"""Base HTTP ingestor, rate limiter, US federal holiday calendar, and release clocks."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from datetime import UTC, date, datetime, timedelta
from datetime import time as dtime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from src.config.series_registry import ReleaseScheduleRule

ET_TZ = ZoneInfo("America/New_York")
UTC_TZ = UTC


class IngestionError(RuntimeError):
    """Base error for data ingestion failures."""


class ConfigurationError(IngestionError):
    """Raised when required API credentials or settings are missing."""


class RateLimitError(IngestionError):
    """Raised when upstream rate limits are exhausted after retries."""


class SchemaDriftError(IngestionError):
    """Raised when an upstream API or spreadsheet schema drifts from expectations."""


class ProviderNotConfiguredError(IngestionError):
    """Raised when a reserved commercial provider stub is called without credentials."""


def _nth_weekday_of_month(year: int, month: int, weekday: int, n: int) -> date:
    """Return the n-th (1-based) occurrence of weekday (0=Mon..6=Sun) in month."""
    first = date(year, month, 1)
    offset = (weekday - first.weekday()) % 7
    return first + timedelta(days=offset + 7 * (n - 1))


def _last_weekday_of_month(year: int, month: int, weekday: int) -> date:
    """Return the last occurrence of weekday (0=Mon..6=Sun) in month."""
    if month == 12:
        next_first = date(year + 1, 1, 1)
    else:
        next_first = date(year, month + 1, 1)
    last = next_first - timedelta(days=1)
    offset = (last.weekday() - weekday) % 7
    return last - timedelta(days=offset)


def _observed_fixed_holiday(raw: date) -> date:
    """Apply US federal holiday weekend observation rule (Sat->Fri, Sun->Mon)."""
    if raw.weekday() == 5:
        return raw - timedelta(days=1)
    if raw.weekday() == 6:
        return raw + timedelta(days=1)
    return raw


def us_federal_holidays(year: int) -> frozenset[date]:
    """Return all 11 observed US federal holidays for a given calendar year."""
    holidays: set[date] = set()

    # Include next year's New Year's Day observed if it falls on Dec 31 of `year`
    next_nyd_obs = _observed_fixed_holiday(date(year + 1, 1, 1))
    if next_nyd_obs.year == year:
        holidays.add(next_nyd_obs)

    holidays.add(_observed_fixed_holiday(date(year, 1, 1)))  # New Year's Day
    holidays.add(_nth_weekday_of_month(year, 1, 0, 3))  # MLK Day
    holidays.add(_nth_weekday_of_month(year, 2, 0, 3))  # Presidents' Day
    holidays.add(_last_weekday_of_month(year, 5, 0))  # Memorial Day
    if year >= 2021:
        holidays.add(_observed_fixed_holiday(date(year, 6, 19)))  # Juneteenth
    holidays.add(_observed_fixed_holiday(date(year, 7, 4)))  # Independence Day
    holidays.add(_nth_weekday_of_month(year, 9, 0, 1))  # Labor Day
    holidays.add(_nth_weekday_of_month(year, 10, 0, 2))  # Columbus Day
    holidays.add(_observed_fixed_holiday(date(year, 11, 11)))  # Veterans Day
    holidays.add(_nth_weekday_of_month(year, 11, 3, 4))  # Thanksgiving
    holidays.add(_observed_fixed_holiday(date(year, 12, 25)))  # Christmas

    return frozenset(holidays)


def is_us_federal_holiday(d: date) -> bool:
    return d in us_federal_holidays(d.year)


def is_us_business_day(d: date) -> bool:
    return d.weekday() < 5 and not is_us_federal_holiday(d)


def next_us_business_day_on_or_after(d: date) -> date:
    cur = d
    while not is_us_business_day(cur):
        cur += timedelta(days=1)
    return cur


def add_us_business_days(d: date, n: int) -> date:
    """Advance date ``d`` by ``n`` US business days (skipping weekends and federal holidays)."""
    if n < 0:
        raise ValueError("n must be non-negative")
    cur = d
    remaining = n
    while remaining > 0:
        cur += timedelta(days=1)
        if is_us_business_day(cur):
            remaining -= 1
    return cur


def _et_to_utc(pub_date: date, clock: dtime) -> datetime:
    return datetime.combine(pub_date, clock, tzinfo=ET_TZ).astimezone(UTC_TZ)


def _next_month_first_biz_day(obs_date: date) -> date:
    if obs_date.month == 12:
        nxt = date(obs_date.year + 1, 1, 1)
    else:
        nxt = date(obs_date.year, obs_date.month + 1, 1)
    return next_us_business_day_on_or_after(nxt)


def compute_release_timestamp(
    obs_date: date,
    rule: ReleaseScheduleRule,
    vintage_date: date | None = None,
) -> datetime:
    """Compute exact market-visible UTC release_timestamp for an observation.

    Never emits ``00:00:00Z`` placeholders and never uses un-scoped today dates.
    When ``vintage_date`` is supplied from an ALFRED vintage request, the
    effective publication date is ``max(scheduled_date, vintage_date)`` paired
    with the series' official Eastern Time release clock.
    """
    clock_et: dtime
    if rule == ReleaseScheduleRule.H41_THURSDAY_1630_ET:
        scheduled_date = next_us_business_day_on_or_after(obs_date + timedelta(days=1))
        clock_et = dtime(16, 30)
    elif rule == ReleaseScheduleRule.H10_NEXT_MONDAY_1615_ET:
        # Fed H.10 batch-releases the entire prior business week on the following Monday 16:15 ET
        next_monday = obs_date + timedelta(days=7 - obs_date.weekday())
        scheduled_date = next_us_business_day_on_or_after(next_monday)
        clock_et = dtime(16, 15)
    elif rule == ReleaseScheduleRule.TREASURY_CLOSE_1700_ET:
        scheduled_date = next_us_business_day_on_or_after(obs_date)
        clock_et = dtime(17, 0)
    elif rule == ReleaseScheduleRule.NYFED_ONRRP_1315_ET:
        scheduled_date = next_us_business_day_on_or_after(obs_date)
        clock_et = dtime(13, 15)
    elif rule == ReleaseScheduleRule.FED_IORB_0900_ET:
        scheduled_date = obs_date
        clock_et = dtime(9, 0)
    elif rule == ReleaseScheduleRule.ICE_HY_OAS_NEXT_BIZ_0800_ET:
        scheduled_date = add_us_business_days(obs_date, 1)
        clock_et = dtime(8, 0)
    elif rule == ReleaseScheduleRule.MOODYS_CREDIT_NEXT_BIZ_1700_ET:
        scheduled_date = add_us_business_days(obs_date, 1)
        clock_et = dtime(17, 0)
    elif rule == ReleaseScheduleRule.NYFED_RATE_NEXT_BIZ_0800_ET:
        scheduled_date = add_us_business_days(obs_date, 1)
        clock_et = dtime(8, 0)
    elif rule == ReleaseScheduleRule.NYFED_EFFR_NEXT_BIZ_0900_ET:
        scheduled_date = add_us_business_days(obs_date, 1)
        clock_et = dtime(9, 0)
    elif rule == ReleaseScheduleRule.NYFED_SRF_1545_ET:
        scheduled_date = next_us_business_day_on_or_after(obs_date)
        clock_et = dtime(15, 45)
    elif rule == ReleaseScheduleRule.NYFED_SOMA_THURSDAY_1630_ET:
        scheduled_date = next_us_business_day_on_or_after(obs_date + timedelta(days=1))
        clock_et = dtime(16, 30)
    elif rule == ReleaseScheduleRule.NYFED_ACM_NEXT_BIZ_1200_ET:
        scheduled_date = add_us_business_days(obs_date, 1)
        clock_et = dtime(12, 0)
    elif rule == ReleaseScheduleRule.NYFED_RDE_MONTHLY_1200_ET:
        scheduled_date = _next_month_first_biz_day(obs_date)
        clock_et = dtime(12, 0)
    elif rule == ReleaseScheduleRule.TREASURY_DTS_NEXT_BIZ_1600_ET:
        scheduled_date = add_us_business_days(obs_date, 1)
        clock_et = dtime(16, 0)
    elif rule == ReleaseScheduleRule.TREASURY_AUCTION_1305_ET:
        scheduled_date = next_us_business_day_on_or_after(obs_date)
        clock_et = dtime(13, 5)
    elif rule == ReleaseScheduleRule.OFR_FSI_T_PLUS_2_1700_ET:
        scheduled_date = add_us_business_days(obs_date, 2)
        clock_et = dtime(17, 0)
    elif rule == ReleaseScheduleRule.OFR_STFM_NEXT_BIZ_0900_ET:
        scheduled_date = add_us_business_days(obs_date, 1)
        clock_et = dtime(9, 0)
    elif rule == ReleaseScheduleRule.FED_EBP_MONTHLY_1200_ET:
        # Fed EBP monthly file is typically published mid-month following observation month
        if obs_date.month == 12:
            mid_next = date(obs_date.year + 1, 1, 15)
        else:
            mid_next = date(obs_date.year, obs_date.month + 1, 15)
        scheduled_date = next_us_business_day_on_or_after(mid_next)
        clock_et = dtime(12, 0)
    elif rule == ReleaseScheduleRule.CFTC_FRIDAY_1530_ET:
        # Tuesday observation -> Friday of the same week at 15:30 ET (holiday shifted)
        days_to_friday = (4 - obs_date.weekday()) % 7
        target_friday = obs_date + timedelta(days=days_to_friday)
        scheduled_date = next_us_business_day_on_or_after(target_friday)
        clock_et = dtime(15, 30)
    elif rule == ReleaseScheduleRule.US_EQUITY_CLOSE_1600_ET:
        scheduled_date = obs_date
        clock_et = dtime(16, 0)
    elif rule == ReleaseScheduleRule.CRYPTO_UTC_DAILY_CLOSE:
        # Daily UTC bar closes at 00:00:00 UTC of the following day
        if vintage_date is not None:
            close_date = max(obs_date + timedelta(days=1), vintage_date)
        else:
            close_date = obs_date + timedelta(days=1)
        return datetime.combine(close_date, dtime(0, 0), tzinfo=UTC_TZ)
    else:
        raise ValueError(f"Unhandled release schedule rule: {rule}")

    if vintage_date is not None:
        effective_date = max(scheduled_date, vintage_date)
    else:
        effective_date = scheduled_date
    return _et_to_utc(effective_date, clock_et)


class TokenBucketRateLimiter:
    """Thread-safe token bucket limiter (e.g., < 120 req/min for FRED)."""

    def __init__(
        self,
        max_per_minute: int,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        if max_per_minute <= 0:
            raise ValueError("max_per_minute must be positive")
        self.max_per_minute = max_per_minute
        self.capacity = float(max_per_minute)
        self.refill_rate = max_per_minute / 60.0
        self._tokens = self.capacity
        self._clock = clock
        self._sleeper = sleeper
        self._last_refill = clock()
        self._lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self._lock:
                now = self._clock()
                elapsed = max(0.0, now - self._last_refill)
                self._tokens = min(self.capacity, self._tokens + elapsed * self.refill_rate)
                self._last_refill = now
                if self._tokens >= 1.0:
                    self._tokens -= 1.0
                    return
                wait_s = (1.0 - self._tokens) / self.refill_rate
            self._sleeper(wait_s)


class BaseIngestor:
    """Shared HTTP client with retry/backoff and optional rate limiting."""

    def __init__(
        self,
        client: httpx.Client | None = None,
        timeout_s: float = 30.0,
        max_retries: int = 3,
        rate_limiter: TokenBucketRateLimiter | None = None,
        sleeper: Callable[[float], None] = time.sleep,
    ) -> None:
        self._owns_client = client is None
        self.client = client or httpx.Client(
            timeout=timeout_s,
            follow_redirects=True,
            headers={"User-Agent": "MacroFlow-Copilot/0.1 (research; read-only)"},
        )
        self.max_retries = max_retries
        self.rate_limiter = rate_limiter
        self._sleeper = sleeper

    def close(self) -> None:
        if self._owns_client:
            self.client.close()

    def __enter__(self) -> BaseIngestor:
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    def _request(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> httpx.Response:
        last_exc: Exception | None = None
        for attempt in range(self.max_retries + 1):
            if self.rate_limiter is not None:
                self.rate_limiter.acquire()
            try:
                response = self.client.get(url, params=params, headers=headers)
            except httpx.TransportError as exc:
                last_exc = exc
                if attempt < self.max_retries:
                    self._sleeper(min(2.0**attempt, 8.0))
                    continue
                raise IngestionError(f"Transport error requesting {url}: {exc}") from exc

            if response.status_code == 429:
                if attempt < self.max_retries:
                    self._sleeper(min(2.0**attempt, 8.0))
                    continue
                raise RateLimitError(f"Rate limited (HTTP 429) requesting {url}")

            if response.status_code >= 500:
                if attempt < self.max_retries:
                    self._sleeper(min(2.0**attempt, 8.0))
                    continue
                raise IngestionError(f"Server error HTTP {response.status_code} requesting {url}")

            if response.status_code >= 400:
                raise IngestionError(
                    f"HTTP {response.status_code} requesting {url}: {response.text[:300]}"
                )
            return response

        raise IngestionError(f"Failed requesting {url}: {last_exc}")

    def get_json(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> Any:
        response = self._request(url, params=params, headers=headers)
        try:
            return response.json()
        except ValueError as exc:
            raise IngestionError(f"Invalid JSON response from {url}: {exc}") from exc

    def get_text(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> str:
        return self._request(url, params=params, headers=headers).text

    def get_bytes(
        self,
        url: str,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
    ) -> bytes:
        return self._request(url, params=params, headers=headers).content
