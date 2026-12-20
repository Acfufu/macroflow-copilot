"""DuckDB connection manager, idempotent upsert, and point-in-time queries."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, date, datetime
from functools import wraps
from pathlib import Path
from threading import RLock
from typing import Any

import duckdb

from src.config.series_registry import assert_allowed_net_liquidity_series
from src.storage.models import (
    BsadfCriticalValueRecord,
    CriticalitySignalRecord,
    EfficiencySeriesKey,
    FactsSnapshotRecord,
    MacroThesisRecord,
    MarketEfficiencyMetricRecord,
    McpAuditLogRecord,
    RawSeriesRecord,
    ThesisStatusLiteral,
    ensure_utc_timestamp,
    validate_efficiency_symbol,
)

SCHEMA_SQL_PATH = Path(__file__).with_name("schema.sql")
SCHEMA_MECHANICAL_FLOWS_SQL_PATH = Path(__file__).with_name("schema_mechanical_flows.sql")

ALLOWED_TABLES: frozenset[str] = frozenset(
    {
        "raw_series",
        "bsadf_critical_values",
        "criticality_signals",
        "facts_snapshots",
        "macro_theses",
        "mcp_audit_logs",
        "market_efficiency_metrics",
    }
)


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class PublicationQuarantineError(RuntimeError):
    """Durable isolation could not be confirmed. Stop serving this store."""


# All application readers share the writer's guard through post-COMMIT verification.
publication_guard = RLock()
_quarantined_files: dict[Path, str] = {}


def _guarded_read(method):
    @wraps(method)
    def read(self, *args, **kwargs):
        with publication_guard:
            self.check_publication_quarantine()
            return method(self, *args, **kwargs)

    return read


def _table_contract(conn: duckdb.DuckDBPyConnection, table: str) -> tuple[list, list]:
    columns = conn.execute(
        """
        SELECT column_name,data_type,is_nullable FROM information_schema.columns
        WHERE table_catalog=current_database() AND table_schema='main' AND table_name=?
        ORDER BY ordinal_position""",
        [table],
    ).fetchall()
    keys = conn.execute(
        """
        SELECT constraint_type,constraint_column_names,referenced_table,referenced_column_names
        FROM duckdb_constraints() WHERE database_name=current_database() AND schema_name='main'
        AND table_name=? AND constraint_type IN ('PRIMARY KEY','FOREIGN KEY')
        ORDER BY constraint_type,constraint_column_names""",
        [table],
    ).fetchall()
    return columns, keys


def _visible_metric(payload: str, published_at: datetime) -> MarketEfficiencyMetricRecord:
    record = MarketEfficiencyMetricRecord.model_validate_json(payload)
    return record.model_copy(
        update={"release_timestamp": max(record.release_timestamp, _to_utc(published_at))}
    )


class MacroFlowDB:
    """Bi-temporal DuckDB database wrapper."""

    def __init__(self, db_path: str | Path = ":memory:", *, existing_only: bool = False) -> None:
        self.db_path = str(db_path)
        if existing_only:
            if not Path(self.db_path).is_file() or Path(self.db_path).stat().st_size == 0:
                raise FileNotFoundError("AUDIT_UNAVAILABLE")
        elif self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(self.db_path)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> MacroFlowDB:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def init_schema(self) -> None:
        """Idempotently initialize core 6 tables and incremental RFC-001 schema."""
        sql = SCHEMA_SQL_PATH.read_text(encoding="utf-8")
        self.conn.execute(sql)
        mech_sql = SCHEMA_MECHANICAL_FLOWS_SQL_PATH.read_text(encoding="utf-8")
        self.conn.execute(mech_sql)

    def list_tables(self) -> list[str]:
        rows = self.conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'main' ORDER BY table_name"
        ).fetchall()
        return [r[0] for r in rows]

    def upsert_raw_series(self, records: Sequence[RawSeriesRecord]) -> int:
        """Idempotently upsert bi-temporal records into raw_series."""
        if not records:
            return 0
        ingested_at = datetime.now(UTC)
        payload = [
            (
                rec.series_id,
                rec.source,
                rec.observation_date,
                ensure_utc_timestamp(rec.release_timestamp),
                rec.value,
                json.dumps(rec.metadata, ensure_ascii=False, sort_keys=True),
                ingested_at,
            )
            for rec in records
        ]
        self.conn.executemany(
            """
            INSERT INTO raw_series (
                series_id, source, observation_date, release_timestamp, value, metadata, ingested_at
            )
            VALUES (?, ?, ?, ?, ?, CAST(? AS JSON), ?)
            ON CONFLICT (series_id, observation_date, release_timestamp)
            DO UPDATE SET
                source = EXCLUDED.source,
                value = EXCLUDED.value,
                metadata = EXCLUDED.metadata,
                ingested_at = EXCLUDED.ingested_at
            """,
            payload,
        )
        return len(payload)

    def query_pit(
        self,
        series_id: str,
        as_of_timestamp: datetime,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[RawSeriesRecord]:
        """Strict Point-in-Time bi-temporal query preventing any lookahead leakage.

        Only considers rows with ``release_timestamp <= as_of_timestamp`` and keeps
        the latest visible release for each ``observation_date``.
        """
        as_of_utc = ensure_utc_timestamp(as_of_timestamp)
        clauses = ["series_id = ?", "release_timestamp <= ?"]
        params: list[Any] = [series_id, as_of_utc]
        if start_date is not None:
            clauses.append("observation_date >= ?")
            params.append(start_date)
        if end_date is not None:
            clauses.append("observation_date <= ?")
            params.append(end_date)

        where_sql = " AND ".join(clauses)
        rows = self.conn.execute(
            f"""
            SELECT series_id, source, observation_date, release_timestamp, value, metadata
            FROM raw_series
            WHERE {where_sql}
            QUALIFY ROW_NUMBER() OVER (
                PARTITION BY series_id, observation_date
                ORDER BY release_timestamp DESC
            ) = 1
            ORDER BY observation_date ASC
            """,
            params,
        ).fetchall()

        results: list[RawSeriesRecord] = []
        for sid, src, obs_dt, rel_ts, val, meta_raw in rows:
            meta = json.loads(meta_raw) if isinstance(meta_raw, str) else (meta_raw or {})
            results.append(
                RawSeriesRecord(
                    series_id=sid,
                    source=src,
                    observation_date=obs_dt,
                    release_timestamp=_to_utc(rel_ts),
                    value=val,
                    metadata=meta,
                )
            )
        return results

    def query_wednesday_net_liquidity_alignment(
        self,
        as_of_timestamp: datetime | None = None,
    ) -> list[dict[str, Any]]:
        """Return Wednesday-aligned WALCL / WDTGAL / RRPONTSYD rows (USD_MILLIONS).

        Strictly excludes non-Wednesday observations and forbids WTREGEN.
        """
        for sid in ("FRED:WALCL", "FRED:WDTGAL", "FRED:RRPONTSYD"):
            assert_allowed_net_liquidity_series(sid)

        if as_of_timestamp is not None:
            as_of_utc = ensure_utc_timestamp(as_of_timestamp)
            time_filter = "AND release_timestamp <= ?"
            params: list[Any] = [as_of_utc]
        else:
            time_filter = ""
            params = []

        rows = self.conn.execute(
            f"""
            WITH latest AS (
                SELECT series_id, observation_date, release_timestamp, value
                FROM raw_series
                WHERE series_id IN ('FRED:WALCL', 'FRED:WDTGAL', 'FRED:RRPONTSYD')
                  AND EXTRACT(DOW FROM observation_date) = 3
                  {time_filter}
                QUALIFY ROW_NUMBER() OVER (
                    PARTITION BY series_id, observation_date
                    ORDER BY release_timestamp DESC
                ) = 1
            )
            SELECT
                w.observation_date,
                w.value AS walcl_usd_m,
                t.value AS wdtgal_usd_m,
                r.value AS rrpontsyd_usd_m,
                (w.value - t.value - r.value) AS net_liquidity_usd_m
            FROM latest w
            INNER JOIN latest t
                ON w.observation_date = t.observation_date AND t.series_id = 'FRED:WDTGAL'
            INNER JOIN latest r
                ON w.observation_date = r.observation_date AND r.series_id = 'FRED:RRPONTSYD'
            WHERE w.series_id = 'FRED:WALCL'
              AND w.value IS NOT NULL
              AND t.value IS NOT NULL
              AND r.value IS NOT NULL
            ORDER BY w.observation_date ASC
            """,
            params,
        ).fetchall()

        return [
            {
                "observation_date": obs_dt,
                "walcl_usd_m": walcl,
                "wdtgal_usd_m": wdtgal,
                "rrpontsyd_usd_m": rrp,
                "net_liquidity_usd_m": net_liq,
            }
            for obs_dt, walcl, wdtgal, rrp, net_liq in rows
        ]

    def count_rows_by_source(self, table_name: str = "raw_series") -> dict[str, int]:
        if table_name != "raw_series":
            raise ValueError("count_rows_by_source only supports raw_series")
        rows = self.conn.execute(
            "SELECT source, COUNT(*) FROM raw_series GROUP BY source ORDER BY source"
        ).fetchall()
        return {src: int(cnt) for src, cnt in rows}

    def export_table_to_parquet(self, table_name: str, output_path: Path) -> Path:
        """Export an allowlisted DuckDB table to Parquet."""
        if table_name not in ALLOWED_TABLES:
            raise ValueError(f"Table {table_name!r} is not in allowlist {sorted(ALLOWED_TABLES)}")
        output_path.parent.mkdir(parents=True, exist_ok=True)
        escaped = str(output_path).replace("'", "''")
        self.conn.execute(f"COPY {table_name} TO '{escaped}' (FORMAT PARQUET)")
        return output_path

    def upsert_bsadf_critical_values(
        self,
        records: Sequence[BsadfCriticalValueRecord],
    ) -> int:
        """Idempotently upsert offline Wild Bootstrap critical values."""
        if not records:
            return 0
        computed_at = datetime.now(UTC)
        payload = [
            (
                rec.series_id,
                rec.as_of_date,
                rec.window_size,
                rec.r0,
                rec.bootstrap_replications,
                rec.cv_90,
                rec.cv_95,
                rec.cv_99,
                computed_at,
            )
            for rec in records
        ]
        self.conn.executemany(
            """
            INSERT INTO bsadf_critical_values (
                series_id, as_of_date, window_size, r0, bootstrap_replications,
                cv_90, cv_95, cv_99, computed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT (series_id, as_of_date)
            DO UPDATE SET
                window_size = EXCLUDED.window_size,
                r0 = EXCLUDED.r0,
                bootstrap_replications = EXCLUDED.bootstrap_replications,
                cv_90 = EXCLUDED.cv_90,
                cv_95 = EXCLUDED.cv_95,
                cv_99 = EXCLUDED.cv_99,
                computed_at = EXCLUDED.computed_at
            """,
            payload,
        )
        return len(payload)

    def query_latest_bsadf_cv(
        self,
        series_id: str,
        as_of_date: date,
    ) -> BsadfCriticalValueRecord | None:
        """Return latest cached BSADF critical values with ``as_of_date <= target``."""
        row = self.conn.execute(
            """
            SELECT series_id, as_of_date, window_size, r0, bootstrap_replications,
                   cv_90, cv_95, cv_99
            FROM bsadf_critical_values
            WHERE series_id = ? AND as_of_date <= ?
            ORDER BY as_of_date DESC
            LIMIT 1
            """,
            [series_id, as_of_date],
        ).fetchone()
        if row is None:
            return None
        return BsadfCriticalValueRecord(
            series_id=row[0],
            as_of_date=row[1],
            window_size=int(row[2]),
            r0=float(row[3]),
            bootstrap_replications=int(row[4]),
            cv_90=float(row[5]),
            cv_95=float(row[6]),
            cv_99=float(row[7]),
        )

    def upsert_criticality_signals(
        self,
        records: Sequence[CriticalitySignalRecord],
    ) -> int:
        """Idempotently upsert daily BSADF/LPPLS criticality signals."""
        if not records:
            return 0
        computed_at = datetime.now(UTC)
        payload = [
            (
                rec.series_id,
                rec.track_type,
                rec.as_of_date,
                rec.bsadf_stat,
                rec.bsadf_cv95,
                rec.bsadf_cv99,
                rec.bsadf_regime,
                rec.lppls_pos_ci,
                rec.lppls_neg_ci,
                rec.lppls_tc_median_days,
                (
                    json.dumps(list(rec.lppls_tc_iqr_days))
                    if rec.lppls_tc_iqr_days is not None
                    else None
                ),
                rec.valid_windows_count,
                rec.total_windows_count,
                computed_at,
            )
            for rec in records
        ]
        self.conn.executemany(
            """
            INSERT INTO criticality_signals (
                series_id, track_type, as_of_date, bsadf_stat, bsadf_cv95, bsadf_cv99,
                bsadf_regime, lppls_pos_ci, lppls_neg_ci, lppls_tc_median_days,
                lppls_tc_iqr_days, valid_windows_count, total_windows_count, computed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CAST(? AS JSON), ?, ?, ?)
            ON CONFLICT (series_id, as_of_date)
            DO UPDATE SET
                track_type = EXCLUDED.track_type,
                bsadf_stat = EXCLUDED.bsadf_stat,
                bsadf_cv95 = EXCLUDED.bsadf_cv95,
                bsadf_cv99 = EXCLUDED.bsadf_cv99,
                bsadf_regime = EXCLUDED.bsadf_regime,
                lppls_pos_ci = EXCLUDED.lppls_pos_ci,
                lppls_neg_ci = EXCLUDED.lppls_neg_ci,
                lppls_tc_median_days = EXCLUDED.lppls_tc_median_days,
                lppls_tc_iqr_days = EXCLUDED.lppls_tc_iqr_days,
                valid_windows_count = EXCLUDED.valid_windows_count,
                total_windows_count = EXCLUDED.total_windows_count,
                computed_at = EXCLUDED.computed_at
            """,
            payload,
        )
        return len(payload)

    def query_criticality_history(
        self,
        series_id: str,
        as_of_date: date,
        lookback_rows: int = 30,
    ) -> list[CriticalitySignalRecord]:
        """Return trailing criticality signals up to ``as_of_date`` in chronological ASC order."""
        rows = self.conn.execute(
            """
            SELECT series_id, track_type, as_of_date, bsadf_stat, bsadf_cv95, bsadf_cv99,
                   bsadf_regime, lppls_pos_ci, lppls_neg_ci, lppls_tc_median_days,
                   lppls_tc_iqr_days, valid_windows_count, total_windows_count
            FROM criticality_signals
            WHERE series_id = ? AND as_of_date <= ?
            ORDER BY as_of_date DESC
            LIMIT ?
            """,
            [series_id, as_of_date, lookback_rows],
        ).fetchall()
        results: list[CriticalitySignalRecord] = []
        for r in reversed(rows):
            iqr_raw = r[10]
            iqr_val: tuple[float, float] | None = None
            if iqr_raw is not None:
                parsed = json.loads(iqr_raw) if isinstance(iqr_raw, str) else iqr_raw
                if isinstance(parsed, (list, tuple)) and len(parsed) == 2:
                    iqr_val = (float(parsed[0]), float(parsed[1]))
            results.append(
                CriticalitySignalRecord(
                    series_id=r[0],
                    track_type=r[1],
                    as_of_date=r[2],
                    bsadf_stat=r[3],
                    bsadf_cv95=r[4],
                    bsadf_cv99=r[5],
                    bsadf_regime=r[6],
                    lppls_pos_ci=r[7],
                    lppls_neg_ci=r[8],
                    lppls_tc_median_days=r[9],
                    lppls_tc_iqr_days=iqr_val,
                    valid_windows_count=int(r[11]),
                    total_windows_count=int(r[12]),
                )
            )
        return results

    def upsert_facts_snapshot(self, record: FactsSnapshotRecord) -> None:
        """Idempotently store an immutable facts_payload snapshot."""
        self.conn.execute(
            """
            INSERT INTO facts_snapshots (
                snapshot_id, as_of_timestamp, regime_state, regime_probs, plumbing_status, payload
            )
            VALUES (?, ?, ?, CAST(? AS JSON), ?, CAST(? AS JSON))
            ON CONFLICT (snapshot_id)
            DO UPDATE SET
                as_of_timestamp = EXCLUDED.as_of_timestamp,
                regime_state = EXCLUDED.regime_state,
                regime_probs = EXCLUDED.regime_probs,
                plumbing_status = EXCLUDED.plumbing_status,
                payload = EXCLUDED.payload
            """,
            [
                record.snapshot_id,
                ensure_utc_timestamp(record.as_of_timestamp),
                record.regime_state,
                json.dumps(record.regime_probs, ensure_ascii=False, sort_keys=True),
                record.plumbing_status,
                json.dumps(record.payload, ensure_ascii=False, sort_keys=True, default=str),
            ],
        )

    def get_latest_facts_snapshot(self) -> FactsSnapshotRecord | None:
        """Return the most recent facts_snapshots row by as_of_timestamp."""
        row = self.conn.execute(
            """
            SELECT snapshot_id, as_of_timestamp, regime_state, regime_probs, plumbing_status, payload
            FROM facts_snapshots
            ORDER BY as_of_timestamp DESC
            LIMIT 1
            """
        ).fetchone()
        if row is None:
            return None
        probs = json.loads(row[3]) if isinstance(row[3], str) else (row[3] or {})
        payload = json.loads(row[5]) if isinstance(row[5], str) else (row[5] or {})
        return FactsSnapshotRecord(
            snapshot_id=row[0],
            as_of_timestamp=_to_utc(row[1]),
            regime_state=row[2],
            regime_probs=probs,
            plumbing_status=row[4],
            payload=payload,
        )

    def list_facts_snapshots(self, *, limit: int = 30) -> list[dict[str, Any]]:
        """Return recent facts_snapshots metadata summaries without loading full payloads."""
        rows = self.conn.execute(
            """
            SELECT snapshot_id, as_of_timestamp, regime_state, regime_probs, plumbing_status
            FROM facts_snapshots
            ORDER BY as_of_timestamp DESC
            LIMIT ?
            """,
            [limit],
        ).fetchall()
        results: list[dict[str, Any]] = []
        for row in rows:
            probs = json.loads(row[3]) if isinstance(row[3], str) else (row[3] or {})
            results.append(
                {
                    "snapshot_id": row[0],
                    "as_of_timestamp": _to_utc(row[1]),
                    "regime_state": row[2],
                    "regime_probs": probs,
                    "plumbing_status": row[4],
                }
            )
        return results

    def get_facts_snapshot_by_id(self, snapshot_id: str) -> FactsSnapshotRecord | None:
        """Return a specific facts_snapshots row by snapshot_id."""
        row = self.conn.execute(
            """
            SELECT snapshot_id, as_of_timestamp, regime_state, regime_probs, plumbing_status, payload
            FROM facts_snapshots
            WHERE snapshot_id = ?
            LIMIT 1
            """,
            [snapshot_id],
        ).fetchone()
        if row is None:
            return None
        probs = json.loads(row[3]) if isinstance(row[3], str) else (row[3] or {})
        payload = json.loads(row[5]) if isinstance(row[5], str) else (row[5] or {})
        return FactsSnapshotRecord(
            snapshot_id=row[0],
            as_of_timestamp=_to_utc(row[1]),
            regime_state=row[2],
            regime_probs=probs,
            plumbing_status=row[4],
            payload=payload,
        )

    def upsert_macro_thesis(self, record: MacroThesisRecord) -> None:
        """Idempotently upsert a macro trade thesis and its kill-switch config."""
        self.conn.execute(
            """
            INSERT INTO macro_theses (
                thesis_id, created_at, instrument, direction, sizing_params, kill_switches, status
            )
            VALUES (?, ?, ?, ?, CAST(? AS JSON), CAST(? AS JSON), ?)
            ON CONFLICT (thesis_id)
            DO UPDATE SET
                created_at = EXCLUDED.created_at,
                instrument = EXCLUDED.instrument,
                direction = EXCLUDED.direction,
                sizing_params = EXCLUDED.sizing_params,
                kill_switches = EXCLUDED.kill_switches,
                status = EXCLUDED.status
            """,
            [
                record.thesis_id,
                ensure_utc_timestamp(record.created_at),
                record.instrument,
                record.direction,
                json.dumps(record.sizing_params, ensure_ascii=False, sort_keys=True, default=str),
                json.dumps(record.kill_switches, ensure_ascii=False, sort_keys=True, default=str),
                record.status,
            ],
        )

    def query_macro_theses(
        self,
        status: ThesisStatusLiteral | None = "ACTIVE",
    ) -> list[MacroThesisRecord]:
        """Query macro_theses rows optionally filtered by status (None returns all)."""
        if status is None:
            rows = self.conn.execute(
                """
                SELECT thesis_id, created_at, instrument, direction,
                       sizing_params, kill_switches, status
                FROM macro_theses
                ORDER BY created_at DESC, thesis_id ASC
                """
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT thesis_id, created_at, instrument, direction,
                       sizing_params, kill_switches, status
                FROM macro_theses
                WHERE status = ?
                ORDER BY created_at DESC, thesis_id ASC
                """,
                [status],
            ).fetchall()

        results: list[MacroThesisRecord] = []
        for thesis_id, created_at, instrument, direction, sizing_raw, ks_raw, st in rows:
            sizing = json.loads(sizing_raw) if isinstance(sizing_raw, str) else (sizing_raw or {})
            ks = json.loads(ks_raw) if isinstance(ks_raw, str) else (ks_raw or {})
            results.append(
                MacroThesisRecord(
                    thesis_id=thesis_id,
                    created_at=_to_utc(created_at),
                    instrument=instrument,
                    direction=direction,
                    sizing_params=sizing,
                    kill_switches=ks,
                    status=st,
                )
            )
        return results

    def update_macro_thesis_status(
        self,
        thesis_id: str,
        status: ThesisStatusLiteral,
    ) -> bool:
        """Update the status of an existing macro thesis. Returns True if a row matched."""
        exists = self.conn.execute(
            "SELECT 1 FROM macro_theses WHERE thesis_id = ?",
            [thesis_id],
        ).fetchone()
        if exists is None:
            return False
        self.conn.execute(
            "UPDATE macro_theses SET status = ? WHERE thesis_id = ?",
            [status, thesis_id],
        )
        return True

    def insert_mcp_audit_log(self, record: McpAuditLogRecord) -> None:
        """Strictly append-only insert into mcp_audit_logs (no UPDATE/DELETE)."""
        called_at = (
            ensure_utc_timestamp(record.called_at)
            if record.called_at is not None
            else datetime.now(UTC)
        )
        self.conn.execute(
            """
            INSERT INTO mcp_audit_logs (
                trace_id, called_at, endpoint_type, endpoint_name,
                request_args, snapshot_id, response_hash
            )
            VALUES (?, ?, ?, ?, CAST(? AS JSON), ?, ?)
            """,
            [
                record.trace_id,
                called_at,
                record.endpoint_type,
                record.endpoint_name,
                json.dumps(record.request_args, ensure_ascii=False, sort_keys=True, default=str),
                record.snapshot_id,
                record.response_hash,
            ],
        )

    def query_mcp_audit_logs(
        self,
        *,
        limit: int = 50,
        endpoint_name: str | None = None,
    ) -> list[McpAuditLogRecord]:
        """Read-only query of mcp_audit_logs ordered newest first."""
        if limit <= 0:
            raise ValueError(f"limit must be positive, got {limit}")
        if endpoint_name is not None:
            rows = self.conn.execute(
                """
                SELECT trace_id, called_at, endpoint_type, endpoint_name,
                       request_args, snapshot_id, response_hash
                FROM mcp_audit_logs
                WHERE endpoint_name = ?
                ORDER BY called_at DESC, trace_id DESC
                LIMIT ?
                """,
                [endpoint_name, limit],
            ).fetchall()
        else:
            rows = self.conn.execute(
                """
                SELECT trace_id, called_at, endpoint_type, endpoint_name,
                       request_args, snapshot_id, response_hash
                FROM mcp_audit_logs
                ORDER BY called_at DESC, trace_id DESC
                LIMIT ?
                """,
                [limit],
            ).fetchall()

        results: list[McpAuditLogRecord] = []
        for trace_id, called_at, ep_type, ep_name, req_raw, snap_id, resp_hash in rows:
            req_args = json.loads(req_raw) if isinstance(req_raw, str) else (req_raw or {})
            results.append(
                McpAuditLogRecord(
                    trace_id=trace_id,
                    called_at=_to_utc(called_at) if called_at is not None else None,
                    endpoint_type=ep_type,
                    endpoint_name=ep_name,
                    request_args=req_args,
                    snapshot_id=snap_id,
                    response_hash=resp_hash,
                )
            )
        return results

    def quarantine_publications(self, run_id: str) -> None:
        """Fail closed within this process if the append-only veto cannot be persisted."""
        with publication_guard:
            if self.db_path == ":memory:":
                self._blocked_run = run_id
            else:
                _quarantined_files[Path(self.db_path).resolve()] = run_id

    def check_publication_quarantine(self) -> None:
        with publication_guard:
            run_id = (
                getattr(self, "_blocked_run", None)
                if self.db_path == ":memory:"
                else _quarantined_files.get(Path(self.db_path).resolve())
            )
            if run_id is not None:
                raise PublicationQuarantineError(f"PUBLICATION_QUARANTINE_REQUIRED {run_id}")

    def migrate_efficiency(self) -> None:
        sql = Path(__file__).with_name("schema_efficiency_versions.sql").read_text(encoding="utf8")
        # Compile the single canonical DDL in isolation before touching the target.
        with duckdb.connect(":memory:") as reference:
            reference.execute(sql)
            expected = {
                t: _table_contract(reference, t)
                for (t,) in reference.execute("SHOW TABLES").fetchall()
            }
        self.conn.execute("BEGIN")
        try:
            existing = set(self.list_tables())
            for table in existing & expected.keys():
                if _table_contract(self.conn, table) != expected[table]:
                    raise ValueError(f"SCHEMA_MISMATCH {table}")
            self.conn.execute(sql)
            for table, contract in expected.items():
                if _table_contract(self.conn, table) != contract:
                    raise ValueError(f"SCHEMA_MISMATCH {table}")
            self.conn.execute("COMMIT")
        except Exception:
            self.conn.execute("ROLLBACK")
            raise

    @_guarded_read
    def efficiency_slice(
        self,
        key: EfficiencySeriesKey,
        cutoff: datetime,
        limit: int | None,
        *,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> tuple[list[MarketEfficiencyMetricRecord], int]:
        cutoff = ensure_utc_timestamp(cutoff)
        if limit is not None and limit < 1:
            raise ValueError("invalid limit")
        if not self.has_efficiency_versions():
            return [], 0
        rows = self.conn.execute(
            """
            WITH visible AS (
                SELECT v.*,p.published_at FROM efficiency_results v JOIN efficiency_runs r USING(run_id)
                INNER JOIN efficiency_run_publications p USING(run_id)
                WHERE r.series_key=? AND r.status='PUBLISHED' AND NOT EXISTS (
                    SELECT 1 FROM efficiency_run_revocations x WHERE x.run_id=p.run_id
                ) AND r.environment='PROD'
                  AND v.available_at<=? AND p.published_at<=? AND v.observation_ts>=coalesce(?,v.observation_ts)
                  AND v.observation_ts<coalesce(?,'infinity'::TIMESTAMPTZ)
                QUALIFY row_number() OVER(PARTITION BY observation_ts ORDER BY greatest(available_at,published_at) DESC, revision DESC)=1
            ) SELECT payload,count(*) OVER(),published_at FROM visible WHERE quality='OK'
              ORDER BY observation_ts DESC LIMIT ?
        """,
            [
                key.model_dump_json(),
                cutoff,
                cutoff,
                ensure_utc_timestamp(start) if start else None,
                ensure_utc_timestamp(end) if end else None,
                limit,
            ],
        ).fetchall()
        total = rows[0][1] if rows else 0
        return [_visible_metric(row[0], row[2]) for row in reversed(rows)], total

    def has_efficiency_versions(self) -> bool:
        return {
            "efficiency_runs",
            "efficiency_inputs",
            "efficiency_results",
            "efficiency_run_publications",
            "efficiency_run_revocations",
        } <= set(self.list_tables())

    @_guarded_read
    def efficiency_at_entries(
        self, key: EfficiencySeriesKey, pairs: Sequence[tuple[datetime, datetime]]
    ) -> dict[datetime, tuple[MarketEfficiencyMetricRecord | None, str]]:
        if not pairs or not self.has_efficiency_versions():
            return {}
        obs, entries = zip(*pairs, strict=True)
        rows = self.conn.execute(
            """
            WITH needed AS (SELECT DISTINCT unnest(?::TIMESTAMPTZ[]) AS obs,unnest(?::TIMESTAMPTZ[]) AS cutoff)
            SELECT cutoff,v.payload,v.quality,p.published_at FROM needed JOIN efficiency_results v ON v.observation_ts=obs AND v.available_at<=cutoff
            JOIN efficiency_runs r USING(run_id)
            INNER JOIN efficiency_run_publications p USING(run_id)
            WHERE p.published_at<=cutoff AND r.series_key=? AND r.environment='PROD' AND r.status='PUBLISHED' AND NOT EXISTS (
                    SELECT 1 FROM efficiency_run_revocations x WHERE x.run_id=p.run_id
                )
            QUALIFY row_number() OVER(PARTITION BY cutoff ORDER BY greatest(available_at,published_at) DESC,revision DESC)=1
        """,
            [
                list(map(ensure_utc_timestamp, obs)),
                list(map(ensure_utc_timestamp, entries)),
                key.model_dump_json(),
            ],
        ).fetchall()
        return {
            _to_utc(t): (
                _visible_metric(raw, published_at) if raw and quality == "OK" else None,
                quality,
            )
            for t, raw, quality, published_at in rows
        }

    def query_market_efficiency_pit(
        self,
        symbol: str,
        timeframe: str,
        *,
        as_of_timestamp: datetime,
        start_ts: datetime | None = None,
        end_ts: datetime | None = None,
        limit: int | None = None,
        key: EfficiencySeriesKey | None = None,
    ) -> list[MarketEfficiencyMetricRecord]:
        from src.analytics.efficiency_suite.schemas import series_key

        selected = key or series_key(symbol, timeframe)
        if selected.symbol != validate_efficiency_symbol(symbol) or selected.timeframe != timeframe:
            raise ValueError("KEY_MISMATCH")
        return self.efficiency_slice(selected, as_of_timestamp, limit, start=start_ts, end=end_ts)[
            0
        ]

    def query_latest_market_efficiency(
        self, symbol: str, timeframe: str, *, as_of_timestamp: datetime
    ) -> MarketEfficiencyMetricRecord | None:
        from src.analytics.efficiency_suite.market_data import due

        rows = self.query_market_efficiency_pit(
            symbol, timeframe, as_of_timestamp=as_of_timestamp, limit=1
        )
        return (
            rows[-1]
            if rows and rows[-1].observation_ts == due(symbol, timeframe, as_of_timestamp)
            else None
        )
