"""Pydantic v2 schemas and window profiles for the efficiency_suite engine (RFC-001)."""

from __future__ import annotations

import math
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from src.storage.models import (
    FORBIDDEN_INDEX_SYMBOLS,
    EfficiencyRegimeLiteral,
    EfficiencySeriesKey,
    EfficiencyTimeframeLiteral,
    MarketEfficiencyMetricRecord,
    ensure_utc_timestamp,
    validate_efficiency_symbol,
)

CRYPTO_CANONICAL_SYMBOLS: frozenset[str] = frozenset({"BTC", "ETH"})


def is_crypto_symbol(symbol: str) -> bool:
    """Return True if the canonicalized symbol belongs to 24/7 UTC crypto markets."""
    return validate_efficiency_symbol(symbol) in CRYPTO_CANONICAL_SYMBOLS


class EfficiencyWindowConfig(BaseModel, extra="forbid", frozen=True):
    """Causal path window (N) and rolling elasticity baseline window (M)."""

    path_window: int = Field(ge=2)
    baseline_window: int = Field(ge=2)


EQUITY_WINDOW_PROFILES: dict[EfficiencyTimeframeLiteral, EfficiencyWindowConfig] = {
    "1H": EfficiencyWindowConfig(path_window=14, baseline_window=140),
    "4H": EfficiencyWindowConfig(path_window=10, baseline_window=100),
    "1D": EfficiencyWindowConfig(path_window=10, baseline_window=120),
}

CRYPTO_WINDOW_PROFILES: dict[EfficiencyTimeframeLiteral, EfficiencyWindowConfig] = {
    "1H": EfficiencyWindowConfig(path_window=24, baseline_window=240),
    "4H": EfficiencyWindowConfig(path_window=12, baseline_window=120),
    "1D": EfficiencyWindowConfig(path_window=10, baseline_window=120),
}


def get_default_window_config(
    symbol: str,
    timeframe: EfficiencyTimeframeLiteral,
) -> EfficiencyWindowConfig:
    """Resolve RFC-001 default (N, M) window configuration for symbol and timeframe."""
    tf = timeframe.strip().upper()
    if tf not in {"1H", "4H", "1D"}:
        raise ValueError(f"Unsupported timeframe {timeframe!r}; expected one of ['1H', '4H', '1D']")
    profiles = CRYPTO_WINDOW_PROFILES if is_crypto_symbol(symbol) else EQUITY_WINDOW_PROFILES
    return profiles[tf]  # type: ignore[index]


class OhlcvBar(BaseModel, extra="forbid"):
    """Closed bi-temporal OHLCV bar consumed strictly by the backend efficiency engine."""

    symbol: str = Field(min_length=1)
    timeframe: EfficiencyTimeframeLiteral
    observation_ts: datetime
    release_timestamp: datetime
    close_ts: datetime | None = None
    source: str = "UNKNOWN"
    requested_start: datetime | None = None
    effective_start: datetime | None = None
    effective_end: datetime | None = None
    coverage_clamped: bool = False
    response_digest: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    zero_volume_part: bool = False
    environment: Literal["PROD", "TEST", "MOCK", "UNKNOWN"] = "UNKNOWN"
    acquired_at: datetime | None = None
    source_published_at: datetime | None = None
    venue: str = "UNKNOWN"
    fallback_reason: str | None = None
    open: float
    high: float
    low: float
    close: float
    volume: float

    @field_validator("symbol")
    @classmethod
    def _validate_symbol(cls, v: str) -> str:
        return validate_efficiency_symbol(v)

    @field_validator("timeframe", mode="before")
    @classmethod
    def _normalize_timeframe(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip().upper()
        return v

    @field_validator("observation_ts", "release_timestamp")
    @classmethod
    def _normalize_utc(cls, v: datetime) -> datetime:
        return ensure_utc_timestamp(v)

    @model_validator(mode="after")
    def _validate_bar(self) -> OhlcvBar:
        if self.close_ts and ensure_utc_timestamp(self.close_ts) <= self.observation_ts:
            raise ValueError("INVALID_CLOSE")
        stamps = [self.release_timestamp]
        for field in ("close_ts", "acquired_at", "source_published_at"):
            value = getattr(self, field)
            if value is not None:
                stamps.append(ensure_utc_timestamp(value))
        self.release_timestamp = max(stamps)
        if self.release_timestamp <= self.observation_ts:
            raise ValueError(
                f"release_timestamp ({self.release_timestamp.isoformat()}) must be >= "
                f"observation_ts ({self.observation_ts.isoformat()})"
            )
        for name in ("open", "high", "low", "close", "volume"):
            val = getattr(self, name)
            if not math.isfinite(val):
                raise ValueError(f"{name} must be finite, got {val!r}")
        if self.open <= 0.0 or self.high <= 0.0 or self.low <= 0.0 or self.close <= 0.0:
            raise ValueError(
                f"OHLC prices must be strictly positive for {self.symbol} @ {self.observation_ts.isoformat()}"
            )
        max_oc = max(self.open, self.close)
        min_oc = min(self.open, self.close)
        if self.high < max_oc:
            raise ValueError(f"high ({self.high}) < max(open, close) ({max_oc})")
        if self.low > min_oc:
            raise ValueError(f"low ({self.low}) > min(open, close) ({min_oc})")
        if self.volume < 0.0:
            raise ValueError(f"volume must be non-negative, got {self.volume}")
        return self


class JournalIdentity(BaseModel):
    """Execution identity is independent of the PnL accounting unit."""

    canonical_asset: str | None = None
    instrument: str | None = None
    venue: str | None = None
    quote_ccy: str | None = None
    pnl_ccy: str | None = None


class TradeJournalEntry(JournalIdentity):
    """Single historical trade record parsed from a read-only CSV journal."""

    trade_id: str = Field(min_length=1)
    entry_ts: datetime
    pnl: float
    symbol: str | None = None
    side: str | None = None
    exit_ts: datetime | None = None
    r_multiple: float | None = None

    @model_validator(mode="before")
    @classmethod
    def _identity(cls, values: Any) -> Any:
        if not isinstance(values, dict):
            return values
        data = dict(values)
        raw = data.get("instrument") or data.get("symbol") or data.get("canonical_asset")
        if not raw:
            return data
        raw = raw.strip().upper()
        asset = validate_efficiency_symbol(raw)
        for field in ("symbol", "canonical_asset"):
            declared = data.get(field)
            if declared and validate_efficiency_symbol(declared) != asset:
                raise ValueError("ASSET_CONFLICT")
            if (
                declared
                and declared.upper() != asset
                and series_key(declared, "1H").instrument != series_key(raw, "1H").instrument
            ):
                raise ValueError("PAIR_CONFLICT")
        venue = (data.get("venue") or "").strip().upper() or None
        quote = (data.get("quote_ccy") or "").strip().upper() or None
        data.update(
            symbol=asset, canonical_asset=asset, instrument=raw, venue=venue, quote_ccy=quote
        )
        if is_crypto_symbol(asset) and raw == asset:
            if venue is None:
                return data
            if venue not in {"BINANCE", "COINBASE"}:
                raise ValueError("UNSUPPORTED_VENUE")
            raw = asset + ("-USD" if venue == "COINBASE" else "USDT")
        key = series_key(raw, "1H", venue=venue)
        if quote and quote != key.quote_ccy:
            raise ValueError("QUOTE_CONFLICT")
        data.update(venue=key.venue, quote_ccy=key.quote_ccy)
        return data

    @field_validator("symbol")
    @classmethod
    def _validate_optional_symbol(cls, v: str | None) -> str | None:
        if v is None:
            return None
        stripped = v.strip()
        return validate_efficiency_symbol(stripped) if stripped else None

    @field_validator("entry_ts")
    @classmethod
    def _normalize_entry_ts(cls, v: datetime) -> datetime:
        return ensure_utc_timestamp(v)

    @field_validator("exit_ts")
    @classmethod
    def _normalize_exit_ts(cls, v: datetime | None) -> datetime | None:
        return ensure_utc_timestamp(v) if v is not None else None

    @model_validator(mode="after")
    def _validate_numeric(self) -> TradeJournalEntry:
        if self.exit_ts and self.exit_ts < self.entry_ts:
            raise ValueError("reversed trade")
        if not math.isfinite(self.pnl):
            raise ValueError(f"pnl must be finite, got {self.pnl!r}")
        if self.r_multiple is not None and not math.isfinite(self.r_multiple):
            raise ValueError(f"r_multiple must be finite, got {self.r_multiple!r}")
        return self


class TaggedTradeRecord(JournalIdentity):
    """Trade annotated strictly with the latest closed bar where release_timestamp <= entry_ts."""

    trade_id: str
    entry_ts: datetime
    pnl: float
    symbol: str
    side: str | None = None
    r_multiple: float | None = None
    reason: str | None = None
    matched_observation_ts: datetime | None = None
    matched_release_timestamp: datetime | None = None
    staleness_hours: float | None = None
    e_path: float | None = None
    e_path_norm: float | None = None
    e_liq: float | None = None
    a_time: float | None = None
    a_vol: float | None = None
    regime: EfficiencyRegimeLiteral | Literal["UNMATCHED"]


class RegimePerformanceSummary(BaseModel):
    """Aggregated journal statistics partitioned by efficiency regime."""

    regime: str
    trade_count: int
    win_count: int
    loss_count: int
    breakeven_count: int
    win_rate: float | None
    avg_win: float | None = None
    avg_loss: float | None = None
    payoff_ratio: float | None = None
    expectancy: float | None
    total_pnl: float
    avg_e_path_norm: float | None = None
    avg_e_liq: float | None = None


class JournalAuditReport(BaseModel):
    """Complete read-only efficiency regime audit across a trade journal."""

    symbol: str
    timeframe: EfficiencyTimeframeLiteral
    matched_summary: RegimePerformanceSummary
    coverage: float | None
    total_trades: int
    matched_trades: int
    unmatched_trades: int
    skipped_other_symbol_count: int = 0
    overall_win_rate: float | None
    overall_payoff_ratio: float | None = None
    overall_expectancy: float | None
    overall_total_pnl: float
    regime_pivot: list[RegimePerformanceSummary]
    tagged_trades: list[TaggedTradeRecord]


__all__ = [
    "CRYPTO_CANONICAL_SYMBOLS",
    "CRYPTO_WINDOW_PROFILES",
    "EQUITY_WINDOW_PROFILES",
    "FORBIDDEN_INDEX_SYMBOLS",
    "EfficiencyRegimeLiteral",
    "EfficiencyTimeframeLiteral",
    "EfficiencyWindowConfig",
    "JournalAuditReport",
    "MarketEfficiencyMetricRecord",
    "OhlcvBar",
    "RegimePerformanceSummary",
    "TaggedTradeRecord",
    "TradeJournalEntry",
    "get_default_window_config",
    "is_crypto_symbol",
    "validate_efficiency_symbol",
    "series_key",
]


def series_key(
    symbol: str,
    tf: EfficiencyTimeframeLiteral,
    config: EfficiencyWindowConfig | None = None,
    venue: str | None = None,
) -> EfficiencySeriesKey:
    sym = validate_efficiency_symbol(symbol)
    cfg = config or get_default_window_config(sym, tf)
    crypto = is_crypto_symbol(sym)
    source = (
        ("COINBASE" if symbol.upper().strip().endswith("USD") else "BINANCE") if crypto else "YAHOO"
    )
    place = (
        source
        if crypto
        else {"SPY": "PCX", "QQQ": "NGM", "GLD": "PCX", "TLT": "NGM", "MU": "NMS"}.get(
            sym, venue or "NMS"
        )
    )
    if venue and place != venue:
        raise ValueError("VENUE_MISMATCH")
    return EfficiencySeriesKey(
        symbol=sym,
        timeframe=tf,
        source=source,
        venue=place,
        instrument=sym + ("USDT" if source == "BINANCE" else "-USD" if crypto else ""),
        quote_ccy="USDT" if source == "BINANCE" else "USD",
        adjustment="SPOT" if crypto else "YAHOO_QUOTE_NO_ADJCLOSE",
        grain="1H" if tf == "4H" and source != "BINANCE" else tf,
        calendar_version="UTC-1" if crypto else "XNYS-4.13.4",
        **cfg.model_dump(),
    )
