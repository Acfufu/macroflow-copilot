"""Standalone offline sync CLI for RFC-001 market_efficiency_metrics.

Usage:
    uv run python -m src.analytics.efficiency_suite.sync --symbols SPY QQQ BTC --timeframes 1H 4H 1D

MCP tools remain strictly read-only, zero-network, and zero-write; this CLI is
the sole ingestion entrypoint that fetches closed OHLCV bars and persists
deterministic efficiency metrics into DuckDB.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from src.analytics.efficiency_suite.schemas import (
    EfficiencyTimeframeLiteral,
    is_crypto_symbol,
    validate_efficiency_symbol,
)
from src.config.settings import Settings
from src.ingestion.adapters.market_prices import MarketPricesAdapter
from src.storage.db import MacroFlowDB, PublicationQuarantineError, publication_guard
from src.storage.models import EfficiencySeriesKey, ensure_utc_timestamp

from .efficiency_engine import compute_efficiency_series
from .market_data import due, grid
from .schemas import EfficiencyWindowConfig, OhlcvBar, series_key

_DEFAULT_EQUITY_LOOKBACK_DAYS: dict[EfficiencyTimeframeLiteral, int] = {
    "1H": 90,
    "4H": 240,
    "1D": 400,
}

_DEFAULT_CRYPTO_LOOKBACK_DAYS: dict[EfficiencyTimeframeLiteral, int] = {
    "1H": 30,
    "4H": 80,
    "1D": 260,
}


def default_lookback_days(symbol: str, timeframe: EfficiencyTimeframeLiteral) -> int:
    """Return calendar lookback days providing sufficient warmup for N + M bars."""
    sym = validate_efficiency_symbol(symbol)
    table = (
        _DEFAULT_CRYPTO_LOOKBACK_DAYS if is_crypto_symbol(sym) else _DEFAULT_EQUITY_LOOKBACK_DAYS
    )
    return table[timeframe]


def _digest(raw: str) -> str:
    return hashlib.sha256(raw.encode()).hexdigest()


_writer = threading.Lock()


def _coverage(
    key: EfficiencySeriesKey, bars: Sequence[OhlcvBar], start: datetime, end: datetime
) -> tuple[datetime, datetime]:
    declared = {
        (b.requested_start, b.effective_start, b.effective_end, b.coverage_clamped) for b in bars
    }
    if len(declared) > 1:
        raise ValueError("MIXED_COVERAGE")
    earliest = (
        max(start, end - timedelta(days=720))
        if key.source == "YAHOO" and key.timeframe != "1D"
        else start
    )
    requested, lo, hi, clamped = next(iter(declared), (None, None, None, False))
    if requested is None and lo is None and hi is None and not clamped:
        return earliest, end
    if (
        requested != start
        or lo is None
        or hi is None
        or not earliest <= lo < hi <= end
        or clamped != (lo > start)
    ):
        raise ValueError("INVALID_COVERAGE")
    return ensure_utc_timestamp(lo), ensure_utc_timestamp(hi)


def _revoke(db: MacroFlowDB, run_id: str, reason: str, detected_at: datetime) -> None:
    try:
        db.conn.execute(
            "INSERT INTO efficiency_run_revocations (run_id,reason,detected_at) VALUES (?,?,?)",
            [run_id, reason, detected_at],
        )
    except Exception as exc:
        db.quarantine_publications(run_id)
        raise PublicationQuarantineError(f"REVOCATION_WRITE_FAILED {run_id}") from exc


def _resolve_commit_error(db: MacroFlowDB, run_id: str, detected_at: datetime) -> None:
    """An exception from COMMIT alone cannot distinguish rollback from lost acknowledgement."""
    try:
        db.conn.execute("ROLLBACK")
        return
    except Exception:
        # A disconnected or already committed transaction has nothing left to roll back.
        # Independently check durable state before releasing readers.
        pass

    def verify(store: MacroFlowDB) -> None:
        if store.conn.execute(
            "SELECT 1 FROM efficiency_run_publications WHERE run_id=?", [run_id]
        ).fetchone():
            _revoke(store, run_id, "PUBLICATION_COMMIT_UNCERTAIN", detected_at)

    try:
        if db.db_path == ":memory:":
            verify(db)
        else:
            with MacroFlowDB(db.db_path, existing_only=True) as reopened:
                verify(reopened)
    except PublicationQuarantineError:
        raise
    except Exception as exc:
        db.quarantine_publications(run_id)
        raise PublicationQuarantineError(f"COMMIT_OUTCOME_UNKNOWN {run_id}") from exc


def _publish(
    db: MacroFlowDB,
    key: EfficiencySeriesKey,
    bars: Sequence[OhlcvBar],
    start: datetime,
    end: datetime,
    run_id: str,
    *,
    now_utc: Callable[[], datetime] | None = None,
    commit_lease: timedelta = timedelta(milliseconds=1000),
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Stage data, atomically publish its receipt and status, then wait out the lease."""
    if commit_lease < timedelta(0):
        raise ValueError("NEGATIVE_LEASE")
    clock = now_utc or (lambda: datetime.now(UTC))

    def now() -> datetime:
        return ensure_utc_timestamp(clock())

    with _writer:
        db.check_publication_quarantine()
        staged = _stage(db, key, bars, start, end, run_id, now)
        if staged is None:
            return 0
        count, manifest = staged
        data_committed_at = now()
        con = db.conn
        with publication_guard:
            con.execute("BEGIN")
            try:
                publish_started_at = now()
                published_at = publish_started_at + commit_lease
                pre_commit_deadline = published_at
                con.execute(
                    "INSERT INTO efficiency_run_publications VALUES (?,?,?,?,?)",
                    [run_id, data_committed_at, publish_started_at, published_at, manifest],
                )
                changed = con.execute(
                    "UPDATE efficiency_runs SET status='PUBLISHED' WHERE run_id=? AND status='STAGED'",
                    [run_id],
                ).fetchone()
                if changed != (1,):
                    raise RuntimeError("MISSING_STAGED_RUN")
                if not publish_started_at <= now() <= pre_commit_deadline:
                    raise TimeoutError("PUBLICATION_PRE_COMMIT_TIMEOUT")
            except Exception:
                con.execute("ROLLBACK")
                raise

            try:
                con.execute("COMMIT")
            except Exception:
                _resolve_commit_error(db, run_id, now())
                raise
            observed_commit_done = now()
            if not publish_started_at <= observed_commit_done <= published_at:
                _revoke(db, run_id, "PUBLICATION_LEASE_EXCEEDED", observed_commit_done)
                raise TimeoutError("PUBLICATION_LEASE_EXCEEDED")
        remaining = (published_at - now()).total_seconds()
        while remaining > 0:
            sleep(remaining)
            remaining = (published_at - now()).total_seconds()
        return count


def _stage(
    db: MacroFlowDB,
    key: EfficiencySeriesKey,
    bars: Sequence[OhlcvBar],
    start: datetime,
    end: datetime,
    run_id: str,
    now: Callable[[], datetime],
) -> tuple[int, str] | None:
    """Offline publisher. Derive a new immutable snapshot from retained input versions."""
    if not bars:
        raise ValueError("SOURCE_EMPTY")
    lo, hi = _coverage(key, bars, start, end)
    slots = grid(key.symbol, key.timeframe, lo, hi)
    bars = [OhlcvBar.model_validate(b.model_dump()) for b in bars]
    incoming = {b.observation_ts: b for b in bars}
    if len({b.response_digest for b in bars}) != 1:
        raise ValueError("MIXED_BATCH")
    if list(incoming) != sorted(incoming) or len(incoming) != len(bars):
        raise ValueError("CONFLICT")
    for b in bars:
        if (
            (b.source, b.venue, b.symbol, b.timeframe)
            != (key.source, key.venue, key.symbol, key.timeframe)
            or b.environment != "PROD"
            or not b.response_digest
            or not b.acquired_at
            or not b.close_ts
            or b.close_ts != slots.get(b.observation_ts)
            or b.acquired_at < b.close_ts
        ):
            raise ValueError("UNVERIFIED_INPUT")
    if key != series_key(
        key.instrument,
        key.timeframe,
        EfficiencyWindowConfig(path_window=key.path_window, baseline_window=key.baseline_window),
        venue=key.venue,
    ):
        raise ValueError("UNVERIFIED_KEY")
    if bars[0].effective_start is None and incoming.keys() != slots.keys():
        raise ValueError("UNPROVEN_COVERAGE")
    raw_key = key.model_dump_json()
    batch_hash = _digest(
        f"{start.isoformat()}|{end.isoformat()}|" + "".join(b.model_dump_json() for b in bars)
    )
    acquired = max(b.acquired_at for b in bars)
    if acquired > now():
        raise ValueError("FUTURE_ACQUISITION")
    con = db.conn
    con.execute("BEGIN")
    try:
        previous = con.execute(
            """SELECT r.series_key,r.input_digest,r.status,p.published_at,x.run_id
            FROM efficiency_runs r LEFT JOIN efficiency_run_publications p USING(run_id)
            LEFT JOIN efficiency_run_revocations x USING(run_id)
            WHERE r.run_id=?""",
            [run_id],
        ).fetchone()
        if previous:
            if previous[:2] != (raw_key, batch_hash):
                raise ValueError("RUN_CONFLICT")
            if previous[4] is not None:
                raise ValueError("REVOKED_RUN")
            if previous[2] != "PUBLISHED" or previous[3] is None or previous[3] > now():
                raise ValueError("UNPUBLISHED_RUN")
            con.execute("ROLLBACK")
            return None

        def latest(table: str) -> dict:
            return {
                t.astimezone(UTC): (rev, digest, payload, avail.astimezone(UTC))
                for t, rev, digest, payload, avail in con.execute(
                    f"""
                SELECT observation_ts,revision,{"digest" if table == "efficiency_inputs" else "dependency_digest"},payload,available_at
                FROM {table} JOIN efficiency_runs USING(run_id) INNER JOIN efficiency_run_publications p USING(run_id)
                WHERE series_key=? AND status='PUBLISHED' AND environment='PROD' AND p.published_at<=?
                  AND NOT EXISTS (SELECT 1 FROM efficiency_run_revocations x WHERE x.run_id=p.run_id)
                QUALIFY row_number() OVER(PARTITION BY observation_ts ORDER BY revision DESC)=1
            """,
                    [raw_key, now()],
                ).fetchall()
            }

        inputs = latest("efficiency_inputs")
        results = latest("efficiency_results")
        con.execute(
            "INSERT INTO efficiency_runs VALUES (?,?, 'PROD','STAGED',?,?,?,?,?,?,?)",
            [
                run_id,
                raw_key,
                start,
                lo,
                hi,
                lo > start,
                acquired,
                batch_hash,
                json.dumps(
                    {
                        "fallback": bars[0].fallback_reason,
                        "response_digest": bars[0].response_digest,
                    }
                ),
            ],
        )
        changes = []
        for t in slots:
            b = incoming.get(t)
            digest = _digest(
                b.model_dump_json(
                    exclude={
                        "acquired_at",
                        "release_timestamp",
                        "fallback_reason",
                        "response_digest",
                        "requested_start",
                        "effective_start",
                        "effective_end",
                        "coverage_clamped",
                    }
                )
                if b
                else "GAP"
            )
            rev, old, _, prev_time = inputs.get(t, (0, None, None, t))
            if digest == old:
                continue
            payload = b.model_dump_json() if b else None
            stamp = max(acquired, b.release_timestamp if b else slots[t], prev_time)
            changes.append((run_id, t, stamp, rev + 1, digest, payload))
            inputs[t] = (rev + 1, digest, payload, stamp)
        if changes:
            con.executemany("INSERT INTO efficiency_inputs VALUES (?,?,?,?,?,?)", changes)
        cfg = EfficiencyWindowConfig(
            path_window=key.path_window, baseline_window=key.baseline_window
        )
        archive = {
            t: OhlcvBar.model_validate_json(row[2]) for t, row in sorted(inputs.items()) if row[2]
        }
        computed = {
            m.observation_ts: m
            for m in compute_efficiency_series(list(archive.values()), window_config=cfg)
        }
        timeline = list(
            grid(key.symbol, key.timeframe, min(inputs), max(inputs) + timedelta(days=2))
        )
        width = key.path_window + key.baseline_window
        pending = []
        for i, t in enumerate(timeline):
            if t not in inputs:
                continue
            deps = timeline[max(0, i - width + 1) : i + 1]
            digest = _digest(
                "|".join(f"{inputs[x][0]}:{inputs[x][1]}" if x in inputs else "GAP" for x in deps)
            )
            rev, old, _, prior = results.get(t, (0, None, None, t))
            if digest == old:
                continue
            metric = computed.get(t)
            quality = "OK"
            if any(x not in archive for x in deps):
                quality = "GAP"
            elif any(not archive[x].volume or archive[x].zero_volume_part for x in deps):
                quality = "ZERO_VOLUME"
            elif len(deps) < width:
                quality = "WARMUP"
            elif metric is None:
                quality = "ZERO_RANGE"
            available = max(prior, *(inputs[x][3] for x in deps if x in inputs))
            pending.append((t, rev + 1, digest, quality, metric, available))
        calculated = now()
        output = []
        for t, rev, digest, quality, metric, available in pending:
            stamp = max(calculated, available)
            payload = (
                metric.model_copy(update={"release_timestamp": stamp}).model_dump_json()
                if quality == "OK"
                else None
            )
            output.append((run_id, t, stamp, rev, digest, quality, payload))
        if output:
            con.executemany("INSERT INTO efficiency_results VALUES (?,?,?,?,?,?,?)", output)
        manifest = _digest(
            json.dumps(
                [run_id, raw_key, batch_hash, changes, output], default=str, separators=(",", ":")
            )
        )
        con.execute("COMMIT")
        return sum(row[5] == "OK" for row in output), manifest
    except Exception:
        con.execute("ROLLBACK")
        raise


def sync_efficiency_metrics(
    *,
    symbols: Sequence[str],
    timeframes: Sequence[EfficiencyTimeframeLiteral],
    db_path: Path | None = None,
    lookback_days_override: int | None = None,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    settings = Settings()
    target = Path(db_path) if db_path else settings.db_path
    if lookback_days_override is not None and lookback_days_override <= 0:
        raise ValueError("INVALID_RANGE")
    cutoff = min(ensure_utc_timestamp(now_utc or datetime.now(UTC)), datetime.now(UTC))
    rows = []
    with MacroFlowDB(target) as db, MarketPricesAdapter(settings) as adapter:
        db.migrate_efficiency()
        for sym in symbols:
            for tf in timeframes:
                key = series_key(sym, tf)
                days = lookback_days_override or default_lookback_days(sym, tf)
                start = cutoff - timedelta(days=days)
                run = uuid.uuid4().hex
                row = {"symbol": sym, "timeframe": tf, "run_id": run}
                lo, hi = _coverage(key, [], start, cutoff)
                published = False
                publish_attempted = False
                try:
                    bars = adapter.fetch_ohlcv_bars(sym, tf, start, cutoff, now_utc=cutoff)
                    if not bars:
                        raise ValueError("SOURCE_EMPTY")
                    key = (
                        series_key(sym, tf)
                        if bars[0].source == "BINANCE"
                        else series_key(
                            key.symbol + "-USD" if bars[0].source == "COINBASE" else sym,
                            tf,
                            venue=bars[0].venue,
                        )
                    )
                    lo, hi = _coverage(key, bars, start, cutoff)
                    row.update(
                        requested_start=start.isoformat(),
                        effective_start=lo.isoformat(),
                        effective_end=hi.isoformat(),
                        coverage_clamped=lo > start,
                    )
                    publish_attempted = True
                    count = _publish(db, key, bars, start, cutoff, run)

                    published = True
                    last = db.efficiency_at_entries(
                        key, [(due(sym, tf, cutoff), datetime.now(UTC))]
                    )
                    quality = next(iter(last.values()), (None, "MISSING"))[1]
                    gaps = len(grid(sym, tf, lo, hi)) - len(bars)
                    row.update(
                        status="SUCCESS"
                        if quality == "OK" and not gaps and lo == start
                        else "PARTIAL",
                        quality=quality,
                        gaps=gaps,
                        source=key.source,
                        fallback=bars[0].fallback_reason,
                        bars_fetched=len(bars),
                        metrics_persisted=count,
                    )
                except PublicationQuarantineError:
                    raise
                except Exception as exc:
                    code = str(exc) if str(exc).isidentifier() else type(exc).__name__
                    if published:
                        row.update(status="REPORT_FAILED", publication="PUBLISHED", error=code)
                    elif publish_attempted:
                        row.update(status="FAILED", error=code)
                    else:
                        db.conn.execute(
                            "INSERT OR IGNORE INTO efficiency_runs VALUES (?,?,'PROD','FAILED',?,?,?,?,?,?,?)",
                            [
                                run,
                                key.model_dump_json(),
                                start,
                                lo,
                                hi,
                                lo > start,
                                datetime.now(UTC),
                                "",
                                code,
                            ],
                        )
                        row.update(status="FAILED", error=code)
                rows.append(row)
    counts = {
        status: sum(r["status"] == status for r in rows)
        for status in ("SUCCESS", "PARTIAL", "FAILED", "REPORT_FAILED")
    }
    return {
        "db_path": str(target),
        "as_of_utc": cutoff.isoformat(),
        "results": rows,
        "counts": counts,
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Sync RFC-001 market_efficiency_metrics offline into DuckDB."
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=["SPY", "QQQ", "BTC"],
        help="Symbols to sync (forbidden: index tickers like ^SPX).",
    )
    parser.add_argument(
        "--timeframes",
        nargs="+",
        default=["1H", "4H", "1D"],
        help="Timeframes to sync: 1H, 4H, 1D.",
    )
    parser.add_argument(
        "--db-path",
        type=Path,
        default=None,
        help="Optional DuckDB file path (defaults to Settings.db_path).",
    )
    parser.add_argument(
        "--lookback-days",
        type=int,
        default=None,
        help="Optional calendar lookback override applied to all symbol/timeframe pairs.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> None:
    args = _build_parser().parse_args(argv)
    if args.lookback_days is not None and args.lookback_days <= 0:
        raise ValueError(f"--lookback-days must be positive, got {args.lookback_days}")
    report = sync_efficiency_metrics(
        symbols=args.symbols,
        timeframes=args.timeframes,
        db_path=args.db_path,
        lookback_days_override=args.lookback_days,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if (
        report["counts"]["REPORT_FAILED"]
        or report["counts"]["FAILED"]
        or report["counts"]["PARTIAL"]
    ):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
