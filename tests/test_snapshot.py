"""End-to-end offline snapshot builder tests (facts_payload & DuckDB persistence)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np

from src.analytics.positioning_flows import CFTC_TFF_CONTRACTS
from src.analytics.snapshot import build_facts_payload
from src.storage.db import MacroFlowDB
from src.storage.models import BsadfCriticalValueRecord, RawSeriesRecord


def test_build_facts_payload_end_to_end_offline(db: MacroFlowDB, tmp_path: Path) -> None:
    n_days = 90
    start_dt = date(2026, 9, 1)
    dates = [start_dt + timedelta(days=i) for i in range(n_days)]
    rng = np.random.default_rng(2026)

    rows: list[RawSeriesRecord] = []
    spy_p = 550.0 * np.exp(np.cumsum(rng.normal(0.0002, 0.009, n_days)))
    tlt_p = 95.0 * np.exp(np.cumsum(rng.normal(0.0, 0.006, n_days)))
    qqq_p = 480.0 * np.exp(np.cumsum(rng.normal(0.0003, 0.011, n_days)))
    gld_p = 240.0 * np.exp(np.cumsum(rng.normal(0.0002, 0.008, n_days)))
    btc_p = 90_000.0 * np.exp(np.cumsum(rng.normal(0.0005, 0.025, n_days)))

    for i, d in enumerate(dates):
        rel = datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)
        if d.weekday() == 2:  # Wednesday
            rows.append(RawSeriesRecord(series_id="FRED:WALCL", source="FRED", observation_date=d, release_timestamp=rel, value=6_750_000.0))
            rows.append(RawSeriesRecord(series_id="FRED:WDTGAL", source="FRED", observation_date=d, release_timestamp=rel, value=900_000.0))
            rows.append(RawSeriesRecord(series_id="FRED:RRPONTSYD", source="FRED", observation_date=d, release_timestamp=rel, value=10_000.0))
            rows.append(RawSeriesRecord(series_id="FRED:WRESBAL", source="FRED", observation_date=d, release_timestamp=rel, value=3_000_000.0))
        if d.weekday() < 5:
            rows.append(RawSeriesRecord(series_id="FRED:IORB", source="FRED", observation_date=d, release_timestamp=rel, value=4.15))
            rows.append(RawSeriesRecord(series_id="NYFED:SOFR", source="NYFED", observation_date=d, release_timestamp=rel, value=4.16, metadata={"p99": 4.21, "median": 4.16}))
            rows.append(RawSeriesRecord(series_id="NYFED:EFFR", source="NYFED", observation_date=d, release_timestamp=rel, value=4.14))
            rows.append(RawSeriesRecord(series_id="NYFED:TGCR", source="NYFED", observation_date=d, release_timestamp=rel, value=4.15))
            rows.append(RawSeriesRecord(series_id="NYFED:SRF_TAKEUP", source="NYFED", observation_date=d, release_timestamp=rel, value=250.0))
            rows.append(RawSeriesRecord(series_id="OFR:REPO-DVP_AR_G30-P", source="OFR", observation_date=d, release_timestamp=rel, value=4.18))
            rows.append(RawSeriesRecord(series_id="FRED:DGS10", source="FRED", observation_date=d, release_timestamp=rel, value=4.40 + 0.002 * i))
            rows.append(RawSeriesRecord(series_id="FRED:DGS2", source="FRED", observation_date=d, release_timestamp=rel, value=4.20 + 0.001 * i))
            rows.append(RawSeriesRecord(series_id="FRED:T10YIE", source="FRED", observation_date=d, release_timestamp=rel, value=2.30))
            rows.append(RawSeriesRecord(series_id="FRED:DTWEXBGS", source="FRED", observation_date=d, release_timestamp=rel, value=124.0))
            rows.append(RawSeriesRecord(series_id="FRED:BAMLH0A0HYM2", source="FRED", observation_date=d, release_timestamp=rel, value=3.10))
            rows.append(RawSeriesRecord(series_id="MKT:SPY", source="MARKET", observation_date=d, release_timestamp=rel, value=float(spy_p[i])))
            rows.append(RawSeriesRecord(series_id="MKT:TLT", source="MARKET", observation_date=d, release_timestamp=rel, value=float(tlt_p[i])))
            rows.append(RawSeriesRecord(series_id="MKT:QQQ", source="MARKET", observation_date=d, release_timestamp=rel, value=float(qqq_p[i])))
            rows.append(RawSeriesRecord(series_id="MKT:GLD", source="MARKET", observation_date=d, release_timestamp=rel, value=float(gld_p[i])))
        rows.append(RawSeriesRecord(series_id="MKT:BTC", source="MARKET", observation_date=d, release_timestamp=rel, value=float(btc_p[i])))

    for sid in CFTC_TFF_CONTRACTS.values():
        rows.append(
            RawSeriesRecord(
                series_id=sid,
                source="CFTC",
                observation_date=dates[-5],
                release_timestamp=datetime(dates[-5].year, dates[-5].month, dates[-5].day, 21, 0, tzinfo=UTC),
                value=-12_000.0,
                metadata={"lev_money_net": -12_000.0, "asset_mgr_net": 25_000.0},
            )
        )
    db.upsert_raw_series(rows)

    # Seed cached BSADF critical values for QQQ so offline test confirms cache consumption
    db.upsert_bsadf_critical_values(
        [
            BsadfCriticalValueRecord(
                series_id="MKT:QQQ",
                as_of_date=dates[-10],
                window_size=90,
                r0=0.20,
                bootstrap_replications=500,
                cv_90=1.2,
                cv_95=1.6,
                cv_99=2.3,
            )
        ]
    )

    as_of_ts = datetime(dates[-1].year, dates[-1].month, dates[-1].day, 23, 59, tzinfo=UTC)
    json_out = tmp_path / "facts_payload.json"
    payload = build_facts_payload(db, as_of_ts, persist=True, export_json_path=json_out)

    assert payload.plumbing_status == "GREEN"
    assert payload.regime.source == "FALLBACK_PLUMBING_PROXY"
    assert payload.regime.regime_state == "CALM"
    assert abs(sum(payload.regime.regime_probs.values()) - 1.0) < 1e-9
    assert any(w.code == "HMM_INSUFFICIENT_HISTORY" for w in payload.data_freshness_warnings)
    assert payload.risk_controls is not None
    assert payload.risk_controls.any_kill_switch_triggered is False
    assert payload.metadata["schema_version"] == "phase3_v1"
    assert payload.fx_offshore.basis is not None
    assert payload.fx_offshore.basis.basis_bps == -1.89 or abs(payload.fx_offshore.basis.basis_bps + 1.89) < 0.02
    assert any(w.code == "RDE_UNAVAILABLE" for w in payload.data_freshness_warnings)
    assert set(payload.cross_validation_tags.keys()) == {"QQQ", "GOLD", "US10Y", "BTC"}

    # Verify DuckDB persistence and exported JSON roundtrip
    stored = db.get_latest_facts_snapshot()
    assert stored is not None
    assert stored.snapshot_id == payload.snapshot_id
    assert stored.regime_state == "CALM"
    assert json_out.exists()
    loaded = json.loads(json_out.read_text(encoding="utf-8"))
    assert loaded["snapshot_id"] == payload.snapshot_id
    assert loaded["regime"]["source"] == "FALLBACK_PLUMBING_PROXY"
    assert loaded["risk_controls"] is not None


def test_build_facts_payload_with_full_hmm_history(db: MacroFlowDB) -> None:
    """With >= 260 trading days of aligned macro/market data, snapshot uses HMM_3STATE_GAUSSIAN."""
    rng = np.random.default_rng(1234)
    bdays: list[date] = []
    cur = date(2025, 11, 1)
    while len(bdays) < 280:
        if cur.weekday() < 5:
            bdays.append(cur)
        cur += timedelta(days=1)

    spy = 500.0 * np.exp(np.cumsum(rng.normal(0.0003, 0.010, len(bdays))))
    tlt = 95.0 * np.exp(np.cumsum(rng.normal(0.0, 0.007, len(bdays))))
    qqq = 450.0 * np.exp(np.cumsum(rng.normal(0.0003, 0.012, len(bdays))))
    gld = 230.0 * np.exp(np.cumsum(rng.normal(0.0002, 0.008, len(bdays))))
    btc = 85_000.0 * np.exp(np.cumsum(rng.normal(0.0004, 0.025, len(bdays))))

    rows: list[RawSeriesRecord] = []
    for i, d in enumerate(bdays):
        rel = datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)
        stress = 1.0 if 150 <= i <= 190 else 0.0
        rows.extend(
            [
                RawSeriesRecord(series_id="FRED:IORB", source="FRED", observation_date=d, release_timestamp=rel, value=4.15),
                RawSeriesRecord(series_id="NYFED:SOFR", source="NYFED", observation_date=d, release_timestamp=rel, value=4.15 + 0.02 + 0.18 * stress),
                RawSeriesRecord(series_id="OFR:FSI_FUNDING", source="OFR", observation_date=d, release_timestamp=rel, value=-0.3 + 2.2 * stress),
                RawSeriesRecord(series_id="FRED:BAA10Y", source="FRED", observation_date=d, release_timestamp=rel, value=1.8 + 0.9 * stress),
                RawSeriesRecord(series_id="FRED:DGS10", source="FRED", observation_date=d, release_timestamp=rel, value=4.25),
                RawSeriesRecord(series_id="FRED:DGS2", source="FRED", observation_date=d, release_timestamp=rel, value=4.05),
                RawSeriesRecord(series_id="FRED:T10YIE", source="FRED", observation_date=d, release_timestamp=rel, value=2.30),
                RawSeriesRecord(series_id="MKT:SPY", source="MARKET", observation_date=d, release_timestamp=rel, value=float(spy[i])),
                RawSeriesRecord(series_id="MKT:TLT", source="MARKET", observation_date=d, release_timestamp=rel, value=float(tlt[i])),
                RawSeriesRecord(series_id="MKT:QQQ", source="MARKET", observation_date=d, release_timestamp=rel, value=float(qqq[i])),
                RawSeriesRecord(series_id="MKT:GLD", source="MARKET", observation_date=d, release_timestamp=rel, value=float(gld[i])),
                RawSeriesRecord(series_id="MKT:BTC", source="MARKET", observation_date=d, release_timestamp=rel, value=float(btc[i])),
            ]
        )
    db.upsert_raw_series(rows)

    as_of_ts = datetime(bdays[-1].year, bdays[-1].month, bdays[-1].day, 23, 59, tzinfo=UTC)
    payload = build_facts_payload(db, as_of_ts, persist=True)
    assert payload.regime.source == "HMM_3STATE_GAUSSIAN"
    assert payload.regime.regime_state in {"CALM", "FRICTION", "DELEVERAGING"}
    assert abs(sum(payload.regime.regime_probs.values()) - 1.0) < 1e-9
    assert payload.regime.training_window_obs >= 200
