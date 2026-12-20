"""Ingestion & adapter unit tests (zero live network required by default)."""

from __future__ import annotations

import io
import json
from datetime import date, datetime
from pathlib import Path

import httpx
import openpyxl
import pandas as pd
import pytest
from pydantic import ValidationError

from src.config.series_registry import CanonicalUnit, RawUnit, ReleaseScheduleRule
from src.config.settings import Settings
from src.ingestion.adapters.futures_provider import (
    CMESettlementProvider,
    DatabentoProvider,
    MockFuturesProvider,
)
from src.ingestion.adapters.market_prices import MarketPricesAdapter, resolve_us10y_series_id
from src.ingestion.base import (
    ConfigurationError,
    IngestionError,
    ProviderNotConfiguredError,
    SchemaDriftError,
    TokenBucketRateLimiter,
    compute_release_timestamp,
)
from src.ingestion.cftc_soda import CftcSodaIngestor
from src.ingestion.fred_alfred import FredAlfredIngestor
from src.ingestion.nyfed_markets import NyFedMarketsIngestor
from src.ingestion.ofr_fed_ebp import OfrFedEbpIngestor
from src.ingestion.treasury_fiscal import TreasuryFiscalIngestor
from tests.conftest import (
    make_mock_client,
    sample_cftc_disagg_row,
    sample_cftc_tff_row,
    sample_fred_response,
    utc_dt,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_fred_missing_dot_and_release_clocks(test_settings: Settings) -> None:
    # Today-stamped realtime_start from FRED default responses must NEVER be used
    today_str = date.today().isoformat()

    def handler(req: httpx.Request) -> httpx.Response:
        sid = req.url.params["series_id"]
        if sid == "WALCL":
            return httpx.Response(
                200,
                json=sample_fred_response(
                    [
                        ("2025-01-08", today_str, "9999-12-31", "6850000"),
                        ("2025-01-15", today_str, "9999-12-31", "."),
                    ]
                ),
            )
        if sid == "DGS10":
            return httpx.Response(
                200, json=sample_fred_response([("2025-01-08", today_str, "9999-12-31", "4.68")])
            )
        if sid == "RRPONTSYD":
            return httpx.Response(
                200, json=sample_fred_response([("2025-01-08", today_str, "9999-12-31", "185.5")])
            )
        if sid == "IORB":
            return httpx.Response(
                200, json=sample_fred_response([("2025-01-08", today_str, "9999-12-31", "4.40")])
            )
        if sid == "BAMLH0A0HYM2":
            return httpx.Response(
                200, json=sample_fred_response([("2025-01-10", today_str, "9999-12-31", "2.89")])
            )
        return httpx.Response(404)

    with FredAlfredIngestor(test_settings, client=make_mock_client(handler)) as fred:
        walcl = fred.fetch_series("WALCL")
        assert walcl[0].release_timestamp == utc_dt(2025, 1, 9, 21, 30)  # Thu 16:30 EST
        assert walcl[0].release_timestamp.date() != date.today()
        assert walcl[1].value is None  # "." coerced cleanly to None

        dgs10 = fred.fetch_series("DGS10")
        assert dgs10[0].release_timestamp == utc_dt(2025, 1, 8, 22, 0)  # 17:00 EST

        rrp = fred.fetch_series("RRPONTSYD")
        assert rrp[0].release_timestamp == utc_dt(2025, 1, 8, 18, 15)  # 13:15 EST

        iorb = fred.fetch_series("IORB")
        assert iorb[0].release_timestamp == utc_dt(2025, 1, 8, 14, 0)  # 09:00 EST

        hy = fred.fetch_series("BAMLH0A0HYM2")
        assert hy[0].release_timestamp == utc_dt(2025, 1, 13, 13, 0)  # Fri -> Mon 08:00 EST

    # Also verify no 00:00:00Z timestamps appear for any FRED rule
    for rec in walcl + dgs10 + rrp + iorb + hy:
        assert not (rec.release_timestamp.hour == 0 and rec.release_timestamp.minute == 0)


def test_fred_dtwexbgs_h10_next_monday_1615_et_and_holiday_shift(test_settings: Settings) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        assert req.url.params["series_id"] == "DTWEXBGS"
        return httpx.Response(
            200,
            json=sample_fred_response(
                [
                    ("2025-01-06", "2026-12-19", "9999-12-31", "129.10"),  # Mon -> next Mon 2025-01-13
                    ("2025-01-08", "2026-12-19", "9999-12-31", "129.35"),  # Wed -> next Mon 2025-01-13
                    ("2025-01-10", "2026-12-19", "9999-12-31", "129.80"),  # Fri -> next Mon 2025-01-13
                    # Week preceding MLK Day (Mon 2025-01-20) -> shifts to Tue 2025-01-21 16:15 EST
                    ("2025-01-13", "2026-12-19", "9999-12-31", "130.05"),
                    ("2025-01-17", "2026-12-19", "9999-12-31", "129.60"),
                    # Summer EDT check (Mon 2025-07-07 -> Mon 2025-07-14 16:15 EDT = 20:15 UTC)
                    ("2025-07-07", "2026-12-19", "9999-12-31", "120.50"),
                ]
            ),
        )

    with FredAlfredIngestor(test_settings, client=make_mock_client(handler)) as fred:
        recs = fred.fetch_series("DTWEXBGS")

    assert len(recs) == 6
    # Entire prior week batch-released next Monday 16:15 EST (21:15 UTC), NOT same-day 17:00 ET
    assert recs[0].release_timestamp == utc_dt(2025, 1, 13, 21, 15)
    assert recs[1].release_timestamp == utc_dt(2025, 1, 13, 21, 15)
    assert recs[2].release_timestamp == utc_dt(2025, 1, 13, 21, 15)
    # MLK Day holiday shifts Mon 2025-01-20 -> Tue 2025-01-21 16:15 EST (21:15 UTC)
    assert recs[3].release_timestamp == utc_dt(2025, 1, 21, 21, 15)
    assert recs[4].release_timestamp == utc_dt(2025, 1, 21, 21, 15)
    # Summer EDT -> 16:15 EDT = 20:15 UTC
    assert recs[5].release_timestamp == utc_dt(2025, 7, 14, 20, 15)
    assert recs[0].metadata["release_rule"] == ReleaseScheduleRule.H10_NEXT_MONDAY_1615_ET.value


def test_fred_alfred_historical_vintages(test_settings: Settings) -> None:
    captured_params: dict[str, str] = {}

    def handler(req: httpx.Request) -> httpx.Response:
        captured_params.update(dict(req.url.params))
        return httpx.Response(
            200,
            json=sample_fred_response(
                [
                    ("2025-01-08", "2025-01-09", "2025-01-15", "6800000"),
                    ("2025-01-08", "2025-01-16", "9999-12-31", "6812500"),
                ]
            ),
        )

    with FredAlfredIngestor(test_settings, client=make_mock_client(handler)) as fred:
        recs = fred.fetch_series(
            "WALCL",
            use_alfred_vintages=True,
            realtime_end=date(2025, 1, 31),
        )

    assert captured_params["realtime_start"] == "1776-07-04"
    assert captured_params["realtime_end"] == "2025-01-31"
    assert len(recs) == 2
    assert recs[0].release_timestamp == utc_dt(2025, 1, 9, 21, 30)
    assert recs[1].release_timestamp == utc_dt(2025, 1, 16, 21, 30)
    assert recs[0].metadata["alfred_vintage"] is True


def test_fred_unit_standardization_wresbal_x1_and_rrpontsyd_x1000(test_settings: Settings) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        sid = req.url.params["series_id"]
        values = {
            "WALCL": "6850000.0",
            "WDTGAL": "720000.0",
            "WRESBAL": "3250000.0",  # Official FRED unit is Millions USD -> MUST be x1!
            "RRPONTSYD": "185.25",  # Official FRED unit is Billions USD -> ONLY one x1000!
            "DGS10": "4.62",
        }
        return httpx.Response(
            200,
            json=sample_fred_response([("2025-01-08", "2025-01-09", "9999-12-31", values[sid])]),
        )

    with FredAlfredIngestor(test_settings, client=make_mock_client(handler)) as fred:
        walcl = fred.fetch_series("WALCL")[0]
        wdtgal = fred.fetch_series("WDTGAL")[0]
        wresbal = fred.fetch_series("WRESBAL")[0]
        rrp = fred.fetch_series("RRPONTSYD")[0]
        dgs10 = fred.fetch_series("DGS10")[0]

    assert walcl.value == pytest.approx(6850000.0)
    assert walcl.metadata["raw_unit"] == RawUnit.USD_MILLIONS.value
    assert walcl.metadata["canonical_unit"] == CanonicalUnit.USD_MILLIONS.value
    assert walcl.metadata["unit_multiplier"] == pytest.approx(1.0)

    assert wdtgal.value == pytest.approx(720000.0)
    assert wdtgal.metadata["unit_multiplier"] == pytest.approx(1.0)

    # CRITICAL ASSERTION: WRESBAL is Millions USD -> x1 ONLY, NEVER x1000!
    assert wresbal.value == pytest.approx(3250000.0)
    assert wresbal.metadata["raw_unit"] == RawUnit.USD_MILLIONS.value
    assert wresbal.metadata["canonical_unit"] == CanonicalUnit.USD_MILLIONS.value
    assert wresbal.metadata["unit_multiplier"] == pytest.approx(1.0)

    # CRITICAL ASSERTION: RRPONTSYD is Billions USD -> x1000 to USD_MILLIONS!
    assert rrp.value == pytest.approx(185250.0)
    assert rrp.metadata["raw_unit"] == RawUnit.USD_BILLIONS.value
    assert rrp.metadata["canonical_unit"] == CanonicalUnit.USD_MILLIONS.value
    assert rrp.metadata["unit_multiplier"] == pytest.approx(1000.0)

    assert dgs10.value == pytest.approx(4.62)
    assert dgs10.metadata["raw_unit"] == RawUnit.PERCENT.value
    assert dgs10.metadata["canonical_unit"] == CanonicalUnit.PERCENT.value


def test_fred_blocks_wtregen_for_net_liquidity(test_settings: Settings) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        raise AssertionError("HTTP must never be called for WTREGEN")

    with FredAlfredIngestor(test_settings, client=make_mock_client(handler)) as fred:
        with pytest.raises(ValueError, match="WTREGEN"):
            fred.fetch_series("WTREGEN", for_net_liquidity=True)
        with pytest.raises(ValueError, match="WTREGEN"):
            fred.fetch_series("FRED:WTREGEN", for_net_liquidity=True)


def test_fred_missing_api_key_rate_limiter_and_http_error(tmp_path: Path) -> None:
    no_key_settings = Settings(
        FRED_API_KEY="",
        MACROFLOW_DB_PATH=tmp_path / "x.duckdb",
        MACROFLOW_PARQUET_DIR=tmp_path / "pq",
    )
    with pytest.raises(ConfigurationError):
        FredAlfredIngestor(no_key_settings)

    # Deterministic token bucket test without real sleeping
    now = [0.0]
    sleeps: list[float] = []

    def clock() -> float:
        return now[0]

    def sleeper(s: float) -> None:
        sleeps.append(s)
        now[0] += s

    limiter = TokenBucketRateLimiter(max_per_minute=2, clock=clock, sleeper=sleeper)
    limiter.acquire()
    limiter.acquire()
    limiter.acquire()
    assert sleeps and sleeps[0] == pytest.approx(30.0)

    cfg = Settings(
        FRED_API_KEY="k",
        MACROFLOW_DB_PATH=tmp_path / "y.duckdb",
        MACROFLOW_PARQUET_DIR=tmp_path / "pq",
        http_max_retries=0,
    )
    err_client = make_mock_client(lambda req: httpx.Response(500, text="server error"))
    with FredAlfredIngestor(cfg, client=err_client) as fred:
        with pytest.raises(IngestionError, match="500"):
            fred.fetch_series("WALCL")


def test_nyfed_sofr_percentiles_and_srf_vs_onrrp_split_and_unit_conversion(
    test_settings: Settings,
) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if "sofr" in path:
            return httpx.Response(
                200,
                json={
                    "refRates": [
                        {
                            "effectiveDate": "2025-01-08",
                            "type": "SOFR",
                            "percentRate": 4.30,
                            "percentPercentile1": 4.25,
                            "percentPercentile25": 4.28,
                            "percentPercentile75": 4.35,
                            "percentPercentile99": 4.45,
                            "volumeInBillions": 2300.5,
                        }
                    ]
                },
            )
        if "rp/repo/all" in path:
            return httpx.Response(
                200,
                json={
                    "repo": {
                        "operations": [
                            {
                                "operationDate": "2025-01-08",
                                "operationId": "OP-R1",
                                "operationType": "Repo",
                                "totalAmtAccepted": 12500000000,  # $12.5B -> 12500 USD_MILLIONS
                            },
                            {
                                "operationDate": "2025-01-09",
                                "operationId": "OP-R2",
                                "operationType": "Repo",
                                "totalAmtAccepted": 0,  # Zero take-up day preserved
                            },
                        ]
                    }
                },
            )
        if "rp/reverserepo/all" in path:
            return httpx.Response(
                200,
                json={
                    "repo": {
                        "operations": [
                            {
                                "operationDate": "2025-01-08",
                                "operationId": "OP-RR1",
                                "operationType": "Reverse Repo",
                                "totalAmtAccepted": 185000000000,  # $185B -> 185000 USD_MILLIONS
                            },
                        ]
                    }
                },
            )
        return httpx.Response(404)

    with NyFedMarketsIngestor(test_settings, client=make_mock_client(handler)) as nyfed:
        sofr = nyfed.fetch_reference_rate("sofr", last_n=5)
        assert len(sofr) == 1
        assert sofr[0].value == pytest.approx(4.30)
        assert sofr[0].metadata["raw_unit"] == RawUnit.PERCENT.value
        assert sofr[0].metadata["volume_usd_millions"] == pytest.approx(2300500.0)
        assert sofr[0].metadata["raw_volume_unit"] == RawUnit.USD_BILLIONS.value
        assert sofr[0].metadata["p99"] == pytest.approx(4.45)

        ops = nyfed.fetch_repo_operations(last_n=5)
        srf_rows = [r for r in ops if r.series_id == "NYFED:SRF_TAKEUP"]
        rrp_rows = [r for r in ops if r.series_id == "NYFED:ONRRP_TAKEUP"]
        assert len(srf_rows) == 2
        assert srf_rows[0].value == pytest.approx(12500.0)
        assert srf_rows[0].metadata["raw_unit"] == RawUnit.USD.value
        assert srf_rows[0].metadata["canonical_unit"] == CanonicalUnit.USD_MILLIONS.value
        assert srf_rows[1].value == pytest.approx(0.0)
        assert len(rrp_rows) == 1
        assert rrp_rows[0].value == pytest.approx(185000.0)

    # Inverted percentiles must raise IngestionError
    bad_client = make_mock_client(
        lambda req: httpx.Response(
            200,
            json={
                "refRates": [
                    {
                        "effectiveDate": "2025-01-08",
                        "type": "SOFR",
                        "percentRate": 4.30,
                        "percentPercentile1": 4.50,
                        "percentPercentile99": 4.40,
                    }
                ]
            },
        )
    )
    with NyFedMarketsIngestor(test_settings, client=bad_client) as nyfed:
        with pytest.raises(IngestionError, match="percentile inversion"):
            nyfed.fetch_reference_rate("sofr")


def test_nyfed_acm_and_rde_excel_parsing_and_schema_drift(test_settings: Settings) -> None:
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "ACM Daily"
    ws.append(["DATE", "ACMTP10", "ACMRNY10"])
    ws.append(["2025-01-08", 0.58, 4.10])
    buf = io.BytesIO()
    wb.save(buf)

    with NyFedMarketsIngestor(test_settings, client=make_mock_client(lambda r: httpx.Response(404))) as nyfed:
        acm_recs = nyfed.parse_acm_10y_excel(buf.getvalue(), filename="ACMTermPremium.xlsx")
        assert len(acm_recs) == 2
        by_id = {r.series_id: r for r in acm_recs}
        assert by_id["NYFED:ACMTP10"].value == pytest.approx(0.58)
        assert by_id["NYFED:ACMRNY10"].value == pytest.approx(4.10)

        # Schema drift check
        bad_wb = openpyxl.Workbook()
        bad_ws = bad_wb.active
        bad_ws.append(["DATE", "WRONG_COL"])
        bad_buf = io.BytesIO()
        bad_wb.save(bad_buf)
        with pytest.raises(SchemaDriftError, match="ACMTP10"):
            nyfed.parse_acm_10y_excel(bad_buf.getvalue(), filename="bad.xlsx")

        # RDE Excel check
        rde_wb = openpyxl.Workbook()
        rde_ws = rde_wb.active
        rde_ws.append(["date", "RDE"])
        rde_ws.append(["2025-01-31", -0.02])
        rde_buf = io.BytesIO()
        rde_wb.save(rde_buf)
        rde_recs = nyfed.parse_rde_excel(rde_buf.getvalue(), filename="RDE_data.xlsx")
        assert len(rde_recs) == 1
        assert rde_recs[0].series_id == "NYFED:RDE"
        assert rde_recs[0].value == pytest.approx(-0.02)


def test_treasury_literal_null_coercion_pagination_and_unit_normalization(
    test_settings: Settings,
) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if "operating_cash_balance" in req.url.path:
            page = req.url.params["page[number]"]
            if page == "1":
                return httpx.Response(
                    200,
                    json={
                        "meta": {"total-pages": 2},
                        "data": [
                            {
                                "record_date": "2025-01-08",
                                "account_type": "Treasury General Account (TGA) Opening Balance",
                                "close_today_bal": "null",
                                "open_today_bal": "700000",
                            },
                            {
                                "record_date": "2025-01-08",
                                "account_type": "Treasury General Account (TGA) Closing Balance",
                                "close_today_bal": "712345",
                                "open_today_bal": "null",
                            },
                        ],
                    },
                )
            return httpx.Response(
                200,
                json={
                    "meta": {"total-pages": 2},
                    "data": [
                        {
                            "record_date": "2025-01-09",
                            "account_type": "Treasury General Account (TGA) Closing Balance",
                            "close_today_bal": "null",
                            "open_today_bal": "null",
                        }
                    ],
                },
            )
        if "treasury_securities_auctions_v2" in req.url.path:
            return httpx.Response(
                200,
                json={
                    "meta": {"total-pages": 1},
                    "data": [
                        {
                            "record_date": "2025-01-15",
                            "comp_auction_close_date": "2025-01-08",
                            "issue_date": "2025-01-15",
                            "security_type": "Note",
                            "security_term": "10-Year",
                            "cusip": "91282CMM0",
                            "grand_total_par_awarded": "39000000000",
                            "total_par_inside_awarded": "35000000000",
                            "prim_deal_comp_par_awarded": "5500000000",
                            "indir_bid_comp_par_awarded": "26000000000",
                            "dir_bid_comp_par_awarded": "null",
                            "soma_noncomp_par_awarded": "4000000000",
                            "high_yield": "4.680",
                            "bid_to_cover_ratio": "2.53",
                        }
                    ],
                },
            )
        return httpx.Response(404)

    with TreasuryFiscalIngestor(test_settings, client=make_mock_client(handler)) as trs:
        dts = trs.fetch_dts_tga()
        assert len(dts) == 2
        assert dts[0].value == pytest.approx(712345.0)
        assert dts[0].metadata["raw_unit"] == RawUnit.USD_MILLIONS.value
        assert dts[0].metadata["unit_multiplier"] == pytest.approx(1.0)
        assert dts[1].value is None  # Literal "null" -> None

        auctions = trs.fetch_auctions()
        assert len(auctions) == 1
        assert auctions[0].series_id == "TREASURY:AUCTION_10Y"
        assert auctions[0].value == pytest.approx(39000.0)
        assert auctions[0].metadata["raw_unit"] == RawUnit.USD.value
        assert auctions[0].metadata["primary_dealer_accepted_usd_millions"] == pytest.approx(5500.0)
        assert auctions[0].metadata["direct_bidder_accepted_usd_millions"] is None

    # Malformed non-numeric string must fail Pydantic validation
    bad_client = make_mock_client(
        lambda r: httpx.Response(
            200,
            json={
                "meta": {"total-pages": 1},
                "data": [
                    {
                        "record_date": "2025-01-08",
                        "account_type": "Treasury General Account (TGA) Closing Balance",
                        "close_today_bal": "NOT_A_NUMBER",
                    }
                ],
            },
        )
    )
    with TreasuryFiscalIngestor(test_settings, client=bad_client) as trs:
        with pytest.raises(ValidationError):
            trs.fetch_dts_tga()


def test_ofr_fsi_t_plus_2_business_day_lag_and_funding_subcomponent(
    test_settings: Settings,
) -> None:
    csv_text = (
        "Date,OFR FSI,Credit,Equity valuation,Safe assets,Funding,Volatility\n"
        "2025-01-08,-1.20,-0.40,-0.30,-0.10,-0.25,-0.15\n"  # Wed -> Fri 2025-01-10
        "2025-01-10,-1.05,-0.35,-0.25,-0.08,-0.22,-0.15\n"  # Fri -> Tue 2025-01-14
        "2025-01-17,-0.90,-0.30,-0.20,-0.05,-0.20,-0.15\n"  # Fri before MLK (Mon 20) -> Wed 2025-01-22
    )
    with OfrFedEbpIngestor(test_settings, client=make_mock_client(lambda r: httpx.Response(404))) as ofr:
        recs = ofr.parse_ofr_fsi_csv(csv_text)

    fsi_by_date = {r.observation_date: r for r in recs if r.series_id == "OFR:FSI"}
    funding_by_date = {r.observation_date: r for r in recs if r.series_id == "OFR:FSI_FUNDING"}

    assert fsi_by_date[date(2025, 1, 8)].release_timestamp == utc_dt(2025, 1, 10, 22, 0)
    assert fsi_by_date[date(2025, 1, 10)].release_timestamp == utc_dt(2025, 1, 14, 22, 0)
    # Fri 2025-01-17 + 2 US business days skips Sat 18, Sun 19, Mon 20 (MLK) -> Wed 2025-01-22
    assert fsi_by_date[date(2025, 1, 17)].release_timestamp == utc_dt(2025, 1, 22, 22, 0)
    assert funding_by_date[date(2025, 1, 8)].value == pytest.approx(-0.25)


def test_ofr_stfm_and_fed_ebp_parsing(test_settings: Settings) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        if "financialresearch.gov/v1/series/full" in str(req.url):
            return httpx.Response(
                200,
                json={
                    "REPO-DVP_AR_G30-P": {
                        "timeseries": {
                            "aggregation": [["2025-01-08", 4.35], ["2025-01-09", None]]
                        }
                    }
                },
            )
        if "ebp_csv.csv" in str(req.url):
            return httpx.Response(
                200,
                text="date,gz_spread,ebp,est_prob\n2025-01-01,1.85,0.12,0.18\n",
            )
        return httpx.Response(404)

    with OfrFedEbpIngestor(test_settings, client=make_mock_client(handler)) as ofr:
        stfm = ofr.fetch_ofr_stfm("REPO-DVP_AR_G30-P")
        assert len(stfm) == 2
        assert stfm[0].value == pytest.approx(4.35)
        assert stfm[1].value is None

        ebp = ofr.fetch_fed_ebp()
        by_id = {r.series_id: r for r in ebp}
        assert by_id["FED:EBP"].source == "FED"
        assert by_id["FED:EBP"].value == pytest.approx(0.12)
        assert by_id["FED:GZ_SPREAD"].value == pytest.approx(1.85)
        assert by_id["FED:EBP_RECESSION_PROB"].value == pytest.approx(0.18)


def test_cftc_tuesday_to_friday_1530_et_dst_and_holiday_shift(test_settings: Settings) -> None:
    # EST winter: Tue 2025-01-07 -> Fri 2025-01-10 15:30 EST = 20:30 UTC
    assert compute_release_timestamp(
        date(2025, 1, 7), ReleaseScheduleRule.CFTC_FRIDAY_1530_ET
    ) == utc_dt(2025, 1, 10, 20, 30)
    # EDT summer: Tue 2025-07-08 -> Fri 2025-07-11 15:30 EDT = 19:30 UTC
    assert compute_release_timestamp(
        date(2025, 7, 8), ReleaseScheduleRule.CFTC_FRIDAY_1530_ET
    ) == utc_dt(2025, 7, 11, 19, 30)
    # Holiday Friday (Jul 4, 2025 Independence Day) shifts to Mon 2025-07-07 15:30 EDT = 19:30 UTC
    assert compute_release_timestamp(
        date(2025, 7, 1), ReleaseScheduleRule.CFTC_FRIDAY_1530_ET
    ) == utc_dt(2025, 7, 7, 19, 30)

    def handler(req: httpx.Request) -> httpx.Response:
        offset = int(req.url.params.get("$offset", "0"))
        path = req.url.path
        if path.endswith("gpe5-46if.json"):
            if offset == 0:
                return httpx.Response(200, json=[sample_cftc_tff_row("2025-01-07")])
            return httpx.Response(200, json=[])
        if path.endswith("yw9f-hn96.json"):
            return httpx.Response(200, json=[sample_cftc_tff_row("2025-01-07")] if offset == 0 else [])
        if path.endswith("72hh-3qpy.json") or path.endswith("kh3c-gbw2.json"):
            return httpx.Response(200, json=[sample_cftc_disagg_row("2025-01-07")] if offset == 0 else [])
        return httpx.Response(404)

    with CftcSodaIngestor(test_settings, client=make_mock_client(handler), page_limit=1) as cftc:
        tff = cftc.fetch_dataset("tff_futures")
        assert len(tff) == 1
        assert tff[0].release_timestamp == utc_dt(2025, 1, 10, 20, 30)
        assert tff[0].value == pytest.approx(40000.0)  # 120k - 80k

        assert len(cftc.fetch_dataset("tff_combined")) == 1
        disagg = cftc.fetch_dataset("disagg_futures")
        assert disagg[0].value == pytest.approx(150000.0)  # 250k - 100k
        assert len(cftc.fetch_dataset("disagg_combined")) == 1


def test_futures_mock_provider_and_no_ibkr_dependency() -> None:
    provider = MockFuturesProvider()
    assert provider.get_sofr_3m_quote().price == pytest.approx(95.74)
    assert provider.get_estr_3m_quote().price == pytest.approx(97.71)
    near, far = provider.get_eurusd_futures_pair()
    assert near.price == pytest.approx(1.03525)
    assert far.price == pytest.approx(1.040425)

    with pytest.raises(ProviderNotConfiguredError):
        CMESettlementProvider().get_sofr_3m_quote()
    with pytest.raises(ProviderNotConfiguredError):
        DatabentoProvider().get_sofr_3m_quote()

    # Assert zero IBKR / ib_async / ib_insync dependencies in project config
    pyproject_text = (REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8").lower()
    env_example_text = (REPO_ROOT / ".env.example").read_text(encoding="utf-8").lower()
    for banned in ("ib_async", "ib_insync", "ibkr", "tws_"):
        assert banned not in pyproject_text
        assert banned not in env_example_text


def test_market_prices_yahoo_v8_chart_fallback(test_settings: Settings) -> None:
    def failing_yf(ticker: str, start: date, end: date) -> pd.DataFrame:
        raise RuntimeError("curl: (77) CA bundle path error")

    yahoo_payload = {
        "chart": {
            "result": [
                {
                    "timestamp": [
                        int(utc_dt(2025, 1, 8, 14, 30).timestamp()),
                        int(utc_dt(2025, 1, 9, 14, 30).timestamp()),
                    ],
                    "indicators": {
                        "quote": [{"close": [512.0, 515.0]}],
                        "adjclose": [{"adjclose": [511.5, 514.25]}],
                    },
                }
            ]
        }
    }
    client = make_mock_client(
        lambda req: httpx.Response(200, json=yahoo_payload)
        if "query1.finance.yahoo.com" in str(req.url)
        else httpx.Response(404)
    )
    with MarketPricesAdapter(test_settings, client=client, yfinance_fetcher=failing_yf) as mkt:
        recs = mkt.fetch_equity_daily("QQQ", date(2025, 1, 8), date(2025, 1, 10))
    assert len(recs) == 2
    assert recs[0].metadata["provider"] == "yahoo_v8_chart"
    assert recs[0].value == pytest.approx(511.5)
    assert recs[1].value == pytest.approx(514.25)


def test_market_prices_equity_fallback_yfinance_to_stooq(test_settings: Settings) -> None:
    def failing_yf(ticker: str, start: date, end: date) -> pd.DataFrame:
        raise RuntimeError("yfinance blocked")

    stooq_csv = (
        "Date,Open,High,Low,Close,Volume\n"
        "2025-01-08,510.0,515.0,508.0,512.50,1000000\n"
        "2025-01-10,511.0,516.0,509.0,514.25,1100000\n"
    )
    client = make_mock_client(
        lambda req: httpx.Response(200, text=stooq_csv)
        if "stooq.com" in str(req.url)
        else httpx.Response(503)
    )
    with MarketPricesAdapter(test_settings, client=client, yfinance_fetcher=failing_yf) as mkt:
        recs = mkt.fetch_equity_daily("QQQ", date(2025, 1, 8), date(2025, 1, 10))
    assert len(recs) == 2
    assert recs[0].metadata["provider"] == "stooq"
    assert recs[0].value == pytest.approx(512.50)
    assert recs[0].release_timestamp == utc_dt(2025, 1, 8, 21, 0)  # 16:00 EST

    # Guard against negative/NaN close prices
    bad_stooq = "Date,Open,High,Low,Close,Volume\n2025-01-08,1,1,1,-5.0,100\n"
    bad_client = make_mock_client(
        lambda req: httpx.Response(200, text=bad_stooq)
        if "stooq.com" in str(req.url)
        else httpx.Response(503)
    )
    with MarketPricesAdapter(test_settings, client=bad_client, yfinance_fetcher=failing_yf) as mkt:
        with pytest.raises(IngestionError, match="non-positive"):
            mkt.fetch_equity_daily("QQQ", date(2025, 1, 8), date(2025, 1, 10))


def test_market_prices_btc_binance_vision_mirror_365_utc_and_coinbase_fallback(
    test_settings: Settings,
) -> None:
    seen_urls: list[str] = []
    # Sat 2025-01-11 (closed), Sun 2025-01-12 (closed), Mon 2025-01-13 (UNCLOSED at 2025-01-13T12:00Z)
    now_cutoff = utc_dt(2025, 1, 13, 12, 0)

    def _ms(dt: datetime) -> int:
        return int(dt.timestamp() * 1000)

    binance_bars = [
        [_ms(utc_dt(2025, 1, 11, 0, 0)), "94000", "95000", "93500", "94500.5", "100", _ms(utc_dt(2025, 1, 11, 23, 59))],
        [_ms(utc_dt(2025, 1, 12, 0, 0)), "94500", "95500", "94000", "95100.0", "110", _ms(utc_dt(2025, 1, 12, 23, 59))],
        [_ms(utc_dt(2025, 1, 13, 0, 0)), "95100", "96000", "94800", "95800.0", "50", _ms(utc_dt(2025, 1, 13, 23, 59))],
    ]

    def binance_handler(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url).split("?", 1)[0])
        return httpx.Response(200, json=binance_bars)

    with MarketPricesAdapter(test_settings, client=make_mock_client(binance_handler)) as mkt:
        recs = mkt.fetch_btc_daily(date(2025, 1, 11), date(2025, 1, 13), now_utc=now_cutoff)

    assert seen_urls == ["https://data-api.binance.vision/api/v3/klines"]
    assert [r.observation_date for r in recs] == [date(2025, 1, 11), date(2025, 1, 12)]  # Sat/Sun kept, Mon dropped!
    assert recs[0].metadata["provider"] == "binance_vision"
    assert recs[0].metadata["calendar"] == "UTC_365_CALENDAR_DAYS"

    # Simulate Binance 451 geo-block -> automatic Coinbase fallback
    def fallback_handler(req: httpx.Request) -> httpx.Response:
        if "binance.vision" in str(req.url):
            return httpx.Response(451, text="Unavailable For Legal Reasons")
        if "coinbase.com" in str(req.url):
            return httpx.Response(
                200,
                json=[
                    [int(utc_dt(2025, 1, 12, 0, 0).timestamp()), 94000, 95500, 94500, 95050.25, 1200],
                    [int(utc_dt(2025, 1, 13, 0, 0).timestamp()), 94800, 96000, 95050, 95750.0, 400],
                ],
            )
        return httpx.Response(404)

    with MarketPricesAdapter(test_settings, client=make_mock_client(fallback_handler)) as mkt:
        cb_recs = mkt.fetch_btc_daily(date(2025, 1, 11), date(2025, 1, 13), now_utc=now_cutoff)

    assert len(cb_recs) == 1
    assert cb_recs[0].observation_date == date(2025, 1, 12)
    assert cb_recs[0].value == pytest.approx(95050.25)
    assert cb_recs[0].metadata["provider"] == "coinbase"


def test_market_prices_us10y_reuses_fred_dgs10(test_settings: Settings) -> None:
    assert resolve_us10y_series_id() == "FRED:DGS10"
    with MarketPricesAdapter(test_settings, client=make_mock_client(lambda r: httpx.Response(404))) as mkt:
        with pytest.raises(ValueError, match="FRED:DGS10"):
            mkt.fetch_equity_daily("US10Y", date(2025, 1, 1), date(2025, 1, 10))


def test_treasury_dts_historical_account_names_and_priority(test_settings: Settings) -> None:
    def handler(req: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "meta": {"total-pages": 1},
                "data": [
                    # Pre-2021-10 historical naming: Federal Reserve Account
                    {
                        "record_date": "2021-09-30",
                        "account_type": "Federal Reserve Account",
                        "close_today_bal": "215000",
                        "open_today_bal": "210000",
                    },
                    {
                        "record_date": "2021-09-30",
                        "account_type": "Total Operating Balance",
                        "close_today_bal": "999999",
                    },
                    # Transition naming 2021-10..2022-04: Treasury General Account (TGA)
                    {
                        "record_date": "2021-10-01",
                        "account_type": "Treasury General Account (TGA)",
                        "close_today_bal": "195000",
                    },
                    # Same-day clash: Closing Balance (priority 3) beats Opening Balance (ignored) & TGA (priority 2)
                    {
                        "record_date": "2022-04-18",
                        "account_type": "Treasury General Account (TGA) Opening Balance",
                        "close_today_bal": "null",
                        "open_today_bal": "500000",
                    },
                    {
                        "record_date": "2022-04-18",
                        "account_type": "Treasury General Account (TGA)",
                        "close_today_bal": "610000",
                    },
                    {
                        "record_date": "2022-04-18",
                        "account_type": "Treasury General Account (TGA) Closing Balance",
                        "close_today_bal": "625000",
                    },
                ],
            },
        )

    with TreasuryFiscalIngestor(test_settings, client=make_mock_client(handler)) as trs:
        recs = trs.fetch_dts_tga(start_date=date(2021, 9, 30), end_date=date(2022, 4, 18))

    by_date = {r.observation_date: r for r in recs}
    assert len(by_date) == 3
    assert by_date[date(2021, 9, 30)].value == pytest.approx(215000.0)
    assert by_date[date(2021, 9, 30)].metadata["tga_naming_era"] == "PRE_2021_FED_RESERVE_ACCT"
    assert by_date[date(2021, 10, 1)].value == pytest.approx(195000.0)
    assert by_date[date(2021, 10, 1)].metadata["tga_naming_era"] == "TRANSITION_TGA"
    assert by_date[date(2022, 4, 18)].value == pytest.approx(625000.0)
    assert by_date[date(2022, 4, 18)].metadata["tga_naming_era"] == "POST_2022_CLOSING"


def test_nyfed_repo_overnight_vs_term_split_and_zero_fill_safety_lock() -> None:
    from src.ingestion.nyfed_markets import fill_zero_repo_business_days

    ops_raw = [
        # 2019-09-17: Overnight Repo ($53.15B) + Term Repo ($10B) -> value MUST be 53,150.0 ONLY!
        {
            "operationDate": "2019-09-17",
            "operationId": "OP-ON-1",
            "operationType": "Repo",
            "term": "Overnight",
            "totalAmtAccepted": 53_150_000_000,
        },
        {
            "operationDate": "2019-09-17",
            "operationId": "OP-TERM-1",
            "operationType": "Repo",
            "term": "14-Day",
            "totalAmtAccepted": 10_000_000_000,
        },
        # 2019-09-19: Term-only day ($20B) -> value=0.0, term_repo_usd_m=20,000.0, preserved!
        {
            "operationDate": "2019-09-19",
            "operationId": "OP-TERM-2",
            "operationType": "Repo",
            "term": "28-Day",
            "totalAmtAccepted": 20_000_000_000,
        },
    ]
    base_recs = NyFedMarketsIngestor._aggregate_repo_operations(ops_raw)
    srf_base = {r.observation_date: r for r in base_recs if r.series_id == "NYFED:SRF_TAKEUP"}
    assert srf_base[date(2019, 9, 17)].value == pytest.approx(53_150.0)
    assert srf_base[date(2019, 9, 17)].metadata["overnight_repo_usd_m"] == pytest.approx(53_150.0)
    assert srf_base[date(2019, 9, 17)].metadata["term_repo_usd_m"] == pytest.approx(10_000.0)
    assert srf_base[date(2019, 9, 17)].metadata["total_repo_usd_m"] == pytest.approx(63_150.0)
    assert srf_base[date(2019, 9, 17)].metadata["facility_era"] == "PRE_SRF_TEMP_REPO"
    assert srf_base[date(2019, 9, 19)].value == pytest.approx(0.0)
    assert srf_base[date(2019, 9, 19)].metadata["term_repo_usd_m"] == pytest.approx(20_000.0)

    # Zero-fill across Mon 2019-09-16 .. Sun 2019-09-22 (5 US biz days; skip Sat/Sun)
    filled = fill_zero_repo_business_days(
        base_recs,
        start_date=date(2019, 9, 16),
        end_date=date(2019, 9, 22),
        series_ids=("NYFED:SRF_TAKEUP",),
    )
    srf_rows = [r for r in filled if r.series_id == "NYFED:SRF_TAKEUP"]
    # EXACTLY 5 rows (NO duplicate 0.0 on 2019-09-17 or 2019-09-19!)
    assert [r.observation_date for r in srf_rows] == [
        date(2019, 9, 16),
        date(2019, 9, 17),
        date(2019, 9, 18),
        date(2019, 9, 19),
        date(2019, 9, 20),
    ]
    by_d = {r.observation_date: r for r in srf_rows}
    assert by_d[date(2019, 9, 16)].value == pytest.approx(0.0)
    assert by_d[date(2019, 9, 16)].metadata["zero_filled_no_operation"] is True
    assert by_d[date(2019, 9, 17)].value == pytest.approx(53_150.0)
    assert by_d[date(2019, 9, 17)].metadata["zero_filled_no_operation"] is False
    assert by_d[date(2019, 9, 19)].metadata["zero_filled_no_operation"] is False


@pytest.mark.live
def test_live_30d_ingestion_smoke() -> None:
    """Opt-in live 30-day smoke test (run via: uv run pytest -m live)."""
    from src.ingestion.pipeline import run_phase1_ingestion

    report = run_phase1_ingestion(days=30)
    assert report["wtregen_rows_present"] == 0
    assert report["us10y_source"] == "FRED:DGS10"
    assert sum(report["rows_by_source"].values()) > 0
    assert json.dumps(report)
