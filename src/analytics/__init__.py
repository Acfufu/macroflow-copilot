"""MacroFlow Copilot Phase 2 deterministic analytics kernel."""

from src.analytics.bubble_criticality import (
    DEANCHOR_QQQ_REAL10Y_ID,
    compute_bsadf_stat,
    compute_gsadf_offline,
    compute_r0,
    compute_tc_horizon,
    evaluate_asset_criticality_daily,
    evaluate_criticality_suite,
    evaluate_macro_deanchor_track,
    fit_lppls_window,
    run_wild_bootstrap_calibration,
    scan_lppls_confidence,
    select_adf_lag_bic,
    transform_series_for_criticality,
)
from src.analytics.fx_offshore import (
    compute_basis_from_provider,
    compute_cross_currency_basis,
    evaluate_fx_offshore,
)
from src.analytics.liquidity_plumbing import (
    compute_net_liquidity_series,
    evaluate_liquidity_plumbing,
)
from src.analytics.positioning_flows import (
    CFTC_TFF_CONTRACTS,
    compute_aligned_log_return_stats,
    compute_risk_parity_leverage,
    compute_vol_control_leverage,
    evaluate_month_end_rebalance,
    evaluate_positioning_flows,
    simulate_risk_parity_deleveraging,
)
from src.analytics.rates_credit import (
    AUCTION_SERIES_BY_TERM,
    classify_yield_curve_quadrant,
    evaluate_rates_credit,
)
from src.analytics.snapshot import build_facts_payload

__all__ = [
    "AUCTION_SERIES_BY_TERM",
    "CFTC_TFF_CONTRACTS",
    "DEANCHOR_QQQ_REAL10Y_ID",
    "build_facts_payload",
    "classify_yield_curve_quadrant",
    "compute_aligned_log_return_stats",
    "compute_basis_from_provider",
    "compute_bsadf_stat",
    "compute_cross_currency_basis",
    "compute_gsadf_offline",
    "compute_net_liquidity_series",
    "compute_r0",
    "compute_risk_parity_leverage",
    "compute_tc_horizon",
    "compute_vol_control_leverage",
    "evaluate_asset_criticality_daily",
    "evaluate_criticality_suite",
    "evaluate_fx_offshore",
    "evaluate_liquidity_plumbing",
    "evaluate_macro_deanchor_track",
    "evaluate_month_end_rebalance",
    "evaluate_positioning_flows",
    "evaluate_rates_credit",
    "fit_lppls_window",
    "run_wild_bootstrap_calibration",
    "scan_lppls_confidence",
    "select_adf_lag_bic",
    "simulate_risk_parity_deleveraging",
    "transform_series_for_criticality",
]
