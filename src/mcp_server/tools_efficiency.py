"""Strictly read-only MCP tools for RFC-001 efficiency_suite.

Both tools:
- Declare ToolAnnotations(readOnlyHint=True, destructiveHint=False, idempotentHint=True, openWorldHint=False)
- Perform zero external network requests, zero business-table writes, and zero implicit DDL
- Write an immutable trace_id audit log entry to ``mcp_audit_logs`` via ``McpAuditLogger``
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from src.analytics.efficiency_suite.efficiency_engine import REGIME_DESCRIPTIONS
from src.analytics.efficiency_suite.journal_tagger import (
    load_trade_journal_csv,
    tag_journal_trades,
)
from src.analytics.efficiency_suite.market_data import due
from src.analytics.efficiency_suite.schemas import (
    series_key,
    validate_efficiency_symbol,
)
from src.analytics.models import DataFreshnessWarning
from src.mcp_server.audit_logger import McpResponseEnvelope
from src.storage.db import publication_guard

if TYPE_CHECKING:
    from src.mcp_server.server import MacroFlowReadOnlyService

_MAX_JOURNAL_CSV_BYTES = 10 * 1024 * 1024
_SUPPORTED_TIMEFRAMES: frozenset[str] = frozenset({"1H", "4H", "1D"})


def default_allowed_csv_roots() -> tuple[Path, ...]:
    """Default read-only directory allowlist for trade journal CSV files."""
    project_root = Path(__file__).resolve().parents[2]
    return (project_root / "data", project_root / "journals")


def validate_readonly_csv_path(
    csv_path: str,
    *,
    allowed_roots: Sequence[Path],
    max_bytes: int = _MAX_JOURNAL_CSV_BYTES,
) -> Path:
    """Validate a user-supplied CSV path against traversal, symlink escape, and allowlist rules."""
    raw = csv_path.strip()
    if not raw:
        raise ValueError("csv_path must not be empty")
    if "\x00" in raw:
        raise ValueError("csv_path must not contain null bytes")
    candidate = Path(raw)
    if ".." in candidate.parts:
        raise ValueError(f"Path traversal segment '..' is forbidden in csv_path: {csv_path!r}")

    resolved = candidate.resolve(strict=True)
    if not resolved.is_file():
        raise ValueError(f"csv_path must refer to a regular file: {csv_path!r}")
    if resolved.suffix.lower() != ".csv":
        raise ValueError(f"csv_path must have .csv extension, got {resolved.suffix!r}")

    resolved_roots = [root.resolve() for root in allowed_roots]
    if not any(resolved.is_relative_to(root) for root in resolved_roots):
        roots_display = [str(r) for r in resolved_roots]
        raise PermissionError(
            f"csv_path {resolved} is outside allowed read-only directories: {roots_display}"
        )

    size_bytes = resolved.stat().st_size
    if size_bytes > max_bytes:
        raise ValueError(
            f"csv_path {resolved.name} ({size_bytes} bytes) exceeds max allowed size ({max_bytes} bytes)"
        )
    return resolved


def _no_efficiency_metrics_warning(symbol: str, timeframe: str) -> DataFreshnessWarning:
    return DataFreshnessWarning(
        code="NO_EFFICIENCY_METRICS",
        series_id=f"EFF:{symbol}:{timeframe}",
        severity="DEGRADED",
        message=(
            f"No eligible version for one or more requested periods for {symbol} ({timeframe}); "
            "no implicit network fetch or DDL was triggered."
        ),
    )


def execute_get_market_efficiency_regime(
    service: MacroFlowReadOnlyService,
    *,
    symbol: str,
    timeframe: str = "4H",
    as_of_date: str | None = None,
    as_of_utc: datetime | None = None,
    lookback_bars: int = 20,
) -> McpResponseEnvelope:
    """Strictly read-only query of latest PIT-visible efficiency metrics and regime."""
    endpoint = "get_market_efficiency_regime"
    canonical_sym = validate_efficiency_symbol(symbol)
    tf = timeframe.strip().upper()
    if tf not in _SUPPORTED_TIMEFRAMES:
        raise ValueError(f"Unsupported timeframe {timeframe!r}; expected one of ['1H', '4H', '1D']")
    if type(lookback_bars) is not int or not (1 <= lookback_bars <= 500):
        raise ValueError(f"lookback_bars must be in [1, 500], got {lookback_bars}")

    now = datetime.now(UTC)
    cutoff = min(as_of_utc or now, now)
    key = series_key(symbol, tf)
    with service._open_request_db() as db:
        expected = due(symbol, tf, cutoff)
        with publication_guard:
            db.conn.execute("BEGIN TRANSACTION READ ONLY")
            try:
                recent, total = db.efficiency_slice(key, cutoff, lookback_bars)
                latest, quality = db.efficiency_at_entries(key, [(expected, cutoff)]).get(
                    cutoff, (None, "STALE" if recent else "NO_VISIBLE_VERSION")
                )
                db.conn.execute("COMMIT")
            except Exception:
                db.conn.execute("ROLLBACK")
                raise
        data = {
            "schema_version": "P06.1",
            "available": latest is not None,
            "quality": quality,
            "symbol": canonical_sym,
            "timeframe": tf,
            "series": key.model_dump(),
            "window_config": {
                "path_window": key.path_window,
                "baseline_window": key.baseline_window,
            },
            "as_of": cutoff.isoformat(),
            "available_at": latest.release_timestamp.isoformat() if latest else None,
            "expected_observation_ts": expected.isoformat(),
            "latest": latest.model_dump(mode="json") if latest else None,
            "regime_description": REGIME_DESCRIPTIONS[latest.regime] if latest else None,
            "total_visible_bars": total,
            "recent_bars": [r.model_dump(mode="json") for r in recent],
        }
        return service.audit_logger.record_and_wrap(
            db,
            endpoint_type="TOOL",
            endpoint_name=endpoint,
            request_args={
                "symbol": canonical_sym,
                "timeframe": tf,
                "lookback_bars": lookback_bars,
                "cutoff": cutoff.isoformat(),
            },
            data=data,
            as_of_timestamp=cutoff,
            data_freshness_warnings=[]
            if latest
            else [_no_efficiency_metrics_warning(canonical_sym, tf)],
        )


def execute_audit_trading_journal_by_efficiency(
    service: MacroFlowReadOnlyService,
    *,
    csv_path: str,
    symbol: str,
    timeframe: str = "4H",
    currency: str | None = None,
    fees: str | None = None,
    single_symbol: bool = False,
) -> McpResponseEnvelope:
    now = datetime.now(UTC)
    tf = timeframe.strip().upper()
    key = series_key(symbol, tf)
    with service._open_request_db() as db:
        safe = validate_readonly_csv_path(csv_path, allowed_roots=service.allowed_csv_roots)
        trades, skipped = load_trade_journal_csv(
            safe, target_symbol=symbol, currency=currency, fees=fees, single_symbol=single_symbol
        )
        if any((t.exit_ts or t.entry_ts) > now for t in trades):
            raise ValueError("FUTURE_TRADE")
        pairs = [
            (due(symbol, tf, t.entry_ts), t.entry_ts)
            for t in trades
            if t.venue == key.venue and t.quote_ccy == key.quote_ccy
        ]
        selected = db.efficiency_at_entries(key, pairs)
        report = tag_journal_trades(
            trades,
            [],
            symbol=symbol,
            timeframe=tf,
            selected=selected,
            skipped_other_symbol_count=skipped,
        )
        data = report.model_dump(mode="json")
        data.update(
            schema_version="P06.1",
            series=key.model_dump(),
            currency=currency,
            pnl_ccy=currency,
            fees=fees,
            note="Retrospective only. Overlap and selection bias may affect groups.",
        )
        return service.audit_logger.record_and_wrap(
            db,
            endpoint_type="TOOL",
            endpoint_name="audit_trading_journal_by_efficiency",
            request_args={"symbol": key.symbol, "timeframe": tf, "single_symbol": single_symbol},
            data=data,
            as_of_timestamp=now,
            data_freshness_warnings=[_no_efficiency_metrics_warning(key.symbol, tf)]
            if report.unmatched_trades
            else [],
        )


def register_efficiency_tools(
    mcp: MCPServer,
    service: MacroFlowReadOnlyService,
    annotations: ToolAnnotations,
) -> None:
    """Register the 2 strictly read-only RFC-001 efficiency tools onto MCPServer."""

    @mcp.tool(
        name="get_market_efficiency_regime",
        description=(
            "Read-only query of bi-temporal path efficiency, orthogonal volume-price elasticity "
            "(e_liq), temporal/volume friction asymmetries, and four-quadrant regime. "
            "Rejects index tickers like ^SPX (use SPY/QQQ/BTC). No network or business writes."
        ),
        annotations=annotations,
    )
    def tool_get_market_efficiency_regime(
        symbol: str,
        timeframe: str = "4H",
        as_of_date: str | None = None,
        lookback_bars: int = 20,
    ) -> dict[str, Any]:
        try:
            return service.get_market_efficiency_regime(
                symbol=symbol,
                timeframe=timeframe,
                as_of_date=as_of_date,
                lookback_bars=lookback_bars,
            ).model_dump(mode="json")
        except (ValueError, PermissionError, FileNotFoundError) as exc:
            raise ToolError("REQUEST_REJECTED") from exc

    @mcp.tool(
        name="audit_trading_journal_by_efficiency",
        description=(
            "Read-only bi-temporal audit of a local trade journal CSV (within allowed data/ or "
            "journals/ roots). Declare currency, fees=NET and single_symbol=true if no ticker column. Strictly matches entries only to closed bars with "
            "release_timestamp <= entry_ts and outputs per-regime win rate, payoff ratio, and expectancy."
        ),
        annotations=annotations,
    )
    def tool_audit_trading_journal_by_efficiency(
        csv_path: str,
        symbol: str,
        timeframe: str = "4H",
        currency: str | None = None,
        fees: str | None = None,
        single_symbol: bool = False,
    ) -> dict[str, Any]:
        try:
            return service.audit_trading_journal_by_efficiency(
                csv_path=csv_path,
                currency=currency,
                fees=fees,
                single_symbol=single_symbol,
                symbol=symbol,
                timeframe=timeframe,
            ).model_dump(mode="json")
        except (ValueError, PermissionError, FileNotFoundError) as exc:
            raise ToolError("REQUEST_REJECTED") from exc
