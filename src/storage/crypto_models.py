"""Validated units at the storage, analytics and MCP boundaries."""

from datetime import UTC, date, datetime, time, timedelta
from typing import Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    NonNegativeFloat,
    PositiveFloat,
    field_validator,
    model_validator,
)

from src.storage.models import ensure_utc_timestamp

VENUES = ("binance", "okx", "bybit", "hyperliquid")
CHAIN = "DERIBIT:BTC_OPT_CHAIN"
CFTC = "CFTC:TFF_FUT_133741"
HOUR = timedelta(hours=1)
DAY = timedelta(days=1)


class Model(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)


class Venue(Model):
    venue: Literal["binance", "okx", "bybit", "hyperliquid"]
    symbol: str = Field(min_length=1)
    quote_ccy: Literal["USD", "USDT", "USDC"]
    observation_ts: AwareDatetime
    release_timestamp: AwareDatetime
    spot_price: PositiveFloat
    oi_usd: PositiveFloat
    oi_btc: PositiveFloat
    funding_rate_interval: float
    funding_interval_hours: int = Field(gt=0, le=24)
    bid_depth_2pct_usd: NonNegativeFloat | None = None
    ask_depth_2pct_usd: NonNegativeFloat | None = None

    @field_validator("observation_ts", "release_timestamp")
    @classmethod
    def utc(cls, v: datetime) -> datetime:
        return ensure_utc_timestamp(v)

    @model_validator(mode="after")
    def check_time(self) -> Self:
        if self.release_timestamp < self.observation_ts or self.observation_ts != hour(
            self.observation_ts
        ):
            raise ValueError("Invalid hourly observation")
        return self

    @property
    def funding_rate_ann(self) -> float:
        return self.funding_rate_interval * 24 * 365 / self.funding_interval_hours

    @property
    def key(self) -> str:
        return f"{self.venue}:{self.symbol}:{self.quote_ccy}"


def hour(ts: datetime) -> datetime:
    return ensure_utc_timestamp(ts).replace(minute=0, second=0, microsecond=0)


class Flow(Model):
    ticker: str = Field(pattern=r"^[A-Z]{2,10}$")
    observation_date: date
    release_timestamp: AwareDatetime
    net_flow_usd: float
    aum_usd: NonNegativeFloat | None = None
    provider: Literal["CSV", "FARSIDE"] = "CSV"

    @model_validator(mode="after")
    def floor_release(self) -> Self:
        floor = datetime.combine(self.observation_date + DAY, time(12), UTC)
        object.__setattr__(
            self, "release_timestamp", max(floor, ensure_utc_timestamp(self.release_timestamp))
        )
        return self


class SpotAudit(Model):
    observation_date: date
    source: Literal["MKT:BTC_USD", "MKT:BTC"]
    provider: str | None = None
    quote_ccy: str | None = None
    raw_price: PositiveFloat
    release_timestamp: AwareDatetime
    conversion_method: Literal["NATIVE_USD", "PIT_USDT_USD_FX"] | None = None
    fx_rate: PositiveFloat | None = None
    fx_source: Literal["FX:USDTUSD"] | None = None
    fx_provider: str | None = None
    fx_release_timestamp: AwareDatetime | None = None


class UsdValuation(Model):
    spot_usd: PositiveFloat | None = None
    spot_audit: SpotAudit | None = None


class Contract(Model):
    day: date
    expiry_date: date
    price: PositiveFloat
    spot: PositiveFloat | None
    spot_audit: SpotAudit | None = None
    sofr: float | None
    multiplier: Literal[5] = 5
