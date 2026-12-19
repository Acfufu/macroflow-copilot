"""OFR Short-Term Funding Monitor, OFR Financial Stress Index (T+2), and Fed EBP ingestor."""

from __future__ import annotations

import csv
import io
from collections.abc import Callable
from datetime import date

import httpx

from src.config.series_registry import (
    CanonicalUnit,
    RawUnit,
    ReleaseScheduleRule,
    normalize_value,
)
from src.config.settings import Settings
from src.ingestion.base import (
    BaseIngestor,
    SchemaDriftError,
    compute_release_timestamp,
)
from src.storage.models import RawSeriesRecord, parse_optional_float

_FSI_COLUMN_MAP: dict[str, tuple[str, str]] = {
    "ofr fsi": ("OFR:FSI", "total"),
    "credit": ("OFR:FSI_CREDIT", "credit"),
    "equity valuation": ("OFR:FSI_EQUITY", "equity_valuation"),
    "safe assets": ("OFR:FSI_SAFE_ASSETS", "safe_assets"),
    "funding": ("OFR:FSI_FUNDING", "funding"),
    "volatility": ("OFR:FSI_VOLATILITY", "volatility"),
}


class OfrFedEbpIngestor(BaseIngestor):
    """Ingestor for OFR STFM repo series, OFR FSI (forced T+2 biz-day lag), and Fed EBP."""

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

    def fetch_ofr_stfm(
        self,
        mnemonic: str = "REPO-DVP_AR_G30-P",
        *,
        raw_unit: RawUnit = RawUnit.PERCENT,
        canonical_unit: CanonicalUnit = CanonicalUnit.PERCENT,
    ) -> list[RawSeriesRecord]:
        """Fetch an OFR STFM series (e.g., REPO-DVP_AR_G30-P)."""
        payload = self.get_json(self.settings.ofr_stfm_url, params={"mnemonic": mnemonic})
        if not isinstance(payload, dict) or mnemonic not in payload:
            raise SchemaDriftError(f"OFR STFM payload missing mnemonic key {mnemonic!r}")
        series_block = payload[mnemonic]
        ts = series_block.get("timeseries", {}).get("aggregation")
        if not isinstance(ts, list):
            raise SchemaDriftError(
                f"OFR STFM payload for {mnemonic!r} missing 'timeseries.aggregation' list"
            )

        records: list[RawSeriesRecord] = []
        for entry in ts:
            if not isinstance(entry, list) or len(entry) != 2:
                raise SchemaDriftError(f"Unexpected OFR STFM entry format: {entry!r}")
            obs_dt = date.fromisoformat(str(entry[0]))
            raw_val = parse_optional_float(entry[1])
            norm_val, mult = normalize_value(raw_val, raw_unit, canonical_unit)
            records.append(
                RawSeriesRecord(
                    series_id=f"OFR:{mnemonic}",
                    source="OFR",
                    observation_date=obs_dt,
                    release_timestamp=compute_release_timestamp(
                        obs_dt, ReleaseScheduleRule.OFR_STFM_NEXT_BIZ_0900_ET
                    ),
                    value=norm_val,
                    metadata={
                        "mnemonic": mnemonic,
                        "raw_unit": raw_unit.value,
                        "canonical_unit": canonical_unit.value,
                        "unit_multiplier": mult,
                    },
                )
            )
        return records

    def parse_ofr_fsi_csv(self, csv_text: str) -> list[RawSeriesRecord]:
        """Parse OFR FSI CSV enforcing T+2 US business day lag on release_timestamp."""
        reader = csv.DictReader(io.StringIO(csv_text))
        if reader.fieldnames is None:
            raise SchemaDriftError("OFR FSI CSV has no header row")

        headers_lower = {h.strip().lower(): h for h in reader.fieldnames}
        if "date" not in headers_lower:
            raise SchemaDriftError(f"OFR FSI CSV missing Date column (found {reader.fieldnames})")
        if "ofr fsi" not in headers_lower or "funding" not in headers_lower:
            raise SchemaDriftError(
                f"OFR FSI CSV missing required OFR FSI / Funding columns (found {reader.fieldnames})"
            )

        date_col = headers_lower["date"]
        records: list[RawSeriesRecord] = []

        for row in reader:
            raw_date = (row.get(date_col) or "").strip()
            if not raw_date:
                continue
            obs_dt = date.fromisoformat(raw_date)
            rel_ts = compute_release_timestamp(
                obs_dt, ReleaseScheduleRule.OFR_FSI_T_PLUS_2_1700_ET
            )
            for col_lower, (series_id, component) in _FSI_COLUMN_MAP.items():
                if col_lower not in headers_lower:
                    continue
                val = parse_optional_float(row.get(headers_lower[col_lower]))
                records.append(
                    RawSeriesRecord(
                        series_id=series_id,
                        source="OFR",
                        observation_date=obs_dt,
                        release_timestamp=rel_ts,
                        value=val,
                        metadata={
                            "raw_unit": RawUnit.INDEX_POINTS.value,
                            "canonical_unit": CanonicalUnit.INDEX_POINTS.value,
                            "unit_multiplier": 1.0,
                            "fsi_component": component,
                            "lag_rule": "T+2_US_BUSINESS_DAYS",
                        },
                    )
                )
        return records

    def fetch_ofr_fsi(self) -> list[RawSeriesRecord]:
        return self.parse_ofr_fsi_csv(self.get_text(self.settings.ofr_fsi_csv_url))

    def parse_fed_ebp_csv(self, csv_text: str) -> list[RawSeriesRecord]:
        """Parse Federal Reserve Excess Bond Premium (EBP) CSV."""
        reader = csv.DictReader(io.StringIO(csv_text))
        if reader.fieldnames is None:
            raise SchemaDriftError("Fed EBP CSV has no header row")

        headers_lower = {h.strip().lower(): h for h in reader.fieldnames}
        if "date" not in headers_lower or "ebp" not in headers_lower:
            raise SchemaDriftError(
                f"Fed EBP CSV missing required date/ebp columns (found {reader.fieldnames})"
            )

        col_specs: list[tuple[str, str, RawUnit, CanonicalUnit]] = [
            ("ebp", "FED:EBP", RawUnit.PERCENT, CanonicalUnit.PERCENT),
            ("gz_spread", "FED:GZ_SPREAD", RawUnit.PERCENT, CanonicalUnit.PERCENT),
            ("est_prob", "FED:EBP_RECESSION_PROB", RawUnit.RATIO, CanonicalUnit.RATIO),
        ]

        records: list[RawSeriesRecord] = []
        date_col = headers_lower["date"]
        for row in reader:
            raw_date = (row.get(date_col) or "").strip()
            if not raw_date:
                continue
            obs_dt = date.fromisoformat(raw_date)
            rel_ts = compute_release_timestamp(
                obs_dt, ReleaseScheduleRule.FED_EBP_MONTHLY_1200_ET
            )
            for col_lower, series_id, raw_unit, canonical_unit in col_specs:
                if col_lower not in headers_lower:
                    continue
                val = parse_optional_float(row.get(headers_lower[col_lower]))
                norm_val, mult = normalize_value(val, raw_unit, canonical_unit)
                records.append(
                    RawSeriesRecord(
                        series_id=series_id,
                        source="FED",
                        observation_date=obs_dt,
                        release_timestamp=rel_ts,
                        value=norm_val,
                        metadata={
                            "raw_unit": raw_unit.value,
                            "canonical_unit": canonical_unit.value,
                            "unit_multiplier": mult,
                        },
                    )
                )
        return records

    def fetch_fed_ebp(self) -> list[RawSeriesRecord]:
        return self.parse_fed_ebp_csv(self.get_text(self.settings.fed_ebp_csv_url))
