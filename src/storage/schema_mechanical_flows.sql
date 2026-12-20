-- MacroFlow Copilot — Incremental Mechanical Flows & Efficiency Schema (v3.0 / RFC-001)
-- Loaded idempotently alongside core 6-table schema.sql (zero modification to schema.sql).

CREATE TABLE IF NOT EXISTS market_efficiency_metrics (
    symbol VARCHAR NOT NULL,                 -- Canonical symbol: 'SPY', 'QQQ', 'BTC', 'MU' (forbidden: '^SPX')
    timeframe VARCHAR NOT NULL,              -- '1H', '4H', '1D'
    observation_ts TIMESTAMPTZ NOT NULL,     -- Bar open UTC timestamp
    release_timestamp TIMESTAMPTZ NOT NULL,  -- Bar close completion UTC timestamp (bi-temporal PIT)
    e_path DOUBLE NOT NULL,                  -- Raw path efficiency in [0, 1]
    e_path_norm DOUBLE NOT NULL,             -- Random-walk normalized path efficiency = 2 * sqrt(N) * e_path
    e_liq DOUBLE NOT NULL,                   -- Orthogonal volume-price elasticity rolling percentile in [0, 1]
    a_time DOUBLE NOT NULL,                  -- Temporal urgency asymmetry in [-1, 1]
    a_vol DOUBLE NOT NULL,                   -- Volume-price friction asymmetry in [-1, 1]
    regime VARCHAR NOT NULL,                 -- 'VACUUM_TREND' | 'HEAVY_PUSH_EXHAUST' | 'WALL_ABSORPTION' | 'THIN_CHOP_FILTER' | 'TRANSITION'
    PRIMARY KEY (symbol, timeframe, observation_ts)
);
