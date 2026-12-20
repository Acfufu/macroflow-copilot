"""Pydantic v2 models and strict numeric cleaners for DuckDB storage tables."""

from __future__ import annotations

import math
import re
from datetime import UTC, date, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator

SourceLiteral = Literal["FRED", "NYFED", "TREASURY", "OFR", "FED", "CFTC", "MARKET"]
TrackTypeLiteral = Literal["ASSET_PRICE", "MACRO_DEANCHOR_RATIO"]
BsadfRegimeLiteral = Literal["NORMAL", "EXPLOSIVE_95", "EXPLOSIVE_99"]
RegimeStateLiteral = Literal["CALM", "FRICTION", "DELEVERAGING"]
PlumbingStatusLiteral = Literal["GREEN", "AMBER", "RED"]
ThesisDirectionLiteral = Literal["LONG", "SHORT", "CONVEX_SPREAD"]
ThesisStatusLiteral = Literal["ACTIVE", "TRIGGERED", "CLOSED"]
EndpointTypeLiteral = Literal["RESOURCE", "TOOL"]

_NULL_SENTINELS = frozenset({"", "null", "none", "n/a", "na", ".", "nan", "-"})


def parse_optional_float(value: Any) -> float | None:
    """Coerce official API string/numeric fields to finite Optional[float].

    Maps literal ``"null"``, ``"NULL"``, ``""``, ``"."``, ``"N/A"``, ``"nan"``
    to ``None``. Raises ``ValueError`` for non-finite numbers or invalid text.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError(f"Boolean value is not a valid numeric field: {value!r}")
    if isinstance(value, (int, float)):
        result = float(value)
        if math.isnan(result):
            return None
        if not math.isfinite(result):
            raise ValueError(f"Non-finite numeric value rejected: {value!r}")
        return result
    if isinstance(value, str):
        cleaned = value.strip()
        if cleaned.lower() in _NULL_SENTINELS:
            return None
        cleaned = cleaned.replace(",", "")
        try:
            result = float(cleaned)
        except ValueError as exc:
            raise ValueError(f"Invalid numeric string: {value!r}") from exc
        if math.isnan(result):
            return None
        if not math.isfinite(result):
            raise ValueError(f"Non-finite numeric string rejected: {value!r}")
        return result
    raise ValueError(f"Unsupported type for numeric field: {type(value).__name__}")


def ensure_utc_timestamp(dt: datetime) -> datetime:
    """Require timezone-aware datetime and normalize to UTC."""
    if dt.tzinfo is None or dt.utcoffset() is None:
        raise ValueError("Timestamp must be timezone-aware (naive datetimes forbidden)")
    return dt.astimezone(UTC)


class RawSeriesRecord(BaseModel):
    """Bi-temporal record stored in DuckDB raw_series."""

    series_id: str = Field(min_length=1)
    source: SourceLiteral
    observation_date: date
    release_timestamp: datetime
    value: float | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("release_timestamp")
    @classmethod
    def _normalize_release_ts(cls, v: datetime) -> datetime:
        return ensure_utc_timestamp(v)

    @field_validator("value", mode="before")
    @classmethod
    def _clean_value(cls, v: Any) -> float | None:
        return parse_optional_float(v)


class BsadfCriticalValueRecord(BaseModel):
    series_id: str = Field(min_length=1)
    as_of_date: date
    window_size: int = Field(gt=0)
    r0: float = Field(gt=0.0, lt=1.0)
    bootstrap_replications: int = Field(ge=1)
    cv_90: float
    cv_95: float
    cv_99: float


class CriticalitySignalRecord(BaseModel):
    series_id: str = Field(min_length=1)
    track_type: TrackTypeLiteral
    as_of_date: date
    bsadf_stat: float | None = None
    bsadf_cv95: float | None = None
    bsadf_cv99: float | None = None
    bsadf_regime: BsadfRegimeLiteral
    lppls_pos_ci: float | None = Field(default=None, ge=0.0, le=1.0)
    lppls_neg_ci: float | None = Field(default=None, ge=0.0, le=1.0)
    lppls_tc_median_days: float | None = None
    lppls_tc_iqr_days: tuple[float, float] | None = None
    valid_windows_count: int = Field(ge=0)
    total_windows_count: int = Field(ge=0)


class FactsSnapshotRecord(BaseModel):
    snapshot_id: str = Field(min_length=1)
    as_of_timestamp: datetime
    regime_state: RegimeStateLiteral
    regime_probs: dict[str, float]
    plumbing_status: PlumbingStatusLiteral
    payload: dict[str, Any]

    @field_validator("as_of_timestamp")
    @classmethod
    def _normalize_as_of_ts(cls, v: datetime) -> datetime:
        return ensure_utc_timestamp(v)


class MacroThesisRecord(BaseModel):
    thesis_id: str = Field(min_length=1)
    created_at: datetime
    instrument: str = Field(min_length=1)
    direction: ThesisDirectionLiteral
    sizing_params: dict[str, Any]
    kill_switches: dict[str, Any]
    status: ThesisStatusLiteral

    @field_validator("created_at")
    @classmethod
    def _normalize_created_at(cls, v: datetime) -> datetime:
        return ensure_utc_timestamp(v)


class McpAuditLogRecord(BaseModel):
    trace_id: str = Field(min_length=1)
    called_at: datetime | None = None
    endpoint_type: EndpointTypeLiteral
    endpoint_name: str = Field(min_length=1)
    request_args: dict[str, Any] = Field(default_factory=dict)
    snapshot_id: str | None = None
    response_hash: str = Field(min_length=1)

    @field_validator("called_at")
    @classmethod
    def _normalize_called_at(cls, v: datetime | None) -> datetime | None:
        return ensure_utc_timestamp(v) if v is not None else None


# ---------------------------------------------------------------------------
# RFC-001 Incremental Storage Models: Market Efficiency Metrics
# ---------------------------------------------------------------------------

EfficiencyTimeframeLiteral = Literal["1H", "4H", "1D"]
EfficiencyRegimeLiteral = Literal[
    "VACUUM_TREND",
    "HEAVY_PUSH_EXHAUST",
    "WALL_ABSORPTION",
    "THIN_CHOP_FILTER",
    "TRANSITION",
]

FORBIDDEN_INDEX_SYMBOLS: frozenset[str] = frozenset(
    {"^SPX", "SPX", "^GSPC", "GSPC", "^NDX", "NDX", "^IXIC", "IXIC", "^DJI", "DJI"}
)

_CRYPTO_SYMBOL_ALIASES: dict[str, str] = {
    "BTC": "BTC",
    "BTCUSDT": "BTC",
    "BTC-USD": "BTC",
    "BTCUSD": "BTC",
    "ETH": "ETH",
    "ETHUSDT": "ETH",
    "ETH-USD": "ETH",
    "ETHUSD": "ETH",
}

_VALID_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9.\-]{0,11}$")


def validate_efficiency_symbol(symbol: str) -> str:
    """Validate and canonicalize a symbol for efficiency metrics.

    Strictly forbids index symbols such as ``^SPX`` / ``^GSPC`` because free
    index feeds lack real index-level dollar volume (``C * V``), distorting
    volume-price elasticity ``e_liq``. Use tradable ETFs ``SPY`` / ``QQQ``.
    """
    raw = symbol.strip().upper()
    if not raw:
        raise ValueError("symbol must not be empty")
    if raw in FORBIDDEN_INDEX_SYMBOLS or raw.startswith("^"):
        raise ValueError(
            f"Index symbol {symbol!r} is forbidden for efficiency metrics because free "
            "index feeds lack real index-level dollar volume (C * V), distorting e_liq. "
            "Use tradable ETFs such as SPY or QQQ instead."
        )
    if raw in _CRYPTO_SYMBOL_ALIASES:
        return _CRYPTO_SYMBOL_ALIASES[raw]
    if not _VALID_SYMBOL_RE.match(raw):
        raise ValueError(f"Invalid symbol format for efficiency metrics: {symbol!r}")
    return raw


class MarketEfficiencyMetricRecord(BaseModel, extra="forbid"):
    """Bi-temporal record stored in DuckDB market_efficiency_metrics."""

    symbol: str = Field(min_length=1)
    timeframe: EfficiencyTimeframeLiteral
    observation_ts: datetime
    release_timestamp: datetime
    close_ts: datetime | None = None
    e_path: float
    e_path_norm: float
    e_liq: float
    a_time: float
    a_vol: float
    regime: EfficiencyRegimeLiteral

    @field_validator("symbol")
    @classmethod
    def _validate_symbol(cls, v: str) -> str:
        return validate_efficiency_symbol(v)

    @field_validator("timeframe", mode="before")
    @classmethod
    def _normalize_timeframe(cls, v: Any) -> Any:
        if isinstance(v, str):
            return v.strip().upper()
        return v

    @field_validator("observation_ts", "release_timestamp")
    @classmethod
    def _normalize_utc(cls, v: datetime) -> datetime:
        return ensure_utc_timestamp(v)

    @model_validator(mode="after")
    def _check_invariants(self) -> MarketEfficiencyMetricRecord:
        if (
            self.close_ts is not None
            and not self.observation_ts
            < ensure_utc_timestamp(self.close_ts)
            <= self.release_timestamp
        ):
            raise ValueError("INVALID_CLOSE")
        if self.release_timestamp < self.observation_ts:
            raise ValueError(
                f"release_timestamp ({self.release_timestamp.isoformat()}) must be >= "
                f"observation_ts ({self.observation_ts.isoformat()})"
            )
        for name in ("e_path", "e_path_norm", "e_liq", "a_time", "a_vol"):
            val = getattr(self, name)
            if not math.isfinite(val):
                raise ValueError(f"{name} must be finite, got {val!r}")
        if not (0.0 <= self.e_path <= 1.0):
            raise ValueError(f"e_path must lie in [0.0, 1.0], got {self.e_path}")
        if self.e_path_norm < 0.0:
            raise ValueError(f"e_path_norm must be >= 0.0, got {self.e_path_norm}")
        if not (0.0 <= self.e_liq <= 1.0):
            raise ValueError(f"e_liq must lie in [0.0, 1.0], got {self.e_liq}")
        if not (-1.0 <= self.a_time <= 1.0):
            raise ValueError(f"a_time must lie in [-1.0, 1.0], got {self.a_time}")
        if not (-1.0 <= self.a_vol <= 1.0):
            raise ValueError(f"a_vol must lie in [-1.0, 1.0], got {self.a_vol}")
        return self


class EfficiencySeriesKey(BaseModel, extra="forbid", frozen=True):
    symbol: str
    timeframe: EfficiencyTimeframeLiteral
    source: Literal["BINANCE", "COINBASE", "YAHOO"]
    venue: str
    instrument: str
    quote_ccy: Literal["USD", "USDT"]
    adjustment: str
    grain: str
    calendar_version: str
    path_window: int = Field(ge=2)
    baseline_window: int = Field(ge=2)
    algorithm: Literal["P06.1"] = "P06.1"
