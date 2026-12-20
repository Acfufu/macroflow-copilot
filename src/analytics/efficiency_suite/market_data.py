"""Exchange sessions and checked provider decoding. No network during replay."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from src.ingestion.base import IngestionError, RateLimitError
from src.storage.models import ensure_utc_timestamp, validate_efficiency_symbol

from .schemas import EfficiencyTimeframeLiteral, OhlcvBar, is_crypto_symbol

if TYPE_CHECKING:
    from src.ingestion.adapters.market_prices import MarketPricesAdapter

H = timedelta(hours=1)
DAY = 24 * H
STEPS = {"1H": H, "4H": 4 * H, "1D": DAY}
NY = ZoneInfo("America/New_York")


@lru_cache(maxsize=1)
def _calendar():
    import exchange_calendars as xc

    return xc.get_calendar("XNYS", start="1990-01-01", end="2035-12-31")


@lru_cache(maxsize=8192)
def _session(day):
    cal = _calendar()
    if not 1990 <= day.year <= 2035:
        raise ValueError("NO_CALENDAR")
    if not cal.is_session(day):
        return None
    return cal.session_open(day).to_pydatetime(), cal.session_close(day).to_pydatetime()


def grid(symbol: str, tf: str, start: datetime, end: datetime) -> dict[datetime, datetime]:
    start, end = map(ensure_utc_timestamp, (start, end))
    step = STEPS[tf]
    out = {}
    if is_crypto_symbol(symbol):
        epoch = datetime(1970, 1, 1, tzinfo=UTC)
        t = epoch + ((start - epoch) // step) * step
        while t + step <= end:
            if t >= start:
                out[t] = t + step
            t += step
    else:
        day = start.date()
        while day <= end.date():
            session = _session(day)
            if session:
                t, close = session
                while t < close:
                    stop = min(t + step, close)
                    if t >= start and stop <= end:
                        out[t] = stop
                    t = stop
            day += DAY
    return out


@lru_cache(maxsize=8192)
def _daily_slots(symbol, tf, day):
    return list(grid(symbol, tf, day - 14 * DAY, day + DAY).items())


def due(symbol: str, tf: str, cutoff: datetime) -> datetime:
    cutoff = ensure_utc_timestamp(cutoff)
    day = cutoff.replace(hour=0, minute=0, second=0, microsecond=0)
    return next(t for t, end in reversed(_daily_slots(symbol, tf, day)) if end <= cutoff)


def _combine(symbol, tf, start, end, parts, source, venue):
    return OhlcvBar(
        symbol=symbol,
        timeframe=tf,
        observation_ts=start,
        close_ts=end,
        release_timestamp=max([end] + [p.release_timestamp for p in parts]),
        source=source,
        venue=venue,
        open=parts[0].open,
        close=parts[-1].close,
        high=max(p.high for p in parts),
        low=min(p.low for p in parts),
        volume=sum(p.volume for p in parts),
        zero_volume_part=any(p.volume == 0 for p in parts),
    )


def _aggregate(symbol, tf, start, end, rows):
    out = []
    for t, stop in grid(symbol, tf, start, end).items():
        slots = grid(symbol, "1H", t, stop)
        if slots and slots.keys() <= rows.keys():
            parts = [rows[k] for k in slots]
            out.append(_combine(symbol, tf, t, stop, parts, parts[0].source, parts[0].venue))
    return out


def equity_rows(
    symbol: str, tf: str, start: datetime, end: datetime, data: dict[str, Any]
) -> list[OhlcvBar]:
    meta = data["meta"]
    venue = meta["exchangeName"]
    if (
        meta["symbol"] != symbol
        or meta["currency"] != "USD"
        or meta.get("exchangeTimezoneName", "America/New_York") != "America/New_York"
        or venue not in {"PCX", "NMS", "NYQ", "NGM", "NCM", "ASE", "BTS"}
        or venue != {"SPY": "PCX", "QQQ": "NGM"}.get(symbol, venue)
    ):
        raise ValueError("SOURCE_MISMATCH")
    daily = tf == "1D"
    if meta["dataGranularity"] not in ({"1d"} if daily else {"1h", "60m"}):
        raise ValueError("GRANULARITY")
    q = data["indicators"]["quote"][0]
    rawtf = "1D" if daily else "1H"
    slots = grid(symbol, rawtf, start, end)
    rows = {}
    for stamp, o, h, low, c, v in zip(
        data["timestamp"], *(q[k] for k in ("open", "high", "low", "close", "volume")), strict=True
    ):
        t = datetime.fromtimestamp(stamp, UTC)
        if daily:
            session = _session(t.astimezone(NY).date())
            if not session:
                continue
            t = session[0]
        if t not in slots:
            continue
        if t in rows:
            raise ValueError("DUPLICATE")
        if rows and t < next(reversed(rows)):
            raise ValueError("OUT_OF_ORDER")
        if None in (o, h, low, c, v):
            continue
        rows[t] = OhlcvBar(
            symbol=symbol,
            timeframe=rawtf,
            observation_ts=t,
            close_ts=slots[t],
            release_timestamp=slots[t],
            source="YAHOO",
            venue=venue,
            open=o,
            high=h,
            low=low,
            close=c,
            volume=v,
        )
    return _aggregate(symbol, tf, start, end, rows) if tf == "4H" else list(rows.values())


def _source_digest(raw: Any) -> str:
    return hashlib.sha256(
        json.dumps(raw, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _crypto(adapter, sym, tf, start, end, coinbase):
    rawtf = "1H" if coinbase and tf == "4H" else tf
    step = STEPS[rawtf]
    slots = grid(sym, rawtf, start, end)
    if not slots:
        return []
    digests = []
    cursor = next(iter(slots))
    rows = {}
    while cursor + step <= end:
        stop = min(end, cursor + (299 if coinbase else 1000) * step)
        if coinbase:
            page = adapter.get_json(
                f"{adapter.settings.coinbase_exchange_base_url}/products/{sym}-USD/candles",
                params={
                    "start": cursor.isoformat(),
                    "end": stop.isoformat(),
                    "granularity": int(step.total_seconds()),
                },
            )
        else:
            page = adapter.get_json(
                adapter.settings.binance_vision_base_url,
                params={
                    "symbol": sym + "USDT",
                    "interval": tf.lower(),
                    "startTime": int(cursor.timestamp() * 1000),
                    "endTime": int(stop.timestamp() * 1000) - 1,
                    "limit": 1000,
                },
            )
        if not isinstance(page, list):
            raise ValueError("SOURCE_FORMAT")
        if not page:
            raise _Empty("SOURCE_EMPTY")
        digests.append(_source_digest(page))
        before = len(rows)
        for raw in page:
            t = datetime.fromtimestamp(raw[0] if coinbase else raw[0] / 1000, UTC)
            if not cursor <= t < stop or t + step > end:
                continue
            if t not in slots:
                raise ValueError("OFF_GRID")
            if coinbase:
                _, low, h, o, c, v = raw
            else:
                _, o, h, low, c, v, last = raw[:7]
                if last != int((t + step).timestamp() * 1000) - 1:
                    raise ValueError("BAD_CLOSE")
            src = "COINBASE" if coinbase else "BINANCE"
            b = OhlcvBar(
                symbol=sym,
                timeframe=rawtf,
                observation_ts=t,
                close_ts=t + step,
                release_timestamp=t + step,
                open=o,
                high=h,
                low=low,
                close=c,
                volume=v,
                source=src,
                venue=src,
            )
            if t in rows and rows[t] != b:
                raise ValueError("CONFLICT")
            rows[t] = b
        if len(rows) == before:
            raise _Empty("NO_PROGRESS")
        cursor = max(rows) + step
    if rows.keys() != slots.keys():
        raise _Empty("SOURCE_GAP")
    result = _aggregate(sym, tf, start, end, rows) if rawtf != tf else [rows[t] for t in slots]
    digest = _source_digest(digests)
    return [b.model_copy(update={"response_digest": digest}) for b in result]


class _Empty(IngestionError):
    pass


def fetch_bars(
    adapter: MarketPricesAdapter,
    symbol: str,
    tf: EfficiencyTimeframeLiteral,
    start: datetime,
    end: datetime,
    cutoff: datetime | None,
) -> list[OhlcvBar]:
    sym = validate_efficiency_symbol(symbol)
    now = ensure_utc_timestamp(cutoff or datetime.now(UTC))
    start, end = ensure_utc_timestamp(start), min(ensure_utc_timestamp(end), now)
    if start >= end or tf not in STEPS:
        raise ValueError("INVALID_RANGE")
    requested_start = start
    reason = None
    if not is_crypto_symbol(sym):
        if tf != "1D":
            start = max(start, now - 720 * DAY)
        if start >= end:
            raise ValueError("SOURCE_EXHAUSTED")
        result = adapter.get_json(
            f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}",
            params={
                "period1": int(start.timestamp()),
                "period2": int(end.timestamp()),
                "interval": "1d" if tf == "1D" else "1h",
                "includePrePost": "false",
                "includeAdjustedClose": "false",
            },
            headers={"User-Agent": "Mozilla/5.0"},
        )
        data = result["chart"]["result"]
        if not data:
            raise _Empty("SOURCE_EMPTY")
        digest = _source_digest(result)
        rows = [
            b.model_copy(update={"response_digest": digest})
            for b in equity_rows(sym, tf, start, end, data[0])
        ]
    elif symbol.strip().upper().endswith("USD"):
        rows = _crypto(adapter, sym, tf, start, end, True)
    else:
        try:
            rows = _crypto(adapter, sym, tf, start, end, False)
        except IngestionError as exc:
            if not isinstance(exc, (_Empty, RateLimitError)) and not str(exc).startswith(
                ("Transport error", "Server error")
            ):
                raise
            reason = str(exc) if isinstance(exc, _Empty) else "TRANSPORT"
            rows = _crypto(adapter, sym, tf, start, end, True)
    # Only the offline adapter with its own HTTP client and known endpoints can publish.
    trusted = adapter._owns_client
    if rows and rows[0].source == "BINANCE":
        trusted = (
            trusted
            and adapter.settings.binance_vision_base_url
            == "https://data-api.binance.vision/api/v3/klines"
        )
    if rows and rows[0].source == "COINBASE":
        trusted = (
            trusted
            and adapter.settings.coinbase_exchange_base_url == "https://api.exchange.coinbase.com"
        )
    acquired = datetime.now(UTC)
    return [
        b.model_copy(
            update={
                "environment": "PROD" if trusted else "TEST",
                "requested_start": requested_start,
                "effective_start": start,
                "effective_end": end,
                "coverage_clamped": start > requested_start,
                "acquired_at": acquired,
                "release_timestamp": max(acquired, b.release_timestamp),
                "fallback_reason": reason,
            }
        )
        for b in rows
    ]
