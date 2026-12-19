-- MacroFlow Copilot — 6-Table Bi-Temporal DuckDB Schema (v1.0.0)
-- All timestamps are stored as TIMESTAMPTZ normalized to UTC.

-- 1. Raw macro and market time series (mandatory bi-temporal timestamps)
CREATE TABLE IF NOT EXISTS raw_series (
    series_id VARCHAR NOT NULL,             -- e.g. 'FRED:WALCL', 'NYFED:SOFR', 'MKT:QQQ'
    source VARCHAR NOT NULL,                -- 'FRED', 'NYFED', 'TREASURY', 'OFR', 'FED', 'CFTC', 'MARKET'
    observation_date DATE NOT NULL,         -- Statistical / economic observation date
    release_timestamp TIMESTAMPTZ NOT NULL, -- UTC timestamp when the market actually saw this value
    value DOUBLE,                           -- Canonical normalized float (NULL allowed)
    metadata JSON,                          -- raw_unit, canonical_unit, unit_multiplier, percentiles, etc.
    ingested_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (series_id, observation_date, release_timestamp)
);

-- 2. BSADF Wild Bootstrap critical values cache (recomputed weekly offline)
CREATE TABLE IF NOT EXISTS bsadf_critical_values (
    series_id VARCHAR NOT NULL,
    as_of_date DATE NOT NULL,
    window_size INTEGER NOT NULL,
    r0 DOUBLE NOT NULL,
    bootstrap_replications INTEGER NOT NULL,
    cv_90 DOUBLE NOT NULL,
    cv_95 DOUBLE NOT NULL,
    cv_99 DOUBLE NOT NULL,
    computed_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (series_id, as_of_date)
);

-- 3. Daily criticality signals (BSADF + multi-window DS LPPLS confidence indicators)
CREATE TABLE IF NOT EXISTS criticality_signals (
    series_id VARCHAR NOT NULL,
    track_type VARCHAR NOT NULL,            -- 'ASSET_PRICE' or 'MACRO_DEANCHOR_RATIO'
    as_of_date DATE NOT NULL,
    bsadf_stat DOUBLE,
    bsadf_cv95 DOUBLE,
    bsadf_cv99 DOUBLE,
    bsadf_regime VARCHAR NOT NULL,          -- 'NORMAL', 'EXPLOSIVE_95', 'EXPLOSIVE_99'
    lppls_pos_ci DOUBLE,
    lppls_neg_ci DOUBLE,
    lppls_tc_median_days DOUBLE,
    lppls_tc_iqr_days JSON,
    valid_windows_count INTEGER NOT NULL,
    total_windows_count INTEGER NOT NULL,
    computed_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (series_id, as_of_date)
);

-- 4. Deterministic facts snapshots (immutable read-only payload for MCP Server)
CREATE TABLE IF NOT EXISTS facts_snapshots (
    snapshot_id VARCHAR PRIMARY KEY,
    as_of_timestamp TIMESTAMPTZ NOT NULL,
    regime_state VARCHAR NOT NULL,          -- 'CALM', 'FRICTION', 'DELEVERAGING'
    regime_probs JSON NOT NULL,
    plumbing_status VARCHAR NOT NULL,       -- 'GREEN', 'AMBER', 'RED'
    payload JSON NOT NULL
);

-- 5. Macro trade journal and falsification kill-switches
CREATE TABLE IF NOT EXISTS macro_theses (
    thesis_id VARCHAR PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL,
    instrument VARCHAR NOT NULL,
    direction VARCHAR NOT NULL,             -- 'LONG', 'SHORT', 'CONVEX_SPREAD'
    sizing_params JSON NOT NULL,
    kill_switches JSON NOT NULL,
    status VARCHAR NOT NULL                 -- 'ACTIVE', 'TRIGGERED', 'CLOSED'
);

-- 6. Read-only MCP audit logs
CREATE TABLE IF NOT EXISTS mcp_audit_logs (
    trace_id VARCHAR PRIMARY KEY,
    called_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    endpoint_type VARCHAR NOT NULL,         -- 'RESOURCE' or 'TOOL'
    endpoint_name VARCHAR NOT NULL,
    request_args JSON,
    snapshot_id VARCHAR,
    response_hash VARCHAR NOT NULL
);
