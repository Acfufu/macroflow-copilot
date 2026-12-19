"""DuckDB connection manager, idempotent upsert, and point-in-time queries."""

from __future__ import annotations

import json
from collections.abc import Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import duckdb

from src.config.series_registry import assert_allowed_net_liquidity_series
from src.storage.models import RawSeriesRecord, ensure_utc_timestamp

SCHEMA_SQL_PATH = Path(__file__).with_name("schema.sql")

ALLOWED_TABLES: frozenset[str] = frozenset(
    {
        "raw_series",
        "bsadf_critical_values",
        "criticality_signals",
        "facts_snapshots",
        "macro_theses",
        "mcp_audit_logs",
    }
)


def _to_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class MacroFlowDB:
    """Bi-temporal DuckDB database wrapper."""

    def __init__(self, db_path: str | Path = ":memory:") -> None:
        self.db_path = str(db_path)
        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self.conn = duckdb.connect(self.db_path)

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> MacroFlowDB:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def init_schema(self) -> None:
        """Idempotently initialize all 6 core bi-temporal tables."""
        sql = SCHEMA_SQL_PATH.read_text(encoding="utf-8")
        self.conn.execute(sql)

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
