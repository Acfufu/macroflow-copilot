"""Shared pytest fixtures for bi-temporal DuckDB storage and mocked official APIs."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest

from src.config.settings import Settings
from src.storage.db import MacroFlowDB


@pytest.fixture()
def db() -> MacroFlowDB:
    """Fresh in-memory DuckDB instance with all 6 tables initialized."""
    instance = MacroFlowDB(":memory:")
    instance.init_schema()
    yield instance
    instance.close()


@pytest.fixture()
def test_settings(tmp_path: Path) -> Settings:
    """Deterministic Settings object using temp paths and synthetic credentials."""
    return Settings(
        FRED_API_KEY="test-fred-key",
        CFTC_APP_TOKEN="test-cftc-token",
        MACROFLOW_DB_PATH=tmp_path / "test.duckdb",
        MACROFLOW_PARQUET_DIR=tmp_path / "parquet",
        fred_max_requests_per_minute=100,
        http_max_retries=1,
    )


def make_mock_client(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.Client:
    """Build an httpx.Client backed by a deterministic MockTransport."""
    return httpx.Client(transport=httpx.MockTransport(handler))


def utc_dt(year: int, month: int, day: int, hour: int, minute: int = 0) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def sample_fred_response(
    rows: list[tuple[str, str, str, str]],
) -> dict[str, Any]:
    """Build a FRED/ALFRED observations JSON payload from (date, rt_start, rt_end, val)."""
    return {
        "observations": [
            {
                "realtime_start": rt_s,
                "realtime_end": rt_e,
                "date": obs_d,
                "value": val,
            }
            for obs_d, rt_s, rt_e, val in rows
        ]
    }


def sample_cftc_tff_row(report_date: str, code: str = "088691") -> dict[str, Any]:
    return {
        "report_date_as_yyyy_mm_dd": f"{report_date}T00:00:00.000",
        "cftc_contract_market_code": code,
        "market_and_exchange_names": "GOLD - COMMODITY EXCHANGE INC.",
        "open_interest_all": "500000",
        "lev_money_positions_long": "120000",
        "lev_money_positions_short": "80000",
        "asset_mgr_positions_long": "210000",
        "asset_mgr_positions_short": "95000",
    }


def sample_cftc_disagg_row(report_date: str, code: str = "067651") -> dict[str, Any]:
    return {
        "report_date_as_yyyy_mm_dd": f"{report_date}T00:00:00.000",
        "cftc_contract_market_code": code,
        "market_and_exchange_names": "CRUDE OIL, LIGHT SWEET",
        "open_interest_all": "1800000",
        "m_money_positions_long_all": "250000",
        "m_money_positions_short_all": "100000",
        "prod_merc_positions_long": "400000",
        "prod_merc_positions_short": "550000",
    }


@pytest.fixture()
def wednesday_sample_date() -> date:
    return date(2025, 1, 8)
