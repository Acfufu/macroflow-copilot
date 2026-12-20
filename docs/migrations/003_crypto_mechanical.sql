-- RFC-002: additive, offline-only migration.
CREATE TABLE IF NOT EXISTS crypto_venue_metrics (
    venue VARCHAR NOT NULL,
    symbol VARCHAR NOT NULL,
    quote_ccy VARCHAR NOT NULL,
    observation_ts TIMESTAMPTZ NOT NULL,
    release_timestamp TIMESTAMPTZ NOT NULL,
    spot_price DOUBLE NOT NULL,
    oi_usd DOUBLE NOT NULL,
    oi_btc DOUBLE NOT NULL,
    funding_rate_interval DOUBLE NOT NULL,
    funding_interval_hours INTEGER NOT NULL,
    bid_depth_2pct_usd DOUBLE,
    ask_depth_2pct_usd DOUBLE,
    funding_rate_ann DOUBLE NOT NULL,
    ingested_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (venue, symbol, quote_ccy, observation_ts, release_timestamp),
    CHECK (release_timestamp >= observation_ts)
);

CREATE TABLE IF NOT EXISTS crypto_etf_daily_flows (
    ticker VARCHAR NOT NULL,
    observation_date DATE NOT NULL,
    release_timestamp TIMESTAMPTZ NOT NULL,
    net_flow_usd DOUBLE NOT NULL,
    aum_usd DOUBLE,
    provider VARCHAR NOT NULL DEFAULT 'CSV',
    ingested_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (ticker, observation_date, release_timestamp),
    CHECK (release_timestamp >= ((observation_date + INTERVAL '36 hours') AT TIME ZONE 'UTC'))
);
