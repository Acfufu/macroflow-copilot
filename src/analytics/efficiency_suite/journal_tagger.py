"""Bi-temporal point-in-time trade journal tagger and regime pivot builder (RFC-001).

Strictly enforces ``bar.release_timestamp <= trade.entry_ts`` so an in-progress
1H/4H/1D bar can NEVER leak into a trade's entry efficiency tag.
"""

from __future__ import annotations

import csv
import math
import re
from bisect import bisect_right
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from src.analytics.efficiency_suite.schemas import (
    EfficiencyTimeframeLiteral,
    JournalAuditReport,
    MarketEfficiencyMetricRecord,
    RegimePerformanceSummary,
    TaggedTradeRecord,
    TradeJournalEntry,
    is_crypto_symbol,
    series_key,
    validate_efficiency_symbol,
)
from src.storage.models import ensure_utc_timestamp

from .market_data import due

_ENTRY_TS_ALIASES: tuple[str, ...] = (
    "entry_ts",
    "entry_time",
    "entry_timestamp",
    "timestamp",
    "open_time",
)
_PNL_ALIASES: tuple[str, ...] = ("pnl", "net_pnl", "realized_pnl")
_TRADE_ID_ALIASES: tuple[str, ...] = ("trade_id", "id")
_SYMBOL_ALIASES: tuple[str, ...] = ("symbol", "ticker")
_SIDE_ALIASES: tuple[str, ...] = ("side", "direction")
_EXIT_TS_ALIASES: tuple[str, ...] = ("exit_ts", "exit_time", "close_time")
_R_MULT_ALIASES: tuple[str, ...] = ("r_multiple", "r")

_ORDERED_REGIMES: tuple[str, ...] = (
    "VACUUM_TREND",
    "HEAVY_PUSH_EXHAUST",
    "WALL_ABSORPTION",
    "THIN_CHOP_FILTER",
    "TRANSITION",
)


def _find_column(header_map: dict[str, str], aliases: Sequence[str]) -> str | None:
    if sum(k in header_map for k in aliases) > 1:
        raise ValueError("AMBIGUOUS_HEADER")
    for alias in aliases:
        if alias in header_map:
            return header_map[alias]
    return None


def _parse_utc_iso_timestamp(raw: str, field_name: str, row_idx: int) -> datetime:
    text = raw.strip()
    if not text:
        raise ValueError(f"Row {row_idx}: empty {field_name}")
    iso_candidate = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        parsed = datetime.fromisoformat(iso_candidate)
    except ValueError as exc:
        raise ValueError(
            f"Row {row_idx}: invalid {field_name} {raw!r}; expected timezone-aware ISO-8601 timestamp"
        ) from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(
            f"Row {row_idx}: naive {field_name} {raw!r} forbidden; include explicit timezone offset or 'Z'"
        )
    return ensure_utc_timestamp(parsed)


def _parse_finite_float(raw: str, field_name: str, row_idx: int) -> float:
    text = raw.strip()
    if not re.fullmatch(r"[+-]?[0-9]+(?:[.][0-9]+)?", text):
        raise ValueError("AMBIGUOUS_NUMBER")
    if not text:
        raise ValueError(f"Row {row_idx}: empty {field_name}")
    try:
        val = float(text)
    except ValueError as exc:
        raise ValueError(f"Row {row_idx}: invalid numeric {field_name} {raw!r}") from exc
    if not math.isfinite(val):
        raise ValueError(f"Row {row_idx}: non-finite {field_name} {raw!r}")
    return val


def load_trade_journal_csv(
    csv_path: Path,
    *,
    target_symbol: str | None = None,
    currency: str | None = None,
    fees: str | None = None,
    single_symbol: bool = False,
    max_bytes: int = 10 * 1024 * 1024,
    max_rows: int = 50_000,
) -> tuple[list[TradeJournalEntry], int]:
    """Load historical trades from a read-only CSV file with strict UTC timestamps.

    Explicit market identity is retained. Bare crypto assets without venue remain
    unmatched. A missing symbol column requires an explicit single-market declaration.
    """
    if not currency or not re.fullmatch("[A-Z]{3,5}", currency) or fees != "NET":
        raise ValueError("DECLARE_CURRENCY_AND_NET_FEES")
    seen = set()
    file_size = csv_path.stat().st_size
    if file_size > max_bytes:
        raise ValueError(
            f"Journal CSV {csv_path.name} ({file_size} bytes) exceeds limit ({max_bytes} bytes)"
        )

    canonical_target = (
        validate_efficiency_symbol(target_symbol) if target_symbol is not None else None
    )
    target = series_key(target_symbol, "1H") if target_symbol else None
    trades: list[TradeJournalEntry] = []
    skipped_other_symbol = 0

    with csv_path.open(mode="r", encoding="utf-8-sig", newline="") as fh:
        reader = csv.DictReader(fh, strict=True)
        if reader.fieldnames is None:
            raise ValueError(f"Journal CSV {csv_path.name} has no header row")

        header_map = {h.strip().lower(): h for h in reader.fieldnames if h is not None}
        if len(header_map) != len(reader.fieldnames):
            raise ValueError("DUPLICATE_HEADER")
        col_entry = _find_column(header_map, _ENTRY_TS_ALIASES)
        col_pnl = _find_column(header_map, _PNL_ALIASES)
        if col_entry is None:
            raise ValueError(
                f"Journal CSV missing entry timestamp column; expected one of {_ENTRY_TS_ALIASES}"
            )
        if col_pnl is None:
            raise ValueError(f"Journal CSV missing PnL column; expected one of {_PNL_ALIASES}")

        col_id = _find_column(header_map, _TRADE_ID_ALIASES)
        col_sym = _find_column(header_map, _SYMBOL_ALIASES)
        col_instrument = header_map.get("instrument")
        col_venue = _find_column(header_map, ("venue", "exchange"))
        col_quote = _find_column(header_map, ("quote_ccy", "quote_currency"))
        col_side = _find_column(header_map, _SIDE_ALIASES)
        col_exit = _find_column(header_map, _EXIT_TS_ALIASES)
        col_r = _find_column(header_map, _R_MULT_ALIASES)

        if not col_sym and not col_instrument and not (single_symbol and canonical_target):
            raise ValueError("DECLARE_SINGLE_SYMBOL")
        for row_idx, row in enumerate(reader, start=1):
            if row_idx > max_rows:
                raise ValueError(f"Journal CSV exceeds maximum row limit ({max_rows})")
            if None in row or None in row.values():
                raise ValueError("MALFORMED_ROW")
            for field in ("currency", "pnl_ccy", "pnl_currency", "ccy", "fees", "fee_basis"):
                if field in header_map and row[header_map[field]].strip() != (
                    fees if field in {"fees", "fee_basis"} else currency
                ):
                    raise ValueError("UNIT_MISMATCH")
            if not any((v or "").strip() for v in row.values()):
                continue

            symbol_text = row[col_sym].strip().upper() if col_sym else None
            instrument = row[col_instrument].strip().upper() if col_instrument else None
            if col_sym and not symbol_text or col_instrument and not instrument:
                raise ValueError("EMPTY_SYMBOL")
            raw = instrument or symbol_text or target_symbol
            if canonical_target and validate_efficiency_symbol(raw) != canonical_target:
                skipped_other_symbol += 1
                continue
            identity = dict(
                symbol=symbol_text or raw,
                instrument=raw,
                venue=row[col_venue] if col_venue else None,
                quote_ccy=row[col_quote] if col_quote else None,
                pnl_ccy=currency,
            )
            raw_id = (row.get(col_id) or "").strip() if col_id is not None else ""
            duplicate_key = raw_id or tuple(row.values())
            if duplicate_key in seen:
                raise ValueError("DUPLICATE_TRADE")
            seen.add(duplicate_key)
            trade_id = raw_id or f"trade_{row_idx:05d}"
            entry_ts = _parse_utc_iso_timestamp(row.get(col_entry) or "", col_entry, row_idx)
            pnl = _parse_finite_float(row.get(col_pnl) or "", col_pnl, row_idx)
            side = (
                (row.get(col_side) or "").strip().upper() or None if col_side is not None else None
            )

            exit_ts: datetime | None = None
            if col_exit is not None:
                raw_exit = (row.get(col_exit) or "").strip()
                if raw_exit:
                    exit_ts = _parse_utc_iso_timestamp(raw_exit, col_exit, row_idx)

            r_multiple: float | None = None
            if col_r is not None:
                raw_r = (row.get(col_r) or "").strip()
                if raw_r:
                    r_multiple = _parse_finite_float(raw_r, col_r, row_idx)

            trade = TradeJournalEntry(
                trade_id=trade_id,
                entry_ts=entry_ts,
                pnl=pnl,
                **identity,
                side=side,
                exit_ts=exit_ts,
                r_multiple=r_multiple,
            )
            if (
                target
                and trade.venue
                and (trade.venue, trade.quote_ccy) != (target.venue, target.quote_ccy)
            ):
                skipped_other_symbol += 1
                continue
            trades.append(trade)

    return trades, skipped_other_symbol


def _compute_group_summary(
    regime_label: str,
    group: Sequence[TaggedTradeRecord],
) -> RegimePerformanceSummary:
    count = len(group)
    if count == 0:
        return RegimePerformanceSummary(
            regime=regime_label,
            trade_count=0,
            win_count=0,
            loss_count=0,
            breakeven_count=0,
            win_rate=None,
            avg_win=None,
            avg_loss=None,
            payoff_ratio=None,
            expectancy=None,
            total_pnl=0.0,
            avg_e_path_norm=None,
            avg_e_liq=None,
        )

    wins = [t.pnl for t in group if t.pnl > 0.0]
    losses = [abs(t.pnl) for t in group if t.pnl < 0.0]
    breakeven = count - len(wins) - len(losses)
    total_pnl = sum(t.pnl for t in group)
    avg_win = (sum(wins) / len(wins)) if wins else None
    avg_loss = (sum(losses) / len(losses)) if losses else None
    payoff_ratio = (
        round(avg_win / avg_loss, 6)
        if (avg_win is not None and avg_loss is not None and avg_loss > 0.0)
        else None
    )
    e_paths = [t.e_path_norm for t in group if t.e_path_norm is not None]
    e_liqs = [t.e_liq for t in group if t.e_liq is not None]

    return RegimePerformanceSummary(
        regime=regime_label,
        trade_count=count,
        win_count=len(wins),
        loss_count=len(losses),
        breakeven_count=breakeven,
        win_rate=round(len(wins) / count, 6),
        avg_win=round(avg_win, 6) if avg_win is not None else None,
        avg_loss=round(avg_loss, 6) if avg_loss is not None else None,
        payoff_ratio=payoff_ratio,
        expectancy=round(total_pnl / count, 6),
        total_pnl=round(total_pnl, 6),
        avg_e_path_norm=round(sum(e_paths) / len(e_paths), 6) if e_paths else None,
        avg_e_liq=round(sum(e_liqs) / len(e_liqs), 6) if e_liqs else None,
    )


def tag_journal_trades(
    trades: Sequence[TradeJournalEntry],
    metrics: Sequence[MarketEfficiencyMetricRecord],
    *,
    symbol: str,
    timeframe: EfficiencyTimeframeLiteral,
    skipped_other_symbol_count: int = 0,
    selected: dict[datetime, tuple[MarketEfficiencyMetricRecord | None, str]] | None = None,
) -> JournalAuditReport:
    """Tag each trade strictly with the latest closed bar where release_timestamp <= entry_ts."""
    canonical_sym = validate_efficiency_symbol(symbol)
    tf = timeframe.strip().upper()
    if tf not in {"1H", "4H", "1D"}:
        raise ValueError(f"Unsupported timeframe {timeframe!r}; expected one of ['1H', '4H', '1D']")

    target = series_key(symbol, tf)
    indexed = {}
    for m in sorted(metrics, key=lambda m: m.release_timestamp):
        if m.symbol == canonical_sym and m.timeframe == tf:
            indexed.setdefault(m.observation_ts, []).append(m)
    tagged: list[TaggedTradeRecord] = []
    matched_count = 0
    unmatched_count = 0

    for trade in trades:
        entry_utc = ensure_utc_timestamp(trade.entry_ts)
        if trade.symbol and trade.symbol != canonical_sym:
            raise ValueError("WRONG_SYMBOL")
        identity = trade.model_dump(
            include={"canonical_asset", "instrument", "venue", "quote_ccy", "pnl_ccy"}
        )
        if is_crypto_symbol(canonical_sym) and not trade.venue:
            bar, reason = None, "AMBIGUOUS_INSTRUMENT"
        elif trade.venue and (trade.venue, trade.quote_ccy) != (target.venue, target.quote_ccy):
            bar, reason = None, "MARKET_MISMATCH"
        elif selected is not None:
            bar, reason = selected.get(entry_utc, (None, "MISSING_OR_NOT_YET_VISIBLE"))
        else:
            versions = indexed.get(due(symbol, tf, entry_utc), [])
            idx = bisect_right(versions, entry_utc, key=lambda row: row.release_timestamp) - 1
            bar = versions[idx] if idx >= 0 else None
            reason = "STALE_OR_MISSING" if not versions else "NOT_YET_VISIBLE"
        if bar is None:
            unmatched_count += 1
            tagged.append(
                TaggedTradeRecord(
                    **identity,
                    trade_id=trade.trade_id,
                    entry_ts=entry_utc,
                    pnl=trade.pnl,
                    symbol=trade.symbol or canonical_sym,
                    side=trade.side,
                    r_multiple=trade.r_multiple,
                    regime="UNMATCHED",
                    reason=reason,
                )
            )
        else:
            matched_count += 1
            staleness_hours = round((entry_utc - bar.release_timestamp).total_seconds() / 3600.0, 4)
            tagged.append(
                TaggedTradeRecord(
                    **identity,
                    trade_id=trade.trade_id,
                    entry_ts=entry_utc,
                    pnl=trade.pnl,
                    symbol=trade.symbol or canonical_sym,
                    side=trade.side,
                    r_multiple=trade.r_multiple,
                    matched_observation_ts=bar.observation_ts,
                    matched_release_timestamp=bar.release_timestamp,
                    staleness_hours=staleness_hours,
                    e_path=bar.e_path,
                    e_path_norm=bar.e_path_norm,
                    e_liq=bar.e_liq,
                    a_time=bar.a_time,
                    a_vol=bar.a_vol,
                    regime=bar.regime,
                )
            )

    grouped: dict[str, list[TaggedTradeRecord]] = {r: [] for r in _ORDERED_REGIMES}
    unmatched_group: list[TaggedTradeRecord] = []
    for item in tagged:
        if item.regime == "UNMATCHED":
            unmatched_group.append(item)
        else:
            grouped[item.regime].append(item)

    pivot = [_compute_group_summary(r, grouped[r]) for r in _ORDERED_REGIMES]
    if unmatched_group:
        pivot.append(_compute_group_summary("UNMATCHED", unmatched_group))

    overall = _compute_group_summary("OVERALL", tagged)
    return JournalAuditReport(
        symbol=canonical_sym,
        timeframe=tf,  # type: ignore[arg-type]
        total_trades=len(tagged),
        coverage=matched_count / len(tagged) if tagged else None,
        matched_summary=_compute_group_summary(
            "MATCHED", [t for t in tagged if t.regime != "UNMATCHED"]
        ),
        matched_trades=matched_count,
        unmatched_trades=unmatched_count,
        skipped_other_symbol_count=skipped_other_symbol_count,
        overall_win_rate=overall.win_rate,
        overall_payoff_ratio=overall.payoff_ratio,
        overall_expectancy=overall.expectancy,
        overall_total_pnl=overall.total_pnl,
        regime_pivot=pivot,
        tagged_trades=tagged,
    )
