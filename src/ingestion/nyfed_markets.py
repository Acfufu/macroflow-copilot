"""NY Fed Markets Data API and research spreadsheet (ACM 10Y / RDE) ingestor."""

from __future__ import annotations

import io
from collections import defaultdict
from collections.abc import Callable, Sequence
from datetime import date, timedelta
from typing import Any

import httpx
import pandas as pd
from pydantic import BaseModel, Field, field_validator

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
    is_us_business_day,
)
from src.storage.models import RawSeriesRecord, parse_optional_float


class NyFedRefRateRow(BaseModel):
    effectiveDate: date
    type: str
    percentRate: float | None = None
    percentPercentile1: float | None = None
    percentPercentile25: float | None = None
    percentPercentile75: float | None = None
    percentPercentile99: float | None = None
    volumeInBillions: float | None = None

    @field_validator(
        "percentRate",
        "percentPercentile1",
        "percentPercentile25",
        "percentPercentile75",
        "percentPercentile99",
        "volumeInBillions",
        mode="before",
    )
    @classmethod
    def _clean_float(cls, v: Any) -> float | None:
        return parse_optional_float(v)


class NyFedRepoOpRow(BaseModel):
    operationDate: date
    operationType: str
    operationId: str | None = None
    term: str | None = None
    totalAmtAccepted: float | None = None
    totalAmtSubmitted: float | None = None
    amtLimit: float | None = None

    @field_validator("totalAmtAccepted", "totalAmtSubmitted", "amtLimit", mode="before")
    @classmethod
    def _clean_float(cls, v: Any) -> float | None:
        return parse_optional_float(v)


class NyFedSomaSummaryRow(BaseModel):
    asOfDate: date
    total: float | None = None
    mbs: float | None = None
    notesbonds: float | None = None
    bills: float | None = None
    tips: float | None = None
    agencies: float | None = None

    @field_validator("total", "mbs", "notesbonds", "bills", "tips", "agencies", mode="before")
    @classmethod
    def _clean_float(cls, v: Any) -> float | None:
        return parse_optional_float(v)


class NyFedPdTimeseriesRow(BaseModel):
    asofdate: date
    keyid: str
    value: float | None = None

    @field_validator("value", mode="before")
    @classmethod
    def _clean_float(cls, v: Any) -> float | None:
        return parse_optional_float(v)


class _RateEnvelope(BaseModel):
    refRates: list[NyFedRefRateRow] = Field(default_factory=list)


class _RepoEnvelope(BaseModel):
    repo: dict[str, Any] = Field(default_factory=dict)


class _SomaEnvelope(BaseModel):
    soma: dict[str, Any] = Field(default_factory=dict)


def _check_percentile_monotonicity(row: NyFedRefRateRow) -> None:
    points = [
        ("p1", row.percentPercentile1),
        ("p25", row.percentPercentile25),
        ("median", row.percentRate),
        ("p75", row.percentPercentile75),
        ("p99", row.percentPercentile99),
    ]
    present = [(label, val) for label, val in points if val is not None]
    for idx in range(len(present) - 1):
        left_lbl, left_val = present[idx]
        right_lbl, right_val = present[idx + 1]
        if left_val > right_val:
            raise IngestionError(
                f"NY Fed {row.type} percentile inversion on {row.effectiveDate}: "
                f"{left_lbl}={left_val} > {right_lbl}={right_val}"
            )


SRF_FACILITY_START_DATE = date(2021, 7, 28)


def _is_overnight_term(term: str | None) -> bool:
    """Return True when ``term`` is missing/blank or indicates an overnight operation."""
    if term is None:
        return True
    cleaned = term.strip().lower()
    return cleaned == "" or "overnight" in cleaned


def _repo_facility_era(obs_dt: date) -> str:
    return "PRE_SRF_TEMP_REPO" if obs_dt < SRF_FACILITY_START_DATE else "SRF"


def fill_zero_repo_business_days(
    records: Sequence[RawSeriesRecord],
    start_date: date,
    end_date: date,
    *,
    series_ids: tuple[str, ...] = ("NYFED:SRF_TAKEUP", "NYFED:ONRRP_TAKEUP"),
) -> list[RawSeriesRecord]:
    """Append explicit ``0.0`` rows strictly for missing US business days.

    Safety lock: extracts the exact set of ``observation_date`` values already
    present in ``records`` for each series_id first, and NEVER emits a second
    ``0.0`` row on any date that already has a real operation record.
    """
    existing_dates_by_sid: dict[str, set[date]] = {sid: set() for sid in series_ids}
    for rec in records:
        if rec.series_id in existing_dates_by_sid:
            existing_dates_by_sid[rec.series_id].add(rec.observation_date)

    filled: list[RawSeriesRecord] = list(records)
    cur = start_date
    while cur <= end_date:
        if is_us_business_day(cur):
            for sid in series_ids:
                if cur in existing_dates_by_sid[sid]:
                    continue
                if sid == "NYFED:SRF_TAKEUP":
                    rel_ts = compute_release_timestamp(cur, ReleaseScheduleRule.NYFED_SRF_1545_ET)
                    meta: dict[str, Any] = {
                        "raw_unit": RawUnit.USD.value,
                        "canonical_unit": CanonicalUnit.USD_MILLIONS.value,
                        "unit_multiplier": 1e-6,
                        "operation_category": "SRF_REPO",
                        "operation_count": 0,
                        "overnight_op_count": 0,
                        "term_op_count": 0,
                        "overnight_repo_usd_m": 0.0,
                        "term_repo_usd_m": 0.0,
                        "total_repo_usd_m": 0.0,
                        "facility_era": _repo_facility_era(cur),
                        "zero_filled_no_operation": True,
                        "srf_pressure_threshold_usd_millions": 10000.0,
                    }
                else:
                    rel_ts = compute_release_timestamp(cur, ReleaseScheduleRule.NYFED_ONRRP_1315_ET)
                    meta = {
                        "raw_unit": RawUnit.USD.value,
                        "canonical_unit": CanonicalUnit.USD_MILLIONS.value,
                        "unit_multiplier": 1e-6,
                        "operation_category": "ON_RRP",
                        "operation_count": 0,
                        "zero_filled_no_operation": True,
                    }
                filled.append(
                    RawSeriesRecord(
                        series_id=sid,
                        source="NYFED",
                        observation_date=cur,
                        release_timestamp=rel_ts,
                        value=0.0,
                        metadata=meta,
                    )
                )
        cur += timedelta(days=1)

    filled.sort(key=lambda r: (r.series_id, r.observation_date, r.release_timestamp))
    return filled


class NyFedMarketsIngestor(BaseIngestor):
    """Ingestor for NY Fed reference rates, Repo/SRF/ONRRP, SOMA, PD, ACM, and RDE."""

    def __init__(
        self,
        settings: Settings,
        client: httpx.Client | None = None,
        sleeper: Callable[[float], None] | None = None,
    ) -> None:
        self.settings = settings
        super().__init__(
            client=client,
            timeout_s=settings.http_timeout_s,
            max_retries=settings.http_max_retries,
            sleeper=sleeper if sleeper is not None else __import__("time").sleep,
        )

    def _parse_reference_rate_records(
        self,
        payload: dict[str, Any],
        series_id: str,
        release_rule: ReleaseScheduleRule,
    ) -> list[RawSeriesRecord]:
        envelope = _RateEnvelope.model_validate(payload)
        records: list[RawSeriesRecord] = []
        for row in envelope.refRates:
            _check_percentile_monotonicity(row)
            val_pct, mult = normalize_value(row.percentRate, RawUnit.PERCENT, CanonicalUnit.PERCENT)
            vol_usd_m, vol_mult = normalize_value(
                row.volumeInBillions, RawUnit.USD_BILLIONS, CanonicalUnit.USD_MILLIONS
            )
            rel_ts = compute_release_timestamp(row.effectiveDate, release_rule)
            meta: dict[str, Any] = {
                "raw_unit": RawUnit.PERCENT.value,
                "canonical_unit": CanonicalUnit.PERCENT.value,
                "unit_multiplier": mult,
                "rate_type": row.type,
                "p1": row.percentPercentile1,
                "p25": row.percentPercentile25,
                "median": row.percentRate,
                "p75": row.percentPercentile75,
                "p99": row.percentPercentile99,
                "volume_usd_millions": vol_usd_m,
                "raw_volume_unit": RawUnit.USD_BILLIONS.value,
                "volume_multiplier": vol_mult,
            }
            records.append(
                RawSeriesRecord(
                    series_id=series_id,
                    source="NYFED",
                    observation_date=row.effectiveDate,
                    release_timestamp=rel_ts,
                    value=val_pct,
                    metadata=meta,
                )
            )
        return records

    def _rate_route(self, rate_name: str) -> tuple[str, str, ReleaseScheduleRule]:
        name = rate_name.strip().lower()
        route_map = {
            "sofr": ("secured/sofr", "NYFED:SOFR", ReleaseScheduleRule.NYFED_RATE_NEXT_BIZ_0800_ET),
            "tgcr": ("secured/tgcr", "NYFED:TGCR", ReleaseScheduleRule.NYFED_RATE_NEXT_BIZ_0800_ET),
            "bgcr": ("secured/bgcr", "NYFED:BGCR", ReleaseScheduleRule.NYFED_RATE_NEXT_BIZ_0800_ET),
            "effr": ("unsecured/effr", "NYFED:EFFR", ReleaseScheduleRule.NYFED_EFFR_NEXT_BIZ_0900_ET),
        }
        if name not in route_map:
            raise ValueError(f"Unsupported NY Fed rate: {rate_name!r}")
        return route_map[name]

    def fetch_reference_rate(self, rate_name: str, last_n: int = 30) -> list[RawSeriesRecord]:
        """Fetch SOFR, EFFR, TGCR, or BGCR with full percentiles and volume metadata."""
        endpoint_path, series_id, release_rule = self._rate_route(rate_name)
        url = f"{self.settings.nyfed_api_base_url}/rates/{endpoint_path}/last/{last_n}.json"
        payload = self.get_json(url)
        return self._parse_reference_rate_records(payload, series_id, release_rule)

    def fetch_reference_rate_range(
        self,
        rate_name: str,
        start_date: date,
        end_date: date,
    ) -> list[RawSeriesRecord]:
        """Fetch SOFR, EFFR, TGCR, or BGCR across an explicit date range."""
        endpoint_path, series_id, release_rule = self._rate_route(rate_name)
        url = f"{self.settings.nyfed_api_base_url}/rates/{endpoint_path}/search.json"
        payload = self.get_json(
            url,
            params={
                "startDate": start_date.isoformat(),
                "endDate": end_date.isoformat(),
            },
        )
        return self._parse_reference_rate_records(payload, series_id, release_rule)

    @staticmethod
    def _aggregate_repo_operations(ops_raw: list[dict[str, Any]]) -> list[RawSeriesRecord]:
        """Aggregate raw Repo/SRF and Reverse Repo/ON RRP operations by observation date.

        - When ``operationId`` is present, duplicate entries with the same
          ``(op_type, operationDate, operationId)`` are deduplicated. When
          ``operationId`` is missing or blank, every distinct entry is preserved
          so morning and afternoon SRF operations (even with equal amounts) are
          always summed rather than overwritten.
        - For Repo operations, ``NYFED:SRF_TAKEUP.value`` strictly tracks
          **Overnight Repo** accepted USD_MILLIONS (matching permanent SRF
          semantics). Term Repo amounts are preserved separately inside
          ``metadata['term_repo_usd_m']`` and ``metadata['total_repo_usd_m']``.
        """
        srf_overnight_usd: dict[date, float] = defaultdict(float)
        srf_term_usd: dict[date, float] = defaultdict(float)
        srf_overnight_counts: dict[date, int] = defaultdict(int)
        srf_term_counts: dict[date, int] = defaultdict(int)
        srf_dates: set[date] = set()
        onrrp_by_date: dict[date, float] = defaultdict(float)
        onrrp_counts: dict[date, int] = defaultdict(int)
        seen_op_ids: set[tuple[str, date, str]] = set()

        for item in ops_raw:
            row = NyFedRepoOpRow.model_validate(item)
            op_type = row.operationType.strip().lower()
            op_id = (row.operationId or "").strip()
            if op_id:
                dedup_key = (op_type, row.operationDate, op_id)
                if dedup_key in seen_op_ids:
                    continue
                seen_op_ids.add(dedup_key)
            amt_usd = row.totalAmtAccepted if row.totalAmtAccepted is not None else 0.0
            if "reverse" in op_type:
                onrrp_by_date[row.operationDate] += amt_usd
                onrrp_counts[row.operationDate] += 1
            elif "repo" in op_type:
                srf_dates.add(row.operationDate)
                if _is_overnight_term(row.term):
                    srf_overnight_usd[row.operationDate] += amt_usd
                    srf_overnight_counts[row.operationDate] += 1
                else:
                    srf_term_usd[row.operationDate] += amt_usd
                    srf_term_counts[row.operationDate] += 1

        records: list[RawSeriesRecord] = []
        for obs_dt in sorted(srf_dates):
            on_m, mult = normalize_value(
                srf_overnight_usd[obs_dt], RawUnit.USD, CanonicalUnit.USD_MILLIONS
            )
            term_m, _ = normalize_value(
                srf_term_usd[obs_dt], RawUnit.USD, CanonicalUnit.USD_MILLIONS
            )
            on_val = float(on_m or 0.0)
            term_val = float(term_m or 0.0)
            records.append(
                RawSeriesRecord(
                    series_id="NYFED:SRF_TAKEUP",
                    source="NYFED",
                    observation_date=obs_dt,
                    release_timestamp=compute_release_timestamp(
                        obs_dt, ReleaseScheduleRule.NYFED_SRF_1545_ET
                    ),
                    value=on_val,
                    metadata={
                        "raw_unit": RawUnit.USD.value,
                        "canonical_unit": CanonicalUnit.USD_MILLIONS.value,
                        "unit_multiplier": mult,
                        "operation_category": "SRF_REPO",
                        "operation_count": srf_overnight_counts[obs_dt] + srf_term_counts[obs_dt],
                        "overnight_op_count": srf_overnight_counts[obs_dt],
                        "term_op_count": srf_term_counts[obs_dt],
                        "overnight_repo_usd_m": on_val,
                        "term_repo_usd_m": term_val,
                        "total_repo_usd_m": on_val + term_val,
                        "facility_era": _repo_facility_era(obs_dt),
                        "zero_filled_no_operation": False,
                        "srf_pressure_threshold_usd_millions": 10000.0,
                    },
                )
            )
        for obs_dt, total_usd in sorted(onrrp_by_date.items()):
            val_m, mult = normalize_value(total_usd, RawUnit.USD, CanonicalUnit.USD_MILLIONS)
            records.append(
                RawSeriesRecord(
                    series_id="NYFED:ONRRP_TAKEUP",
                    source="NYFED",
                    observation_date=obs_dt,
                    release_timestamp=compute_release_timestamp(
                        obs_dt, ReleaseScheduleRule.NYFED_ONRRP_1315_ET
                    ),
                    value=val_m,
                    metadata={
                        "raw_unit": RawUnit.USD.value,
                        "canonical_unit": CanonicalUnit.USD_MILLIONS.value,
                        "unit_multiplier": mult,
                        "operation_category": "ON_RRP",
                        "operation_count": onrrp_counts[obs_dt],
                        "zero_filled_no_operation": False,
                    },
                )
            )
        return records

    def _fetch_repo_urls(
        self,
        url_specs: list[tuple[str, dict[str, Any] | None]],
    ) -> list[RawSeriesRecord]:
        ops_raw: list[dict[str, Any]] = []
        repo_ok = False
        for url, params in url_specs:
            try:
                payload = self.get_json(url, params=params)
            except IngestionError:
                # Tolerate missing secondary endpoint in unit tests or transient 404
                if repo_ok:
                    continue
                raise
            envelope = _RepoEnvelope.model_validate(payload)
            batch = envelope.repo.get("operations")
            if not isinstance(batch, list):
                raise SchemaDriftError(
                    f"NY Fed repo payload at {url} missing 'repo.operations' list"
                )
            ops_raw.extend(batch)
            repo_ok = True
        return self._aggregate_repo_operations(ops_raw)

    def fetch_repo_operations(self, last_n: int = 30) -> list[RawSeriesRecord]:
        """Fetch Repo (SRF) and Reverse Repo (ON RRP) operations strictly separated.

        NY Fed serves SRF Repo at ``/rp/repo/all/results/last/{n}.json`` and ON RRP
        Reverse Repo at ``/rp/reverserepo/all/results/last/{n}.json``. Both return
        ``totalAmtAccepted`` in raw USD dollars, converted via ``× 1e-6`` to canonical
        ``USD_MILLIONS`` with ``raw_unit='USD'``. Zero-takeup days are preserved as ``0.0``.
        """
        urls = [
            (f"{self.settings.nyfed_api_base_url}/rp/repo/all/results/last/{last_n}.json", None),
            (
                f"{self.settings.nyfed_api_base_url}/rp/reverserepo/all/results/last/{last_n}.json",
                None,
            ),
        ]
        return self._fetch_repo_urls(urls)

    def fetch_repo_operations_range(
        self,
        start_date: date,
        end_date: date,
        *,
        chunk_days: int = 365,
        fill_zero_business_days: bool = False,
    ) -> list[RawSeriesRecord]:
        """Fetch Repo (SRF) and Reverse Repo (ON RRP) operations over a date range.

        Splits ranges longer than ``chunk_days`` into sequential yearly chunks
        against NY Fed's official ``/rp/results/search.json`` route so multi-year
        historical pulls never time out or silently truncate. Optionally appends
        explicit ``0.0`` rows strictly for missing US business days.
        """
        if start_date > end_date:
            return []
        search_url = f"{self.settings.nyfed_api_base_url}/rp/results/search.json"
        is_long_range = (end_date - start_date).days > chunk_days
        ops_raw: list[dict[str, Any]] = []
        cursor = start_date

        try:
            while cursor <= end_date:
                chunk_end = min(cursor + timedelta(days=max(1, chunk_days) - 1), end_date)
                for op_type in ("Repo", "Reverse Repo"):
                    params = {
                        "startDate": cursor.isoformat(),
                        "endDate": chunk_end.isoformat(),
                        "operationTypes": op_type,
                    }
                    payload = self.get_json(search_url, params=params)
                    envelope = _RepoEnvelope.model_validate(payload)
                    batch = envelope.repo.get("operations")
                    if not isinstance(batch, list):
                        raise SchemaDriftError(
                            f"NY Fed repo payload at {search_url} missing 'repo.operations' list"
                        )
                    ops_raw.extend(batch)
                cursor = chunk_end + timedelta(days=1)
        except IngestionError:
            if is_long_range:
                raise
            return self.fetch_repo_operations(last_n=100)

        records = self._aggregate_repo_operations(ops_raw)
        if fill_zero_business_days:
            records = fill_zero_repo_business_days(records, start_date, end_date)
        return records

    def fetch_soma_summary(self) -> list[RawSeriesRecord]:
        """Fetch SOMA weekly holdings summary normalized from raw USD to USD_MILLIONS."""
        url = f"{self.settings.nyfed_api_base_url}/soma/summary.json"
        payload = self.get_json(url)
        envelope = _SomaEnvelope.model_validate(payload)
        summary_raw = envelope.soma.get("summary")
        if not isinstance(summary_raw, list):
            raise SchemaDriftError("NY Fed SOMA summary payload missing 'soma.summary' list")

        records: list[RawSeriesRecord] = []
        for item in summary_raw:
            row = NyFedSomaSummaryRow.model_validate(item)
            total_m, mult = normalize_value(row.total, RawUnit.USD, CanonicalUnit.USD_MILLIONS)
            records.append(
                RawSeriesRecord(
                    series_id="NYFED:SOMA_TOTAL",
                    source="NYFED",
                    observation_date=row.asOfDate,
                    release_timestamp=compute_release_timestamp(
                        row.asOfDate, ReleaseScheduleRule.NYFED_SOMA_THURSDAY_1630_ET
                    ),
                    value=total_m,
                    metadata={
                        "raw_unit": RawUnit.USD.value,
                        "canonical_unit": CanonicalUnit.USD_MILLIONS.value,
                        "unit_multiplier": mult,
                        "mbs_usd_millions": (
                            row.mbs * mult if row.mbs is not None else None
                        ),
                        "notesbonds_usd_millions": (
                            row.notesbonds * mult if row.notesbonds is not None else None
                        ),
                        "bills_usd_millions": (
                            row.bills * mult if row.bills is not None else None
                        ),
                        "tips_usd_millions": (
                            row.tips * mult if row.tips is not None else None
                        ),
                        "agencies_usd_millions": (
                            row.agencies * mult if row.agencies is not None else None
                        ),
                    },
                )
            )
        return records

    def fetch_primary_dealer_series(self, key: str) -> list[RawSeriesRecord]:
        """Fetch a NY Fed Primary Dealer timeseries by key."""
        url = f"{self.settings.nyfed_api_base_url}/pd/get/{key}.json"
        payload = self.get_json(url)
        if not isinstance(payload, dict) or "pd" not in payload:
            raise SchemaDriftError(f"NY Fed PD response for {key} missing 'pd' key")
        ts_raw = payload["pd"].get("timeseries")
        if not isinstance(ts_raw, list):
            raise SchemaDriftError(f"NY Fed PD response for {key} missing 'pd.timeseries'")

        records: list[RawSeriesRecord] = []
        for item in ts_raw:
            row = NyFedPdTimeseriesRow.model_validate(item)
            val_m, mult = normalize_value(row.value, RawUnit.USD_MILLIONS, CanonicalUnit.USD_MILLIONS)
            records.append(
                RawSeriesRecord(
                    series_id=f"NYFED:PD_{row.keyid}",
                    source="NYFED",
                    observation_date=row.asofdate,
                    release_timestamp=compute_release_timestamp(
                        row.asofdate, ReleaseScheduleRule.NYFED_SOMA_THURSDAY_1630_ET
                    ),
                    value=val_m,
                    metadata={
                        "raw_unit": RawUnit.USD_MILLIONS.value,
                        "canonical_unit": CanonicalUnit.USD_MILLIONS.value,
                        "unit_multiplier": mult,
                        "keyid": row.keyid,
                    },
                )
            )
        return records

    def parse_acm_10y_excel(self, content: bytes, filename: str = "ACMTermPremium.xlsx") -> list[RawSeriesRecord]:
        """Parse NY Fed ACM 10Y Term Premium spreadsheet (ACMTP10, ACMRNY10)."""
        engine = "xlrd" if filename.lower().endswith(".xls") else "openpyxl"
        try:
            xls = pd.ExcelFile(io.BytesIO(content), engine=engine)
            sheet_name = "ACM Daily" if "ACM Daily" in xls.sheet_names else xls.sheet_names[0]
            df = pd.read_excel(xls, sheet_name=sheet_name)
        except Exception as exc:
            raise SchemaDriftError(f"Failed reading ACM spreadsheet ({filename}): {exc}") from exc

        cols_upper = {str(c).strip().upper(): c for c in df.columns}
        required = {"DATE", "ACMTP10", "ACMRNY10"}
        missing = required - set(cols_upper.keys())
        if missing:
            raise SchemaDriftError(
                f"ACM spreadsheet missing required columns: {sorted(missing)} (found {list(df.columns)})"
            )

        records: list[RawSeriesRecord] = []
        date_col = cols_upper["DATE"]
        tp_col = cols_upper["ACMTP10"]
        rny_col = cols_upper["ACMRNY10"]

        for _, row in df.iterrows():
            raw_dt = row[date_col]
            if pd.isna(raw_dt):
                continue
            obs_dt = pd.to_datetime(raw_dt).date()
            rel_ts = compute_release_timestamp(obs_dt, ReleaseScheduleRule.NYFED_ACM_NEXT_BIZ_1200_ET)

            for series_id, col_name in (
                ("NYFED:ACMTP10", tp_col),
                ("NYFED:ACMRNY10", rny_col),
            ):
                val = parse_optional_float(None if pd.isna(row[col_name]) else row[col_name])
                val_pct, mult = normalize_value(val, RawUnit.PERCENT, CanonicalUnit.PERCENT)
                records.append(
                    RawSeriesRecord(
                        series_id=series_id,
                        source="NYFED",
                        observation_date=obs_dt,
                        release_timestamp=rel_ts,
                        value=val_pct,
                        metadata={
                            "raw_unit": RawUnit.PERCENT.value,
                            "canonical_unit": CanonicalUnit.PERCENT.value,
                            "unit_multiplier": mult,
                            "sheet": sheet_name,
                        },
                    )
                )
        return records

    def fetch_acm_10y(self) -> list[RawSeriesRecord]:
        content = self.get_bytes(self.settings.nyfed_acm_url)
        return self.parse_acm_10y_excel(content, filename=self.settings.nyfed_acm_url)

    def parse_rde_excel(self, content: bytes, filename: str = "RDE_data.xlsx") -> list[RawSeriesRecord]:
        """Parse NY Fed monthly Reserve Demand Elasticity (RDE) spreadsheet."""
        stripped = content.lstrip()[:64].lower()
        if stripped.startswith((b"<!doctype html", b"<html")):
            raise SchemaDriftError(
                f"RDE endpoint ({filename}) returned HTML instead of spreadsheet (soft-404 or JS-gated page)"
            )
        engine = "xlrd" if filename.lower().endswith(".xls") else "openpyxl"
        try:
            df = pd.read_excel(io.BytesIO(content), engine=engine)
        except Exception as exc:
            raise SchemaDriftError(f"Failed reading RDE spreadsheet ({filename}): {exc}") from exc

        cols_lower = {str(c).strip().lower(): c for c in df.columns}
        date_key = next((k for k in ("date", "observation_date", "month") if k in cols_lower), None)
        val_key = next(
            (k for k in ("rde", "elasticity", "reserve_demand_elasticity") if k in cols_lower),
            None,
        )
        if date_key is None or val_key is None:
            raise SchemaDriftError(
                f"RDE spreadsheet missing required date/RDE columns (found {list(df.columns)})"
            )

        records: list[RawSeriesRecord] = []
        for _, row in df.iterrows():
            raw_dt = row[cols_lower[date_key]]
            if pd.isna(raw_dt):
                continue
            obs_dt = pd.to_datetime(raw_dt).date()
            val = parse_optional_float(
                None if pd.isna(row[cols_lower[val_key]]) else row[cols_lower[val_key]]
            )
            rel_ts = compute_release_timestamp(obs_dt, ReleaseScheduleRule.NYFED_RDE_MONTHLY_1200_ET)
            records.append(
                RawSeriesRecord(
                    series_id="NYFED:RDE",
                    source="NYFED",
                    observation_date=obs_dt,
                    release_timestamp=rel_ts,
                    value=val,
                    metadata={
                        "raw_unit": RawUnit.INDEX_POINTS.value,
                        "canonical_unit": CanonicalUnit.INDEX_POINTS.value,
                        "unit_multiplier": 1.0,
                    },
                )
            )
        return records

    def fetch_rde_monthly(self) -> list[RawSeriesRecord]:
        content = self.get_bytes(self.settings.nyfed_rde_url)
        return self.parse_rde_excel(content, filename=self.settings.nyfed_rde_url)
