"""Offline unit tests for MAD Z-Score, 3-state HMM, splicing, release clocks, and causality."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import httpx
import numpy as np
import pytest

from src.analytics.regime_hmm import (
    DEFAULT_CLIP_Z,
    apply_asymmetric_regime_confirmation,
    compute_mad_zscore,
    evaluate_regime_hmm,
    fit_three_state_hmm,
    forward_filter_posteriors,
    run_walkforward_hmm_backtest,
    splice_policy_floor_rate,
    splice_sofr_rate,
)
from src.config.series_registry import FRED_SERIES_REGISTRY, ReleaseScheduleRule
from src.config.settings import Settings
from src.ingestion.fred_alfred import FredAlfredIngestor
from src.storage.db import MacroFlowDB
from src.storage.models import RawSeriesRecord
from tests.conftest import make_mock_client, sample_fred_response, utc_dt


def _seed_synthetic_hmm_db(
    db: MacroFlowDB,
    n_days: int = 300,
    *,
    start: date = date(2024, 1, 2),
    seed: int = 7,
    inject_tail_shock: bool = False,
) -> list[date]:
    rng = np.random.default_rng(seed)
    bdays: list[date] = []
    cur = start
    while len(bdays) < n_days:
        if cur.weekday() < 5:
            bdays.append(cur)
        cur += timedelta(days=1)

    # Create clear calm / friction / deleveraging regimes so HMM separates all 3 cleanly
    spy_rets = np.empty(n_days, dtype=np.float64)
    tlt_rets = np.empty(n_days, dtype=np.float64)
    rows: list[RawSeriesRecord] = []

    for i, d in enumerate(bdays):
        rel = datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)
        if 120 <= i < 160:
            # Deleveraging episode
            spy_rets[i] = rng.normal(-0.004, 0.028)
            tlt_rets[i] = rng.normal(-0.002, 0.018)
            spread = 0.25 + rng.normal(0.0, 0.03)
            fsi_f = 2.5 + rng.normal(0.0, 0.25)
            hy = 6.2 + rng.normal(0.0, 0.20)
        elif 200 <= i < 240:
            # Friction episode
            spy_rets[i] = rng.normal(-0.001, 0.014)
            tlt_rets[i] = rng.normal(-0.0005, 0.010)
            spread = 0.08 + rng.normal(0.0, 0.015)
            fsi_f = 0.8 + rng.normal(0.0, 0.15)
            hy = 4.2 + rng.normal(0.0, 0.15)
        else:
            # Calm episode
            spy_rets[i] = rng.normal(0.0005, 0.006)
            tlt_rets[i] = rng.normal(0.0002, 0.005)
            spread = 0.01 + rng.normal(0.0, 0.005)
            fsi_f = -0.4 + rng.normal(0.0, 0.08)
            hy = 2.9 + rng.normal(0.0, 0.08)

        if inject_tail_shock and i == n_days - 1:
            spy_rets[i] = -0.18
            tlt_rets[i] = -0.10
            spread = 2.50
            fsi_f = 12.0
            hy = 15.0

        rows.extend(
            [
                RawSeriesRecord(series_id="FRED:IORB", source="FRED", observation_date=d, release_timestamp=rel, value=4.00),
                RawSeriesRecord(series_id="NYFED:SOFR", source="NYFED", observation_date=d, release_timestamp=rel, value=4.00 + spread),
                RawSeriesRecord(series_id="OFR:FSI_FUNDING", source="OFR", observation_date=d, release_timestamp=rel, value=float(fsi_f)),
                RawSeriesRecord(series_id="FRED:BAA10Y", source="FRED", observation_date=d, release_timestamp=rel, value=float(hy)),
            ]
        )

    spy_p = 500.0 * np.exp(np.cumsum(spy_rets))
    tlt_p = 95.0 * np.exp(np.cumsum(tlt_rets))
    for i, d in enumerate(bdays):
        rel = datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)
        rows.append(RawSeriesRecord(series_id="MKT:SPY", source="MARKET", observation_date=d, release_timestamp=rel, value=float(spy_p[i])))
        rows.append(RawSeriesRecord(series_id="MKT:TLT", source="MARKET", observation_date=d, release_timestamp=rel, value=float(tlt_p[i])))

    db.upsert_raw_series(rows)
    return bdays


def test_mad_zscore_exact_formula_zero_mad_guard_and_winsorize() -> None:
    x = np.array([1.0, 2.0, 3.0, 4.0, 5.0])
    z, med, mad = compute_mad_zscore(x)
    assert med == pytest.approx(3.0)
    assert mad == pytest.approx(1.0)
    np.testing.assert_allclose(z, 0.6745 * (x - 3.0) / 1.0, rtol=1e-12)

    # Constant vector -> zero-MAD fallback emits finite zeros, no NaN/Inf
    z_const, med_c, scale_c = compute_mad_zscore(np.array([5.0, 5.0, 5.0, 5.0]))
    assert med_c == pytest.approx(5.0)
    assert scale_c > 0.0
    assert np.all(np.isfinite(z_const))
    np.testing.assert_allclose(z_const, 0.0)

    # 2019-09-17 repo spike (+70 sigma) MUST be clipped to [-6.0, +6.0]
    calm_hist = np.array([-0.5, 0.0, 0.5, 0.0, -0.2, 0.3, 0.1, -0.1, 0.2, 100.0])
    z_win, _, _ = compute_mad_zscore(calm_hist, clip_z=DEFAULT_CLIP_Z)
    assert float(np.max(z_win)) == pytest.approx(6.0)
    assert float(np.min(z_win)) >= -6.0
    assert np.all(np.isfinite(z_win))


def test_ioer_iorb_and_sofr_splice_and_fred_release_clocks(test_settings: Settings) -> None:
    # Registry rules check
    assert FRED_SERIES_REGISTRY["SOFR"].release_rule == ReleaseScheduleRule.NYFED_RATE_NEXT_BIZ_0800_ET
    assert FRED_SERIES_REGISTRY["IOER"].release_rule == ReleaseScheduleRule.FED_IORB_0900_ET
    assert FRED_SERIES_REGISTRY["EFFR"].release_rule == ReleaseScheduleRule.NYFED_EFFR_NEXT_BIZ_0900_ET
    assert FRED_SERIES_REGISTRY["BAA10Y"].release_rule == ReleaseScheduleRule.MOODYS_CREDIT_NEXT_BIZ_1700_ET

    # Exact EST/EDT release clock check via FredAlfredIngestor
    def handler(req: httpx.Request) -> httpx.Response:
        sid = req.url.params["series_id"]
        if sid == "SOFR":
            # Fri 2025-01-17 -> next US biz day skipping MLK Day (Mon 2025-01-20) -> Tue 2025-01-21 08:00 EST (13:00 UTC)
            return httpx.Response(200, json=sample_fred_response([("2025-01-17", "2026-12-19", "9999-12-31", "4.29")]))
        if sid == "IOER":
            # Effective date 2021-07-28 09:00 EDT = 13:00 UTC
            return httpx.Response(200, json=sample_fred_response([("2021-07-28", "2026-12-19", "9999-12-31", "0.15")]))
        if sid == "BAA10Y":
            # Fri 2025-01-17 -> next US biz day skipping MLK Day (Mon 2025-01-20) -> Tue 2025-01-21 17:00 EST (22:00 UTC)
            return httpx.Response(200, json=sample_fred_response([("2025-01-17", "2026-12-19", "9999-12-31", "1.62")]))
        return httpx.Response(404)

    with FredAlfredIngestor(test_settings, client=make_mock_client(handler)) as fred:
        sofr = fred.fetch_series("SOFR")
        ioer = fred.fetch_series("IOER")
        baa10y = fred.fetch_series("BAA10Y")
    assert sofr[0].release_timestamp == utc_dt(2025, 1, 21, 13, 0)
    assert ioer[0].release_timestamp == utc_dt(2021, 7, 28, 13, 0)
    assert baa10y[0].release_timestamp == utc_dt(2025, 1, 21, 22, 0)

    # Splicing rule: < 2021-07-29 uses IOER, >= 2021-07-29 uses IORB
    rel = utc_dt(2021, 8, 1, 14, 0)
    ioer_recs = [
        RawSeriesRecord(series_id="FRED:IOER", source="FRED", observation_date=date(2021, 7, 28), release_timestamp=rel, value=0.15),
        RawSeriesRecord(series_id="FRED:IOER", source="FRED", observation_date=date(2021, 7, 29), release_timestamp=rel, value=9.99),
    ]
    iorb_recs = [
        RawSeriesRecord(series_id="FRED:IORB", source="FRED", observation_date=date(2021, 7, 28), release_timestamp=rel, value=8.88),
        RawSeriesRecord(series_id="FRED:IORB", source="FRED", observation_date=date(2021, 7, 29), release_timestamp=rel, value=0.15),
    ]
    spliced_floor = splice_policy_floor_rate(iorb_recs, ioer_recs)
    assert spliced_floor[date(2021, 7, 28)] == pytest.approx(0.15)
    assert spliced_floor[date(2021, 7, 29)] == pytest.approx(0.15)

    # SOFR splicing prefers NYFED:SOFR over FRED:SOFR
    ny_sofr = [RawSeriesRecord(series_id="NYFED:SOFR", source="NYFED", observation_date=date(2022, 1, 3), release_timestamp=rel, value=0.05)]
    fr_sofr = [
        RawSeriesRecord(series_id="FRED:SOFR", source="FRED", observation_date=date(2021, 1, 4), release_timestamp=rel, value=0.08),
        RawSeriesRecord(series_id="FRED:SOFR", source="FRED", observation_date=date(2022, 1, 3), release_timestamp=rel, value=0.99),
    ]
    spliced_sofr = splice_sofr_rate(ny_sofr, fr_sofr)
    assert spliced_sofr[date(2021, 1, 4)] == pytest.approx(0.08)
    assert spliced_sofr[date(2022, 1, 3)] == pytest.approx(0.05)


def test_hmm_fixed_seed_monotonic_ordering_and_logspace_stability() -> None:
    rng = np.random.default_rng(42)
    z_calm = rng.normal(-1.0, 0.4, size=(100, 6))
    z_fric = rng.normal(0.5, 0.5, size=(100, 6))
    z_delev = rng.normal(2.5, 0.6, size=(100, 6))
    z_train = np.vstack([z_calm, z_fric, z_delev])

    m1 = fit_three_state_hmm(z_train, random_state=42, min_covar=0.05)
    m2 = fit_three_state_hmm(z_train, random_state=42, min_covar=0.05)

    assert m1.risk_scores["CALM"] < m1.risk_scores["FRICTION"] < m1.risk_scores["DELEVERAGING"]
    np.testing.assert_allclose(m1.means_, m2.means_, rtol=0.0, atol=0.0)
    assert float(np.min(m1.covars_)) >= 0.05

    # Long horizon T=2500 log-space forward filter must stay finite and sum to 1.0
    z_long = np.vstack([z_train] * 8 + [z_calm])
    post = forward_filter_posteriors(m1, z_long)
    assert post.shape == (z_long.shape[0], 3)
    assert np.all(np.isfinite(post))
    np.testing.assert_allclose(np.sum(post, axis=1), 1.0, atol=1e-12)


def test_asymmetric_regime_confirmation_hysteresis() -> None:
    raw = [
        "CALM",
        "DELEVERAGING",  # 1-day spike -> must NOT escalate
        "CALM",  # resets streak
        "FRICTION",  # day 1
        "FRICTION",  # day 2 -> escalates to FRICTION
        "CALM",  # de-escalate day 1
        "CALM",  # day 2
        "CALM",  # day 3
        "CALM",  # day 4 -> still FRICTION!
        "FRICTION",  # interrupts streak -> reset!
        "CALM",  # day 1
        "CALM",  # day 2
        "CALM",  # day 3
        "CALM",  # day 4
        "CALM",  # day 5 -> confirms back to CALM
    ]
    steps = apply_asymmetric_regime_confirmation(raw, escalate_confirm_days=2, deescalate_confirm_days=5)  # type: ignore[arg-type]
    confirmed = [s.confirmed_state for s in steps]
    assert confirmed == [
        "CALM",
        "CALM",
        "CALM",
        "CALM",
        "FRICTION",
        "FRICTION",
        "FRICTION",
        "FRICTION",
        "FRICTION",
        "FRICTION",
        "FRICTION",
        "FRICTION",
        "FRICTION",
        "FRICTION",
        "CALM",
    ]
    assert steps[4].transition_confirmed is True
    assert steps[14].transition_confirmed is True


def test_hmm_strict_anti_lookahead_bit_identical(tmp_path) -> None:
    db_clean = MacroFlowDB(tmp_path / "clean.duckdb")
    db_shock = MacroFlowDB(tmp_path / "shock.duckdb")
    try:
        db_clean.init_schema()
        db_shock.init_schema()
        bdays = _seed_synthetic_hmm_db(db_clean, n_days=280, inject_tail_shock=False)
        _seed_synthetic_hmm_db(db_shock, n_days=280, inject_tail_shock=True)

        # Query strictly before the injected tail shock day (bdays[-2])
        cutoff_d = bdays[-2]
        cutoff_ts = datetime(cutoff_d.year, cutoff_d.month, cutoff_d.day, 23, 59, tzinfo=UTC)

        res_clean = evaluate_regime_hmm(db_clean, cutoff_ts, min_train_obs=120)
        res_shock = evaluate_regime_hmm(db_shock, cutoff_ts, min_train_obs=120)

        assert res_clean.source == "HMM_3STATE_GAUSSIAN"
        assert res_clean.regime_state == res_shock.regime_state
        assert res_clean.regime_probs == res_shock.regime_probs
        assert res_clean.feature_zscores == res_shock.feature_zscores

        # Walk-forward backtest up to cutoff_d must also be bit-identical
        wf_clean = run_walkforward_hmm_backtest(
            db_clean, start_date=bdays[180], end_date=cutoff_d, refit_interval_days=21, min_train_obs=120
        )
        wf_shock = run_walkforward_hmm_backtest(
            db_shock, start_date=bdays[180], end_date=cutoff_d, refit_interval_days=21, min_train_obs=120
        )
        assert wf_clean.model_dump() == wf_shock.model_dump()
    finally:
        db_clean.close()
        db_shock.close()
