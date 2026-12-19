"""Money market plumbing and Wednesday-aligned Fed net liquidity diagnostics."""

from __future__ import annotations

from collections import defaultdict
from datetime import date, datetime

from src.analytics.models import (
    DataFreshnessWarning,
    LiquidityPlumbingReport,
    NetLiquidityPoint,
    SpreadRegimeLiteral,
)
from src.storage.db import MacroFlowDB
from src.storage.models import PlumbingStatusLiteral, RawSeriesRecord

SRF_PRESSURE_THRESHOLD_USD_M = 10_000.0  # $10B in canonical USD_MILLIONS
SRF_SEVERE_THRESHOLD_USD_M = 25_000.0  # $25B severe stress escalation
ON_RRP_BUFFER_EXHAUSTION_RATIO = 0.01  # 1% of WALCL
SOFR_IORB_AMBER_BPS = 5.0
SOFR_IORB_RED_BPS = 15.0
SOFR_TAIL_AMBER_BPS = 10.0
SOFR_TAIL_RED_BPS = 25.0
DISPERSION_LOCAL_DELEVERAGING_BPS = 5.0
DISPERSION_GLOBAL_FREEZE_BPS = 50.0


def _latest_valid(records: list[RawSeriesRecord]) -> RawSeriesRecord | None:
    for rec in reversed(records):
        if rec.value is not None:
            return rec
    return None


def _classify_repo_dispersion(spread_bps: float | None) -> SpreadRegimeLiteral:
    if spread_bps is None:
        return "UNAVAILABLE"
    if spread_bps >= DISPERSION_GLOBAL_FREEZE_BPS:
        return "GLOBAL_FUNDING_FREEZE"
    if spread_bps >= DISPERSION_LOCAL_DELEVERAGING_BPS:
        return "LOCAL_DELEVERAGING"
    return "NORMAL"


def _aggregate_daily_values(records: list[RawSeriesRecord]) -> list[tuple[date, float]]:
    """Defensively sum any multiple records sharing the same observation_date."""
    totals: dict[date, float] = defaultdict(float)
    seen_any: dict[date, bool] = defaultdict(bool)
    for rec in records:
        if rec.value is None:
            continue
        totals[rec.observation_date] += float(rec.value)
        seen_any[rec.observation_date] = True
    return [(obs_dt, totals[obs_dt]) for obs_dt in sorted(seen_any.keys())]


def compute_net_liquidity_series(
    db: MacroFlowDB,
    as_of_timestamp: datetime,
) -> list[NetLiquidityPoint]:
    """Compute Wednesday point-in-time net liquidity: WALCL - WDTGAL - RRPONTSYD.

    Strictly uses ``MacroFlowDB.query_wednesday_net_liquidity_alignment`` which
    excludes non-Wednesday dates and blocks ``WTREGEN``. Computes discrete 1W, 4W,
    and 13W level changes with zero smoothing.
    """
    rows = db.query_wednesday_net_liquidity_alignment(as_of_timestamp=as_of_timestamp)
    points: list[NetLiquidityPoint] = []
    for idx, row in enumerate(rows):
        net_liq = float(row["net_liquidity_usd_m"])
        d1w = net_liq - float(rows[idx - 1]["net_liquidity_usd_m"]) if idx >= 1 else None
        d4w = net_liq - float(rows[idx - 4]["net_liquidity_usd_m"]) if idx >= 4 else None
        d13w = net_liq - float(rows[idx - 13]["net_liquidity_usd_m"]) if idx >= 13 else None
        points.append(
            NetLiquidityPoint(
                observation_date=row["observation_date"],
                walcl_usd_m=float(row["walcl_usd_m"]),
                wdtgal_usd_m=float(row["wdtgal_usd_m"]),
                rrpontsyd_usd_m=float(row["rrpontsyd_usd_m"]),
                net_liquidity_usd_m=net_liq,
                delta_1w_usd_m=d1w,
                delta_4w_usd_m=d4w,
                delta_13w_usd_m=d13w,
            )
        )
    return points


def evaluate_liquidity_plumbing(
    db: MacroFlowDB,
    as_of_timestamp: datetime,
) -> LiquidityPlumbingReport:
    """Evaluate Fed liquidity buffers, repo ceiling spreads, SRF peak, and optional RDE."""
    warnings: list[DataFreshnessWarning] = []
    status_reasons: list[str] = []

    net_liq_series = compute_net_liquidity_series(db, as_of_timestamp)
    latest_net_liq = net_liq_series[-1] if net_liq_series else None
    if latest_net_liq is None:
        warnings.append(
            DataFreshnessWarning(
                code="NET_LIQUIDITY_UNAVAILABLE",
                series_id="FRED:WALCL",
                severity="DEGRADED",
                message="No Wednesday-aligned WALCL/WDTGAL/RRPONTSYD records available PIT.",
            )
        )

    walcl_rec = _latest_valid(db.query_pit("FRED:WALCL", as_of_timestamp))
    wresbal_rec = _latest_valid(db.query_pit("FRED:WRESBAL", as_of_timestamp))
    rrp_fred_rec = _latest_valid(db.query_pit("FRED:RRPONTSYD", as_of_timestamp))
    rrp_nyfed_rec = _latest_valid(db.query_pit("NYFED:ONRRP_TAKEUP", as_of_timestamp))
    iorb_rec = _latest_valid(db.query_pit("FRED:IORB", as_of_timestamp))
    sofr_rec = _latest_valid(db.query_pit("NYFED:SOFR", as_of_timestamp))
    effr_rec = _latest_valid(db.query_pit("NYFED:EFFR", as_of_timestamp))
    tgcr_rec = _latest_valid(db.query_pit("NYFED:TGCR", as_of_timestamp))
    srf_rows = db.query_pit("NYFED:SRF_TAKEUP", as_of_timestamp)
    gcf_rec = _latest_valid(db.query_pit("OFR:REPO-GCF_AR_G30-P", as_of_timestamp))
    dvp_rec = _latest_valid(db.query_pit("OFR:REPO-DVP_AR_G30-P", as_of_timestamp))
    fsi_rec = _latest_valid(db.query_pit("OFR:FSI", as_of_timestamp))
    fsi_funding_rec = _latest_valid(db.query_pit("OFR:FSI_FUNDING", as_of_timestamp))
    rde_rec = _latest_valid(db.query_pit("NYFED:RDE", as_of_timestamp))

    # Reserve buffer & ON RRP cushion
    on_rrp_usd_m = (
        rrp_fred_rec.value
        if rrp_fred_rec is not None
        else (rrp_nyfed_rec.value if rrp_nyfed_rec is not None else None)
    )
    walcl_usd_m = walcl_rec.value if walcl_rec is not None else None
    on_rrp_ratio: float | None = None
    buffer_exhaustion_warning = False
    if on_rrp_usd_m is not None and walcl_usd_m is not None and walcl_usd_m > 0:
        on_rrp_ratio = on_rrp_usd_m / walcl_usd_m
        if on_rrp_ratio < ON_RRP_BUFFER_EXHAUSTION_RATIO:
            buffer_exhaustion_warning = True
            status_reasons.append(
                f"ON_RRP_BUFFER_EXHAUSTED ({on_rrp_ratio:.4%} < {ON_RRP_BUFFER_EXHAUSTION_RATIO:.1%})"
            )

    # Money-market spreads (all PERCENT differences * 100 -> _bps)
    sofr_pct = sofr_rec.value if sofr_rec is not None else None
    effr_pct = effr_rec.value if effr_rec is not None else None
    tgcr_pct = tgcr_rec.value if tgcr_rec is not None else None
    iorb_pct = iorb_rec.value if iorb_rec is not None else None

    sofr_iorb_spread_bps = (
        (sofr_pct - iorb_pct) * 100.0
        if (sofr_pct is not None and iorb_pct is not None)
        else None
    )
    effr_iorb_spread_bps = (
        (effr_pct - iorb_pct) * 100.0
        if (effr_pct is not None and iorb_pct is not None)
        else None
    )

    sofr_tail_dispersion_bps: float | None = None
    if sofr_rec is not None:
        p99 = sofr_rec.metadata.get("p99")
        med = sofr_rec.metadata.get("median", sofr_rec.value)
        if p99 is not None and med is not None:
            sofr_tail_dispersion_bps = (float(p99) - float(med)) * 100.0

    # GCF - TGCR dispersion (explicit fallback to OFR DVP - TGCR when GCF unavailable)
    gcf_tgcr_spread_bps: float | None = None
    spread_basis_source: str | None = None
    if gcf_rec is not None and gcf_rec.value is not None and tgcr_pct is not None:
        gcf_tgcr_spread_bps = (gcf_rec.value - tgcr_pct) * 100.0
        spread_basis_source = "OFR_GCF_MINUS_NYFED_TGCR"
    elif dvp_rec is not None and dvp_rec.value is not None and tgcr_pct is not None:
        gcf_tgcr_spread_bps = (dvp_rec.value - tgcr_pct) * 100.0
        spread_basis_source = "OFR_DVP_MINUS_NYFED_TGCR"
        warnings.append(
            DataFreshnessWarning(
                code="GCF_FALLBACK_TO_OFR_DVP",
                series_id="OFR:REPO-DVP_AR_G30-P",
                severity="INFO",
                message="OFR GCF unavailable; using OFR DVP minus NYFED TGCR as dispersion proxy.",
            )
        )
    repo_dispersion_regime = _classify_repo_dispersion(gcf_tgcr_spread_bps)

    # SRF 20-business-day peak (sum multiple same-day operations defensively)
    srf_daily = _aggregate_daily_values(srf_rows)
    srf_window = srf_daily[-20:]
    srf_20d_obs_count = len(srf_window)
    srf_20d_max_usd_m: float | None = None
    srf_20d_max_date: date | None = None
    srf_pressure_triggered = False

    if srf_20d_obs_count == 0:
        warnings.append(
            DataFreshnessWarning(
                code="SRF_UNAVAILABLE",
                series_id="NYFED:SRF_TAKEUP",
                severity="DEGRADED",
                message="No NYFED:SRF_TAKEUP observations available PIT.",
            )
        )
    else:
        if srf_20d_obs_count < 20:
            warnings.append(
                DataFreshnessWarning(
                    code="SRF_WINDOW_PARTIAL",
                    series_id="NYFED:SRF_TAKEUP",
                    severity="WARNING",
                    message=(
                        f"Only {srf_20d_obs_count} business days of SRF takeup available "
                        "(target: 20 business days)."
                    ),
                )
            )
        peak_date, peak_val = max(srf_window, key=lambda pair: pair[1])
        srf_20d_max_date = peak_date
        srf_20d_max_usd_m = peak_val
        if srf_20d_max_usd_m > SRF_PRESSURE_THRESHOLD_USD_M:
            srf_pressure_triggered = True
            status_reasons.append(
                f"SRF_PRESSURE_SIGNAL (20d max {srf_20d_max_usd_m:.1f}M > {SRF_PRESSURE_THRESHOLD_USD_M:.0f}M on {peak_date})"
            )

    # Optional NYFED:RDE graceful degradation
    if rde_rec is not None and rde_rec.value is not None:
        rde_value: float | None = rde_rec.value
        rde_status = "OK"
    else:
        rde_value = None
        rde_status = "DEGRADED_UNAVAILABLE"
        warnings.append(
            DataFreshnessWarning(
                code="RDE_UNAVAILABLE",
                series_id="NYFED:RDE",
                severity="DEGRADED",
                message=(
                    "NYFED:RDE is unavailable (JS-gated official page); proceeding with "
                    "graceful degradation using remaining plumbing indicators."
                ),
            )
        )

    # Deterministic plumbing traffic light (GREEN / AMBER / RED)
    # High SRF takeup MUST ALWAYS signal funding stress (AMBER/RED), never easing.
    amber_triggers = 0
    red_triggers = 0

    if srf_pressure_triggered:
        if srf_20d_max_usd_m is not None and srf_20d_max_usd_m > SRF_SEVERE_THRESHOLD_USD_M:
            red_triggers += 1
        else:
            amber_triggers += 1

    if sofr_iorb_spread_bps is not None:
        if sofr_iorb_spread_bps >= SOFR_IORB_RED_BPS:
            red_triggers += 1
            status_reasons.append(f"SOFR_IORB_RED ({sofr_iorb_spread_bps:.1f} bps)")
        elif sofr_iorb_spread_bps >= SOFR_IORB_AMBER_BPS:
            amber_triggers += 1
            status_reasons.append(f"SOFR_IORB_AMBER ({sofr_iorb_spread_bps:.1f} bps)")

    if sofr_tail_dispersion_bps is not None:
        if sofr_tail_dispersion_bps >= SOFR_TAIL_RED_BPS:
            red_triggers += 1
            status_reasons.append(f"SOFR_TAIL_RED ({sofr_tail_dispersion_bps:.1f} bps)")
        elif sofr_tail_dispersion_bps >= SOFR_TAIL_AMBER_BPS:
            amber_triggers += 1
            status_reasons.append(f"SOFR_TAIL_AMBER ({sofr_tail_dispersion_bps:.1f} bps)")

    if repo_dispersion_regime == "GLOBAL_FUNDING_FREEZE":
        red_triggers += 1
        status_reasons.append(f"REPO_DISPERSION_FREEZE ({gcf_tgcr_spread_bps:.1f} bps)")
    elif repo_dispersion_regime == "LOCAL_DELEVERAGING":
        amber_triggers += 1
        status_reasons.append(f"REPO_DISPERSION_LOCAL ({gcf_tgcr_spread_bps:.1f} bps)")

    if red_triggers > 0 or (srf_pressure_triggered and amber_triggers >= 2):
        plumbing_status: PlumbingStatusLiteral = "RED"
    elif amber_triggers > 0:
        plumbing_status = "AMBER"
    else:
        plumbing_status = "GREEN"

    return LiquidityPlumbingReport(
        as_of_timestamp=as_of_timestamp,
        plumbing_status=plumbing_status,
        latest_net_liquidity=latest_net_liq,
        net_liquidity_history=net_liq_series,
        wresbal_usd_m=wresbal_rec.value if wresbal_rec is not None else None,
        on_rrp_usd_m=on_rrp_usd_m,
        on_rrp_ratio=on_rrp_ratio,
        buffer_exhaustion_warning=buffer_exhaustion_warning,
        sofr_pct=sofr_pct,
        effr_pct=effr_pct,
        tgcr_pct=tgcr_pct,
        iorb_pct=iorb_pct,
        sofr_iorb_spread_bps=sofr_iorb_spread_bps,
        effr_iorb_spread_bps=effr_iorb_spread_bps,
        sofr_tail_dispersion_bps=sofr_tail_dispersion_bps,
        gcf_tgcr_spread_bps=gcf_tgcr_spread_bps,
        spread_basis_source=spread_basis_source,
        repo_dispersion_regime=repo_dispersion_regime,
        srf_20d_max_usd_m=srf_20d_max_usd_m,
        srf_20d_max_date=srf_20d_max_date,
        srf_20d_obs_count=srf_20d_obs_count,
        srf_pressure_triggered=srf_pressure_triggered,
        ofr_fsi_latest=fsi_rec.value if fsi_rec is not None else None,
        ofr_fsi_funding_latest=fsi_funding_rec.value if fsi_funding_rec is not None else None,
        rde_value=rde_value,
        rde_status=rde_status,
        status_reasons=status_reasons,
        warnings=warnings,
    )
