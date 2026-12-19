"""CFTC SODA API ingestor (TFF + Disaggregated Commodities) with Friday 15:30 ET mapping."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from typing import Any

import httpx
from pydantic import BaseModel, ConfigDict, field_validator

from src.config.series_registry import CanonicalUnit, RawUnit, ReleaseScheduleRule
from src.config.settings import Settings
from src.ingestion.base import (
    BaseIngestor,
    IngestionError,
    SchemaDriftError,
    compute_release_timestamp,
)
from src.storage.models import RawSeriesRecord, parse_optional_float

CFTC_DATASETS: dict[str, tuple[str, str]] = {
    "tff_futures": ("gpe5-46if.json", "TFF_FUT"),
    "tff_combined": ("yw9f-hn96.json", "TFF_CMB"),
    "disagg_futures": ("72hh-3qpy.json", "DISAGG_FUT"),
    "disagg_combined": ("kh3c-gbw2.json", "DISAGG_CMB"),
}


def _parse_cftc_date(raw: Any) -> date:
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    s = str(raw).strip()
    if "T" in s:
        s = s.split("T", 1)[0]
    return date.fromisoformat(s)


class CftcRow(BaseModel):
    """Validated CFTC SODA row supporting both TFF and Disaggregated schemas."""

    model_config = ConfigDict(extra="allow")

    report_date_as_yyyy_mm_dd: date
    cftc_contract_market_code: str
    market_and_exchange_names: str | None = None
    open_interest_all: float | None = None
    # TFF positioning fields
    lev_money_positions_long: float | None = None
    lev_money_positions_short: float | None = None
    asset_mgr_positions_long: float | None = None
    asset_mgr_positions_short: float | None = None
    # Disaggregated commodities positioning fields
    m_money_positions_long_all: float | None = None
    m_money_positions_short_all: float | None = None
    prod_merc_positions_long: float | None = None
    prod_merc_positions_short: float | None = None

    @field_validator("report_date_as_yyyy_mm_dd", mode="before")
    @classmethod
    def _clean_date(cls, v: Any) -> date:
        return _parse_cftc_date(v)

    @field_validator(
        "open_interest_all",
        "lev_money_positions_long",
        "lev_money_positions_short",
        "asset_mgr_positions_long",
        "asset_mgr_positions_short",
        "m_money_positions_long_all",
        "m_money_positions_short_all",
        "prod_merc_positions_long",
        "prod_merc_positions_short",
        mode="before",
    )
    @classmethod
    def _clean_contracts(cls, v: Any) -> float | None:
        return parse_optional_float(v)


class CftcSodaIngestor(BaseIngestor):
    """Ingestor for CFTC public reporting SODA API endpoints."""

    def __init__(
        self,
        settings: Settings,
        client: httpx.Client | None = None,
        sleeper: Callable[[float], None] | None = None,
        page_limit: int = 1000,
        max_pages: int = 50,
    ) -> None:
        self.settings = settings
        self.page_limit = page_limit
        self.max_pages = max_pages
        super().__init__(
            client=client,
            timeout_s=settings.http_timeout_s,
            max_retries=settings.http_max_retries,
            sleeper=sleeper if sleeper is not None else __import__("time").sleep,
        )

    def fetch_dataset(
        self,
        dataset_key: str,
        *,
        start_date: date | None = None,
        end_date: date | None = None,
        contract_codes: tuple[str, ...] | None = None,
    ) -> list[RawSeriesRecord]:
        """Fetch one of the 4 CFTC SODA datasets with SoQL pagination."""
        if dataset_key not in CFTC_DATASETS:
            raise ValueError(
                f"Unknown CFTC dataset {dataset_key!r}; expected one of {sorted(CFTC_DATASETS)}"
            )
        endpoint_file, prefix = CFTC_DATASETS[dataset_key]
        url = f"{self.settings.cftc_soda_base_url}/{endpoint_file}"

        where_clauses: list[str] = []
        if start_date is not None:
            where_clauses.append(
                f"report_date_as_yyyy_mm_dd >= '{start_date.isoformat()}T00:00:00.000'"
            )
        if end_date is not None:
            where_clauses.append(
                f"report_date_as_yyyy_mm_dd <= '{end_date.isoformat()}T23:59:59.999'"
            )
        if contract_codes:
            quoted = ", ".join(f"'{c}'" for c in contract_codes)
            where_clauses.append(f"cftc_contract_market_code IN ({quoted})")

        headers: dict[str, str] = {}
        if self.settings.cftc_app_token:
            headers["X-App-Token"] = self.settings.cftc_app_token

        raw_rows: list[dict[str, Any]] = []
        for page_idx in range(self.max_pages):
            params: dict[str, Any] = {
                "$limit": self.page_limit,
                "$offset": page_idx * self.page_limit,
                "$order": "report_date_as_yyyy_mm_dd ASC",
            }
            if where_clauses:
                params["$where"] = " AND ".join(where_clauses)
            payload = self.get_json(url, params=params, headers=headers or None)
            if not isinstance(payload, list):
                raise SchemaDriftError(f"CFTC SODA response at {url} is not a JSON list")
            raw_rows.extend(payload)
            if len(payload) < self.page_limit:
                break
        else:
            raise IngestionError(f"CFTC SODA pagination exceeded max_pages={self.max_pages}")

        records: list[RawSeriesRecord] = []
        for item in raw_rows:
            row = CftcRow.model_validate(item)
            obs_dt = row.report_date_as_yyyy_mm_dd
            rel_ts = compute_release_timestamp(obs_dt, ReleaseScheduleRule.CFTC_FRIDAY_1530_ET)

            if dataset_key.startswith("tff"):
                lev_net = (
                    (row.lev_money_positions_long or 0.0) - (row.lev_money_positions_short or 0.0)
                    if row.lev_money_positions_long is not None
                    or row.lev_money_positions_short is not None
                    else None
                )
                asset_net = (
                    (row.asset_mgr_positions_long or 0.0) - (row.asset_mgr_positions_short or 0.0)
                    if row.asset_mgr_positions_long is not None
                    or row.asset_mgr_positions_short is not None
                    else None
                )
                meta: dict[str, Any] = {
                    "raw_unit": RawUnit.CONTRACTS.value,
                    "canonical_unit": CanonicalUnit.CONTRACTS.value,
                    "unit_multiplier": 1.0,
                    "dataset": dataset_key,
                    "contract_code": row.cftc_contract_market_code,
                    "market_name": row.market_and_exchange_names,
                    "open_interest": row.open_interest_all,
                    "lev_money_long": row.lev_money_positions_long,
                    "lev_money_short": row.lev_money_positions_short,
                    "lev_money_net": lev_net,
                    "asset_mgr_long": row.asset_mgr_positions_long,
                    "asset_mgr_short": row.asset_mgr_positions_short,
                    "asset_mgr_net": asset_net,
                }
                primary_val = lev_net
            else:
                mm_net = (
                    (row.m_money_positions_long_all or 0.0)
                    - (row.m_money_positions_short_all or 0.0)
                    if row.m_money_positions_long_all is not None
                    or row.m_money_positions_short_all is not None
                    else None
                )
                meta = {
                    "raw_unit": RawUnit.CONTRACTS.value,
                    "canonical_unit": CanonicalUnit.CONTRACTS.value,
                    "unit_multiplier": 1.0,
                    "dataset": dataset_key,
                    "contract_code": row.cftc_contract_market_code,
                    "market_name": row.market_and_exchange_names,
                    "open_interest": row.open_interest_all,
                    "managed_money_long": row.m_money_positions_long_all,
                    "managed_money_short": row.m_money_positions_short_all,
                    "managed_money_net": mm_net,
                    "prod_merc_long": row.prod_merc_positions_long,
                    "prod_merc_short": row.prod_merc_positions_short,
                }
                primary_val = mm_net

            records.append(
                RawSeriesRecord(
                    series_id=f"CFTC:{prefix}_{row.cftc_contract_market_code}",
                    source="CFTC",
                    observation_date=obs_dt,
                    release_timestamp=rel_ts,
                    value=primary_val,
                    metadata=meta,
                )
            )
        return records
