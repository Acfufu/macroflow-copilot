"""Offline golden, anti-lookahead, and degeneracy-guard tests for bubble_criticality."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest

import src.analytics.bubble_criticality as bc
from src.analytics.bubble_criticality import (
    DEANCHOR_QQQ_REAL10Y_ID,
    US10Y_POLARITY_NOTE,
    classify_multiscale_resonance,
    compute_bsadf_stat,
    compute_r0,
    compute_tc_horizon,
    evaluate_asset_criticality_daily,
    evaluate_lppls_persistence_count,
    evaluate_macro_deanchor_track,
    run_wild_bootstrap_calibration,
    scan_lppls_confidence,
    select_adf_lag_bic,
    transform_series_for_criticality,
)
from src.config.series_registry import load_criticality_profiles
from src.storage.db import MacroFlowDB
from src.storage.models import RawSeriesRecord


def _make_synthetic_lppls(
    *,
    t_start: int = -150,
    t_end: int = 200,
    tc: float = 220.0,
    m: float = 0.45,
    omega: float = 8.5,
    a: float = 5.0,
    b: float = -0.3,
    c1: float = 0.014,
    c2: float = 0.011,
    noise_sigma: float = 0.0015,
    seed: int = 123,
) -> np.ndarray:
    rng = np.random.default_rng(seed)
    t = np.arange(t_start, t_end + 1, dtype=np.float64)
    tau = tc - t
    tau_m = np.power(tau, m)
    w_log = omega * np.log(tau)
    y = a + b * tau_m + c1 * tau_m * np.cos(w_log) + c2 * tau_m * np.sin(w_log)
    if noise_sigma > 0.0:
        y = y + rng.normal(0.0, noise_sigma, size=y.shape)
    return y


def _make_gbm_log_prices(n_steps: int = 500, sigma: float = 0.012, seed: int = 42) -> np.ndarray:
    rng = np.random.default_rng(seed)
    increments = rng.normal(0.0, sigma, size=n_steps - 1)
    return np.concatenate([[np.log(100.0)], np.log(100.0) + np.cumsum(increments)])


# ---------------------------------------------------------------------------
# Golden Test 3: Synthetic Positive LPPLS Bubble Detection
# ---------------------------------------------------------------------------


def test_golden_synthetic_positive_lppls_detection() -> None:
    profiles = load_criticality_profiles()
    qqq = profiles["QQQ"]
    y = _make_synthetic_lppls(
        t_start=-150,
        t_end=200,
        tc=220.0,
        m=0.45,
        omega=8.5,
        b=-0.3,
        c1=0.014,
        c2=0.011,
        noise_sigma=0.0015,
        seed=123,
    )
    res = scan_lppls_confidence(y, qqq)
    assert res.pos_ci is not None
    assert res.pos_ci >= 0.70
    assert res.tc_median_days is not None
    assert abs(res.tc_median_days - 20.0) <= 5.0
    assert res.tc_iqr_days is not None
    assert res.tc_iqr_days[0] <= res.tc_median_days <= res.tc_iqr_days[1]


# ---------------------------------------------------------------------------
# Golden Test 4: 500-step GBM Random Walk Zero False Positives
# ---------------------------------------------------------------------------


def test_golden_gbm_random_walk_zero_false_positives() -> None:
    profiles = load_criticality_profiles()
    qqq = profiles["QQQ"]
    log_p = _make_gbm_log_prices(n_steps=500, sigma=0.012, seed=42)

    cv = run_wild_bootstrap_calibration(
        log_p,
        qqq,
        as_of_date=date(2026, 12, 18),
        seed=42,
        bootstrap_B_override=500,
    )
    stat, r0, lag_k = compute_bsadf_stat(log_p, qqq)
    assert lag_k == 1
    assert r0 == pytest.approx(compute_r0(500))
    assert stat < cv.cv_95  # BSADF regime == NORMAL

    res = scan_lppls_confidence(log_p, qqq)
    assert res.pos_ci is not None and res.pos_ci < 0.15
    assert res.neg_ci is not None and res.neg_ci < 0.15


# ---------------------------------------------------------------------------
# Golden Test 5: Bi-Temporal Anti-Lookahead Bit-Exactness
# ---------------------------------------------------------------------------


def test_golden_bitemporal_pit_anti_lookahead_bit_exact(db: MacroFlowDB) -> None:
    profiles = load_criticality_profiles()
    qqq = profiles["QQQ"]
    n_bars = 260
    log_p = _make_synthetic_lppls(t_start=-59, t_end=n_bars - 60, tc=220.0, noise_sigma=0.001, seed=7)
    prices = np.exp(log_p)
    start_dt = date(2025, 1, 2)
    dates = [start_dt + timedelta(days=i) for i in range(n_bars)]

    t2_minus_1_dt = dates[-2]
    t2_dt = dates[-1]
    as_of_ts = datetime(t2_minus_1_dt.year, t2_minus_1_dt.month, t2_minus_1_dt.day, 22, 0, tzinfo=UTC)

    records = [
        RawSeriesRecord(
            series_id=qqq.series_id,
            source="MARKET",
            observation_date=d,
            release_timestamp=datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC),
            value=float(p),
        )
        for d, p in zip(dates[:-1], prices[:-1], strict=True)
    ]
    db.upsert_raw_series(records)

    cv = run_wild_bootstrap_calibration(
        log_p[:-1], qqq, as_of_date=t2_minus_1_dt, seed=42, bootstrap_B_override=500
    )
    db.upsert_bsadf_critical_values([cv])

    before = evaluate_asset_criticality_daily(db, "QQQ", as_of_ts, persist=False)

    # Inject an extreme future spike at t2 with release_timestamp strictly after as_of_ts
    db.upsert_raw_series(
        [
            RawSeriesRecord(
                series_id=qqq.series_id,
                source="MARKET",
                observation_date=t2_dt,
                release_timestamp=datetime(t2_dt.year, t2_dt.month, t2_dt.day, 21, 0, tzinfo=UTC),
                value=float(prices[-1] * 100.0),
            )
        ]
    )
    after = evaluate_asset_criticality_daily(db, "QQQ", as_of_ts, persist=False)

    # Bit-for-bit identical output when querying t2 - 1
    assert after.bsadf_stat == before.bsadf_stat
    assert after.lppls_pos_ci == before.lppls_pos_ci
    assert after.lppls_neg_ci == before.lppls_neg_ci
    assert after.lppls_tc_median_days == before.lppls_tc_median_days


# ---------------------------------------------------------------------------
# Asset-Specific Transforms, Horizons, BTC BIC, and AIC Guard
# ---------------------------------------------------------------------------


def test_us10y_synthetic_zero_coupon_transform_and_horizon_cap() -> None:
    profiles = load_criticality_profiles()
    assert profiles["QQQ"].lppls.tc_horizon_max_days == 60
    assert profiles["GOLD"].lppls.tc_horizon_max_days == 75
    assert profiles["US10Y"].lppls.tc_horizon_max_days == 45
    assert profiles["BTC"].lppls.tc_horizon_max_days == 90

    us10y = profiles["US10Y"]
    yields_pct = np.array([4.0, 4.5, 5.0], dtype=np.float64)
    lppls_y, bsadf_y = transform_series_for_criticality(yields_pct, us10y)

    expected_lppls = np.log(100.0) - 10.0 * (yields_pct / 100.0)
    np.testing.assert_allclose(lppls_y, expected_lppls)
    np.testing.assert_allclose(bsadf_y, yields_pct)
    assert us10y.lppls.tc_horizon_frac == pytest.approx(0.15)
    assert us10y.lppls.tc_horizon_max_days == 45
    assert compute_tc_horizon(200, us10y) == pytest.approx(30.0)  # 0.15 * 200
    assert compute_tc_horizon(360, us10y) == pytest.approx(45.0)  # capped at 45
    assert "B>0" in US10Y_POLARITY_NOTE


def test_us10y_runaway_yield_surge_maps_to_positive_b_negative_bubble() -> None:
    us10y = load_criticality_profiles()["US10Y"]
    # Construct synthetic bond log-price crashing sharply (yield surging) -> B > 0
    # Use c1=0.009, c2=0.009 -> C=0.01273, D=0.45*0.25/(8.5*0.01273)=1.04 >= 1.0 (US10Y), C/|B|=0.051 >= 0.05
    bond_log_p = _make_synthetic_lppls(
        t_start=-40,
        t_end=140,
        tc=155.0,
        m=0.45,
        omega=8.5,
        a=4.2,
        b=0.25,
        c1=0.009,
        c2=0.009,
        noise_sigma=0.0005,
        seed=99,
    )
    res = scan_lppls_confidence(bond_log_p, us10y)
    assert res.neg_ci is not None
    assert res.neg_ci >= 0.40


def test_btc_calendar_r0_floor_bic_fixed_and_aic_forbidden() -> None:
    btc = load_criticality_profiles()["BTC"]
    assert btc.calendar_days_per_year == 365
    assert compute_r0(1095, btc.bsadf.r0_floor) == pytest.approx(0.082)
    assert btc.bsadf.adf_lag_method == "BIC"
    assert btc.bsadf.forbid_aic is True

    log_p = _make_gbm_log_prices(n_steps=260, sigma=0.02, seed=11)
    k_hat = select_adf_lag_bic(log_p, btc.bsadf.adf_lag_max)
    assert 0 <= k_hat <= 6

    # Ensure AIC method raises ValueError unconditionally
    bad_profile = btc.model_copy(
        deep=True,
        update={"bsadf": btc.bsadf.model_copy(update={"adf_lag_method": "AIC"})},
    )
    with pytest.raises(ValueError, match="AIC"):
        compute_bsadf_stat(log_p, bad_profile)

    # Ensure Wild Bootstrap invokes BIC selection ONCE (not inside inner loop)
    calls = {"count": 0}
    orig_bic = bc.select_adf_lag_bic

    def _counting_bic(y_arr: np.ndarray, max_lag: int) -> int:
        calls["count"] += 1
        return orig_bic(y_arr, max_lag)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(bc, "select_adf_lag_bic", _counting_bic)
        cv = run_wild_bootstrap_calibration(
            log_p,
            btc,
            as_of_date=date(2026, 12, 18),
            seed=42,
            bootstrap_B_override=500,
            bootstrap_Sb_override=60,
        )
    assert calls["count"] == 1
    assert cv.cv_99 >= cv.cv_95 >= cv.cv_90


# ---------------------------------------------------------------------------
# Degeneracy Guards, Short-History Graceful Handling, Resonance, Persistence
# ---------------------------------------------------------------------------


def test_lppls_oscillation_denom_floor_and_relative_amplitude_guards() -> None:
    qqq = load_criticality_profiles()["QQQ"]

    # 1) Singularity test: tc - t2 = 0.01 must be clamped to 3.0 days.
    # On L=40 with omega=6.0: unclamped O = 6/(2pi)*ln(40.01/0.01) = 7.92 (bypass!),
    # clamped O = 6/(2pi)*ln(40.01/3.0) = 2.47 < min_oscillation_O (2.5) -> rejected!
    t_short = np.arange(0, 41, dtype=np.float64)
    y_short_dummy = np.zeros_like(t_short)
    _, o_val, _, _ = bc._lppls_metrics_from_params(
        y_short_dummy, t_short, tc=40.01, m=0.5, omega=6.0, a=5.0, b=-0.3, c1=0.02, c2=0.01, tc_denom_floor_days=3
    )
    expected_o = (6.0 / (2.0 * math.pi)) * math.log((40.01 - 0.0) / 3.0)
    assert o_val == pytest.approx(expected_o, rel=1e-6)
    assert o_val < qqq.lppls.min_oscillation_O
    reject = bc._validate_lppls_physics(
        tc_offset=0.01,
        tc_horizon=20.0,
        m=0.5,
        omega=6.0,
        b=-0.3,
        damping_d=1.2,
        oscillation_o=o_val,
        rel_amplitude=0.08,
        rmse_rel=0.01,
        profile=qqq,
        expected_sign=-1,
    )
    assert reject == "OSCILLATION_TOO_LOW"

    # 2) Relative amplitude floor (< 0.05) rejects smooth non-oscillating power-law curves
    reject_amp = bc._validate_lppls_physics(
        tc_offset=15.0,
        tc_horizon=20.0,
        m=0.5,
        omega=9.0,
        b=-0.3,
        damping_d=2.0,
        oscillation_o=3.5,
        rel_amplitude=0.02,
        rmse_rel=0.001,
        profile=qqq,
        expected_sign=-1,
    )
    assert reject_amp == "REL_AMPLITUDE_TOO_SMALL"


def test_lppls_short_history_truncation_and_degradation() -> None:
    qqq = load_criticality_profiles()["QQQ"]
    short_y = _make_gbm_log_prices(n_steps=40, sigma=0.01, seed=1)
    res_short = scan_lppls_confidence(short_y, qqq)
    assert res_short.pos_ci is None
    assert any("INSUFFICIENT_HISTORY_FOR_LPPLS_POS" in w.code for w in res_short.warnings)

    mid_y = _make_gbm_log_prices(n_steps=120, sigma=0.01, seed=2)
    res_mid = scan_lppls_confidence(mid_y, qqq)
    assert res_mid.pos_ci is not None
    assert any("LPPLS_WINDOW_TRUNCATED_POS" in w.code for w in res_mid.warnings)


def test_multiscale_resonance_and_pure_counting_persistence() -> None:
    assert classify_multiscale_resonance(0.50, 0.10, 0.05, 0.35) == "LOCAL_CROWDING"
    assert classify_multiscale_resonance(0.50, 0.40, 0.05, 0.35) == "CRITICAL_PHASE"
    assert classify_multiscale_resonance(0.10, 0.40, 0.45, 0.35) == "CRITICAL_PHASE"
    assert classify_multiscale_resonance(0.20, 0.10, 0.05, 0.35) == "NONE"

    # 2/5 -> False, 3/5 -> True (pure count, no smoothing)
    c2, ok2 = evaluate_lppls_persistence_count([0.1, 0.4, 0.1, 0.4, 0.1], 0.35, 5, 3)
    assert (c2, ok2) == (2, False)
    c3, ok3 = evaluate_lppls_persistence_count([0.1, 0.4, 0.4, 0.1, 0.4], 0.35, 5, 3)
    assert (c3, ok3) == (3, True)


def test_daily_path_never_calls_wild_bootstrap_and_deanchor_prefix_isolated(
    db: MacroFlowDB,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    qqq = load_criticality_profiles()["QQQ"]
    n_bars = 140
    start_dt = date(2026, 5, 1)
    dates = [start_dt + timedelta(days=i) for i in range(n_bars)]
    log_p = _make_gbm_log_prices(n_steps=n_bars, sigma=0.01, seed=5)
    rows: list[RawSeriesRecord] = []
    for i, d in enumerate(dates):
        rel = datetime(d.year, d.month, d.day, 21, 0, tzinfo=UTC)
        rows.append(RawSeriesRecord(series_id=qqq.series_id, source="MARKET", observation_date=d, release_timestamp=rel, value=float(np.exp(log_p[i]))))
        rows.append(RawSeriesRecord(series_id="FRED:DGS10", source="FRED", observation_date=d, release_timestamp=rel, value=4.3 + 0.002 * i))
        rows.append(RawSeriesRecord(series_id="FRED:T10YIE", source="FRED", observation_date=d, release_timestamp=rel, value=2.3))
    db.upsert_raw_series(rows)

    def _forbid_bootstrap(*args: object, **kwargs: object) -> None:
        raise AssertionError("Daily evaluation MUST NEVER call run_wild_bootstrap_calibration!")

    monkeypatch.setattr(bc, "run_wild_bootstrap_calibration", _forbid_bootstrap)

    as_of_ts = datetime(dates[-1].year, dates[-1].month, dates[-1].day, 23, 0, tzinfo=UTC)
    asset_res = evaluate_asset_criticality_daily(db, "QQQ", as_of_ts, persist=True)
    assert asset_res.degraded_reason == "MISSING_BSADF_CV_CACHE"

    deanchor_res = evaluate_macro_deanchor_track(db, as_of_ts, persist=True)
    assert len(deanchor_res) == 1
    assert deanchor_res[0].series_id == DEANCHOR_QQQ_REAL10Y_ID
    assert deanchor_res[0].track_type == "MACRO_DEANCHOR_RATIO"

    # Both rows coexist in criticality_signals without primary-key collision
    cnt = db.conn.execute("SELECT COUNT(*) FROM criticality_signals").fetchone()[0]
    assert cnt == 2
