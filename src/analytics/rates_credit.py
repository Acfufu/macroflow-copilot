"""Treasury real rates, ACM term premium, curve quadrants, auctions, and credit divergence."""

from __future__ import annotations

from datetime import datetime

from src.analytics.models import (
    AuctionMicrostructureSummary,
    CurveQuadrantLiteral,
    CurveQuadrantResult,
    DataFreshnessWarning,
    RatesCreditReport,
    TrendDirectionLiteral,
)
from src.storage.db import MacroFlowDB
from src.storage.models import RawSeriesRecord

AUCTION_SERIES_BY_TERM: dict[str, str] = {
    "3Y": "TREASURY:AUCTION_3Y",
    "10Y": "TREASURY:AUCTION_10Y",
    "30Y": "TREASURY:AUCTION_30Y",
}

EBP_ELEVATED_BPS = 50.0  # 0.50%
HY_OAS_COMPRESSED_BPS = 350.0  # 3.50%


def _non_null(records: list[RawSeriesRecord]) -> list[RawSeriesRecord]:
    return [r for r in records if r.value is not None]


def _delta_bps(records: list[RawSeriesRecord], lookback: int) -> float | None:
    valid = _non_null(records)
    if len(valid) <= lookback:
        return None
    latest = valid[-1].value
    prior = valid[-1 - lookback].value
    if latest is None or prior is None:
        return None
    return (latest - prior) * 100.0


def _latest_aligned_diff_pct(
    left: list[RawSeriesRecord],
    right: list[RawSeriesRecord],
) -> float | None:
    """Compute left - right strictly on the latest common observation_date."""
    left_map = {r.observation_date: r.value for r in left if r.value is not None}
    right_map = {r.observation_date: r.value for r in right if r.value is not None}
    common = sorted(set(left_map.keys()) & set(right_map.keys()))
    if not common:
        return None
    dt = common[-1]
    return float(left_map[dt]) - float(right_map[dt])


def classify_yield_curve_quadrant(
    delta_dgs2_bps: float | None,
    delta_dgs10_bps: float | None,
    horizon_days: int = 5,
) -> CurveQuadrantResult:
    """Classify yield curve move into one of four discrete quadrants.

    - ``BEAR_FLATTENER``: rates rising, 2s10s slope flattening (delta_10y - delta_2y < 0)
    - ``BEAR_STEEPENER``: rates rising, 2s10s slope steepening (delta_10y - delta_2y >= 0)
    - ``BULL_FLATTENER``: rates falling, 2s10s slope flattening (equity risk/reward warning)
    - ``BULL_STEEPENER``: rates falling, 2s10s slope steepening
    """
    if delta_dgs2_bps is None or delta_dgs10_bps is None:
        return CurveQuadrantResult(
            horizon_days=horizon_days,
            delta_dgs2_bps=delta_dgs2_bps,
            delta_dgs10_bps=delta_dgs10_bps,
            delta_slope_bps=None,
            quadrant="UNAVAILABLE",
            equity_risk_reward_warning=False,
        )

    delta_slope_bps = delta_dgs10_bps - delta_dgs2_bps
    avg_move_bps = 0.5 * (delta_dgs2_bps + delta_dgs10_bps)
    is_flattening = delta_slope_bps < 0.0

    if avg_move_bps >= 0.0:
        quadrant: CurveQuadrantLiteral = "BEAR_FLATTENER" if is_flattening else "BEAR_STEEPENER"
        eq_warn = False
    else:
        quadrant = "BULL_FLATTENER" if is_flattening else "BULL_STEEPENER"
        eq_warn = quadrant == "BULL_FLATTENER"

    return CurveQuadrantResult(
        horizon_days=horizon_days,
        delta_dgs2_bps=delta_dgs2_bps,
        delta_dgs10_bps=delta_dgs10_bps,
        delta_slope_bps=delta_slope_bps,
        quadrant=quadrant,
        equity_risk_reward_warning=eq_warn,
    )


def _trend_from_delta(delta: float | None, eps: float = 0.1) -> TrendDirectionLiteral:
    if delta is None:
        return "UNAVAILABLE"
    if delta > eps:
        return "RISING"
    if delta < -eps:
        return "FALLING"
    return "FLAT"


def _summarize_auction(term: str, series_id: str, records: list[RawSeriesRecord]) -> AuctionMicrostructureSummary:
    if not records:
        return AuctionMicrostructureSummary(series_id=series_id, term=term, observation_count=0)
    latest = records[-1]
    prev = records[-2] if len(records) >= 2 else None

    pd_pct = latest.metadata.get("primary_dealer_takedown_pct")
    ind_pct = latest.metadata.get("indirect_bidder_pct")
    pd_prev = prev.metadata.get("primary_dealer_takedown_pct") if prev is not None else None
    ind_prev = prev.metadata.get("indirect_bidder_pct") if prev is not None else None

    pd_delta = (float(pd_pct) - float(pd_prev)) if (pd_pct is not None and pd_prev is not None) else None
    ind_delta = (
        (float(ind_pct) - float(ind_prev)) if (ind_pct is not None and ind_prev is not None) else None
    )

    return AuctionMicrostructureSummary(
        series_id=series_id,
        term=term,
        auction_date=latest.observation_date,
        total_accepted_usd_m=(
            float(latest.value) if latest.value is not None else latest.metadata.get("total_accepted_usd_millions")
        ),
        primary_dealer_takedown_pct=float(pd_pct) if pd_pct is not None else None,
        primary_dealer_delta_pct=pd_delta,
        indirect_bidder_pct=float(ind_pct) if ind_pct is not None else None,
        indirect_bidder_delta_pct=ind_delta,
        indirect_trend=_trend_from_delta(ind_delta),
        bid_to_cover_ratio=(
            float(latest.metadata["bid_to_cover_ratio"])
            if latest.metadata.get("bid_to_cover_ratio") is not None
            else None
        ),
        high_yield_pct=(
            float(latest.metadata["high_yield_pct"])
            if latest.metadata.get("high_yield_pct") is not None
            else None
        ),
        observation_count=len(records),
    )


def evaluate_rates_credit(
    db: MacroFlowDB,
    as_of_timestamp: datetime,
) -> RatesCreditReport:
    """Evaluate real rates, ACM term premium, curve quadrants, auctions, and EBP/HY OAS."""
    warnings: list[DataFreshnessWarning] = []

    dgs10_rows = _non_null(db.query_pit("FRED:DGS10", as_of_timestamp))
    dgs2_rows = _non_null(db.query_pit("FRED:DGS2", as_of_timestamp))
    t10yie_rows = _non_null(db.query_pit("FRED:T10YIE", as_of_timestamp))
    t10y2y_rows = _non_null(db.query_pit("FRED:T10Y2Y", as_of_timestamp))
    acmtp_rows = _non_null(db.query_pit("NYFED:ACMTP10", as_of_timestamp))
    acmrny_rows = _non_null(db.query_pit("NYFED:ACMRNY10", as_of_timestamp))
    ebp_rows = _non_null(db.query_pit("FED:EBP", as_of_timestamp))
    hy_oas_rows = _non_null(db.query_pit("FRED:BAMLH0A0HYM2", as_of_timestamp))

    dgs10_pct = dgs10_rows[-1].value if dgs10_rows else None
    dgs2_pct = dgs2_rows[-1].value if dgs2_rows else None
    t10yie_pct = t10yie_rows[-1].value if t10yie_rows else None
    implied_real_10y_pct = _latest_aligned_diff_pct(dgs10_rows, t10yie_rows)
    if implied_real_10y_pct is None and dgs10_pct is not None and t10yie_pct is not None:
        implied_real_10y_pct = dgs10_pct - t10yie_pct
        warnings.append(
            DataFreshnessWarning(
                code="REAL_10Y_DATE_MISMATCH",
                series_id="FRED:T10YIE",
                severity="WARNING",
                message="No common observation_date for DGS10 and T10YIE; used latest available pair.",
            )
        )

    curve_2s10s_bps: float | None = None
    if t10y2y_rows and t10y2y_rows[-1].value is not None:
        curve_2s10s_bps = float(t10y2y_rows[-1].value) * 100.0
    elif dgs10_pct is not None and dgs2_pct is not None:
        curve_2s10s_bps = (dgs10_pct - dgs2_pct) * 100.0

    acm_tp10_bps = float(acmtp_rows[-1].value) * 100.0 if acmtp_rows and acmtp_rows[-1].value is not None else None
    acm_rny10_pct = float(acmrny_rows[-1].value) if acmrny_rows and acmrny_rows[-1].value is not None else None

    quadrant_5d = classify_yield_curve_quadrant(
        delta_dgs2_bps=_delta_bps(dgs2_rows, 5),
        delta_dgs10_bps=_delta_bps(dgs10_rows, 5),
        horizon_days=5,
    )
    quadrant_20d = classify_yield_curve_quadrant(
        delta_dgs2_bps=_delta_bps(dgs2_rows, 20),
        delta_dgs10_bps=_delta_bps(dgs10_rows, 20),
        horizon_days=20,
    )

    auctions_by_term: dict[str, AuctionMicrostructureSummary] = {}
    for term, series_id in AUCTION_SERIES_BY_TERM.items():
        auc_rows = db.query_pit(series_id, as_of_timestamp)
        summary = _summarize_auction(term, series_id, auc_rows)
        auctions_by_term[term] = summary
        if summary.observation_count == 0:
            warnings.append(
                DataFreshnessWarning(
                    code="AUCTION_TERM_UNAVAILABLE",
                    series_id=series_id,
                    severity="INFO",
                    message=f"No auction records available PIT for {series_id}.",
                )
            )

    ebp_bps = float(ebp_rows[-1].value) * 100.0 if ebp_rows and ebp_rows[-1].value is not None else None
    ebp_delta_bps = _delta_bps(ebp_rows, 1)
    hy_oas_bps = float(hy_oas_rows[-1].value) * 100.0 if hy_oas_rows and hy_oas_rows[-1].value is not None else None
    hy_oas_delta_bps = _delta_bps(hy_oas_rows, 20)

    credit_divergence_flag = False
    if ebp_bps is not None and hy_oas_bps is not None:
        if ebp_bps > EBP_ELEVATED_BPS and hy_oas_bps < HY_OAS_COMPRESSED_BPS:
            credit_divergence_flag = True
        elif (
            ebp_delta_bps is not None
            and hy_oas_delta_bps is not None
            and ebp_delta_bps > 10.0
            and hy_oas_delta_bps < -10.0
        ):
            credit_divergence_flag = True

    return RatesCreditReport(
        as_of_timestamp=as_of_timestamp,
        dgs10_pct=dgs10_pct,
        dgs2_pct=dgs2_pct,
        t10yie_pct=t10yie_pct,
        implied_real_10y_pct=implied_real_10y_pct,
        curve_2s10s_bps=curve_2s10s_bps,
        acm_tp10_bps=acm_tp10_bps,
        acm_rny10_pct=acm_rny10_pct,
        quadrant_5d=quadrant_5d,
        quadrant_20d=quadrant_20d,
        auctions_by_term=auctions_by_term,
        ebp_bps=ebp_bps,
        ebp_delta_bps=ebp_delta_bps,
        hy_oas_bps=hy_oas_bps,
        hy_oas_delta_bps=hy_oas_delta_bps,
        credit_divergence_flag=credit_divergence_flag,
        warnings=warnings,
    )
