"""RFC-002 deterministic output models and option contract."""

from datetime import date
from typing import Literal

from pydantic import AwareDatetime, Field, PositiveFloat

from src.storage.crypto_models import CFTC as CFTC
from src.storage.crypto_models import CHAIN as CHAIN
from src.storage.crypto_models import DAY as DAY
from src.storage.crypto_models import HOUR as HOUR
from src.storage.crypto_models import VENUES as VENUES
from src.storage.crypto_models import Contract as Contract
from src.storage.crypto_models import Flow as Flow
from src.storage.crypto_models import Model, UsdValuation
from src.storage.crypto_models import Venue as Venue
from src.storage.crypto_models import hour as hour


class Option(Model):
    kind: Literal["C", "P"]
    strike: PositiveFloat
    iv: PositiveFloat
    expiry: AwareDatetime
    oi: PositiveFloat
    multiplier: PositiveFloat = 1


class Funding(Model):
    annual: float | None = None
    oi_btc: float | None = None
    weights: dict[str, float] = Field(default_factory=dict)
    mad_z_30d: float | None = None
    perp_cme_spread: float | None = None


class Carry(UsdValuation):
    day: date | None = None
    contract: str | None = None
    dte: int | None = None
    basis_ann: float | None = None
    sofr: float | None = None
    spread: float | None = None
    slope: float | None = None
    transition: str | None = None
    label: str = "UNAVAILABLE"


class Etf(UsdValuation):
    start_exclusive: date | None = None
    end_date: date | None = None
    sessions: int = 0
    observed: int = 0
    net_flow_usd: float | None = None
    delta_short_usd: float | None = None
    rho_carry: float | None = None
    label: str = "UNAVAILABLE"


class Ladder(Model):
    scenario: Literal["SYNTHETIC_SYMMETRIC"] = "SYNTHETIC_SYMMETRIC"
    hours: int = 0
    down_usd: float | None = None
    up_usd: float | None = None
    bid_depth_2pct_usd: float | None = None
    ask_depth_2pct_usd: float | None = None
    cir_down: float | None = None
    cir_up: float | None = None
    levels_usd: dict[int, tuple[float, float]] = Field(default_factory=dict)


class Gamma(Model):
    proxy: Literal["CONVENTIONAL_CALL_POS_PUT_NEG_PROXY"] = "CONVENTIONAL_CALL_POS_PUT_NEG_PROXY"
    gross_gex_usd_per_1pct: float | None = None
    assumed_net_gex_usd_per_1pct: float | None = None
    deribit_gamma_flip: float | None = None
    by_expiry_strike: dict[str, float] = Field(default_factory=dict)


class Rotation(Model):
    ratio: float | None = None
    log_change_20d: float | None = None
    log_change_60d: float | None = None
    realized_vol_20d: float | None = None
    realized_vol_60d: float | None = None
    risk_appetite_tag: str = "UNAVAILABLE"
    calendar_days_per_year: Literal[365] = 365


class Snapshot(Model):
    as_of_timestamp: AwareDatetime
    available: bool
    degraded_components: list[str]
    data_coverage: dict[str, str]
    carry_basis: Carry
    funding: Funding
    etf_flow: Etf
    lfi: float | None
    liquidation: Ladder
    deribit_gamma: Gamma
    ethbtc_risk_appetite: Rotation
