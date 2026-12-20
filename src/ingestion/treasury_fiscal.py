"""U.S. Treasury Fiscal Data API ingestor (DTS daily TGA + Treasury Auctions v2)."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

import httpx
from pydantic import BaseModel, field_validator

from src.config.series_registry import (
    CanonicalUnit,
    RawUnit,
    ReleaseScheduleRule,
    normalize_value,
)
from src.config.settings import Settings
from src.ingestion.base import (
    BaseIngestor,
    IngestionError,
    SchemaDriftError,
    compute_release_timestamp,
)
from src.storage.models import RawSeriesRecord, parse_optional_float


class DtsCashRow(BaseModel):
    """Pydantic v2 validator for DTS operating_cash_balance rows."""

    record_date: date
    account_type: str
    close_today_bal: float | None = None
    open_today_bal: float | None = None
    open_month_bal: float | None = None
    open_fiscal_year_bal: float | None = None

    @field_validator(
        "close_today_bal",
        "open_today_bal",
        "open_month_bal",
        "open_fiscal_year_bal",
        mode="before",
    )
    @classmethod
    def _clean_literal_null(cls, v: Any) -> float | None:
        return parse_optional_float(v)


class TreasuryAuctionRow(BaseModel):
    """Pydantic v2 validator for Treasury Securities Auctions v2 rows (with legacy fallbacks)."""

    record_date: date | None = None
    issue_date: date | None = None
    comp_auction_close_date: date | None = None
    security_type: str | None = None
    security_term: str | None = None
    cusip: str | None = None
    # Official Fiscal Data Auctions v2 par-awarded fields (raw USD)
    grand_total_par_awarded: float | None = None
    total_par_inside_awarded: float | None = None
    prim_deal_comp_par_awarded: float | None = None
    prim_deal_noncomp_par_awarded: float | None = None
    indir_bid_comp_par_awarded: float | None = None
    indir_bid_noncomp_par_awarded: float | None = None
    dir_bid_comp_par_awarded: float | None = None
    dir_bid_noncomp_par_awarded: float | None = None
    soma_noncomp_par_awarded: float | None = None
    # Legacy aliases (for backward compatibility with older fixtures)
    total_accepted: float | None = None
    primary_dealer_accepted: float | None = None
    indirect_bidder_accepted: float | None = None
    direct_bidder_accepted: float | None = None
    high_yield: float | None = None
    bid_to_cover_ratio: float | None = None

    @field_validator(
        "grand_total_par_awarded",
        "total_par_inside_awarded",
        "prim_deal_comp_par_awarded",
        "prim_deal_noncomp_par_awarded",
        "indir_bid_comp_par_awarded",
        "indir_bid_noncomp_par_awarded",
        "dir_bid_comp_par_awarded",
        "dir_bid_noncomp_par_awarded",
        "soma_noncomp_par_awarded",
        "total_accepted",
        "primary_dealer_accepted",
        "indirect_bidder_accepted",
        "direct_bidder_accepted",
        "high_yield",
        "bid_to_cover_ratio",
        mode="before",
    )
    @classmethod
    def _clean_literal_null(cls, v: Any) -> float | None:
        return parse_optional_float(v)


class TreasuryFiscalIngestor(BaseIngestor):
    """Ingestor for Treasury Fiscal Data API with auto-pagination and literal 'null' cleaning."""

    def __init__(
        self,
        settings: Settings,
        client: httpx.Client | None = None,
        sleeper: Callable[[float], None] | None = None,
        max_pages: int = 100,
    ) -> None:
        self.settings = settings
        self.max_pages = max_pages
        super().__init__(
            client=client,
            timeout_s=settings.http_timeout_s,
            max_retries=settings.http_max_retries,
            sleeper=sleeper if sleeper is not None else __import__("time").sleep,
        )

    def _fetch_all_pages(
        self,
        url: str,
        base_params: dict[str, Any],
        page_size: int = 1000,
    ) -> list[dict[str, Any]]:
        collected: list[dict[str, Any]] = []
        page_num = 1
        while page_num <= self.max_pages:
            params = {
                **base_params,
                "page[number]": page_num,
                "page[size]": page_size,
            }
            payload = self.get_json(url, params=params)
            if not isinstance(payload, dict) or "data" not in payload or "meta" not in payload:
                raise SchemaDriftError(f"Treasury API response missing data/meta at {url}")
            rows = payload["data"]
            if not isinstance(rows, list):
                raise SchemaDriftError(f"Treasury API 'data' is not a list at {url}")
            collected.extend(rows)

            total_pages = int(payload["meta"].get("total-pages", 1))
            if page_num >= total_pages:
                break
            page_num += 1
        else:
            raise IngestionError(
                f"Treasury API pagination exceeded max_pages={self.max_pages} at {url}"
            )
        return collected

    def fetch_dts_tga(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
    ) -> list[RawSeriesRecord]:
        """Fetch daily DTS TGA closing balance (canonical USD_MILLIONS, x1)."""
        filters: list[str] = []
        if start_date is not None:
            filters.append(f"record_date:gte:{start_date.isoformat()}")
        if end_date is not None:
            filters.append(f"record_date:lte:{end_date.isoformat()}")

        params: dict[str, Any] = {"sort": "record_date"}
        if filters:
            params["filter"] = ",".join(filters)

        raw_rows = self._fetch_all_pages(self.settings.treasury_dts_url, params)

        # Deduplicate per date across all 3 official TGA historical naming eras:
        #   3: "Treasury General Account (TGA) Closing Balance" (2022-04+)
        #   2: "Treasury General Account (TGA)" (2021-10..2022-04 transition)
        #   1: "Federal Reserve Account" (pre-2021-10 historical naming)
        chosen: dict[date, tuple[int, str, DtsCashRow]] = {}
        for item in raw_rows:
            row = DtsCashRow.model_validate(item)
            acct = row.account_type.strip().lower()
            if "opening balance" in acct or "total operating balance" in acct:
                continue
            if "treasury general account" in acct and "closing balance" in acct:
                priority = 3
                era = "POST_2022_CLOSING"
                val_candidate = (
                    row.close_today_bal if row.close_today_bal is not None else row.open_today_bal
                )
            elif "treasury general account" in acct or "tga" in acct:
                priority = 2
                era = "TRANSITION_TGA"
                val_candidate = row.close_today_bal
            elif "federal reserve account" in acct and "total" not in acct:
                priority = 1
                era = "PRE_2021_FED_RESERVE_ACCT"
                val_candidate = row.close_today_bal
            else:
                continue
            if val_candidate is None and priority < 3:
                continue
            prev = chosen.get(row.record_date)
            if prev is None or priority > prev[0]:
                chosen[row.record_date] = (priority, era, row)

        records: list[RawSeriesRecord] = []
        for obs_dt, (priority, era, row) in sorted(chosen.items()):
            raw_bal = (
                row.close_today_bal
                if row.close_today_bal is not None
                else (row.open_today_bal if priority == 3 else None)
            )
            norm_val, mult = normalize_value(
                raw_bal, RawUnit.USD_MILLIONS, CanonicalUnit.USD_MILLIONS
            )
            records.append(
                RawSeriesRecord(
                    series_id="TREASURY:DTS_TGA",
                    source="TREASURY",
                    observation_date=obs_dt,
                    release_timestamp=compute_release_timestamp(
                        obs_dt, ReleaseScheduleRule.TREASURY_DTS_NEXT_BIZ_1600_ET
                    ),
                    value=norm_val,
                    metadata={
                        "raw_unit": RawUnit.USD_MILLIONS.value,
                        "canonical_unit": CanonicalUnit.USD_MILLIONS.value,
                        "unit_multiplier": mult,
                        "account_type": row.account_type,
                        "tga_naming_era": era,
                    },
                )
            )
        return records

    def fetch_auctions(
        self,
        start_date: date | None = None,
        end_date: date | None = None,
        terms: tuple[str, ...] = ("3-Year", "10-Year", "30-Year"),
    ) -> list[RawSeriesRecord]:
        """Fetch 3Y/10Y/30Y Treasury auctions normalized from raw USD to USD_MILLIONS."""
        filters: list[str] = ["security_type:in:(Note,Bond)"]
        if start_date is not None:
            filters.append(f"issue_date:gte:{start_date.isoformat()}")
        if end_date is not None:
            filters.append(f"issue_date:lte:{end_date.isoformat()}")

        params: dict[str, Any] = {
            "filter": ",".join(filters),
            "sort": "issue_date",
        }
        raw_rows = self._fetch_all_pages(self.settings.treasury_auctions_url, params)

        allowed_terms = {t.lower() for t in terms}
        records: list[RawSeriesRecord] = []

        for item in raw_rows:
            row = TreasuryAuctionRow.model_validate(item)
            term = (row.security_term or "").strip()
            if not any(term.lower().startswith(at) for at in allowed_terms):
                continue
            obs_dt = row.comp_auction_close_date or row.record_date or row.issue_date
            if obs_dt is None:
                continue

            raw_total = (
                row.grand_total_par_awarded
                if row.grand_total_par_awarded is not None
                else row.total_accepted
            )
            raw_pd = (
                row.prim_deal_comp_par_awarded
                if row.prim_deal_comp_par_awarded is not None
                else row.primary_dealer_accepted
            )
            raw_ind = (
                row.indir_bid_comp_par_awarded
                if row.indir_bid_comp_par_awarded is not None
                else row.indirect_bidder_accepted
            )
            raw_dir = (
                row.dir_bid_comp_par_awarded
                if row.dir_bid_comp_par_awarded is not None
                else row.direct_bidder_accepted
            )

            norm_total, mult = normalize_value(
                raw_total, RawUnit.USD, CanonicalUnit.USD_MILLIONS
            )
            norm_inside, _ = normalize_value(
                row.total_par_inside_awarded, RawUnit.USD, CanonicalUnit.USD_MILLIONS
            )
            norm_pd, _ = normalize_value(raw_pd, RawUnit.USD, CanonicalUnit.USD_MILLIONS)
            norm_ind, _ = normalize_value(raw_ind, RawUnit.USD, CanonicalUnit.USD_MILLIONS)
            norm_dir, _ = normalize_value(raw_dir, RawUnit.USD, CanonicalUnit.USD_MILLIONS)
            norm_soma, _ = normalize_value(
                row.soma_noncomp_par_awarded, RawUnit.USD, CanonicalUnit.USD_MILLIONS
            )
            denom = norm_inside if (norm_inside and norm_inside > 0) else norm_total
            pd_pct = (norm_pd / denom * 100.0) if (norm_pd is not None and denom) else None
            ind_pct = (norm_ind / denom * 100.0) if (norm_ind is not None and denom) else None

            term_code = term.split("-", 1)[0] + "Y"
            records.append(
                RawSeriesRecord(
                    series_id=f"TREASURY:AUCTION_{term_code}",
                    source="TREASURY",
                    observation_date=obs_dt,
                    release_timestamp=compute_release_timestamp(
                        obs_dt, ReleaseScheduleRule.TREASURY_AUCTION_1305_ET
                    ),
                    value=norm_total,
                    metadata={
                        "raw_unit": RawUnit.USD.value,
                        "canonical_unit": CanonicalUnit.USD_MILLIONS.value,
                        "unit_multiplier": mult,
                        "security_type": row.security_type,
                        "security_term": term,
                        "cusip": row.cusip,
                        "issue_date": row.issue_date.isoformat() if row.issue_date else None,
                        "auction_date": obs_dt.isoformat(),
                        "total_accepted_usd_millions": norm_total,
                        "total_inside_usd_millions": norm_inside,
                        "primary_dealer_accepted_usd_millions": norm_pd,
                        "indirect_bidder_accepted_usd_millions": norm_ind,
                        "direct_bidder_accepted_usd_millions": norm_dir,
                        "soma_noncomp_usd_millions": norm_soma,
                        "primary_dealer_takedown_pct": pd_pct,
                        "indirect_bidder_pct": ind_pct,
                        "high_yield_pct": row.high_yield,
                        "bid_to_cover_ratio": row.bid_to_cover_ratio,
                    },
                )
            )
        return records
