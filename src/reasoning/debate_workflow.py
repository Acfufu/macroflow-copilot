"""Sequential 3-node adversarial macro debate workflow with deterministic fact verification.

Pipeline (all nodes consume the exact same immutable ``FactsPayload``):
1. Bull Liquidity Analyst
2. Bear Balance-Sheet Auditor
3. Risk Judge (convex expression ideas + weekly watch redlines)
4. Deterministic Python Consistency & Anti-Hallucination Validator (hard gate)

Human-in-the-loop mandatory: advisory output only, zero execution routing.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from src.analytics.models import CrossValidationTagLiteral, FactsPayload
from src.reasoning.llm_client import BaseLLMClient, create_llm_client
from src.reasoning.policy_scorer import PolicyScoreResult
from src.storage.db import MacroFlowDB

DebateRoleLiteral = Literal["BULL_LIQUIDITY_ANALYST", "BEAR_BALANCE_SHEET_AUDITOR"]
ConvexStructureLiteral = Literal[
    "CALL_OPTION_REPLACEMENT",
    "CONVEX_PUT_SPREAD_HEDGE",
    "STAGED_ASYMMETRIC_REBOUND",
    "DURATION_CURVE_EXPRESSION",
    "CASH_OR_WAIT",
]
ViolationCodeLiteral = Literal[
    "UNKNOWN_METRIC_KEY",
    "FABRICATED_MISSING_VALUE",
    "NUMERIC_MISMATCH",
    "UNBACKED_PROSE_CLAIM",
    "FORBIDDEN_TA_TERM",
    "RISK_POLICY_VIOLATION",
]
WorkflowStatusLiteral = Literal["APPROVED_FOR_HUMAN_REVIEW", "BLOCKED_HALLUCINATION_DETECTED"]

RegistryValue = float | str | bool | None

_TA_ENGLISH_RE = re.compile(
    r"\b(?:RSI|MACD|EMA|SMA|KDJ|VWAP|STOCH|OBV|ICHIMOKU|FIBONACCI)\b"
    r"|\b(?:bollinger\s+bands?|moving\s+average|head\s+and\s+shoulders|"
    r"support\s+level|resistance\s+level|golden\s+cross|death\s+cross|candlestick)\b",
    re.IGNORECASE,
)
_TA_CHINESE_RE = re.compile(
    r"(?:均线|[KkＫ]线|布林带|金叉|死叉|支撑位|阻力位|头肩顶|头肩底|双顶|双底)"
)

# Match criticality / probability keywords closely followed by a numeric claim.
_PROSE_CRITICALITY_CLAIM_RE = re.compile(
    r"(?P<label>"
    r"LPPLS(?:\s*(?:正泡沫|负泡沫|pos|neg)?\s*(?:置信度|置信指标|CI|概率))?"
    r"|BSADF(?:\s*(?:统计量|stat))?"
    r"|泡沫概率"
    r"|正泡沫(?:置信度|置信指标|概率)?"
    r"|负泡沫(?:置信度|置信指标|概率)?"
    r"|bubble\s+probability"
    r"|DELEVERAGING(?:\s*(?:prob|probability|概率))?"
    r"|FRICTION(?:\s*(?:prob|probability|概率))?"
    r"|CALM(?:\s*(?:prob|probability|概率))?"
    r")"
    r"[^.;。\n!?]{0,24}?"
    r"(?P<num>-?\d+(?:\.\d+)?)\s*(?P<pct>%|pct|percent)?",
    re.IGNORECASE,
)

_NAKED_SHORT_RE = re.compile(r"(?:naked\s+short|裸空|直接做空)", re.IGNORECASE)
_NAKED_SHORT_NEGATION_RE = re.compile(
    r"(?:forbid|forbids|forbidding|never|avoid|no|prohibit|prohibited|without|"
    r"严禁|禁止|不得|不要|避免|不宜|切勿|不能)",
    re.IGNORECASE,
)
_CHASE_HIGH_RE = re.compile(r"(?:chase\s+highs?|追高)", re.IGNORECASE)

_RATIO_LIKE_HINTS = ("prob", "_ci", "ratio", "vol", "corr", "confidence")


class MetricCitation(BaseModel):
    """Structured metric citation checked deterministically against ``ground_truth_registry``."""

    metric_key: str = Field(min_length=1)
    cited_value: float | str | bool
    unit: str | None = None


class DebateArgument(BaseModel):
    """Structured output from the Bull or Bear debate node."""

    role: DebateRoleLiteral
    thesis_summary: str = Field(min_length=1)
    key_points: list[str] = Field(default_factory=list)
    criticality_assessment: str = Field(min_length=1)
    rebuttal_points: list[str] = Field(default_factory=list)
    citations: list[MetricCitation] = Field(default_factory=list)


class ConvexExpressionIdea(BaseModel):
    """Non-executable structural convexity expression suggestion."""

    asset_or_theme: str = Field(min_length=1)
    structure_type: ConvexStructureLiteral
    rationale: str = Field(min_length=1)
    sizing_guardrail: str = Field(min_length=1)
    linked_cross_validation_tag: CrossValidationTagLiteral | None = None


class WatchRedline(BaseModel):
    """Verifiable macro watch level tied to deterministic facts or kill-switch layers."""

    metric_key: str = Field(min_length=1)
    current_value: float | str | bool | None = None
    trigger_condition: str = Field(min_length=1)
    linked_kill_switch_layer: str | None = None
    action_if_breached: str = Field(min_length=1)


class RiskJudgeVerdict(BaseModel):
    """Synthesis verdict produced by the Risk Judge node (always human-gated)."""

    executive_summary: str = Field(min_length=1)
    regime_and_plumbing_synthesis: str = Field(min_length=1)
    bull_points_validated: list[str] = Field(default_factory=list)
    bear_points_validated: list[str] = Field(default_factory=list)
    rejected_claims: list[str] = Field(default_factory=list)
    convex_expression_recommendations: list[ConvexExpressionIdea] = Field(default_factory=list)
    weekly_watch_redlines: list[WatchRedline] = Field(default_factory=list)
    citations: list[MetricCitation] = Field(default_factory=list)
    human_approval_required: Literal[True] = True


class HallucinationViolation(BaseModel):
    """Single violation detected by the deterministic post-debate consistency validator."""

    code: ViolationCodeLiteral
    severity: Literal["BLOCK", "WARNING"]
    node: str
    field: str
    detail: str


class ConsistencyAuditReport(BaseModel):
    """Outcome of the deterministic Python fact-consistency check."""

    passed: bool
    checked_citations_count: int
    facts_snapshot_id: str
    facts_sha256: str
    violations: list[HallucinationViolation] = Field(default_factory=list)


class DebateWorkflowReport(BaseModel):
    """Complete output of the 3-node adversarial debate workflow and hard gate."""

    status: WorkflowStatusLiteral
    verdict_approved_for_display: bool
    snapshot_id: str
    as_of_timestamp: datetime
    facts_sha256: str
    bull_argument: DebateArgument
    bear_argument: DebateArgument
    judge_verdict: RiskJudgeVerdict | None
    raw_judge_verdict: RiskJudgeVerdict
    consistency_audit: ConsistencyAuditReport
    policy_context: list[PolicyScoreResult] = Field(default_factory=list)
    human_approval_required: Literal[True] = True


def compute_facts_sha256(facts: FactsPayload) -> str:
    """Compute canonical SHA-256 fingerprint locking the immutable ``FactsPayload``."""
    serialized = json.dumps(
        facts.model_dump(mode="json"),
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(serialized.encode("utf-8")).hexdigest()


def extract_ground_truth_registry(
    facts: FactsPayload,
    *,
    policy_context: Sequence[PolicyScoreResult] = (),
) -> dict[str, RegistryValue]:
    """Flatten every citable deterministic metric from ``FactsPayload`` and ``policy_context``."""
    reg: dict[str, RegistryValue] = {
        "plumbing_status": facts.plumbing_status,
        "regime_state": facts.regime.regime_state,
        "raw_regime_state": facts.regime.raw_regime_state,
        "regime.source": facts.regime.source,
        "regime.pending_streak_days": float(facts.regime.pending_streak_days),
        "regime.training_window_obs": float(facts.regime.training_window_obs),
    }

    for state_key, prob in facts.regime.regime_probs.items():
        reg[f"regime_probs.{state_key}"] = float(prob)
        reg[f"regime_probs.{state_key.upper()}"] = float(prob)

    # Liquidity plumbing
    lp = facts.liquidity_plumbing
    net_liq = lp.latest_net_liquidity
    reg.update(
        {
            "liquidity_plumbing.net_liquidity_usd_m": net_liq.net_liquidity_usd_m if net_liq else None,
            "liquidity_plumbing.walcl_usd_m": net_liq.walcl_usd_m if net_liq else None,
            "liquidity_plumbing.wdtgal_usd_m": net_liq.wdtgal_usd_m if net_liq else None,
            "liquidity_plumbing.rrpontsyd_usd_m": net_liq.rrpontsyd_usd_m if net_liq else None,
            "liquidity_plumbing.delta_1w_usd_m": net_liq.delta_1w_usd_m if net_liq else None,
            "liquidity_plumbing.delta_4w_usd_m": net_liq.delta_4w_usd_m if net_liq else None,
            "liquidity_plumbing.delta_13w_usd_m": net_liq.delta_13w_usd_m if net_liq else None,
            "liquidity_plumbing.wresbal_usd_m": lp.wresbal_usd_m,
            "liquidity_plumbing.on_rrp_usd_m": lp.on_rrp_usd_m,
            "liquidity_plumbing.on_rrp_ratio": lp.on_rrp_ratio,
            "liquidity_plumbing.buffer_exhaustion_warning": lp.buffer_exhaustion_warning,
            "liquidity_plumbing.sofr_pct": lp.sofr_pct,
            "liquidity_plumbing.effr_pct": lp.effr_pct,
            "liquidity_plumbing.tgcr_pct": lp.tgcr_pct,
            "liquidity_plumbing.iorb_pct": lp.iorb_pct,
            "liquidity_plumbing.sofr_iorb_spread_bps": lp.sofr_iorb_spread_bps,
            "liquidity_plumbing.effr_iorb_spread_bps": lp.effr_iorb_spread_bps,
            "liquidity_plumbing.sofr_tail_dispersion_bps": lp.sofr_tail_dispersion_bps,
            "liquidity_plumbing.gcf_tgcr_spread_bps": lp.gcf_tgcr_spread_bps,
            "liquidity_plumbing.repo_dispersion_regime": lp.repo_dispersion_regime,
            "liquidity_plumbing.srf_20d_max_usd_m": lp.srf_20d_max_usd_m,
            "liquidity_plumbing.srf_pressure_triggered": lp.srf_pressure_triggered,
            "liquidity_plumbing.ofr_fsi_latest": lp.ofr_fsi_latest,
            "liquidity_plumbing.ofr_fsi_funding_latest": lp.ofr_fsi_funding_latest,
            "liquidity_plumbing.rde_value": lp.rde_value,
            "liquidity_plumbing.rde_status": lp.rde_status,
        }
    )

    # Rates & credit
    rc = facts.rates_credit
    reg.update(
        {
            "rates_credit.dgs10_pct": rc.dgs10_pct,
            "rates_credit.dgs2_pct": rc.dgs2_pct,
            "rates_credit.t10yie_pct": rc.t10yie_pct,
            "rates_credit.implied_real_10y_pct": rc.implied_real_10y_pct,
            "rates_credit.curve_2s10s_bps": rc.curve_2s10s_bps,
            "rates_credit.acm_tp10_bps": rc.acm_tp10_bps,
            "rates_credit.acm_rny10_pct": rc.acm_rny10_pct,
            "rates_credit.quadrant_5d": rc.quadrant_5d.quadrant,
            "rates_credit.quadrant_20d": rc.quadrant_20d.quadrant,
            "rates_credit.ebp_bps": rc.ebp_bps,
            "rates_credit.ebp_delta_bps": rc.ebp_delta_bps,
            "rates_credit.hy_oas_bps": rc.hy_oas_bps,
            "rates_credit.hy_oas_delta_bps": rc.hy_oas_delta_bps,
            "rates_credit.credit_divergence_flag": rc.credit_divergence_flag,
        }
    )

    # FX & offshore
    fx = facts.fx_offshore
    reg.update(
        {
            "fx_offshore.basis_bps": fx.basis.basis_bps if fx.basis else None,
            "fx_offshore.implied_eur_rate": fx.basis.implied_eur_rate if fx.basis else None,
            "fx_offshore.dtwexbgs_latest": fx.dtwexbgs_latest,
            "fx_offshore.dtwexbgs_delta_5d_pct": fx.dtwexbgs_delta_5d_pct,
            "fx_offshore.dtwexbgs_delta_20d_pct": fx.dtwexbgs_delta_20d_pct,
            "fx_offshore.triple_selloff_tag": fx.triple_selloff.tag,
            "fx_offshore.triple_selloff_active": fx.triple_selloff.active,
        }
    )

    # Positioning & flows
    pf = facts.positioning_flows
    reg.update(
        {
            "positioning_flows.spy_realized_vol_60d": pf.spy_realized_vol_60d,
            "positioning_flows.tlt_realized_vol_60d": pf.tlt_realized_vol_60d,
            "positioning_flows.spy_tlt_corr_60d": pf.spy_tlt_corr_60d,
            "positioning_flows.risk_parity_gross_leverage": (
                pf.current_risk_parity.gross_leverage if pf.current_risk_parity else None
            ),
            "positioning_flows.vol_control_leverage": pf.vol_control_leverage,
            "positioning_flows.month_end_rebalance_direction": (
                pf.month_end_rebalance.direction if pf.month_end_rebalance else None
            ),
            "positioning_flows.month_end_rebalance_active": (
                pf.month_end_rebalance.active if pf.month_end_rebalance else None
            ),
        }
    )
    for c_key, c_info in pf.cftc_crowding.items():
        reg[f"cftc.{c_key}.lev_money_percentile"] = c_info.lev_money_percentile
        reg[f"cftc.{c_key}.lev_money_delta_1w"] = c_info.lev_money_delta_1w
        reg[f"cftc.{c_key}.asset_mgr_percentile"] = c_info.asset_mgr_percentile
        reg[f"cftc.{c_key}.asset_mgr_delta_1w"] = c_info.asset_mgr_delta_1w

    # Criticality dual track
    for asset_key, detail in facts.criticality.assets.items():
        prefix = f"criticality.{asset_key}"
        reg[f"{prefix}.bsadf_stat"] = detail.bsadf_stat
        reg[f"{prefix}.bsadf_cv95"] = detail.bsadf_cv95
        reg[f"{prefix}.bsadf_cv99"] = detail.bsadf_cv99
        reg[f"{prefix}.bsadf_regime"] = detail.bsadf_regime
        reg[f"{prefix}.lppls_pos_ci"] = detail.lppls_pos_ci
        reg[f"{prefix}.lppls_neg_ci"] = detail.lppls_neg_ci
        reg[f"{prefix}.lppls_tc_median_days"] = detail.lppls_tc_median_days
        reg[f"{prefix}.ci_persistence_count_5d"] = float(detail.ci_persistence_count_5d)
        reg[f"{prefix}.lppls_alert_confirmed"] = detail.lppls_alert_confirmed
        reg[f"{prefix}.lppls_neg_alert_confirmed"] = detail.lppls_neg_alert_confirmed

    for de_key, detail in facts.criticality.macro_deanchor.items():
        prefix = f"deanchor.{de_key}"
        reg[f"{prefix}.bsadf_stat"] = detail.bsadf_stat
        reg[f"{prefix}.bsadf_cv95"] = detail.bsadf_cv95
        reg[f"{prefix}.bsadf_cv99"] = detail.bsadf_cv99
        reg[f"{prefix}.bsadf_regime"] = detail.bsadf_regime
        reg[f"{prefix}.lppls_pos_ci"] = detail.lppls_pos_ci
        reg[f"{prefix}.lppls_neg_ci"] = detail.lppls_neg_ci

    # Cross-validation tags & risk controls
    for asset_key, tag in facts.cross_validation_tags.items():
        reg[f"cross_validation_tag.{asset_key}"] = tag

    if facts.risk_controls is not None:
        reg["risk_controls.any_kill_switch_triggered"] = (
            facts.risk_controls.any_kill_switch_triggered
        )
        for asset_key, dec in facts.risk_controls.cross_validation_decisions.items():
            reg[f"risk_controls.{asset_key}.linear_long_cap_multiplier"] = (
                dec.linear_long_cap_multiplier
            )
            reg[f"risk_controls.{asset_key}.forbid_naked_short"] = dec.forbid_naked_short
            reg[f"risk_controls.{asset_key}.forbid_chasing_highs"] = dec.forbid_chasing_highs
    else:
        reg["risk_controls.any_kill_switch_triggered"] = False

    # Requirement #5: Allowlist policy_context hawk_dove_score, tier, confidence, backstop signal
    for idx, p in enumerate(policy_context):
        for prefix in (f"policy.{p.source}", f"policy.{idx}.{p.source}"):
            reg[f"{prefix}.hawk_dove_score"] = float(p.hawk_dove_score)
            reg[f"{prefix}.tier"] = p.tier
            reg[f"{prefix}.confidence"] = float(p.confidence)
            reg[f"{prefix}.policy_backstop_signal"] = bool(p.policy_backstop_signal)

    return reg


def _is_ratio_like(metric_key: str, unit: str | None) -> bool:
    key_l = metric_key.lower()
    if unit and unit.strip() in {"%", "pct", "percent"}:
        return True
    return any(tok in key_l for tok in _RATIO_LIKE_HINTS)


def numbers_equivalent(
    cited: float,
    truth: float,
    *,
    unit: str | None = None,
    metric_key: str = "",
) -> bool:
    """Compare cited vs. truth numbers with decimal <-> percent equivalence (e.g. 0.831 <-> 83.1%)."""
    if not (math.isfinite(cited) and math.isfinite(truth)):
        return False

    # 1. Direct equivalence
    abs_tol = 0.005 if abs(truth) <= 1.5 and _is_ratio_like(metric_key, unit) else 0.02
    if math.isclose(cited, truth, rel_tol=0.005, abs_tol=abs_tol):
        return True

    # 2. Decimal truth (e.g. 0.831) vs percent cited (e.g. 83.1 or 83.1%)
    allow_scale = (unit is not None and unit.strip() in {"%", "pct", "percent"}) or _is_ratio_like(
        metric_key, unit
    ) or (0.0 <= abs(truth) <= 1.0)
    if allow_scale:
        if math.isclose(cited, truth * 100.0, rel_tol=0.005, abs_tol=0.5):
            return True
        if math.isclose(cited * 100.0, truth, rel_tol=0.005, abs_tol=0.5):
            return True

    return False


def _collect_numeric_truths(registry: dict[str, RegistryValue]) -> list[tuple[str, float]]:
    return [
        (k, float(v))
        for k, v in registry.items()
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(float(v))
    ]


def _scan_text_for_ta_terms(node_name: str, field_name: str, text: str) -> list[HallucinationViolation]:
    violations: list[HallucinationViolation] = []
    en_hit = _TA_ENGLISH_RE.search(text)
    if en_hit:
        violations.append(
            HallucinationViolation(
                code="FORBIDDEN_TA_TERM",
                severity="BLOCK",
                node=node_name,
                field=field_name,
                detail=f"Forbidden technical analysis term detected: {en_hit.group(0)!r}",
            )
        )
    zh_hit = _TA_CHINESE_RE.search(text)
    if zh_hit:
        violations.append(
            HallucinationViolation(
                code="FORBIDDEN_TA_TERM",
                severity="BLOCK",
                node=node_name,
                field=field_name,
                detail=f"Forbidden technical analysis term detected: {zh_hit.group(0)!r}",
            )
        )
    return violations


def _scan_prose_criticality_claims(
    node_name: str,
    field_name: str,
    text: str,
    numeric_truths: list[tuple[str, float]],
) -> list[HallucinationViolation]:
    """Flag numeric probability/CI/BSADF claims in prose that match zero ground-truth values."""
    violations: list[HallucinationViolation] = []
    for match in _PROSE_CRITICALITY_CLAIM_RE.finditer(text):
        label = match.group("label").strip()
        num_str = match.group("num")
        unit = "%" if match.group("pct") else None
        try:
            claimed = float(num_str)
        except ValueError:
            continue

        matched = any(
            numbers_equivalent(claimed, truth, unit=unit, metric_key=key)
            for key, truth in numeric_truths
        )
        if not matched:
            violations.append(
                HallucinationViolation(
                    code="UNBACKED_PROSE_CLAIM",
                    severity="BLOCK",
                    node=node_name,
                    field=field_name,
                    detail=(
                        f"Unbacked numeric claim {match.group(0)!r} ({label} -> {num_str}{unit or ''}) "
                        "does not match any value in facts_payload or policy_context."
                    ),
                )
            )
    return violations


def _check_citations(
    node_name: str,
    citations: Sequence[MetricCitation],
    registry: dict[str, RegistryValue],
) -> list[HallucinationViolation]:
    violations: list[HallucinationViolation] = []
    for idx, cit in enumerate(citations):
        field = f"citations[{idx}]({cit.metric_key})"
        if cit.metric_key not in registry:
            violations.append(
                HallucinationViolation(
                    code="UNKNOWN_METRIC_KEY",
                    severity="BLOCK",
                    node=node_name,
                    field=field,
                    detail=f"Unknown metric key {cit.metric_key!r} not in ground_truth_registry.",
                )
            )
            continue

        truth = registry[cit.metric_key]
        if truth is None:
            violations.append(
                HallucinationViolation(
                    code="FABRICATED_MISSING_VALUE",
                    severity="BLOCK",
                    node=node_name,
                    field=field,
                    detail=(
                        f"Ground truth for {cit.metric_key!r} is None/unavailable, "
                        f"but LLM cited {cit.cited_value!r}."
                    ),
                )
            )
            continue

        if isinstance(truth, bool):
            if not isinstance(cit.cited_value, bool) or cit.cited_value != truth:
                violations.append(
                    HallucinationViolation(
                        code="NUMERIC_MISMATCH",
                        severity="BLOCK",
                        node=node_name,
                        field=field,
                        detail=f"Boolean mismatch for {cit.metric_key!r}: cited {cit.cited_value!r} != truth {truth!r}.",
                    )
                )
            continue

        if isinstance(truth, (int, float)):
            if isinstance(cit.cited_value, bool):
                violations.append(
                    HallucinationViolation(
                        code="NUMERIC_MISMATCH",
                        severity="BLOCK",
                        node=node_name,
                        field=field,
                        detail=f"Expected numeric value for {cit.metric_key!r}, got bool {cit.cited_value!r}.",
                    )
                )
                continue
            try:
                cited_num = (
                    float(str(cit.cited_value).strip().rstrip("%"))
                    if isinstance(cit.cited_value, str)
                    else float(cit.cited_value)
                )
                effective_unit = cit.unit or (
                    "%" if isinstance(cit.cited_value, str) and cit.cited_value.strip().endswith("%") else None
                )
            except ValueError:
                violations.append(
                    HallucinationViolation(
                        code="NUMERIC_MISMATCH",
                        severity="BLOCK",
                        node=node_name,
                        field=field,
                        detail=f"Non-numeric citation {cit.cited_value!r} for numeric metric {cit.metric_key!r}.",
                    )
                )
                continue
            if not numbers_equivalent(
                cited_num, float(truth), unit=effective_unit, metric_key=cit.metric_key
            ):
                violations.append(
                    HallucinationViolation(
                        code="NUMERIC_MISMATCH",
                        severity="BLOCK",
                        node=node_name,
                        field=field,
                        detail=(
                            f"Numeric mismatch for {cit.metric_key!r}: cited {cit.cited_value!r} "
                            f"vs ground truth {truth!r}."
                        ),
                    )
                )
            continue

        # String comparison (case-insensitive normalized whitespace)
        if str(cit.cited_value).strip().upper() != str(truth).strip().upper():
            violations.append(
                HallucinationViolation(
                    code="NUMERIC_MISMATCH",
                    severity="BLOCK",
                    node=node_name,
                    field=field,
                    detail=f"String mismatch for {cit.metric_key!r}: cited {cit.cited_value!r} != truth {truth!r}.",
                )
            )
    return violations


def _has_affirmative_match(text: str, pattern: re.Pattern[str]) -> bool:
    for match in pattern.finditer(text):
        prefix_start = max(0, match.start() - 28)
        prefix = text[prefix_start : match.start()]
        if not _NAKED_SHORT_NEGATION_RE.search(prefix):
            return True
    return False


def _check_risk_policy_compliance(
    facts: FactsPayload,
    judge: RiskJudgeVerdict,
) -> list[HallucinationViolation]:
    violations: list[HallucinationViolation] = []
    meltup_assets = [
        asset for asset, tag in facts.cross_validation_tags.items() if tag == "LIQUIDITY_DRIVEN_MELTUP"
    ]
    fragile_assets = [
        asset
        for asset, tag in facts.cross_validation_tags.items()
        if tag == "HIGH_FRAGILITY_PHASE_TRANSITION"
    ]

    if meltup_assets:
        judge_texts = [
            ("executive_summary", judge.executive_summary),
            ("regime_and_plumbing_synthesis", judge.regime_and_plumbing_synthesis),
            *[
                (f"convex_expression_recommendations[{i}].rationale", rec.rationale)
                for i, rec in enumerate(judge.convex_expression_recommendations)
            ],
            *[
                (f"convex_expression_recommendations[{i}].sizing_guardrail", rec.sizing_guardrail)
                for i, rec in enumerate(judge.convex_expression_recommendations)
            ],
        ]
        for field_name, txt in judge_texts:
            if _has_affirmative_match(txt, _NAKED_SHORT_RE):
                violations.append(
                    HallucinationViolation(
                        code="RISK_POLICY_VIOLATION",
                        severity="BLOCK",
                        node="RISK_JUDGE",
                        field=field_name,
                        detail=(
                            f"Affirmative naked short recommendation violates LIQUIDITY_DRIVEN_MELTUP "
                            f"hard constraint active on {meltup_assets}."
                        ),
                    )
                )

    if fragile_assets:
        for i, rec in enumerate(judge.convex_expression_recommendations):
            if _has_affirmative_match(rec.rationale, _CHASE_HIGH_RE):
                violations.append(
                    HallucinationViolation(
                        code="RISK_POLICY_VIOLATION",
                        severity="BLOCK",
                        node="RISK_JUDGE",
                        field=f"convex_expression_recommendations[{i}].rationale",
                        detail=(
                            f"Chasing highs violates HIGH_FRAGILITY_PHASE_TRANSITION "
                            f"hard constraint active on {fragile_assets}."
                        ),
                    )
                )
    return violations


def verify_debate_numeric_consistency(
    facts: FactsPayload,
    bull: DebateArgument,
    bear: DebateArgument,
    judge: RiskJudgeVerdict,
    *,
    policy_context: Sequence[PolicyScoreResult] = (),
) -> ConsistencyAuditReport:
    """Deterministic Python post-debate fact, TA-denylist, and risk-policy gate."""
    registry = extract_ground_truth_registry(facts, policy_context=policy_context)
    numeric_truths = _collect_numeric_truths(registry)
    violations: list[HallucinationViolation] = []
    checked = 0

    for node_name, arg in (
        ("BULL_LIQUIDITY_ANALYST", bull),
        ("BEAR_BALANCE_SHEET_AUDITOR", bear),
    ):
        checked += len(arg.citations)
        violations.extend(_check_citations(node_name, arg.citations, registry))
        prose_fields = [
            ("thesis_summary", arg.thesis_summary),
            ("criticality_assessment", arg.criticality_assessment),
            *[(f"key_points[{i}]", p) for i, p in enumerate(arg.key_points)],
            *[(f"rebuttal_points[{i}]", p) for i, p in enumerate(arg.rebuttal_points)],
        ]
        for f_name, txt in prose_fields:
            violations.extend(_scan_text_for_ta_terms(node_name, f_name, txt))
            violations.extend(_scan_prose_criticality_claims(node_name, f_name, txt, numeric_truths))

    checked += len(judge.citations)
    violations.extend(_check_citations("RISK_JUDGE", judge.citations, registry))
    judge_prose = [
        ("executive_summary", judge.executive_summary),
        ("regime_and_plumbing_synthesis", judge.regime_and_plumbing_synthesis),
        *[(f"bull_points_validated[{i}]", p) for i, p in enumerate(judge.bull_points_validated)],
        *[(f"bear_points_validated[{i}]", p) for i, p in enumerate(judge.bear_points_validated)],
        *[
            (f"convex_expression_recommendations[{i}].rationale", r.rationale)
            for i, r in enumerate(judge.convex_expression_recommendations)
        ],
        *[
            (f"convex_expression_recommendations[{i}].sizing_guardrail", r.sizing_guardrail)
            for i, r in enumerate(judge.convex_expression_recommendations)
        ],
        *[
            (f"weekly_watch_redlines[{i}].trigger_condition", w.trigger_condition)
            for i, w in enumerate(judge.weekly_watch_redlines)
        ],
    ]
    for f_name, txt in judge_prose:
        violations.extend(_scan_text_for_ta_terms("RISK_JUDGE", f_name, txt))
        violations.extend(_scan_prose_criticality_claims("RISK_JUDGE", f_name, txt, numeric_truths))

    violations.extend(_check_risk_policy_compliance(facts, judge))
    passed = not any(v.severity == "BLOCK" for v in violations)

    return ConsistencyAuditReport(
        passed=passed,
        checked_citations_count=checked,
        facts_snapshot_id=facts.snapshot_id,
        facts_sha256=compute_facts_sha256(facts),
        violations=violations,
    )


def _format_context_block(
    facts: FactsPayload,
    policy_context: Sequence[PolicyScoreResult],
    extra: dict[str, object] | None = None,
) -> str:
    registry = extract_ground_truth_registry(facts, policy_context=policy_context)
    payload: dict[str, object] = {
        "snapshot_id": facts.snapshot_id,
        "as_of_timestamp": facts.as_of_timestamp.isoformat(),
        "ground_truth_registry": registry,
        "policy_context": [p.model_dump(mode="json") for p in policy_context],
    }
    if extra:
        payload.update(extra)
    return f"CONTEXT_JSON:\n{json.dumps(payload, ensure_ascii=False, default=str)}"


_BULL_SYSTEM_PROMPT = (
    "You are the Bull Liquidity Analyst. Using ONLY the provided ground_truth_registry "
    "(and policy_context if present), argue the constructive liquidity/resilience thesis. "
    "If LIQUIDITY_DRIVEN_MELTUP is active, explain why premature naked shorts are dangerous. "
    "Rules: Cite exact metric_key and values from ground_truth_registry; NEVER compute or invent "
    "probabilities or missing values; ZERO technical analysis indicators (no RSI/MACD/MA/candlesticks)."
)

_BEAR_SYSTEM_PROMPT = (
    "You are the Bear Balance-Sheet Auditor. Using ONLY the provided ground_truth_registry "
    "(and policy_context if present), audit reserve slope, term premium, offshore dollar basis, "
    "systematic deleveraging risk, and HIGH_FRAGILITY_PHASE_TRANSITION fragility. Rebut weak bull "
    "assumptions. Cite exact metric_key/values; NEVER invent numbers; ZERO technical analysis."
)

_JUDGE_SYSTEM_PROMPT = (
    "You are the independent Risk Judge. Synthesize both sides strictly against the immutable "
    "ground_truth_registry, HMM regime, criticality cross-validation matrix, and four-layer "
    "kill-switches. Output ONLY defined-risk convex expression ideas and verifiable weekly watch "
    "redlines. Strictly obey LIQUIDITY_DRIVEN_MELTUP (forbid naked shorts) and "
    "HIGH_FRAGILITY_PHASE_TRANSITION (cut linear long cap 50%, forbid chasing highs). "
    "Set human_approval_required=true. ZERO technical analysis."
)


def run_bull_liquidity_analyst(
    facts: FactsPayload,
    llm_client: BaseLLMClient,
    *,
    policy_context: Sequence[PolicyScoreResult] = (),
) -> DebateArgument:
    user_prompt = (
        "Produce the Bull Liquidity Analyst structured JSON argument.\n"
        + _format_context_block(facts, policy_context)
    )
    resp = llm_client.generate_structured(
        system_prompt=_BULL_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        response_model=DebateArgument,
        task_name="bull_liquidity_analyst",
    )
    return resp.parsed


def run_bear_balance_sheet_auditor(
    facts: FactsPayload,
    bull_argument: DebateArgument,
    llm_client: BaseLLMClient,
    *,
    policy_context: Sequence[PolicyScoreResult] = (),
) -> DebateArgument:
    user_prompt = (
        "Produce the Bear Balance-Sheet Auditor structured JSON argument and rebuttal.\n"
        + _format_context_block(
            facts,
            policy_context,
            extra={"bull_argument": bull_argument.model_dump(mode="json")},
        )
    )
    resp = llm_client.generate_structured(
        system_prompt=_BEAR_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        response_model=DebateArgument,
        task_name="bear_balance_sheet_auditor",
    )
    return resp.parsed


def run_risk_judge(
    facts: FactsPayload,
    bull_argument: DebateArgument,
    bear_argument: DebateArgument,
    llm_client: BaseLLMClient,
    *,
    policy_context: Sequence[PolicyScoreResult] = (),
) -> RiskJudgeVerdict:
    user_prompt = (
        "Produce the Risk Judge structured JSON verdict with convex ideas and weekly watch redlines.\n"
        + _format_context_block(
            facts,
            policy_context,
            extra={
                "bull_argument": bull_argument.model_dump(mode="json"),
                "bear_argument": bear_argument.model_dump(mode="json"),
            },
        )
    )
    resp = llm_client.generate_structured(
        system_prompt=_JUDGE_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        response_model=RiskJudgeVerdict,
        task_name="risk_judge",
    )
    return resp.parsed


def run_macro_debate_workflow(
    facts: FactsPayload,
    llm_client: BaseLLMClient,
    *,
    policy_context: Sequence[PolicyScoreResult] = (),
    strict_block: bool = True,
) -> DebateWorkflowReport:
    """Execute Bull -> Bear -> Judge -> Deterministic Hallucination Gate sequentially."""
    facts_sha = compute_facts_sha256(facts)
    bull = run_bull_liquidity_analyst(facts, llm_client, policy_context=policy_context)
    bear = run_bear_balance_sheet_auditor(facts, bull, llm_client, policy_context=policy_context)
    raw_judge = run_risk_judge(facts, bull, bear, llm_client, policy_context=policy_context)

    audit = verify_debate_numeric_consistency(
        facts, bull, bear, raw_judge, policy_context=policy_context
    )

    if audit.passed:
        status: WorkflowStatusLiteral = "APPROVED_FOR_HUMAN_REVIEW"
        approved_display = True
        display_verdict: RiskJudgeVerdict | None = raw_judge
    else:
        status = "BLOCKED_HALLUCINATION_DETECTED"
        approved_display = False
        display_verdict = None if strict_block else raw_judge

    return DebateWorkflowReport(
        status=status,
        verdict_approved_for_display=approved_display,
        snapshot_id=facts.snapshot_id,
        as_of_timestamp=facts.as_of_timestamp,
        facts_sha256=facts_sha,
        bull_argument=bull,
        bear_argument=bear,
        judge_verdict=display_verdict,
        raw_judge_verdict=raw_judge,
        consistency_audit=audit,
        policy_context=list(policy_context),
        human_approval_required=True,
    )


def render_macro_briefing_markdown(
    facts: FactsPayload,
    report: DebateWorkflowReport,
    *,
    trace_id: str | None = None,
) -> str:
    """Render an auditable Markdown macro briefing report (strictly advisory)."""
    lines: list[str] = [
        "# MacroFlow Copilot — Adversarial Macro Briefing",
        "",
        "> **HUMAN-IN-THE-LOOP ADVISORY ONLY** — Zero automatic order execution. Zero technical analysis.",
        "",
        f"- **Snapshot ID**: `{facts.snapshot_id}`",
        f"- **As-Of (UTC)**: `{facts.as_of_timestamp.isoformat()}`",
        f"- **Facts SHA-256**: `{report.facts_sha256}`",
        f"- **Trace ID**: `{trace_id or 'N/A (offline run)'}`",
        f"- **Gate Status**: `{report.status}` (Consistency passed: `{report.consistency_audit.passed}`, checked citations: `{report.consistency_audit.checked_citations_count}`)",
        f"- **Regime / Plumbing**: `{facts.regime.regime_state}` / `{facts.plumbing_status}`",
        "",
    ]

    if not report.consistency_audit.passed:
        lines.append("## Blocked Violations")
        for v in report.consistency_audit.violations:
            lines.append(f"- **[{v.code}]** `{v.node}.{v.field}`: {v.detail}")
        lines.append("")
        return "\n".join(lines)

    lines.extend(
        [
            "## 1. Bull Liquidity Analyst",
            f"**Thesis**: {report.bull_argument.thesis_summary}",
            "",
            f"**Criticality View**: {report.bull_argument.criticality_assessment}",
            "",
        ]
    )
    for pt in report.bull_argument.key_points:
        lines.append(f"- {pt}")

    lines.extend(
        [
            "",
            "## 2. Bear Balance-Sheet Auditor",
            f"**Thesis**: {report.bear_argument.thesis_summary}",
            "",
            f"**Criticality View**: {report.bear_argument.criticality_assessment}",
            "",
        ]
    )
    for pt in report.bear_argument.key_points:
        lines.append(f"- {pt}")
    for rb in report.bear_argument.rebuttal_points:
        lines.append(f"- *Rebuttal*: {rb}")

    verdict = report.judge_verdict
    if verdict is not None:
        lines.extend(
            [
                "",
                "## 3. Risk Judge Synthesis",
                verdict.executive_summary,
                "",
                "### Convex Expression Recommendations",
            ]
        )
        for idea in verdict.convex_expression_recommendations:
            lines.append(
                f"- **{idea.asset_or_theme}** (`{idea.structure_type}`, tag=`{idea.linked_cross_validation_tag}`): "
                f"{idea.rationale} | Guardrail: {idea.sizing_guardrail}"
            )
        lines.extend(["", "### Weekly Watch Redlines"])
        for rl in verdict.weekly_watch_redlines:
            lines.append(
                f"- `{rl.metric_key}` (current={rl.current_value}): {rl.trigger_condition} -> {rl.action_if_breached}"
            )

    lines.append("")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run the 3-node adversarial macro debate workflow over the latest persisted snapshot."
    )
    parser.add_argument("--db", type=Path, default=Path("data/macroflow.duckdb"))
    parser.add_argument(
        "--provider",
        choices=["mock", "openai", "openai_compat", "anthropic", "anthropic_compat", "gemini"],
        default=None,
    )
    parser.add_argument("--model", type=str, default=None, help="Custom LLM model identifier.")
    parser.add_argument("--base-url", type=str, default=None, help="Custom API base URL.")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args(argv)

    with MacroFlowDB(args.db) as db:
        snap_rec = db.get_latest_facts_snapshot()
    if snap_rec is None:
        raise SystemExit(f"No persisted facts_snapshots found in {args.db}")
    facts = FactsPayload.model_validate(snap_rec.payload)

    if args.provider is not None or args.model is not None or args.base_url is not None:
        from src.config.settings import Settings
        from src.reasoning.llm_client import LLMConfig, normalize_provider_name

        s = Settings()
        provider = normalize_provider_name(args.provider) if args.provider else s.llm_provider
        api_key = s.llm_api_key
        if api_key is None:
            if provider == "openai_compat":
                api_key = s.openai_api_key
            elif provider == "anthropic_compat":
                api_key = s.anthropic_api_key
            elif provider == "gemini":
                api_key = s.gemini_api_key
        llm = create_llm_client(
            LLMConfig(
                provider=provider,  # type: ignore[arg-type]
                model=args.model or s.llm_model,
                api_key=api_key,
                base_url=args.base_url or s.llm_base_url,
                temperature=s.llm_temperature,
                max_tokens=s.llm_max_tokens,
                anthropic_version=s.anthropic_version,
                timeout_s=s.llm_timeout_s,
            )
        )
    else:
        llm = create_llm_client()

    report = run_macro_debate_workflow(facts, llm)
    md = render_macro_briefing_markdown(facts, report)
    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(md, encoding="utf-8")
    else:
        print(md)
    return 0 if report.consistency_audit.passed else 2


if __name__ == "__main__":
    raise SystemExit(main())
