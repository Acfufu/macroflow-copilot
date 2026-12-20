"""FastAPI strictly read-only routes for the MacroFlow Copilot Web Cockpit."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from src.analytics.models import (
    CrossValidationDecision,
    DataFreshnessWarning,
    FactsPayload,
)
from src.analytics.positioning_flows import compute_risk_parity_leverage
from src.api.deps import ApiRuntime, get_runtime
from src.api.schemas import (
    CriticalityHistoryResponse,
    CriticalityOverviewResponse,
    DebateBriefingResponse,
    DebateProviderLiteral,
    DebateRunRequest,
    DeleveragingCurvePoint,
    DeleveragingSimulationRequest,
    DeleveragingSimulationResponse,
    HealthResponse,
    KillSwitchesResponse,
    KillSwitchLayerContext,
    PlumbingNetLiquidityResponse,
    PositionSizeRequest,
    PositionSizeResponse,
    RatesCreditFxResponse,
    SnapshotEnvelopeResponse,
    SnapshotListResponse,
    SnapshotSummaryItem,
)
from src.mcp_server.server import resolve_criticality_target
from src.reasoning.debate_workflow import (
    render_macro_briefing_markdown,
    run_macro_debate_workflow,
)

router = APIRouter(prefix="/api/v1", tags=["macroflow-readonly"])
RuntimeDep = Annotated[ApiRuntime, Depends(get_runtime)]


def _no_snapshot_warning(endpoint_name: str) -> DataFreshnessWarning:
    return DataFreshnessWarning(
        code="NO_PERSISTED_SNAPSHOT",
        series_id=None,
        severity="DEGRADED",
        message=(
            f"No persisted facts_snapshots row found when serving {endpoint_name}; "
            "no implicit snapshot build or write was triggered."
        ),
    )


def _extract_cv_decisions(payload: FactsPayload) -> dict[str, CrossValidationDecision]:
    if payload.risk_controls is None:
        return {}
    return dict(payload.risk_controls.cross_validation_decisions)


def _build_kill_switch_layer_contexts(
    payload: FactsPayload | None,
) -> list[KillSwitchLayerContext]:
    if payload is None:
        return [
            KillSwitchLayerContext(
                layer="POLICY_BACKSTOP",
                title="央行 / 政策兜底信号",
                description="监测央行流动性工具干预、SRF 异常启用或政策语调转向兜底。",
                live_signal_active=False,
                current_metric_summary="暂无快照",
            ),
            KillSwitchLayerContext(
                layer="PLUMBING_NORMALIZATION_5D",
                title="5 日货币市场管道修复",
                description="核验 SOFR/IORB 贴顶回落、GCF-TGCR 收敛及 SRF 取用量归零。",
                live_signal_active=False,
                current_metric_summary="暂无快照",
            ),
            KillSwitchLayerContext(
                layer="CROWDING_WASHOUT_OR_NEG_BUBBLE",
                title="拥挤度出清 / 负泡沫极值",
                description="检测 CFTC 杠杆基金极端拥挤出清或 LPPLS 负泡沫置信度突破。",
                live_signal_active=False,
                current_metric_summary="暂无快照",
            ),
            KillSwitchLayerContext(
                layer="REAL_RATE_CREDIT_DIVERGENCE",
                title="实际利率与信用利差背离",
                description="跟踪隐含 10Y 实际利率与 EBP / HY OAS 是否持续背离。",
                live_signal_active=False,
                current_metric_summary="暂无快照",
            ),
        ]

    lp = payload.liquidity_plumbing
    rc = payload.rates_credit
    pf = payload.positioning_flows
    assets = payload.criticality.assets

    srf_bn = (lp.srf_20d_max_usd_m / 1000.0) if lp.srf_20d_max_usd_m is not None else None
    plumbing_normal = (
        payload.plumbing_status == "GREEN"
        and not lp.srf_pressure_triggered
        and lp.repo_dispersion_regime == "NORMAL"
    )
    neg_bubble_assets = [
        k for k, d in assets.items() if d.lppls_neg_alert_confirmed or (d.lppls_neg_ci or 0.0) >= 0.35
    ]
    cftc_extremes = [
        k
        for k, c in pf.cftc_crowding.items()
        if c.lev_money_percentile is not None and (c.lev_money_percentile <= 10.0 or c.lev_money_percentile >= 90.0)
    ]

    return [
        KillSwitchLayerContext(
            layer="POLICY_BACKSTOP",
            title="央行 / 政策兜底信号",
            description="监测 SRF 大额取用（> $10B 属管道压力信号，严禁误读为宽松利好）及流动性缓冲状态。",
            live_signal_active=bool(lp.srf_pressure_triggered or lp.buffer_exhaustion_warning),
            current_metric_summary=(
                f"SRF 20D 峰值: {f'${srf_bn:.2f}B' if srf_bn is not None else '—'} | "
                f"ON RRP 占比: {f'{lp.on_rrp_ratio * 100:.2f}%' if lp.on_rrp_ratio is not None else '—'}"
            ),
        ),
        KillSwitchLayerContext(
            layer="PLUMBING_NORMALIZATION_5D",
            title="5 日货币市场管道修复",
            description="核验管道状态灯回归 GREEN、Repo 分层利差回归 NORMAL 且无 SRF 压力。",
            live_signal_active=plumbing_normal,
            current_metric_summary=(
                f"管道: {payload.plumbing_status} | "
                f"SOFR-IORB: {f'{lp.sofr_iorb_spread_bps:+.2f} bps' if lp.sofr_iorb_spread_bps is not None else '—'} | "
                f"Repo: {lp.repo_dispersion_regime}"
            ),
        ),
        KillSwitchLayerContext(
            layer="CROWDING_WASHOUT_OR_NEG_BUBBLE",
            title="拥挤度出清 / 负泡沫极值",
            description="检测负泡沫置信指标 ≥ 35% 或 CFTC TFF 杠杆基金 3Y 分位触及 ≤10% / ≥90% 极值。",
            live_signal_active=bool(neg_bubble_assets or cftc_extremes),
            current_metric_summary=(
                f"负泡沫告警: {', '.join(neg_bubble_assets) if neg_bubble_assets else '无'} | "
                f"CFTC 极值: {', '.join(cftc_extremes) if cftc_extremes else '无'}"
            ),
        ),
        KillSwitchLayerContext(
            layer="REAL_RATE_CREDIT_DIVERGENCE",
            title="实际利率与信用利差背离",
            description="跟踪隐含 10Y 实际利率与 Fed EBP / HY OAS 信用利差背离标志。",
            live_signal_active=bool(rc.credit_divergence_flag),
            current_metric_summary=(
                f"背离标志: {'触发' if rc.credit_divergence_flag else '未触发'} | "
                f"EBP: {f'{rc.ebp_bps:.1f} bps' if rc.ebp_bps is not None else '—'} | "
                f"HY OAS: {f'{rc.hy_oas_bps:.1f} bps' if rc.hy_oas_bps is not None else '—'}"
            ),
        ),
    ]


def _build_rho_curve(
    *,
    target_vol: float,
    eq_vol: float,
    bd_vol: float,
    rho_old: float,
    vol_multiplier: float,
    rp_pool_bn: float,
) -> list[DeleveragingCurvePoint]:
    before = compute_risk_parity_leverage(target_vol, eq_vol, bd_vol, rho_old)
    points: list[DeleveragingCurvePoint] = []
    # Sample -0.60 .. +0.80 in 0.05 increments (29 points) for smooth client slider preview.
    for step in range(-12, 17):
        rho = round(step * 0.05, 2)
        after = compute_risk_parity_leverage(
            target_vol,
            eq_vol * vol_multiplier,
            bd_vol * vol_multiplier,
            rho,
        )
        lev_change_pct = (after.gross_leverage / before.gross_leverage - 1.0) * 100.0
        forced_pct = max(0.0, -lev_change_pct)
        supply_bn = round(rp_pool_bn * max(0.0, before.gross_leverage - after.gross_leverage), 4)
        points.append(
            DeleveragingCurvePoint(
                rho=rho,
                gross_leverage=round(after.gross_leverage, 6),
                forced_deleveraging_pct=round(forced_pct, 4),
                rp_estimated_supply_bn=supply_bn,
            )
        )
    return points


@router.get("/health", response_model=HealthResponse)
def get_health(runtime: RuntimeDep) -> HealthResponse:
    """Read-only health probe; opens and immediately closes a short-lived DB session."""
    with runtime.open_request_db() as db:
        rec = db.get_latest_facts_snapshot()
    return HealthResponse(
        status="ok",
        db_available=True,
        latest_snapshot_id=rec.snapshot_id if rec is not None else None,
        latest_as_of_timestamp=rec.as_of_timestamp if rec is not None else None,
    )


@router.get("/snapshot/latest", response_model=SnapshotEnvelopeResponse)
def get_latest_snapshot(
    runtime: RuntimeDep,
) -> SnapshotEnvelopeResponse:
    """Return latest immutable ``FactsPayload`` (zero DB writes)."""
    with runtime.open_request_db() as db:
        rec = db.get_latest_facts_snapshot()
    if rec is None:
        return SnapshotEnvelopeResponse(
            available=False,
            data_freshness_warnings=[_no_snapshot_warning("/api/v1/snapshot/latest")],
        )
    payload = FactsPayload.model_validate(rec.payload)
    return SnapshotEnvelopeResponse(
        available=True,
        snapshot_id=payload.snapshot_id,
        as_of_timestamp=payload.as_of_timestamp,
        snapshot=payload,
        data_freshness_warnings=payload.data_freshness_warnings,
    )


@router.get("/snapshots", response_model=SnapshotListResponse)
def list_snapshots(
    runtime: RuntimeDep,
    limit: Annotated[int, Query(ge=1, le=200)] = 30,
) -> SnapshotListResponse:
    """Return historical snapshot metadata summaries (zero DB writes)."""
    with runtime.open_request_db() as db:
        rows = db.list_facts_snapshots(limit=limit)
    items = [SnapshotSummaryItem.model_validate(row) for row in rows]
    return SnapshotListResponse(count=len(items), snapshots=items)


@router.get("/snapshots/{snapshot_id}", response_model=SnapshotEnvelopeResponse)
def get_snapshot_by_id(
    snapshot_id: str,
    runtime: RuntimeDep,
) -> SnapshotEnvelopeResponse:
    """Return one historical immutable snapshot by ID (zero DB writes)."""
    with runtime.open_request_db() as db:
        rec = db.get_facts_snapshot_by_id(snapshot_id)
    if rec is None:
        raise HTTPException(status_code=404, detail=f"Snapshot {snapshot_id!r} not found")
    payload = FactsPayload.model_validate(rec.payload)
    return SnapshotEnvelopeResponse(
        available=True,
        snapshot_id=payload.snapshot_id,
        as_of_timestamp=payload.as_of_timestamp,
        snapshot=payload,
        data_freshness_warnings=payload.data_freshness_warnings,
    )


@router.get("/plumbing/net-liquidity", response_model=PlumbingNetLiquidityResponse)
def get_plumbing_net_liquidity(
    runtime: RuntimeDep,
    limit: Annotated[int, Query(ge=1, le=1000)] = 260,
) -> PlumbingNetLiquidityResponse:
    """Return plumbing diagnostics and Wednesday-aligned net liquidity time series (zero DB writes)."""
    with runtime.open_request_db() as db:
        rec = db.get_latest_facts_snapshot()
    if rec is None:
        return PlumbingNetLiquidityResponse(
            available=False,
            data_freshness_warnings=[_no_snapshot_warning("/api/v1/plumbing/net-liquidity")],
        )
    payload = FactsPayload.model_validate(rec.payload)
    history = payload.liquidity_plumbing.net_liquidity_history[-limit:]
    return PlumbingNetLiquidityResponse(
        available=True,
        snapshot_id=payload.snapshot_id,
        as_of_timestamp=payload.as_of_timestamp,
        plumbing_status=payload.plumbing_status,
        liquidity_plumbing=payload.liquidity_plumbing,
        net_liquidity_history=history,
        data_freshness_warnings=payload.liquidity_plumbing.warnings,
    )


@router.get("/rates-credit", response_model=RatesCreditFxResponse)
def get_rates_credit(
    runtime: RuntimeDep,
) -> RatesCreditFxResponse:
    """Return rates, curve quadrants, auctions, credit divergence, and FX basis (zero DB writes)."""
    with runtime.open_request_db() as db:
        rec = db.get_latest_facts_snapshot()
    if rec is None:
        return RatesCreditFxResponse(
            available=False,
            data_freshness_warnings=[_no_snapshot_warning("/api/v1/rates-credit")],
        )
    payload = FactsPayload.model_validate(rec.payload)
    combined_warnings = [*payload.rates_credit.warnings, *payload.fx_offshore.warnings]
    return RatesCreditFxResponse(
        available=True,
        snapshot_id=payload.snapshot_id,
        as_of_timestamp=payload.as_of_timestamp,
        rates_credit=payload.rates_credit,
        fx_offshore=payload.fx_offshore,
        data_freshness_warnings=combined_warnings,
    )


@router.get("/criticality", response_model=CriticalityOverviewResponse)
def get_criticality_overview(
    runtime: RuntimeDep,
) -> CriticalityOverviewResponse:
    """Return 4+1 dual-track BSADF/LPPLS criticality summary (zero DB writes)."""
    with runtime.open_request_db() as db:
        rec = db.get_latest_facts_snapshot()
    if rec is None:
        return CriticalityOverviewResponse(
            available=False,
            data_freshness_warnings=[_no_snapshot_warning("/api/v1/criticality")],
        )
    payload = FactsPayload.model_validate(rec.payload)
    return CriticalityOverviewResponse(
        available=True,
        snapshot_id=payload.snapshot_id,
        as_of_timestamp=payload.as_of_timestamp,
        criticality=payload.criticality,
        cross_validation_tags=dict(payload.cross_validation_tags),
        cross_validation_decisions=_extract_cv_decisions(payload),
        data_freshness_warnings=payload.criticality.warnings,
    )


@router.get("/criticality/{asset_key}/history", response_model=CriticalityHistoryResponse)
def get_criticality_history(
    asset_key: str,
    runtime: RuntimeDep,
    limit: Annotated[int, Query(ge=1, le=365)] = 90,
) -> CriticalityHistoryResponse:
    """Read-only history lookup from ``criticality_signals`` (no online bootstrap)."""
    canonical_series_id, norm_asset_key, is_deanchor = resolve_criticality_target(asset_key)
    with runtime.open_request_db() as db:
        rec = db.get_latest_facts_snapshot()
        as_of_date = rec.as_of_timestamp.date() if rec is not None else datetime.now(UTC).date()
        history = db.query_criticality_history(
            canonical_series_id,
            as_of_date,
            lookback_rows=limit,
        )
    track_type = history[-1].track_type if history else (
        "MACRO_DEANCHOR_RATIO" if is_deanchor else "ASSET_PRICE"
    )
    return CriticalityHistoryResponse(
        asset_key=norm_asset_key,
        series_id=canonical_series_id,
        track_type=track_type,
        count=len(history),
        history=history,
    )


@router.get("/risk/kill-switches", response_model=KillSwitchesResponse)
def get_risk_kill_switches(
    runtime: RuntimeDep,
) -> KillSwitchesResponse:
    """Audited strictly read-only four-layer falsification evaluation (mutate_status=False)."""
    from src.mcp_server.server import MacroFlowReadOnlyService

    with runtime.open_request_db() as db:
        service = MacroFlowReadOnlyService(db_path=runtime.db_path, db=db)
        envelope = service.get_risk_kill_switches()
        rec = db.get_latest_facts_snapshot()
    payload = FactsPayload.model_validate(rec.payload) if rec is not None else None
    data = envelope.data
    return KillSwitchesResponse(
        trace_id=envelope.trace_id,
        response_hash=envelope.response_hash,
        available=bool(data.get("available", False)),
        snapshot_id=envelope.snapshot_id,
        as_of_timestamp=envelope.as_of_timestamp,
        any_kill_switch_triggered=bool(data.get("any_kill_switch_triggered", False)),
        active_thesis_evaluations=data.get("active_thesis_evaluations", []),
        cross_validation_decisions=data.get("cross_validation_decisions", {}),
        layer_contexts=_build_kill_switch_layer_contexts(payload),
        data_freshness_warnings=envelope.data_freshness_warnings,
    )


@router.post("/simulate/deleveraging", response_model=DeleveragingSimulationResponse)
def simulate_deleveraging(
    body: DeleveragingSimulationRequest,
    runtime: RuntimeDep,
) -> DeleveragingSimulationResponse:
    """Audited read-only systematic deleveraging shock simulator + rho preview curve."""
    envelope = runtime.run_audited_service(
        lambda svc: svc.simulate_deleveraging_shock(
            rho_new=body.rho_new,
            vol_multiplier=body.vol_multiplier,
            rp_pool_bn=body.rp_pool_bn,
            vc_pool_bn=body.vc_pool_bn,
            target_vol=body.target_vol,
            equity_vol=body.equity_vol,
            bond_vol=body.bond_vol,
            rho_old=body.rho_old,
        )
    )
    baseline = envelope.data["baseline_inputs"]
    rho_curve = _build_rho_curve(
        target_vol=float(baseline["target_vol"]),
        eq_vol=float(baseline["equity_vol"]),
        bd_vol=float(baseline["bond_vol"]),
        rho_old=float(baseline["rho_old"]),
        vol_multiplier=float(baseline["vol_multiplier"]),
        rp_pool_bn=float(body.rp_pool_bn),
    )
    return DeleveragingSimulationResponse(
        trace_id=envelope.trace_id,
        response_hash=envelope.response_hash,
        snapshot_id=envelope.snapshot_id,
        as_of_timestamp=envelope.as_of_timestamp,
        result=envelope.data,
        rho_curve=rho_curve,
        data_freshness_warnings=envelope.data_freshness_warnings,
    )


@router.post("/simulate/position-size", response_model=PositionSizeResponse)
def simulate_position_size(
    body: PositionSizeRequest,
    runtime: RuntimeDep,
) -> PositionSizeResponse:
    """Audited read-only volatility-scaled position sizing calculator."""
    envelope = runtime.run_audited_service(
        lambda svc: svc.calculate_position_size(
            equity=body.equity,
            max_risk_pct=body.max_risk_pct,
            horizon_vol=body.horizon_vol,
            k_sigma=body.k_sigma,
            direction=body.direction,
            cross_validation_tag=body.cross_validation_tag,
            asset_key=body.asset_key,
        )
    )
    return PositionSizeResponse(
        trace_id=envelope.trace_id,
        response_hash=envelope.response_hash,
        snapshot_id=envelope.snapshot_id,
        as_of_timestamp=envelope.as_of_timestamp,
        result=envelope.data,  # type: ignore[arg-type]
        data_freshness_warnings=envelope.data_freshness_warnings,
    )


def _execute_and_cache_debate(
    *,
    runtime: ApiRuntime,
    facts: FactsPayload,
    provider: DebateProviderLiteral,
    include_markdown: bool,
) -> DebateBriefingResponse:
    llm_client = runtime.resolve_llm_client(provider)
    # Hard-locked server-side: strict_block=True can NEVER be disabled by callers.
    report = run_macro_debate_workflow(facts, llm_client, strict_block=True)
    if not report.consistency_audit.passed:
        report = report.model_copy(
            update={"judge_verdict": None, "verdict_approved_for_display": False}
        )
    markdown = render_macro_briefing_markdown(facts, report) if include_markdown else None
    runtime.put_cached_debate(facts.snapshot_id, provider, report, markdown)
    return DebateBriefingResponse(
        available=True,
        provider=provider,
        cached=False,
        snapshot_id=facts.snapshot_id,
        as_of_timestamp=facts.as_of_timestamp,
        report=report,
        markdown=markdown,
        data_freshness_warnings=facts.data_freshness_warnings,
    )


@router.get("/debate/latest", response_model=DebateBriefingResponse)
def get_latest_debate(
    runtime: RuntimeDep,
    provider: Annotated[DebateProviderLiteral, Query()] = "mock",
    snapshot_id: Annotated[str | None, Query()] = None,
    include_markdown: Annotated[bool, Query()] = True,
) -> DebateBriefingResponse:
    """Return cached adversarial debate briefing (auto-computes ``mock`` in-memory only)."""
    with runtime.open_request_db() as db:
        rec = (
            db.get_facts_snapshot_by_id(snapshot_id)
            if snapshot_id is not None
            else db.get_latest_facts_snapshot()
        )
    if rec is None:
        return DebateBriefingResponse(
            available=False,
            provider=provider,
            data_freshness_warnings=[_no_snapshot_warning("/api/v1/debate/latest")],
        )

    facts = FactsPayload.model_validate(rec.payload)
    cached = runtime.get_cached_debate(facts.snapshot_id, provider)
    if cached is not None:
        report, markdown = cached
        return DebateBriefingResponse(
            available=True,
            provider=provider,
            cached=True,
            snapshot_id=facts.snapshot_id,
            as_of_timestamp=facts.as_of_timestamp,
            report=report,
            markdown=markdown if include_markdown else None,
            data_freshness_warnings=facts.data_freshness_warnings,
        )

    if provider == "mock":
        return _execute_and_cache_debate(
            runtime=runtime,
            facts=facts,
            provider="mock",
            include_markdown=include_markdown,
        )

    return DebateBriefingResponse(
        available=False,
        provider=provider,
        cached=False,
        snapshot_id=facts.snapshot_id,
        as_of_timestamp=facts.as_of_timestamp,
        data_freshness_warnings=facts.data_freshness_warnings,
    )


@router.post("/debate/run", response_model=DebateBriefingResponse)
def run_debate(
    body: DebateRunRequest,
    runtime: RuntimeDep,
) -> DebateBriefingResponse:
    """On-demand adversarial macro debate run (default ``mock``, ``strict_block=True`` hard-locked)."""
    with runtime.open_request_db() as db:
        rec = (
            db.get_facts_snapshot_by_id(body.snapshot_id)
            if body.snapshot_id is not None
            else db.get_latest_facts_snapshot()
        )
    if rec is None:
        if body.snapshot_id is not None:
            raise HTTPException(status_code=404, detail=f"Snapshot {body.snapshot_id!r} not found")
        return DebateBriefingResponse(
            available=False,
            provider=body.provider,
            data_freshness_warnings=[_no_snapshot_warning("/api/v1/debate/run")],
        )

    facts = FactsPayload.model_validate(rec.payload)
    return _execute_and_cache_debate(
        runtime=runtime,
        facts=facts,
        provider=body.provider,
        include_markdown=body.include_markdown,
    )
