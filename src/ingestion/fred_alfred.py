"""FRED & ALFRED official API ingestor with vintage support and canonical unit normalization."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any

import httpx
from pydantic import BaseModel, Field, field_validator

from src.config.series_registry import (
    FRED_SERIES_REGISTRY,
    NET_LIQUIDITY_SERIES,
    SeriesSpec,
    assert_allowed_net_liquidity_series,
    normalize_value,
)
from src.config.settings import Settings
from src.ingestion.base import (
    BaseIngestor,
    ConfigurationError,
    SchemaDriftError,
    TokenBucketRateLimiter,
    compute_release_timestamp,
)
from src.storage.models import RawSeriesRecord, parse_optional_float


class FredObservationRow(BaseModel):
    """Validated FRED/ALFRED observation row."""

    date: date
    realtime_start: date | None = None
    realtime_end: date | None = None
    value: float | None = None

    @field_validator("value", mode="before")
    @classmethod
    def _clean_dot(cls, v: Any) -> float | None:
        return parse_optional_float(v)


class FredObservationsResponse(BaseModel):
    """Top-level FRED observations payload."""

    observations: list[FredObservationRow] = Field(default_factory=list)


class FredAlfredIngestor(BaseIngestor):
    """Ingestor for FRED and ALFRED point-in-time vintage observations."""

    def __init__(
        self,
        settings: Settings,
        client: httpx.Client | None = None,
        rate_limiter: TokenBucketRateLimiter | None = None,
        sleeper: Callable[[float], None] | None = None,
    ) -> None:
        if not settings.fred_api_key or not settings.fred_api_key.strip():
            raise ConfigurationError("FRED_API_KEY is required for FredAlfredIngestor")
        if settings.fred_max_requests_per_minute >= 120:
            raise ConfigurationError("fred_max_requests_per_minute must be strictly < 120")
        self.settings = settings
        self.api_key = settings.fred_api_key.strip()
        limiter = rate_limiter or TokenBucketRateLimiter(
            max_per_minute=settings.fred_max_requests_per_minute
        )
        super().__init__(
            client=client,
            timeout_s=settings.http_timeout_s,
            max_retries=settings.http_max_retries,
            rate_limiter=limiter,
            sleeper=sleeper if sleeper is not None else __import__("time").sleep,
        )

    def fetch_series(
        self,
        series_code: str,
        observation_start: date | None = None,
        observation_end: date | None = None,
        *,
        use_alfred_vintages: bool = False,
        realtime_start: date | None = None,
        realtime_end: date | None = None,
        for_net_liquidity: bool = False,
    ) -> list[RawSeriesRecord]:
        """Fetch a registered FRED/ALFRED series with exact ET->UTC release timestamps.

        When ``use_alfred_vintages=False``, FRED's default today-stamped
        ``realtime_start`` field is strictly ignored and ``release_timestamp`` is
        derived from the series' official release calendar in ``series_registry.py``.
        When ``use_alfred_vintages=True``, historical ALFRED vintage bounds are
        passed explicitly (default ``1776-07-04``..today) and each row's
        ``realtime_start`` governs its effective publication date.
        """
        code = series_code.strip().upper()
        if for_net_liquidity:
            assert_allowed_net_liquidity_series(code)
        if code not in FRED_SERIES_REGISTRY:
            raise ValueError(
                f"Unregistered FRED series {code!r}; register it in series_registry.py first"
            )
        spec: SeriesSpec = FRED_SERIES_REGISTRY[code]

        params: dict[str, Any] = {
            "series_id": code,
            "api_key": self.api_key,
            "file_type": "json",
            "sort_order": "asc",
        }
        if observation_start is not None:
            params["observation_start"] = observation_start.isoformat()
        if observation_end is not None:
            params["observation_end"] = observation_end.isoformat()

        if use_alfred_vintages:
            params["realtime_start"] = (
                realtime_start.isoformat() if realtime_start is not None else "1776-07-04"
            )
            params["realtime_end"] = (
                realtime_end.isoformat() if realtime_end is not None else date.today().isoformat()
            )

        payload = self.get_json(self.settings.fred_base_url, params=params)
        if not isinstance(payload, dict) or "observations" not in payload:
            raise SchemaDriftError(f"FRED response for {code} missing 'observations' key")

        parsed = FredObservationsResponse.model_validate(payload)
        records: list[RawSeriesRecord] = []

        for row in parsed.observations:
            # Never trust FRED's default today-stamped realtime_start unless vintage mode is explicit
            vintage_dt = row.realtime_start if use_alfred_vintages else None
            rel_ts = compute_release_timestamp(
                obs_date=row.date,
                rule=spec.release_rule,
                vintage_date=vintage_dt,
            )
            norm_val, multiplier = normalize_value(
                row.value, spec.raw_unit, spec.canonical_unit
            )
            meta: dict[str, Any] = {
                "fred_series_id": code,
                "raw_unit": spec.raw_unit.value,
                "canonical_unit": spec.canonical_unit.value,
                "unit_multiplier": multiplier,
                "release_rule": spec.release_rule.value,
                "alfred_vintage": use_alfred_vintages,
                "is_wednesday": row.date.weekday() == 2,
            }
            if use_alfred_vintages and row.realtime_start is not None:
                meta["alfred_realtime_start"] = row.realtime_start.isoformat()
            if use_alfred_vintages and row.realtime_end is not None:
                meta["alfred_realtime_end"] = row.realtime_end.isoformat()

            records.append(
                RawSeriesRecord(
                    series_id=spec.series_id,
                    source="FRED",
                    observation_date=row.date,
                    release_timestamp=rel_ts,
                    value=norm_val,
                    metadata=meta,
                )
            )
        return records

    def fetch_net_liquidity_components(
        self,
        observation_start: date | None = None,
        observation_end: date | None = None,
    ) -> list[RawSeriesRecord]:
        """Fetch strictly WALCL, WDTGAL, and RRPONTSYD (never WTREGEN)."""
        all_records: list[RawSeriesRecord] = []
        for full_id in NET_LIQUIDITY_SERIES:
            code = full_id.split(":", 1)[1]
            all_records.extend(
                self.fetch_series(
                    code,
                    observation_start=observation_start,
                    observation_end=observation_end,
                    for_net_liquidity=True,
                )
            )
        return all_records

    def fetch_all_core(
        self,
        observation_start: date | None = None,
        observation_end: date | None = None,
    ) -> list[RawSeriesRecord]:
        all_records: list[RawSeriesRecord] = []
        for code in FRED_SERIES_REGISTRY:
            all_records.extend(
                self.fetch_series(
                    code,
                    observation_start=observation_start,
                    observation_end=observation_end,
                )
            )
        return all_records
