"""Offline golden and boundary unit tests for src/analytics/risk_engine.py."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import numpy as np
import pytest

from src.analytics.liquidity_plumbing import evaluate_liquidity_plumbing
from src.analytics.models import (
    CriticalitySignalDetail,
    CriticalitySummaryReport,
    LpplsScaleBreakdown,
)
from src.analytics.positioning_flows import CFTC_TFF_CONTRACTS, evaluate_positioning_flows
from src.analytics.rates_credit import evaluate_rates_credit
from src.analytics.risk_engine import (
    audit_effective_independent_bets,
    calculate_volatility_scaled_size,
    evaluate_all_active_theses,
    evaluate_cross_validation_action,
    evaluate_kill_switches,
)
from src.storage.db import MacroFlowDB
from src.storage.models import MacroThesisRecord, RawSeriesRecord

AS_OF = datetime(2026, 12, 18, 23, 59, tzinfo=UTC)


def _pos_bubble_detail(asset_key: str = "QQQ") -> CriticalitySignalDetail:
    return CriticalitySignalDetail(
        series_id="MKT:QQQ",
        asset_key=asset_key,
        track_type="ASSET_PRICE",
        as_of_date=date(2026, 12, 18),
        transform_bsadf="log_price",
        bsadf_regime="EXPLOSIVE_95",
        lppls_pos_ci=0.55,
        lppls_neg_ci=0.02,
        pos_scale_breakdown=LpplsScaleBreakdown(short_ci=0.6, medium_ci=0.5, long_ci=0.4, resonance_state="CRITICAL_PHASE"),
        ci_persistence_count_5d=4,
        lppls_alert_confirmed=True,
    )


def _neg_bubble_detail(asset_key: str = "QQQ") -> CriticalitySignalDetail:
    return CriticalitySignalDetail(
        series_id="MKT:QQQ",
        asset_key=asset_key,
        track_type="ASSET_PRICE",
        as_of_date=date(2026, 12, 18),
        transform_bsadf="log_price",
        bsadf_regime="NORMAL",
        lppls_pos_ci=0.02,
        lppls_neg_ci=0.52,
        neg_scale_breakdown=LpplsScaleBreakdown(short_ci=0.5, medium_ci=0.5, long_ci=0.4, resonance_state="CRITICAL_PHASE"),
        neg_ci_persistence_count_5d=4,
        lppls_neg_alert_confirmed=True,
    )


def test_golden_volatility_scaled_sizing_and_constraints() -> None:
    # AGENTS.md §2 golden test: 100,000 / 2% / 7.6% -> 26,315.79
    base = calculate_volatility_scaled_size(
        account_equity=100_000.0,
        max_risk_pct=0.02,
        horizon_vol=0.038,
        k_sigma=2.0,
    )
    assert base.base_notional_usd == pytest.approx(26_315.79, abs=0.01)
    assert base.adjusted_notional_usd == pytest.approx(26_315.79, abs=0.01)

    # HIGH_FRAGILITY_PHASE_TRANSITION halves linear long cap
    fragile = calculate_volatility_scaled_size(
        account_equity=100_000.0,
        max_risk_pct=0.02,
        horizon_vol=0.076,
        direction="LONG",
        cross_validation_tag="HIGH_FRAGILITY_PHASE_TRANSITION",
    )
    assert fragile.sizing_multiplier == pytest.approx(0.50)
    assert fragile.adjusted_notional_usd == pytest.approx(13_157.90, abs=0.01)
    assert fragile.forbid_chasing_highs is True

    # LIQUIDITY_DRIVEN_MELTUP forbids naked shorts
    meltup_short = calculate_volatility_scaled_size(
        account_equity=100_000.0,
        max_risk_pct=0.02,
        horizon_vol=0.076,
        direction="SHORT",
        cross_validation_tag="LIQUIDITY_DRIVEN_MELTUP",
    )
    assert meltup_short.sizing_multiplier == pytest.approx(0.0)
    assert meltup_short.forbid_naked_short is True

    with pytest.raises(ValueError):
        calculate_volatility_scaled_size(-100.0, 0.02, 0.076)


def test_audit_effective_independent_bets_covariance_enb() -> None:
    # 3 equal-weight, equal-vol uncorrelated assets -> ENB = 3.0
    weights = [1.0 / 3.0, 1.0 / 3.0, 1.0 / 3.0]
    vols = [0.15, 0.15, 0.15]
    eye = np.eye(3)
    crisis = np.array(
        [
            [1.0, 0.85, 0.85],
            [0.85, 1.0, 0.85],
            [0.85, 0.85, 1.0],
        ]
    )
    res = audit_effective_independent_bets(
        weights=weights,
        vols=vols,
        normal_corr=eye,
        crisis_corr=crisis,
        asset_names=["QQQ", "GOLD", "BTC"],
        min_enb_threshold=1.5,
    )
    assert res.enb_normal == pytest.approx(3.0, abs=1e-4)
    assert res.enb_crisis < 1.5
    assert res.concentration_warning is True
    assert res.crisis_vol_multiplier > 1.5
    assert res.diversification_collapse_pct > 50.0


def test_cross_validation_matrix_all_branches_closed() -> None:
    pos = _pos_bubble_detail()

    # Branch 1: Tight plumbing -> HIGH_FRAGILITY_PHASE_TRANSITION (-50% long cap)
    d1 = evaluate_cross_validation_action(
        pos,
        plumbing_status="AMBER",
        positive_corr_crowded=False,
        basis_stable=True,
        deanchor_explosive=False,
    )
    assert d1.tag == "HIGH_FRAGILITY_PHASE_TRANSITION"
    assert d1.linear_long_cap_multiplier == pytest.approx(0.50)
    assert d1.forbid_chasing_highs is True

    # Branch 2a: GREEN + stable basis + deanchor=False -> LIQUIDITY_DRIVEN_MELTUP
    d2a = evaluate_cross_validation_action(
        pos,
        plumbing_status="GREEN",
        positive_corr_crowded=False,
        basis_stable=True,
        deanchor_explosive=False,
    )
    assert d2a.tag == "LIQUIDITY_DRIVEN_MELTUP"
    assert d2a.forbid_naked_short is True
    assert d2a.deanchor_priority_warning is False

    # Branch 2b (Hard Detail #3): GREEN + stable basis + deanchor=True
    # MUST stay LIQUIDITY_DRIVEN_MELTUP (NEVER fall back to ORDERLY_REPRICING!) with priority warning
    d2b = evaluate_cross_validation_action(
        pos,
        plumbing_status="GREEN",
        positive_corr_crowded=False,
        basis_stable=True,
        deanchor_explosive=True,
    )
    assert d2b.tag == "LIQUIDITY_DRIVEN_MELTUP"
    assert d2b.forbid_naked_short is True
    assert d2b.deanchor_priority_warning is True
    assert "DEANCHOR" in d2b.action_summary

    # Branch 3: Negative bubble + RED -> FORCED_LIQUIDATION_EXHAUSTION
    d3 = evaluate_cross_validation_action(
        _neg_bubble_detail(),
        plumbing_status="RED",
        positive_corr_crowded=False,
        basis_stable=True,
        deanchor_explosive=False,
    )
    assert d3.tag == "FORCED_LIQUIDATION_EXHAUSTION"
    assert d3.short_exhaustion_circuit_breaker is True
    assert d3.forbid_naked_short is True

    # Branch 4: LOCAL_CROWDING only -> ORDERLY_REPRICING (no haircut)
    local_only = pos.model_copy(update={"lppls_alert_confirmed": False})
    d4 = evaluate_cross_validation_action(
        local_only,
        plumbing_status="AMBER",
        positive_corr_crowded=True,
        basis_stable=True,
        deanchor_explosive=False,
    )
    assert d4.tag == "ORDERLY_REPRICING"
    assert d4.linear_long_cap_multiplier == pytest.approx(1.0)


def _seed_kill_switch_db(db: MacroFlowDB, *, normalized_days: int = 5, walcl_jump_usd_m: float = 0.0) -> None:
    bdays = [date(2026, 12, 11) + timedelta(days=i) for i in range(10) if (date(2026, 12, 11) + timedelta(days=i)).weekday() < 5][-5:]
    rows: list[RawSeriesRecord] = [
        RawSeriesRecord(series_id="FRED:WALCL", source="FRED", observation_date=date(2026, 12, 9), release_timestamp=datetime(2026, 12, 10, 21, 30, tzinfo=UTC), value=6_700_000.0),
        RawSeriesRecord(series_id="FRED:WDTGAL", source="FRED", observation_date=date(2026, 12, 9), release_timestamp=datetime(2026, 12, 10, 21, 30, tzinfo=UTC), value=800_000.0),
        RawSeriesRecord(series_id="FRED:RRPONTSYD", source="FRED", observation_date=date(2026, 12, 9), release_timestamp=datetime(2026, 12, 10, 21, 30, tzinfo=UTC), value=50_000.0),
        RawSeriesRecord(series_id="FRED:WALCL", source="FRED", observation_date=date(2026, 12, 16), release_timestamp=datetime(2026, 12, 17, 21, 30, tzinfo=UTC), value=6_700_000.0 + walcl_jump_usd_m),
        RawSeriesRecord(series_id="FRED:WDTGAL", source="FRED", observation_date=date(2026, 12, 16), release_timestamp=datetime(2026, 12, 17, 21, 30, tzinfo=UTC), value=800_000.0),
        RawSeriesRecord(series_id="FRED:RRPONTSYD", source="FRED", observation_date=date(2026, 12, 16), release_timestamp=datetime(2026, 12, 17, 21, 30, tzinfo=UTC), value=50_000.0),
        RawSeriesRecord(series_id="FRED:DGS10", source="FRED", observation_date=bdays[-1], release_timestamp=AS_OF, value=4.30),
        RawSeriesRecord(series_id="FRED:DGS2", source="FRED", observation_date=bdays[-1], release_timestamp=AS_OF, value=4.05),
        RawSeriesRecord(series_id="FRED:T10YIE", source="FRED", observation_date=bdays[-1], release_timestamp=AS_OF, value=2.30),
    ]
    for i, d in enumerate(bdays):
        rel = datetime(d.year, d.month, d.day, 18, 0, tzinfo=UTC)
        is_norm = i >= (5 - normalized_days)
        rows.append(RawSeriesRecord(series_id="FRED:IORB", source="FRED", observation_date=d, release_timestamp=rel, value=4.15))
        rows.append(RawSeriesRecord(series_id="NYFED:SOFR", source="NYFED", observation_date=d, release_timestamp=rel, value=4.17 if is_norm else 4.35))
        rows.append(RawSeriesRecord(series_id="NYFED:SRF_TAKEUP", source="NYFED", observation_date=d, release_timestamp=rel, value=0.0 if is_norm else 5_000.0))

    # CFTC: 5 weeks where latest sits right at 50th percentile (neutral band)
    for w, val in enumerate([-20_000.0, -10_000.0, 10_000.0, 20_000.0, 0.0]):
        obs_dt = date(2026, 11, 10) + timedelta(days=7 * w)
        rows.append(
            RawSeriesRecord(
                series_id=CFTC_TFF_CONTRACTS["SP500"],
                source="CFTC",
                observation_date=obs_dt,
                release_timestamp=datetime(obs_dt.year, obs_dt.month, obs_dt.day, 21, 0, tzinfo=UTC),
                value=val,
                metadata={"lev_money_net": val},
            )
        )
    db.upsert_raw_series(rows)


def test_kill_switch_four_layers_and_readonly_default(db: MacroFlowDB) -> None:
    _seed_kill_switch_db(db, normalized_days=4, walcl_jump_usd_m=0.0)
    thesis = MacroThesisRecord(
        thesis_id="th_001",
        created_at=AS_OF,
        instrument="QQQ",
        direction="CONVEX_SPREAD",
        sizing_params={"equity_usd": 100_000.0, "max_risk_pct": 0.02},
        kill_switches={
            "policy_backstop": {"walcl_expansion_threshold_usd_m": 100_000.0},
            "plumbing_normalization_5d": {"required_days": 5, "max_spread_bps": 5.0, "max_srf_usd_m": 0.0},
            "crowding_washout": {"cftc_contract": "SP500", "neutral_low_pct": 35.0, "neutral_high_pct": 65.0},
            "real_rate_credit_divergence": {"enabled": False},
        },
        status="ACTIVE",
    )
    db.upsert_macro_thesis(thesis)

    plumbing = evaluate_liquidity_plumbing(db, AS_OF)
    rates = evaluate_rates_credit(db, AS_OF)
    positioning = evaluate_positioning_flows(db, AS_OF)
    empty_crit = CriticalitySummaryReport(as_of_timestamp=AS_OF)

    # 4 normalized days must NOT trigger Layer 2; CFTC 60th pct DOES trigger Layer 3
    ev = evaluate_kill_switches(
        thesis,
        db=db,
        as_of_timestamp=AS_OF,
        plumbing=plumbing,
        rates=rates,
        positioning=positioning,
        criticality=empty_crit,
        mutate_status=False,
    )
    layers = {item.layer: item for item in ev.layers}
    assert layers["POLICY_BACKSTOP"].triggered is False
    assert layers["PLUMBING_NORMALIZATION_5D"].triggered is False
    assert layers["CROWDING_WASHOUT_OR_NEG_BUBBLE"].triggered is True
    assert layers["REAL_RATE_CREDIT_DIVERGENCE"].triggered is False
    assert ev.status_mutated is False
    assert db.query_macro_theses(status="ACTIVE")[0].thesis_id == "th_001"

    # Now add 5th normalized day + $150B WALCL expansion -> Layers 1 & 2 trigger too
    _seed_kill_switch_db(db, normalized_days=5, walcl_jump_usd_m=150_000.0)
    plumbing2 = evaluate_liquidity_plumbing(db, AS_OF)
    evals_mut = evaluate_all_active_theses(
        db,
        AS_OF,
        plumbing=plumbing2,
        rates=rates.model_copy(update={"credit_divergence_flag": True}),
        positioning=positioning,
        criticality=empty_crit,
        mutate_status=True,
    )
    assert len(evals_mut) == 1
    assert evals_mut[0].triggered_any is True
    assert "POLICY_BACKSTOP" in evals_mut[0].triggered_layers
    assert "PLUMBING_NORMALIZATION_5D" in evals_mut[0].triggered_layers
    assert evals_mut[0].status_mutated is True
    assert db.query_macro_theses(status="ACTIVE") == []
    assert db.query_macro_theses(status="TRIGGERED")[0].thesis_id == "th_001"
