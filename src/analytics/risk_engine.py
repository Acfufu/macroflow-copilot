"""Non-technical risk engine: volatility-scaled sizing, ENB audit, cross-validation, and kill-switches.

Strictly zero technical analysis indicators. Every calculation is deterministic
and read-only by default (``mutate_status=False``).
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import date, datetime
from typing import Any

import numpy as np

from src.analytics.models import (
    CriticalitySignalDetail,
    CriticalitySummaryReport,
    CrossValidationDecision,
    CrossValidationTagLiteral,
    EffectiveBetsAuditResult,
    KillSwitchLayerResult,
    LiquidityPlumbingReport,
    PositioningFlowsReport,
    PositionSizingResult,
    RatesCreditReport,
    ThesisKillSwitchEvaluation,
)
from src.analytics.regime_hmm import (
    _align_macro_pit_values,
    _align_policy_floor_pit_values,
    _query_all_releases_pit,
)
from src.storage.db import MacroFlowDB
from src.storage.models import (
    MacroThesisRecord,
    PlumbingStatusLiteral,
    ThesisDirectionLiteral,
    ThesisStatusLiteral,
    ensure_utc_timestamp,
)

DEFAULT_WALCL_EXPANSION_THRESHOLD_USD_M = 100_000.0  # $100B weekly balance-sheet expansion
DEFAULT_PLUMBING_NORM_MAX_SPREAD_BPS = 5.0
DEFAULT_PLUMBING_NORM_MAX_SRF_USD_M = 0.0
DEFAULT_PLUMBING_NORM_DAYS = 5
DEFAULT_CROWDING_NEUTRAL_LOW_PCT = 35.0
DEFAULT_CROWDING_NEUTRAL_HIGH_PCT = 65.0
DEFAULT_MIN_ENB_THRESHOLD = 1.5

_INSTRUMENT_TO_ASSET_KEY: dict[str, str] = {
    "QQQ": "QQQ",
    "MKT:QQQ": "QQQ",
    "SPY": "QQQ",
    "MKT:SPY": "QQQ",
    "GOLD": "GOLD",
    "GLD": "GOLD",
    "MKT:GLD": "GOLD",
    "US10Y": "US10Y",
    "FRED:DGS10": "US10Y",
    "TLT": "US10Y",
    "BTC": "BTC",
    "MKT:BTC": "BTC",
}


def calculate_volatility_scaled_size(
    account_equity: float,
    max_risk_pct: float,
    horizon_vol: float,
    *,
    k_sigma: float = 1.0,
    direction: ThesisDirectionLiteral = "LONG",
    cross_validation_tag: CrossValidationTagLiteral | None = None,
) -> PositionSizingResult:
    """Compute volatility-scaled notional cap linked to criticality cross-validation.

    .. math::
        \\text{Notional} = \\frac{\\text{AccountEquity} \\times \\text{MaxRiskPct}}{k \\cdot \\sigma_{\\text{horizon}}}
    """
    if account_equity <= 0.0 or not math.isfinite(account_equity):
        raise ValueError(f"account_equity must be positive and finite, got {account_equity}")
    if not (0.0 < max_risk_pct <= 1.0) or not math.isfinite(max_risk_pct):
        raise ValueError(f"max_risk_pct must lie in (0, 1], got {max_risk_pct}")
    if horizon_vol <= 0.0 or not math.isfinite(horizon_vol):
        raise ValueError(f"horizon_vol must be positive and finite, got {horizon_vol}")
    if k_sigma <= 0.0 or not math.isfinite(k_sigma):
        raise ValueError(f"k_sigma must be positive and finite, got {k_sigma}")

    effective_vol_band = k_sigma * horizon_vol
    base_notional = round((account_equity * max_risk_pct) / effective_vol_band, 2)

    multiplier = 1.0
    forbid_chasing = False
    forbid_naked_short = False
    constraints: list[str] = []
    structure = "LINEAR_WITHIN_VOL_BUDGET"

    if cross_validation_tag == "HIGH_FRAGILITY_PHASE_TRANSITION":
        if direction == "LONG":
            multiplier = 0.50
            forbid_chasing = True
            structure = "CONVEX_PUT_SPREAD_HEDGE"
            constraints.append("LONG_CAP_REDUCED_50PCT")
            constraints.append("FORBID_CHASING_HIGHS")
        elif direction == "CONVEX_SPREAD":
            structure = "CONVEX_PUT_SPREAD_HEDGE"
            constraints.append("PREFER_DEFINED_RISK_CONVEX_HEDGE")
    elif cross_validation_tag == "LIQUIDITY_DRIVEN_MELTUP":
        forbid_naked_short = True
        constraints.append("FORBID_NAKED_SHORT")
        if direction == "SHORT":
            multiplier = 0.0
            structure = "NO_NAKED_SHORT_USE_CALL_OR_STAY_FLAT"
        elif direction == "LONG":
            structure = "CALL_OPTION_REPLACEMENT"
            constraints.append("REPLACE_LINEAR_LONG_WITH_CALL_OPTIONS")
    elif cross_validation_tag == "FORCED_LIQUIDATION_EXHAUSTION":
        forbid_naked_short = True
        constraints.append("SHORT_EXHAUSTION_CIRCUIT_BREAKER")
        if direction == "SHORT":
            multiplier = 0.0
            structure = "STAGED_ASYMMETRIC_UPSIDE_REBOUND"
        elif direction == "LONG":
            structure = "STAGED_ASYMMETRIC_UPSIDE_REBOUND"

    adjusted_notional = round(base_notional * multiplier, 2)
    return PositionSizingResult(
        account_equity_usd=float(account_equity),
        max_risk_pct=float(max_risk_pct),
        horizon_vol=float(horizon_vol),
        k_sigma=float(k_sigma),
        effective_vol_band=float(effective_vol_band),
        direction=direction,
        cross_validation_tag=cross_validation_tag,
        base_notional_usd=base_notional,
        sizing_multiplier=multiplier,
        adjusted_notional_usd=adjusted_notional,
        forbid_chasing_highs=forbid_chasing,
        forbid_naked_short=forbid_naked_short,
        hard_constraints=constraints,
        recommended_structure=structure,
    )


def _validate_corr_matrix(corr: np.ndarray, n: int, label: str) -> np.ndarray:
    mat = np.asarray(corr, dtype=np.float64)
    if mat.shape != (n, n):
        raise ValueError(f"{label} shape {mat.shape} != ({n}, {n})")
    if not np.all(np.isfinite(mat)):
        raise ValueError(f"{label} contains non-finite values")
    if not np.allclose(mat, mat.T, atol=1e-8):
        raise ValueError(f"{label} must be symmetric")
    eigvals = np.linalg.eigvalsh(mat)
    if float(np.min(eigvals)) < -1e-10:
        raise ValueError(f"{label} is not positive semi-definite (min eig={float(np.min(eigvals)):.3e})")
    return 0.5 * (mat + mat.T)


def _meucci_enb_from_covariance(
    weights: np.ndarray,
    cov: np.ndarray,
) -> tuple[float, float, list[float]]:
    """Compute Meucci Effective Number of Bets (ENB) via covariance eigen-decomposition.

    ``Sigma = diag(vols) @ corr @ diag(vols) = Q Lambda Q^T``.
    Principal-component variance shares: ``p_k = (w_tilde_k^2 * lambda_k) / (w^T Sigma w)``.
    """
    eigvals, eigvecs = np.linalg.eigh(cov)
    eigvals_pos = np.maximum(eigvals, 0.0)
    w_tilde = eigvecs.T @ weights
    contrib = (w_tilde * w_tilde) * eigvals_pos
    total_var = float(np.sum(contrib))
    if total_var <= 1e-18:
        raise ValueError("Portfolio variance under covariance matrix must be strictly positive")
    shares = contrib / total_var
    nz = shares[shares > 1e-15]
    enb = float(np.exp(-np.sum(nz * np.log(nz))))
    port_vol = math.sqrt(total_var)
    return enb, port_vol, [float(s) for s in reversed(shares)]


def audit_effective_independent_bets(
    weights: Sequence[float],
    vols: Sequence[float],
    normal_corr: np.ndarray,
    crisis_corr: np.ndarray,
    *,
    asset_names: Sequence[str] | None = None,
    min_enb_threshold: float = DEFAULT_MIN_ENB_THRESHOLD,
) -> EffectiveBetsAuditResult:
    """Audit portfolio true independent bets using explicit covariance matrices.

    Constructs ``Sigma = diag(vols) @ corr @ diag(vols)`` for both normal and
    crisis correlation regimes and computes Meucci ENB from eigen-decomposition.
    """
    w = np.asarray(weights, dtype=np.float64)
    v = np.asarray(vols, dtype=np.float64)
    if w.ndim != 1 or w.size == 0:
        raise ValueError("weights must be a non-empty 1D sequence")
    if v.shape != w.shape:
        raise ValueError(f"vols shape {v.shape} must match weights shape {w.shape}")
    if not np.all(np.isfinite(w)) or not np.all(np.isfinite(v)) or np.any(v <= 0.0):
        raise ValueError("weights must be finite and vols must be strictly positive and finite")
    if float(np.sum(np.abs(w))) <= 1e-12:
        raise ValueError("weights cannot all be zero")

    n = int(w.size)
    names = list(asset_names) if asset_names is not None else [f"asset_{i}" for i in range(n)]
    if len(names) != n:
        raise ValueError(f"asset_names length {len(names)} != {n}")

    c_norm = _validate_corr_matrix(normal_corr, n, "normal_corr")
    c_crisis = _validate_corr_matrix(crisis_corr, n, "crisis_corr")

    diag_v = np.diag(v)
    sigma_normal = diag_v @ c_norm @ diag_v
    sigma_crisis = diag_v @ c_crisis @ diag_v

    enb_norm, vol_norm, _ = _meucci_enb_from_covariance(w, sigma_normal)
    enb_crisis, vol_crisis, shares_crisis = _meucci_enb_from_covariance(w, sigma_crisis)

    weighted_vol_sum = float(np.sum(np.abs(w) * v))
    dr_norm = weighted_vol_sum / vol_norm
    dr_crisis = weighted_vol_sum / vol_crisis
    crisis_mult = vol_crisis / vol_norm
    collapse_pct = max(0.0, (1.0 - enb_crisis / enb_norm) * 100.0) if enb_norm > 0.0 else 0.0
    conc_warning = bool(n >= 2 and enb_crisis < min_enb_threshold)

    return EffectiveBetsAuditResult(
        asset_count=n,
        asset_names=names,
        enb_normal=round(enb_norm, 6),
        enb_crisis=round(enb_crisis, 6),
        diversification_ratio_normal=round(dr_norm, 6),
        diversification_ratio_crisis=round(dr_crisis, 6),
        portfolio_vol_normal=round(vol_norm, 6),
        portfolio_vol_crisis=round(vol_crisis, 6),
        crisis_vol_multiplier=round(crisis_mult, 6),
        diversification_collapse_pct=round(collapse_pct, 4),
        concentration_warning=conc_warning,
        eigen_risk_shares_crisis=shares_crisis,
    )


def estimate_crisis_correlation_matrix(
    db: MacroFlowDB,
    series_ids: Sequence[str],
    as_of_timestamp: datetime,
    *,
    lookback_days: int = 756,
    stress_quantile: float = 0.80,
) -> tuple[np.ndarray, np.ndarray, int]:
    """Estimate normal and upper-tail crisis correlation matrices strictly PIT.

    Uses exact date intersection across all supplied ``series_ids`` (zero ffill).
    """
    if len(series_ids) < 2:
        raise ValueError("Need >= 2 series_ids to estimate correlation matrices")
    if not (0.5 <= stress_quantile < 1.0):
        raise ValueError("stress_quantile must lie in [0.5, 1.0)")

    as_of_utc = ensure_utc_timestamp(as_of_timestamp)
    price_maps: list[dict[date, float]] = []
    for sid in series_ids:
        recs = db.query_pit(sid, as_of_utc)
        pmap = {
            r.observation_date: float(r.value)
            for r in recs
            if r.value is not None and math.isfinite(r.value) and r.value > 0.0
        }
        price_maps.append(pmap)

    common_dates = sorted(set.intersection(*(set(m.keys()) for m in price_maps)))
    if len(common_dates) < 25:
        raise ValueError(
            f"Insufficient strictly aligned history ({len(common_dates)} dates) for crisis corr."
        )
    common_dates = common_dates[-(lookback_days + 1) :]

    prices = np.column_stack(
        [np.array([m[d] for d in common_dates], dtype=np.float64) for m in price_maps]
    )
    rets = np.diff(np.log(prices), axis=0)
    normal_corr = np.corrcoef(rets, rowvar=False)

    # Stress days defined by cross-asset average absolute return >= stress_quantile
    stress_metric = np.mean(np.abs(rets), axis=1)
    cutoff = float(np.quantile(stress_metric, stress_quantile))
    stress_mask = stress_metric >= cutoff
    if int(np.sum(stress_mask)) < max(10, len(series_ids) + 2):
        crisis_corr = normal_corr.copy()
    else:
        crisis_corr = np.corrcoef(rets[stress_mask], rowvar=False)

    normal_corr = np.nan_to_num(0.5 * (normal_corr + normal_corr.T), nan=0.0)
    crisis_corr = np.nan_to_num(0.5 * (crisis_corr + crisis_corr.T), nan=0.0)
    np.fill_diagonal(normal_corr, 1.0)
    np.fill_diagonal(crisis_corr, 1.0)
    return normal_corr, crisis_corr, int(rets.shape[0])


def evaluate_cross_validation_action(
    detail: CriticalitySignalDetail,
    *,
    plumbing_status: PlumbingStatusLiteral,
    positive_corr_crowded: bool,
    basis_stable: bool,
    deanchor_explosive: bool,
    policy_backstop_active: bool = False,
    crowding_washed_out: bool = False,
) -> CrossValidationDecision:
    """Closed-branch deterministic criticality & macro-plumbing cross-validation matrix.

    Enforces Hard Detail #3: when a positive bubble alarm is active with
    ``plumbing_status == "GREEN"`` and ``basis_stable=True`` (and not
    ``positive_corr_crowded``), it ALWAYS emits ``LIQUIDITY_DRIVEN_MELTUP``
    regardless of ``deanchor_explosive`` — never falling back to ``ORDERLY_REPRICING``.
    When ``deanchor_explosive=True``, ``deanchor_priority_warning=True`` is attached.
    """
    pos_alarm = bool(
        detail.lppls_alert_confirmed
        and detail.bsadf_regime in {"EXPLOSIVE_95", "EXPLOSIVE_99"}
    )
    neg_alarm = bool(detail.lppls_neg_alert_confirmed)

    if pos_alarm:
        if plumbing_status in {"AMBER", "RED"} or positive_corr_crowded:
            return CrossValidationDecision(
                asset_key=detail.asset_key,
                tag="HIGH_FRAGILITY_PHASE_TRANSITION",
                linear_long_cap_multiplier=0.50,
                forbid_chasing_highs=True,
                forbid_naked_short=False,
                short_exhaustion_circuit_breaker=False,
                deanchor_priority_warning=deanchor_explosive,
                recommended_structure="CONVEX_PUT_SPREAD_HEDGE",
                action_summary=(
                    "Positive bubble confirmed under tight/crowded plumbing: "
                    "cut linear long cap by 50%, forbid chasing highs, hedge via convex put spreads."
                ),
            )
        if plumbing_status == "GREEN" and basis_stable:
            summary = (
                "Positive bubble confirmed with GREEN plumbing and stable basis: "
                "forbid naked shorts and replace linear longs with upside call options."
            )
            if deanchor_explosive:
                summary = (
                    "[HIGH-PRIORITY DEANCHOR ALERT] "
                    + summary
                    + " Macro deanchor track is also explosive; keep strict convexity and monitor funding."
                )
            return CrossValidationDecision(
                asset_key=detail.asset_key,
                tag="LIQUIDITY_DRIVEN_MELTUP",
                linear_long_cap_multiplier=1.0,
                forbid_chasing_highs=False,
                forbid_naked_short=True,
                short_exhaustion_circuit_breaker=False,
                deanchor_priority_warning=deanchor_explosive,
                recommended_structure="CALL_OPTION_REPLACEMENT",
                action_summary=summary,
            )
        return CrossValidationDecision(
            asset_key=detail.asset_key,
            tag="HIGH_FRAGILITY_PHASE_TRANSITION",
            linear_long_cap_multiplier=0.50,
            forbid_chasing_highs=True,
            forbid_naked_short=False,
            short_exhaustion_circuit_breaker=False,
            deanchor_priority_warning=deanchor_explosive,
            recommended_structure="CONVEX_PUT_SPREAD_HEDGE",
            action_summary=(
                "Positive bubble confirmed with unstable offshore dollar basis: "
                "cut linear long cap by 50%, forbid chasing highs, hedge via convex put spreads."
            ),
        )

    if neg_alarm and (
        plumbing_status in {"AMBER", "RED"} or policy_backstop_active or crowding_washed_out
    ):
        return CrossValidationDecision(
            asset_key=detail.asset_key,
            tag="FORCED_LIQUIDATION_EXHAUSTION",
            linear_long_cap_multiplier=1.0,
            forbid_chasing_highs=False,
            forbid_naked_short=True,
            short_exhaustion_circuit_breaker=True,
            deanchor_priority_warning=False,
            recommended_structure="STAGED_ASYMMETRIC_UPSIDE_REBOUND",
            action_summary=(
                "Negative bubble exhaustion triggered with stress/washout/backstop: "
                "activate short crowding exhaustion circuit breaker; prepare staged asymmetric rebound."
            ),
        )

    return CrossValidationDecision(
        asset_key=detail.asset_key,
        tag="ORDERLY_REPRICING",
        linear_long_cap_multiplier=1.0,
        forbid_chasing_highs=False,
        forbid_naked_short=False,
        short_exhaustion_circuit_breaker=False,
        deanchor_priority_warning=False,
        recommended_structure="REGIME_DRIVEN",
        action_summary=(
            "No confirmed dual-gate explosive phase transition (or local crowding only): "
            "defer sizing posture to HMM regime and yield curve quadrant."
        ),
    )


def _check_plumbing_normalization_5d(
    db: MacroFlowDB,
    as_of_utc: datetime,
    *,
    required_days: int = DEFAULT_PLUMBING_NORM_DAYS,
    max_spread_bps: float = DEFAULT_PLUMBING_NORM_MAX_SPREAD_BPS,
    max_srf_usd_m: float = DEFAULT_PLUMBING_NORM_MAX_SRF_USD_M,
) -> tuple[bool, int, dict[str, Any]]:
    """Verify trailing ``required_days`` consecutive trading days normalized AND SRF <= cap."""
    srf_rows = db.query_pit("NYFED:SRF_TAKEUP", as_of_utc)
    srf_valid = [r for r in srf_rows if r.value is not None and math.isfinite(r.value)]
    if len(srf_valid) < required_days:
        return (
            False,
            0,
            {
                "srf_obs_available": len(srf_valid),
                "required_days": required_days,
                "reason": "insufficient_srf_history",
            },
        )

    recent_srf = srf_valid[-required_days:]
    target_dates = [r.observation_date for r in recent_srf]

    nyfed_sofr = _query_all_releases_pit(db, "NYFED:SOFR", as_of_utc)
    fred_sofr = _query_all_releases_pit(db, "FRED:SOFR", as_of_utc)
    iorb_rel = _query_all_releases_pit(db, "FRED:IORB", as_of_utc)
    ioer_rel = _query_all_releases_pit(db, "FRED:IOER", as_of_utc)

    sofr_vals = _align_macro_pit_values(
        target_dates,
        fred_sofr,
        as_of_utc=as_of_utc,
        max_staleness_days=5,
        priority_releases=nyfed_sofr,
    )
    floor_vals = _align_policy_floor_pit_values(
        target_dates,
        iorb_rel,
        ioer_rel,
        as_of_utc=as_of_utc,
        max_staleness_days=5,
    )
    spreads_bps = (sofr_vals - floor_vals) * 100.0

    # Walk backwards from the latest date counting consecutive qualifying days
    streak = 0
    for idx in range(required_days - 1, -1, -1):
        srf_val = float(recent_srf[idx].value)  # type: ignore[arg-type]
        spread_val = float(spreads_bps[idx])
        if math.isfinite(spread_val) and spread_val <= max_spread_bps and srf_val <= max_srf_usd_m:
            streak += 1
        else:
            break

    triggered = streak >= required_days
    return (
        triggered,
        streak,
        {
            "required_days": required_days,
            "consecutive_normalized_days": streak,
            "max_spread_bps_threshold": max_spread_bps,
            "max_srf_usd_m_threshold": max_srf_usd_m,
            "recent_srf_usd_m": [float(r.value) for r in recent_srf],  # type: ignore[arg-type]
            "recent_spreads_bps": [
                round(float(x), 4) if math.isfinite(x) else None for x in spreads_bps
            ],
        },
    )


def evaluate_kill_switches(
    thesis: MacroThesisRecord,
    *,
    db: MacroFlowDB,
    as_of_timestamp: datetime,
    plumbing: LiquidityPlumbingReport,
    rates: RatesCreditReport,
    positioning: PositioningFlowsReport,
    criticality: CriticalitySummaryReport,
    policy_backstop_events: Sequence[str] = (),
    mutate_status: bool = False,
) -> ThesisKillSwitchEvaluation:
    """Evaluate all four deterministic falsification kill-switch layers for a thesis."""
    as_of_utc = ensure_utc_timestamp(as_of_timestamp)
    cfg = thesis.kill_switches or {}

    # Layer 1: Policy / Central Bank Backstop (WALCL threshold strictly in _usd_m)
    l1_cfg = cfg.get("policy_backstop") if isinstance(cfg.get("policy_backstop"), dict) else {}
    walcl_thresh_usd_m = float(
        l1_cfg.get(
            "walcl_expansion_threshold_usd_m",
            cfg.get("walcl_expansion_threshold_usd_m", DEFAULT_WALCL_EXPANSION_THRESHOLD_USD_M),
        )
    )
    walcl_delta_1w_usd_m = (
        plumbing.latest_net_liquidity.delta_1w_usd_m
        if plumbing.latest_net_liquidity is not None
        else None
    )
    walcl_1w_expansion_usd_m: float | None = None
    if len(plumbing.net_liquidity_history) >= 2:
        walcl_1w_expansion_usd_m = (
            plumbing.net_liquidity_history[-1].walcl_usd_m
            - plumbing.net_liquidity_history[-2].walcl_usd_m
        )
    explicit_backstop = bool(l1_cfg.get("active", False)) or bool(policy_backstop_events)
    walcl_triggered = (
        walcl_1w_expansion_usd_m is not None
        and walcl_1w_expansion_usd_m >= walcl_thresh_usd_m
    )
    l1_triggered = explicit_backstop or walcl_triggered
    l1_result = KillSwitchLayerResult(
        layer="POLICY_BACKSTOP",
        triggered=l1_triggered,
        summary=(
            "Policy/CB backstop event or emergency WALCL expansion triggered."
            if l1_triggered
            else "No policy backstop or emergency WALCL expansion detected."
        ),
        metrics={
            "events": list(policy_backstop_events),
            "explicit_flag": bool(l1_cfg.get("active", False)),
            "walcl_1w_expansion_usd_m": walcl_1w_expansion_usd_m,
            "net_liq_1w_delta_usd_m": walcl_delta_1w_usd_m,
            "walcl_expansion_threshold_usd_m": walcl_thresh_usd_m,
        },
    )

    # Layer 2: 5 consecutive days of plumbing spread normalization AND SRF == 0
    l2_cfg = (
        cfg.get("plumbing_normalization_5d")
        if isinstance(cfg.get("plumbing_normalization_5d"), dict)
        else {}
    )
    l2_days = int(l2_cfg.get("required_days", DEFAULT_PLUMBING_NORM_DAYS))
    l2_spread_bps = float(l2_cfg.get("max_spread_bps", DEFAULT_PLUMBING_NORM_MAX_SPREAD_BPS))
    l2_srf_usd_m = float(l2_cfg.get("max_srf_usd_m", DEFAULT_PLUMBING_NORM_MAX_SRF_USD_M))
    l2_triggered, _, l2_metrics = _check_plumbing_normalization_5d(
        db,
        as_of_utc,
        required_days=l2_days,
        max_spread_bps=l2_spread_bps,
        max_srf_usd_m=l2_srf_usd_m,
    )
    l2_result = KillSwitchLayerResult(
        layer="PLUMBING_NORMALIZATION_5D",
        triggered=l2_triggered,
        summary=(
            f"Plumbing spread normalized and SRF <= {l2_srf_usd_m:.1f} USD_M for {l2_days} consecutive days."
            if l2_triggered
            else f"Plumbing normalization streak < {l2_days} consecutive days."
        ),
        metrics=l2_metrics,
    )

    # Layer 3: CFTC crowding washout to neutral band OR negative bubble exhaustion
    l3_cfg = (
        cfg.get("crowding_washout") if isinstance(cfg.get("crowding_washout"), dict) else {}
    )
    cftc_key = str(l3_cfg.get("cftc_contract", cfg.get("cftc_contract", ""))) or None
    low_pct = float(l3_cfg.get("neutral_low_pct", DEFAULT_CROWDING_NEUTRAL_LOW_PCT))
    high_pct = float(l3_cfg.get("neutral_high_pct", DEFAULT_CROWDING_NEUTRAL_HIGH_PCT))
    cftc_neutral_hit = False
    cftc_pct_val: float | None = None
    if cftc_key and cftc_key in positioning.cftc_crowding:
        cftc_pct_val = positioning.cftc_crowding[cftc_key].lev_money_percentile
        if cftc_pct_val is not None and low_pct <= cftc_pct_val <= high_pct:
            cftc_neutral_hit = True

    asset_key = str(l3_cfg.get("asset_key", _INSTRUMENT_TO_ASSET_KEY.get(thesis.instrument.upper(), thesis.instrument.upper())))
    crit_detail = criticality.assets.get(asset_key)
    neg_bubble_hit = bool(crit_detail is not None and crit_detail.lppls_neg_alert_confirmed)
    l3_triggered = cftc_neutral_hit or neg_bubble_hit
    l3_result = KillSwitchLayerResult(
        layer="CROWDING_WASHOUT_OR_NEG_BUBBLE",
        triggered=l3_triggered,
        summary=(
            "Crowding returned to neutral band or negative-bubble exhaustion triggered."
            if l3_triggered
            else "No CFTC crowding washout or negative-bubble exhaustion."
        ),
        metrics={
            "cftc_contract": cftc_key,
            "lev_money_percentile": cftc_pct_val,
            "neutral_band_pct": [low_pct, high_pct],
            "cftc_neutral_hit": cftc_neutral_hit,
            "asset_key": asset_key,
            "lppls_neg_alert_confirmed": neg_bubble_hit,
        },
    )

    # Layer 4: Real rate vs. EBP / HY OAS credit divergence
    l4_cfg = (
        cfg.get("real_rate_credit_divergence")
        if isinstance(cfg.get("real_rate_credit_divergence"), dict)
        else {}
    )
    l4_enabled = bool(l4_cfg.get("enabled", True))
    l4_triggered = bool(l4_enabled and rates.credit_divergence_flag)
    l4_result = KillSwitchLayerResult(
        layer="REAL_RATE_CREDIT_DIVERGENCE",
        triggered=l4_triggered,
        summary=(
            "Real-rate vs. EBP/HY OAS credit divergence flag is active."
            if l4_triggered
            else "No real-rate/credit divergence falsification triggered."
        ),
        metrics={
            "enabled": l4_enabled,
            "credit_divergence_flag": rates.credit_divergence_flag,
            "implied_real_10y_pct": rates.implied_real_10y_pct,
            "ebp_bps": rates.ebp_bps,
            "hy_oas_bps": rates.hy_oas_bps,
        },
    )

    layers = [l1_result, l2_result, l3_result, l4_result]
    triggered_layers = [item.layer for item in layers if item.triggered]
    triggered_any = bool(triggered_layers)
    rec_status: ThesisStatusLiteral = "TRIGGERED" if triggered_any else thesis.status
    mutated = False
    if mutate_status and triggered_any and thesis.status == "ACTIVE":
        mutated = db.update_macro_thesis_status(thesis.thesis_id, "TRIGGERED")

    return ThesisKillSwitchEvaluation(
        thesis_id=thesis.thesis_id,
        instrument=thesis.instrument,
        direction=thesis.direction,
        current_status=thesis.status,
        triggered_any=triggered_any,
        triggered_layers=triggered_layers,
        layers=layers,
        recommended_status=rec_status,
        status_mutated=mutated,
    )


def evaluate_all_active_theses(
    db: MacroFlowDB,
    as_of_timestamp: datetime,
    *,
    plumbing: LiquidityPlumbingReport,
    rates: RatesCreditReport,
    positioning: PositioningFlowsReport,
    criticality: CriticalitySummaryReport,
    policy_backstop_events: Sequence[str] = (),
    mutate_status: bool = False,
) -> list[ThesisKillSwitchEvaluation]:
    """Evaluate all ``ACTIVE`` rows in ``macro_theses`` (strictly read-only by default)."""
    theses = db.query_macro_theses(status="ACTIVE")
    return [
        evaluate_kill_switches(
            thesis,
            db=db,
            as_of_timestamp=as_of_timestamp,
            plumbing=plumbing,
            rates=rates,
            positioning=positioning,
            criticality=criticality,
            policy_backstop_events=policy_backstop_events,
            mutate_status=mutate_status,
        )
        for thesis in theses
    ]
