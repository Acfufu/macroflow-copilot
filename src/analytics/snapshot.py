"""Deterministic facts_payload snapshot builder and DuckDB persistence."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from src.analytics.bubble_criticality import evaluate_criticality_suite
from src.analytics.fx_offshore import evaluate_fx_offshore
from src.analytics.liquidity_plumbing import evaluate_liquidity_plumbing
from src.analytics.models import (
    CriticalitySignalDetail,
    CrossValidationTagLiteral,
    DataFreshnessWarning,
    FactsPayload,
    RegimeProxyBlock,
)
from src.analytics.positioning_flows import evaluate_positioning_flows
from src.analytics.rates_credit import evaluate_rates_credit
from src.ingestion.adapters.futures_provider import FuturesQuoteProvider
from src.storage.db import MacroFlowDB
from src.storage.models import FactsSnapshotRecord, PlumbingStatusLiteral, ensure_utc_timestamp

_PLUMBING_TO_REGIME_PROXY: dict[PlumbingStatusLiteral, tuple[str, dict[str, float]]] = {
    "GREEN": ("CALM", {"calm": 0.80, "friction": 0.15, "deleveraging": 0.05}),
    "AMBER": ("FRICTION", {"calm": 0.15, "friction": 0.70, "deleveraging": 0.15}),
    "RED": ("DELEVERAGING", {"calm": 0.05, "friction": 0.20, "deleveraging": 0.75}),
}


def _classify_cross_validation_tag(
    detail: CriticalitySignalDetail,
    plumbing_status: PlumbingStatusLiteral,
    positive_corr_crowded: bool,
    basis_stable: bool,
    deanchor_explosive: bool,
) -> CrossValidationTagLiteral:
    """Apply AGENTS.md §4.4 dual-track & macro-plumbing cross-validation gate."""
    pos_alarm = detail.lppls_alert_confirmed and detail.bsadf_regime in {
        "EXPLOSIVE_95",
        "EXPLOSIVE_99",
    }
    neg_alarm = detail.lppls_neg_alert_confirmed

    if pos_alarm:
        if plumbing_status in {"AMBER", "RED"} or positive_corr_crowded:
            return "HIGH_FRAGILITY_PHASE_TRANSITION"
        if plumbing_status == "GREEN" and basis_stable and not deanchor_explosive:
            return "LIQUIDITY_DRIVEN_MELTUP"
        return "HIGH_FRAGILITY_PHASE_TRANSITION"

    if neg_alarm and plumbing_status in {"AMBER", "RED"}:
        return "FORCED_LIQUIDATION_EXHAUSTION"

    return "ORDERLY_REPRICING"


def _make_snapshot_id(as_of_utc: datetime, assets: Sequence[str]) -> str:
    stamp = as_of_utc.strftime("%Y%m%dT%H%M%SZ")
    digest = hashlib.sha256(",".join(sorted(assets)).encode("utf-8")).hexdigest()[:8]
    return f"snap_{stamp}_{digest}"


def build_facts_payload(
    db: MacroFlowDB,
    as_of_timestamp: datetime,
    *,
    futures_provider: FuturesQuoteProvider | None = None,
    assets: Sequence[str] = ("QQQ", "GOLD", "US10Y", "BTC"),
    persist: bool = True,
    export_json_path: Path | None = None,
) -> FactsPayload:
    """Build an immutable deterministic ``facts_payload`` strictly point-in-time."""
    as_of_utc = ensure_utc_timestamp(as_of_timestamp)

    plumbing = evaluate_liquidity_plumbing(db, as_of_utc)
    rates = evaluate_rates_credit(db, as_of_utc)
    fx = evaluate_fx_offshore(db, as_of_utc, futures_provider=futures_provider)
    positioning = evaluate_positioning_flows(db, as_of_utc)
    criticality = evaluate_criticality_suite(
        db, as_of_utc, assets=tuple(assets), persist=persist
    )

    # Phase 2 regime proxy mapped deterministically from plumbing_status (Phase 3 replaces with HMM)
    regime_state, regime_probs = _PLUMBING_TO_REGIME_PROXY[plumbing.plumbing_status]
    regime_block = RegimeProxyBlock(
        regime_state=regime_state,  # type: ignore[arg-type]
        regime_probs=regime_probs,
        source="PHASE2_PLUMBING_PROXY_PENDING_HMM",
    )

    positive_corr_crowded = (
        positioning.spy_tlt_corr_60d is not None and positioning.spy_tlt_corr_60d > 0.25
    )
    basis_stable = bool(fx.triple_selloff.basis_stable) if fx.triple_selloff.basis_stable is not None else True
    deanchor_detail = criticality.macro_deanchor.get("QQQ_VS_REAL10Y")
    deanchor_explosive = (
        deanchor_detail is not None
        and deanchor_detail.bsadf_regime in {"EXPLOSIVE_95", "EXPLOSIVE_99"}
    )

    cross_tags: dict[str, CrossValidationTagLiteral] = {
        key: _classify_cross_validation_tag(
            detail=detail,
            plumbing_status=plumbing.plumbing_status,
            positive_corr_crowded=positive_corr_crowded,
            basis_stable=basis_stable,
            deanchor_explosive=deanchor_explosive,
        )
        for key, detail in criticality.assets.items()
    }

    all_warnings: list[DataFreshnessWarning] = [
        *plumbing.warnings,
        *rates.warnings,
        *fx.warnings,
        *positioning.warnings,
        *criticality.warnings,
    ]

    snapshot_id = _make_snapshot_id(as_of_utc, assets)
    payload = FactsPayload(
        snapshot_id=snapshot_id,
        as_of_timestamp=as_of_utc,
        plumbing_status=plumbing.plumbing_status,
        regime=regime_block,
        cross_validation_tags=cross_tags,
        liquidity_plumbing=plumbing,
        rates_credit=rates,
        fx_offshore=fx,
        positioning_flows=positioning,
        criticality=criticality,
        data_freshness_warnings=all_warnings,
        metadata={
            "schema_version": "phase2_v1",
            "assets": list(assets),
            "regime_proxy_note": (
                "Deterministic plumbing_status proxy pending Phase 3 three-state HMM."
            ),
        },
    )

    if persist:
        db.upsert_facts_snapshot(
            FactsSnapshotRecord(
                snapshot_id=payload.snapshot_id,
                as_of_timestamp=payload.as_of_timestamp,
                regime_state=payload.regime.regime_state,
                regime_probs=payload.regime.regime_probs,
                plumbing_status=payload.plumbing_status,
                payload=payload.model_dump(mode="json"),
            )
        )

    if export_json_path is not None:
        export_json_path.parent.mkdir(parents=True, exist_ok=True)
        export_json_path.write_text(
            json.dumps(payload.model_dump(mode="json"), indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    return payload
