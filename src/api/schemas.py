"""Pydantic v2 request and response schemas for the read-only FastAPI backend."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from src.analytics.models import (
    CriticalitySummaryReport,
    CrossValidationDecision,
    CrossValidationTagLiteral,
    DataFreshnessWarning,
    FactsPayload,
    FxOffshoreReport,
    KillSwitchLayerLiteral,
    LiquidityPlumbingReport,
    NetLiquidityPoint,
    PositionSizingResult,
    RatesCreditReport,
    ThesisKillSwitchEvaluation,
)
from src.reasoning.debate_workflow import DebateWorkflowReport
from src.storage.models import (
    CriticalitySignalRecord,
    PlumbingStatusLiteral,
    RegimeStateLiteral,
    ThesisDirectionLiteral,
)

DebateProviderLiteral = Literal["mock", "gemini", "openai_compat"]


class HealthResponse(BaseModel):
    """Service health and DuckDB short-lived lock mode metadata."""

    status: Literal["ok", "degraded"] = "ok"
    read_only: Literal[True] = True
    connection_mode: Literal["short_lived_per_request"] = "short_lived_per_request"
    db_available: bool
    latest_snapshot_id: str | None = None
    latest_as_of_timestamp: datetime | None = None


class SnapshotSummaryItem(BaseModel):
    """Lightweight metadata row for historical snapshot selection."""

    snapshot_id: str
    as_of_timestamp: datetime
    regime_state: RegimeStateLiteral
    regime_probs: dict[str, float]
    plumbing_status: PlumbingStatusLiteral


class SnapshotListResponse(BaseModel):
    """Historical snapshot summary listing."""

    read_only: Literal[True] = True
    count: int
    snapshots: list[SnapshotSummaryItem] = Field(default_factory=list)


class SnapshotEnvelopeResponse(BaseModel):
    """Single immutable ``FactsPayload`` snapshot envelope."""

    read_only: Literal[True] = True
    available: bool
    snapshot_id: str | None = None
    as_of_timestamp: datetime | None = None
    snapshot: FactsPayload | None = None
    data_freshness_warnings: list[DataFreshnessWarning] = Field(default_factory=list)


class PlumbingNetLiquidityResponse(BaseModel):
    """Money market plumbing diagnostics and Wednesday-aligned net liquidity series."""

    read_only: Literal[True] = True
    available: bool
    snapshot_id: str | None = None
    as_of_timestamp: datetime | None = None
    formula_note: str = "WALCL - WDTGAL - RRPONTSYD (Wednesday PIT; WTREGEN forbidden)"
    plumbing_status: PlumbingStatusLiteral | None = None
    liquidity_plumbing: LiquidityPlumbingReport | None = None
    net_liquidity_history: list[NetLiquidityPoint] = Field(default_factory=list)
    data_freshness_warnings: list[DataFreshnessWarning] = Field(default_factory=list)


class RatesCreditFxResponse(BaseModel):
    """Yield curve quadrants, auctions, credit divergence, and offshore USD basis."""

    read_only: Literal[True] = True
    available: bool
    snapshot_id: str | None = None
    as_of_timestamp: datetime | None = None
    rates_credit: RatesCreditReport | None = None
    fx_offshore: FxOffshoreReport | None = None
    data_freshness_warnings: list[DataFreshnessWarning] = Field(default_factory=list)


class CriticalityOverviewResponse(BaseModel):
    """Dual-track 4+1 BSADF/LPPLS criticality summary and cross-validation decisions."""

    read_only: Literal[True] = True
    available: bool
    snapshot_id: str | None = None
    as_of_timestamp: datetime | None = None
    criticality: CriticalitySummaryReport | None = None
    cross_validation_tags: dict[str, CrossValidationTagLiteral] = Field(default_factory=dict)
    cross_validation_decisions: dict[str, CrossValidationDecision] = Field(default_factory=dict)
    data_freshness_warnings: list[DataFreshnessWarning] = Field(default_factory=list)


class CriticalityHistoryResponse(BaseModel):
    """Read-only trailing history from ``criticality_signals`` (no online bootstrap)."""

    read_only: Literal[True] = True
    asset_key: str
    series_id: str
    track_type: str | None = None
    online_bootstrap_executed: Literal[False] = False
    gsadf_live_triggered: Literal[False] = False
    count: int
    history: list[CriticalitySignalRecord] = Field(default_factory=list)


class KillSwitchLayerContext(BaseModel):
    """Live environment summary for one of the four macro falsification layers."""

    layer: KillSwitchLayerLiteral
    title: str
    description: str
    live_signal_active: bool
    current_metric_summary: str


class KillSwitchesResponse(BaseModel):
    """Audited strictly read-only four-layer falsification evaluation."""

    read_only: Literal[True] = True
    mutate_status_locked: Literal[False] = False
    trace_id: str
    response_hash: str
    available: bool
    snapshot_id: str | None = None
    as_of_timestamp: datetime | None = None
    any_kill_switch_triggered: bool = False
    active_thesis_evaluations: list[ThesisKillSwitchEvaluation] = Field(default_factory=list)
    cross_validation_decisions: dict[str, CrossValidationDecision] = Field(default_factory=dict)
    layer_contexts: list[KillSwitchLayerContext] = Field(default_factory=list)
    data_freshness_warnings: list[DataFreshnessWarning] = Field(default_factory=list)


class DeleveragingSimulationRequest(BaseModel):
    """Input parameters for systematic risk-parity & vol-control shock simulation."""

    model_config = ConfigDict(extra="forbid")

    rho_new: float = Field(gt=-1.0, le=1.0)
    vol_multiplier: float = Field(default=1.0, gt=0.0, le=5.0)
    rp_pool_bn: float = Field(default=400.0, ge=0.0)
    vc_pool_bn: float = Field(default=300.0, ge=0.0)
    target_vol: float = Field(default=0.10, gt=0.0, le=1.0)
    equity_vol: float | None = Field(default=None, gt=0.0, le=5.0)
    bond_vol: float | None = Field(default=None, gt=0.0, le=5.0)
    rho_old: float | None = Field(default=None, gt=-1.0, le=1.0)


class DeleveragingCurvePoint(BaseModel):
    """Sampled correlation-response point enabling jitter-free slider preview."""

    rho: float
    gross_leverage: float
    forced_deleveraging_pct: float
    rp_estimated_supply_bn: float


class DeleveragingSimulationResponse(BaseModel):
    """Audited deleveraging shock output plus correlation response curve."""

    read_only: Literal[True] = True
    trace_id: str
    response_hash: str
    snapshot_id: str | None = None
    as_of_timestamp: datetime
    result: dict[str, Any]
    rho_curve: list[DeleveragingCurvePoint] = Field(default_factory=list)
    data_freshness_warnings: list[DataFreshnessWarning] = Field(default_factory=list)


class PositionSizeRequest(BaseModel):
    """Input parameters for volatility-scaled notional cap calculation."""

    model_config = ConfigDict(extra="forbid")

    equity: float = Field(gt=0.0)
    max_risk_pct: float = Field(gt=0.0, le=0.5)
    horizon_vol: float = Field(gt=0.0, le=5.0)
    k_sigma: float = Field(default=1.0, gt=0.0, le=10.0)
    direction: ThesisDirectionLiteral = "LONG"
    cross_validation_tag: CrossValidationTagLiteral | None = None
    asset_key: str | None = None


class PositionSizeResponse(BaseModel):
    """Audited volatility-scaled sizing result with cross-validation guardrails."""

    read_only: Literal[True] = True
    trace_id: str
    response_hash: str
    snapshot_id: str | None = None
    as_of_timestamp: datetime
    result: PositionSizingResult
    data_freshness_warnings: list[DataFreshnessWarning] = Field(default_factory=list)


class DebateRunRequest(BaseModel):
    """Trigger request for adversarial macro debate briefing (``strict_block`` locked server-side)."""

    model_config = ConfigDict(extra="forbid")

    provider: DebateProviderLiteral = "mock"
    snapshot_id: str | None = None
    include_markdown: bool = True


class DebateBriefingResponse(BaseModel):
    """Adversarial macro debate briefing output with hard-locked anti-hallucination gate."""

    read_only: Literal[True] = True
    human_approval_required: Literal[True] = True
    strict_block_enforced: Literal[True] = True
    available: bool
    provider: DebateProviderLiteral
    cached: bool = False
    snapshot_id: str | None = None
    as_of_timestamp: datetime | None = None
    report: DebateWorkflowReport | None = None
    markdown: str | None = None
    data_freshness_warnings: list[DataFreshnessWarning] = Field(default_factory=list)
