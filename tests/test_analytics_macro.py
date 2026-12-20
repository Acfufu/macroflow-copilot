"""Offline golden and boundary unit tests for the four macro analytics modules."""

from __future__ import annotations

import ast
import math
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import numpy as np
import pytest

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
    _business_days_remaining_in_month,
    compute_aligned_log_return_stats,
    compute_risk_parity_leverage,
    compute_vol_control_leverage,
    evaluate_month_end_rebalance,
    evaluate_positioning_flows,
    simulate_risk_parity_deleveraging,
)
from src.analytics.rates_credit import (
    classify_yield_curve_quadrant,
    evaluate_rates_credit,
)
from src.ingestion.adapters.futures_provider import MockFuturesProvider
from src.ingestion.nyfed_markets import NyFedMarketsIngestor
from src.storage.db import MacroFlowDB
from src.storage.models import RawSeriesRecord

AS_OF = datetime(2026, 12, 19, 23, 0, tzinfo=UTC)


def _rec(
    series_id: str,
    source: str,
    obs_date: date,
    value: float | None,
    *,
    rel_ts: datetime | None = None,
    metadata: dict | None = None,
) -> RawSeriesRecord:
    return RawSeriesRecord(
        series_id=series_id,
        source=source,  # type: ignore[arg-type]
        observation_date=obs_date,
        release_timestamp=rel_ts or datetime(obs_date.year, obs_date.month, obs_date.day, 21, 0, tzinfo=UTC),
        value=value,
        metadata=metadata or {},
    )


def _biz_dates(n: int, end_date: date = date(2026, 12, 18)) -> list[date]:
    days: list[date] = []
    cur = end_date
    while len(days) < n:
        if cur.weekday() < 5:
            days.append(cur)
        cur -= timedelta(days=1)
    return list(reversed(days))


# ---------------------------------------------------------------------------
# Golden Test 1: ClarusFT Cross-Currency Basis (-1.89 bps)
# ---------------------------------------------------------------------------


def test_golden_clarusft_cross_currency_basis_direct() -> None:
    res = compute_cross_currency_basis(
        sofr_price=95.74,
        estr_price=97.71,
        fx_near=1.03525,
        fx_far=1.040425,
        days=91,
    )
    assert res.implied_eur_rate == pytest.approx(0.022711, abs=1e-4)
    assert res.basis_bps == pytest.approx(-1.89, abs=0.02)


def test_golden_clarusft_cross_currency_basis_mock_provider() -> None:
    provider = MockFuturesProvider(as_of_timestamp=AS_OF)
    res = compute_basis_from_provider(provider)
    assert res.is_mock is True
    assert res.quote_source == "MOCK"
    assert res.implied_eur_rate == pytest.approx(0.022711, abs=1e-4)
    assert res.basis_bps == pytest.approx(-1.89, abs=0.02)


# ---------------------------------------------------------------------------
# Golden Test 2: Two-Asset Risk Parity Deleveraging (34.2%)
# ---------------------------------------------------------------------------


def test_golden_risk_parity_deleveraging() -> None:
    res = simulate_risk_parity_deleveraging(
        target_vol=0.10,
        equity_vol=0.12,
        bond_vol=0.055,
        corr_before=-0.35,
        corr_after=0.50,
    )
    assert res.before.gross_leverage == pytest.approx(2.326, abs=0.002)
    assert res.after.gross_leverage == pytest.approx(1.531, abs=0.002)
    assert res.forced_deleveraging_pct == pytest.approx(34.2, abs=0.2)


def test_risk_parity_and_vol_control_validation() -> None:
    state = compute_risk_parity_leverage(0.10, 0.12, 0.055, -0.35)
    assert state.weight_equity > 0 and state.weight_bond > 0
    assert compute_vol_control_leverage(0.20, target_vol=0.10, max_leverage=1.5) == pytest.approx(0.5)
    assert compute_vol_control_leverage(0.02, target_vol=0.10, max_leverage=1.5) == pytest.approx(1.5)
    with pytest.raises(ValueError):
        compute_risk_parity_leverage(0.10, 0.12, 0.055, -1.0)


# ---------------------------------------------------------------------------
# Liquidity Plumbing: SRF multi-op sum, 20D peak pressure, RDE degradation, _bps
# ---------------------------------------------------------------------------


def test_srf_multi_operation_same_day_sums_without_dropping() -> None:
    # Two same-day SRF operations WITHOUT operationId and with IDENTICAL amounts ($6B each)
    # Must sum to $12B (12,000 USD_MILLIONS), never deduplicated into $6B!
    ops_raw = [
        {
            "operationDate": "2026-12-16",
            "operationType": "Repo",
            "operationId": None,
            "totalAmtAccepted": 6_000_000_000,
        },
        {
            "operationDate": "2026-12-16",
            "operationType": "Repo",
            "operationId": "",
            "totalAmtAccepted": 6_000_000_000,
        },
        # Duplicate explicit operationId MUST still be deduplicated
        {
            "operationDate": "2026-12-17",
            "operationType": "Repo",
            "operationId": "OP-AM-1",
            "totalAmtAccepted": 1_000_000_000,
        },
        {
            "operationDate": "2026-12-17",
            "operationType": "Repo",
            "operationId": "OP-AM-1",
            "totalAmtAccepted": 1_000_000_000,
        },
        {
            "operationDate": "2026-12-17",
            "operationType": "Repo",
            "operationId": "OP-PM-2",
            "totalAmtAccepted": 2_500_000_000,
        },
        {
            "operationDate": "2026-12-17",
            "operationType": "Reverse Repo",
            "operationId": "RRP-1",
            "totalAmtAccepted": 500_000_000,
        },
    ]
    records = NyFedMarketsIngestor._aggregate_repo_operations(ops_raw)
    by_key = {(r.series_id, r.observation_date): r for r in records}

    srf_16 = by_key[("NYFED:SRF_TAKEUP", date(2026, 12, 16))]
    assert srf_16.value == pytest.approx(12_000.0)
    assert srf_16.metadata["operation_count"] == 2

    srf_17 = by_key[("NYFED:SRF_TAKEUP", date(2026, 12, 17))]
    assert srf_17.value == pytest.approx(3_500.0)
    assert srf_17.metadata["operation_count"] == 2

    rrp_17 = by_key[("NYFED:ONRRP_TAKEUP", date(2026, 12, 17))]
    assert rrp_17.value == pytest.approx(500.0)


def test_liquidity_plumbing_srf_pressure_rde_degradation_and_bps_spreads(db: MacroFlowDB) -> None:
    wed1 = date(2026, 12, 9)
    wed2 = date(2026, 12, 16)
    bdays = _biz_dates(20, end_date=date(2026, 12, 18))

    rows: list[RawSeriesRecord] = [
        _rec("FRED:WALCL", "FRED", wed1, 6_743_107.0),
        _rec("FRED:WDTGAL", "FRED", wed1, 823_025.0),
        _rec("FRED:RRPONTSYD", "FRED", wed1, 281.0),
        _rec("FRED:WALCL", "FRED", wed2, 6_749_679.0),
        _rec("FRED:WDTGAL", "FRED", wed2, 924_399.0),
        _rec("FRED:RRPONTSYD", "FRED", wed2, 9_871.0),
        # Forbidden WTREGEN must never leak into net liquidity
        _rec("FRED:WTREGEN", "FRED", wed2, 500_000.0),
        _rec("FRED:WRESBAL", "FRED", wed2, 2_995_713.0),
        _rec("FRED:IORB", "FRED", date(2026, 12, 18), 4.15),
        _rec(
            "NYFED:SOFR",
            "NYFED",
            date(2026, 12, 18),
            4.17,
            metadata={"p99": 4.24, "median": 4.17},
        ),
        _rec("NYFED:EFFR", "NYFED", date(2026, 12, 18), 4.14),
        _rec("NYFED:TGCR", "NYFED", date(2026, 12, 18), 4.15),
        _rec("OFR:REPO-DVP_AR_G30-P", "OFR", date(2026, 12, 18), 4.26),
        _rec("OFR:FSI", "OFR", date(2026, 12, 16), -1.25),
        _rec("OFR:FSI_FUNDING", "OFR", date(2026, 12, 16), -0.40),
    ]
    for idx, d in enumerate(bdays):
        # Single day spikes to $12B (12,000 USD_M) -> MUST trigger AMBER/RED stress
        val = 12_000.0 if idx == 5 else 200.0
        rows.append(_rec("NYFED:SRF_TAKEUP", "NYFED", d, val))
    db.upsert_raw_series(rows)

    net_liq = compute_net_liquidity_series(db, AS_OF)
    assert len(net_liq) == 2
    assert net_liq[-1].net_liquidity_usd_m == pytest.approx(5_815_409.0)
    assert net_liq[-1].delta_1w_usd_m == pytest.approx(5_815_409.0 - 5_919_801.0)

    report = evaluate_liquidity_plumbing(db, AS_OF)
    assert report.srf_20d_obs_count == 20
    assert report.srf_20d_max_usd_m == pytest.approx(12_000.0)
    assert report.srf_pressure_triggered is True
    assert report.plumbing_status in {"AMBER", "RED"}
    assert report.buffer_exhaustion_warning is True  # 9,871 / 6,749,679 < 1%
    assert report.sofr_iorb_spread_bps == pytest.approx(2.0)
    assert report.effr_iorb_spread_bps == pytest.approx(-1.0)
    assert report.sofr_tail_dispersion_bps == pytest.approx(7.0)
    assert report.gcf_tgcr_spread_bps == pytest.approx(11.0)
    assert report.spread_basis_source == "OFR_DVP_MINUS_NYFED_TGCR"
    assert report.repo_dispersion_regime == "LOCAL_DELEVERAGING"
    # NYFED:RDE intentionally omitted -> graceful degradation
    assert report.rde_value is None
    assert report.rde_status == "DEGRADED_UNAVAILABLE"
    assert any(w.code == "RDE_UNAVAILABLE" for w in report.warnings)


# ---------------------------------------------------------------------------
# Rates & Credit: 4 quadrants, auctions, _bps spreads, credit divergence
# ---------------------------------------------------------------------------


def test_yield_curve_four_quadrants() -> None:
    q_bf = classify_yield_curve_quadrant(delta_dgs2_bps=20.0, delta_dgs10_bps=10.0, horizon_days=5)
    assert q_bf.quadrant == "BEAR_FLATTENER"
    assert q_bf.equity_risk_reward_warning is False

    q_bs = classify_yield_curve_quadrant(delta_dgs2_bps=10.0, delta_dgs10_bps=25.0, horizon_days=5)
    assert q_bs.quadrant == "BEAR_STEEPENER"

    q_buf = classify_yield_curve_quadrant(delta_dgs2_bps=-10.0, delta_dgs10_bps=-25.0, horizon_days=5)
    assert q_buf.quadrant == "BULL_FLATTENER"
    assert q_buf.equity_risk_reward_warning is True

    q_bus = classify_yield_curve_quadrant(delta_dgs2_bps=-25.0, delta_dgs10_bps=-10.0, horizon_days=5)
    assert q_bus.quadrant == "BULL_STEEPENER"


def test_rates_credit_auctions_and_bps_conversion(db: MacroFlowDB) -> None:
    bdays = _biz_dates(25)
    rows: list[RawSeriesRecord] = []
    for i, d in enumerate(bdays):
        rows.append(_rec("FRED:DGS2", "FRED", d, 4.50 + 0.01 * i))
        rows.append(_rec("FRED:DGS10", "FRED", d, 4.60 + 0.02 * i))
        rows.append(_rec("FRED:T10YIE", "FRED", d, 2.30))
        rows.append(_rec("FRED:T10Y2Y", "FRED", d, (4.60 + 0.02 * i) - (4.50 + 0.01 * i)))
        rows.append(_rec("NYFED:ACMTP10", "NYFED", d, 0.55))
        rows.append(_rec("NYFED:ACMRNY10", "NYFED", d, 4.53))
        rows.append(_rec("FRED:BAMLH0A0HYM2", "FRED", d, 3.10))

    rows.append(_rec("FED:EBP", "FED", date(2026, 11, 30), 0.72))
    rows.append(
        _rec(
            "TREASURY:AUCTION_10Y",
            "TREASURY",
            date(2026, 11, 12),
            39_000.0,
            metadata={"primary_dealer_takedown_pct": 14.0, "indirect_bidder_pct": 66.0, "bid_to_cover_ratio": 2.48},
        )
    )
    rows.append(
        _rec(
            "TREASURY:AUCTION_10Y",
            "TREASURY",
            date(2026, 12, 10),
            39_000.0,
            metadata={"primary_dealer_takedown_pct": 11.5, "indirect_bidder_pct": 70.2, "bid_to_cover_ratio": 2.58},
        )
    )
    db.upsert_raw_series(rows)

    rep = evaluate_rates_credit(db, AS_OF)
    assert rep.implied_real_10y_pct == pytest.approx(rep.dgs10_pct - 2.30)  # type: ignore[operator]
    assert rep.acm_tp10_bps == pytest.approx(55.0)
    assert rep.ebp_bps == pytest.approx(72.0)
    assert rep.hy_oas_bps == pytest.approx(310.0)
    assert rep.credit_divergence_flag is True
    assert rep.quadrant_5d.quadrant == "BEAR_STEEPENER"
    assert rep.auctions_by_term["10Y"].primary_dealer_takedown_pct == pytest.approx(11.5)
    assert rep.auctions_by_term["10Y"].indirect_bidder_pct == pytest.approx(70.2)
    assert rep.auctions_by_term["10Y"].indirect_trend == "RISING"


# ---------------------------------------------------------------------------
# FX Triple Selloff & Positioning Strict Date Intersection / CFTC / Rebalance
# ---------------------------------------------------------------------------


def test_fx_triple_selloff_ex_post_hedging(db: MacroFlowDB) -> None:
    bdays = _biz_dates(10)
    rows: list[RawSeriesRecord] = []
    for i, d in enumerate(bdays):
        rows.append(_rec("FRED:DGS10", "FRED", d, 4.20 + 0.05 * i))  # rising yields
        rows.append(_rec("MKT:SPY", "MARKET", d, 600.0 - 2.0 * i))  # falling equities
        rows.append(_rec("FRED:DTWEXBGS", "FRED", d, 125.0 - 0.3 * i))  # falling USD
    db.upsert_raw_series(rows)

    rep = evaluate_fx_offshore(db, AS_OF, futures_provider=MockFuturesProvider(AS_OF))
    assert rep.triple_selloff.active is True
    assert rep.triple_selloff.tag == "EX_POST_HEDGING"
    assert rep.triple_selloff.basis_stable is True
    assert any(w.code == "ASIA_SESSION_INTRADAY_UNAVAILABLE" for w in rep.warnings)


def test_spy_tlt_strict_date_intersection_no_ffill() -> None:
    bdays = _biz_dates(20)
    rng = np.random.default_rng(7)
    spy_prices = 500.0 * np.exp(np.cumsum(rng.normal(0.0, 0.01, len(bdays))))
    tlt_prices = 95.0 * np.exp(np.cumsum(rng.normal(0.0, 0.008, len(bdays))))

    spy_recs = [_rec("MKT:SPY", "MARKET", d, float(p)) for d, p in zip(bdays, spy_prices, strict=True)]
    tlt_recs = [_rec("MKT:TLT", "MARKET", d, float(p)) for d, p in zip(bdays, tlt_prices, strict=True)]
    base_vol_s, base_vol_t, base_corr, base_n = compute_aligned_log_return_stats(spy_recs, tlt_recs, window=60)

    # Inject a solo SPY-only trading day (bond market holiday) with an extreme move.
    # Strict intersection MUST ignore it completely (NO forward-fill of TLT).
    solo_date = date(2026, 12, 19)
    spy_with_solo = [*spy_recs, _rec("MKT:SPY", "MARKET", solo_date, 999.0)]
    vol_s2, vol_t2, corr2, n2 = compute_aligned_log_return_stats(spy_with_solo, tlt_recs, window=60)

    assert n2 == base_n
    assert vol_s2 == base_vol_s
    assert vol_t2 == base_vol_t
    assert corr2 == base_corr
    assert math.isfinite(base_corr)


def test_cftc_crowding_and_month_end_rebalance(db: MacroFlowDB) -> None:
    bdays = _biz_dates(30)
    rows: list[RawSeriesRecord] = []
    for i, d in enumerate(bdays):
        rows.append(_rec("MKT:SPY", "MARKET", d, 500.0 + i))
        rows.append(_rec("MKT:TLT", "MARKET", d, 100.0 - 0.1 * i))

    for w in range(10):
        obs_dt = date(2026, 10, 13) + timedelta(days=7 * w)
        for sid in CFTC_TFF_CONTRACTS.values():
            rows.append(
                _rec(
                    sid,
                    "CFTC",
                    obs_dt,
                    float(w * 1000),
                    metadata={"lev_money_net": float(w * 1000), "asset_mgr_net": float(5000 - w * 200)},
                )
            )
    db.upsert_raw_series(rows)

    rep = evaluate_positioning_flows(db, AS_OF)
    for key in ("UST_10Y", "SP500", "JPY", "EUR"):
        item = rep.cftc_crowding[key]
        assert item.weeks_available == 10
        assert item.lev_money_percentile == pytest.approx(100.0)
        assert item.lev_money_delta_1w == pytest.approx(1000.0)
        assert item.asset_mgr_delta_1w == pytest.approx(-200.0)

    # Month-end rebalance boundary (active strictly T-8 .. T-1)
    assert evaluate_month_end_rebalance(0.04, -0.01, 9).active is False
    assert evaluate_month_end_rebalance(0.04, -0.01, 9).direction == "INACTIVE"
    sig_sell = evaluate_month_end_rebalance(0.04, -0.01, 5)
    assert sig_sell.active is True
    assert sig_sell.direction == "SELL_EQUITY_BUY_BONDS"
    sig_buy = evaluate_month_end_rebalance(-0.03, 0.01, 1)
    assert sig_buy.direction == "BUY_EQUITY_SELL_BONDS"


def test_month_end_business_days_excludes_us_federal_holidays() -> None:
    # Nov 2026: Thanksgiving is Thu 2026-11-26.
    # Remaining weekdays in [2026-11-23, 2026-12-01) = Mon23, Tue24, Wed25, [Thu26 holiday], Fri27, Mon30 -> 5 (not 6!)
    assert _business_days_remaining_in_month(date(2026, 11, 23)) == 5
    # Dec 2026: Christmas is Fri 2026-12-25.
    # Remaining weekdays in [2026-12-21, 2027-01-01) = Mon21..Thu24 (4), [Fri25 holiday], Mon28..Thu31 (4) -> 8 (not 9!)
    assert _business_days_remaining_in_month(date(2026, 12, 21)) == 8


# ---------------------------------------------------------------------------
# Zero Technical Analysis Static Guard
# ---------------------------------------------------------------------------


def test_zero_technical_analysis_in_analytics_package() -> None:
    forbidden = {"ema", "sma", "macd", "rsi", "bollinger", "candlestick", "kline", "vwap"}
    analytics_dir = Path("src/analytics")
    py_files = sorted(analytics_dir.glob("*.py"))
    assert len(py_files) >= 6

    for path in py_files:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Name):
                assert node.id.lower() not in forbidden, f"Forbidden TA identifier {node.id} in {path}"
            elif isinstance(node, ast.FunctionDef):
                lower = node.name.lower()
                for tok in forbidden:
                    assert tok not in lower.split("_"), f"Forbidden TA function {node.name} in {path}"
            elif isinstance(node, ast.Attribute):
                assert node.attr.lower() not in forbidden, f"Forbidden TA attribute {node.attr} in {path}"
