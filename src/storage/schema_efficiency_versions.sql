-- 002. Existing core and legacy tables are intentionally outside this migration.
CREATE TABLE IF NOT EXISTS efficiency_runs (
    run_id VARCHAR PRIMARY KEY,
    series_key VARCHAR NOT NULL,
    environment VARCHAR NOT NULL,
    status VARCHAR NOT NULL,
    requested_start TIMESTAMPTZ NOT NULL,
    effective_start TIMESTAMPTZ NOT NULL,
    effective_end TIMESTAMPTZ NOT NULL,
    coverage_clamped BOOLEAN NOT NULL,
    acquired_at TIMESTAMPTZ NOT NULL,
    input_digest VARCHAR NOT NULL,
    detail VARCHAR,
    CHECK (requested_start <= effective_start AND coverage_clamped = (requested_start < effective_start))
);
CREATE TABLE IF NOT EXISTS efficiency_inputs (
    run_id VARCHAR NOT NULL REFERENCES efficiency_runs(run_id),
    observation_ts TIMESTAMPTZ NOT NULL,
    available_at TIMESTAMPTZ NOT NULL,
    revision BIGINT NOT NULL,
    digest VARCHAR NOT NULL,
    payload JSON,
    PRIMARY KEY(run_id,observation_ts)
);
CREATE TABLE IF NOT EXISTS efficiency_results (
    run_id VARCHAR NOT NULL REFERENCES efficiency_runs(run_id),
    observation_ts TIMESTAMPTZ NOT NULL,
    available_at TIMESTAMPTZ NOT NULL,
    revision BIGINT NOT NULL,
    dependency_digest VARCHAR NOT NULL,
    quality VARCHAR NOT NULL,
    payload JSON,
    PRIMARY KEY(run_id,observation_ts)
);

-- Tx 2 inserts this receipt and publishes the staged run atomically.
CREATE TABLE IF NOT EXISTS efficiency_run_publications (
    run_id VARCHAR PRIMARY KEY REFERENCES efficiency_runs(run_id),
    data_committed_at TIMESTAMPTZ NOT NULL,
    publish_started_at TIMESTAMPTZ NOT NULL,
    published_at TIMESTAMPTZ NOT NULL,
    manifest_sha256 VARCHAR NOT NULL,
    CHECK (data_committed_at <= publish_started_at AND publish_started_at <= published_at)
);

-- An append-only veto applies to all cutoffs, including retrospective replay.
CREATE TABLE IF NOT EXISTS efficiency_run_revocations (
    run_id VARCHAR PRIMARY KEY REFERENCES efficiency_run_publications(run_id),
    reason VARCHAR NOT NULL,
    detected_at TIMESTAMPTZ NOT NULL
);
