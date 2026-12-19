# Migration 001 — Initial 6-Table Bi-Temporal DuckDB Schema

- **Schema Version**: `1.0.0`
- **Source File**: `src/storage/schema.sql`
- **Phase**: Phase 1 (Scaffolding & Official Data Ingestion)

## Tables Created

1. `raw_series` — Primary key `(series_id, observation_date, release_timestamp)`.
   Stores raw official macro and market series with mandatory bi-temporal timestamps
   (`observation_date` as `DATE`, `release_timestamp` as UTC `TIMESTAMPTZ`).
2. `bsadf_critical_values` — Primary key `(series_id, as_of_date)`.
   Offline Wild Bootstrap critical value cache (recomputed weekly by scheduler).
3. `criticality_signals` — Primary key `(series_id, as_of_date)`.
   Daily BSADF and multi-window DS LPPLS confidence indicator outputs.
4. `facts_snapshots` — Primary key `snapshot_id`.
   Deterministic immutable snapshots consumed by read-only MCP Server.
5. `macro_theses` — Primary key `thesis_id`.
   Macro trade journal and four-layer falsification kill-switch records.
6. `mcp_audit_logs` — Primary key `trace_id`.
   Read-only MCP call audit trail with request arguments and response hash.

## Canonical Unit & Bi-Temporal Invariants

- All USD dollar balance/amount/volume values stored in `raw_series.value` are normalized to `USD_MILLIONS`
  (`FRED:WALCL`, `FRED:WDTGAL`, `FRED:WRESBAL`, `TREASURY:DTS_TGA` are `× 1`; `FRED:RRPONTSYD` is `× 1000`;
  raw USD dollar amounts from NY Fed Repo/SOMA and Treasury Auctions are `× 1e-6`).
- All interest rates, yields, and spreads are normalized to `PERCENT`.
- Original unit and multiplier are preserved in `metadata.raw_unit`, `metadata.canonical_unit`,
  and `metadata.unit_multiplier`.
- Point-in-time queries enforce `release_timestamp <= as_of_timestamp` and pick the latest visible
  `release_timestamp` per `(series_id, observation_date)` to prevent lookahead bias.
