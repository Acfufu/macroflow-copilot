"""Offline unit tests for LLM client abstraction, policy scorer, and 3-node debate workflow."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest

from src.analytics.models import (
    CriticalitySignalDetail,
    CriticalitySummaryReport,
    CrossCurrencyBasisResult,
    CrossValidationDecision,
    CurveQuadrantResult,
    FactsPayload,
    FxOffshoreReport,
    LiquidityPlumbingReport,
    NetLiquidityPoint,
    PositioningFlowsReport,
    RatesCreditReport,
    RegimeAssessment,
    RiskControlsReport,
    RiskParityState,
    TripleSelloffDiagnostic,
)
from src.config.settings import Settings
from src.reasoning.debate_workflow import (
    DebateArgument,
    RiskJudgeVerdict,
    render_macro_briefing_markdown,
    run_macro_debate_workflow,
)
from src.reasoning.llm_client import (
    LLMClientError,
    LLMConfig,
    LLMSchemaValidationError,
    MockLLMClient,
    create_llm_client,
)
from src.reasoning.policy_scorer import (
    PolicyScoreResult,
    compute_policy_sentence_diffs,
    score_policy_document,
)


def _make_facts(
    *,
    plumbing_status: str = "GREEN",
    qqq_tag: str = "ORDERLY_REPRICING",
    qqq_pos_ci: float = 0.12,
    qqq_alert: bool = False,
    calm_prob: float = 0.831,
) -> FactsPayload:
    ts = datetime(2026, 12, 18, 22, 0, 0, tzinfo=UTC)
    obs = ts.date()
    return FactsPayload(
        snapshot_id="snap_reasoning_test",
        as_of_timestamp=ts,
        plumbing_status=plumbing_status,  # type: ignore[arg-type]
        regime=RegimeAssessment(
            regime_state="CALM",
            raw_regime_state="CALM",
            regime_probs={
                "CALM": calm_prob,
                "FRICTION": round(1.0 - calm_prob - 0.045, 3),
                "DELEVERAGING": 0.045,
            },
            source="HMM_3STATE_GAUSSIAN",
            training_window_obs=500,
        ),
        cross_validation_tags={"QQQ": qqq_tag},  # type: ignore[arg-type]
        risk_controls=RiskControlsReport(
            cross_validation_decisions={
                "QQQ": CrossValidationDecision(
                    asset_key="QQQ",
                    tag=qqq_tag,  # type: ignore[arg-type]
                    linear_long_cap_multiplier=(
                        0.5 if qqq_tag == "HIGH_FRAGILITY_PHASE_TRANSITION" else 1.0
                    ),
                    forbid_chasing_highs=(qqq_tag == "HIGH_FRAGILITY_PHASE_TRANSITION"),
                    forbid_naked_short=(qqq_tag == "LIQUIDITY_DRIVEN_MELTUP"),
                    recommended_structure="REGIME_DRIVEN",
                    action_summary="Test decision",
                )
            }
        ),
        liquidity_plumbing=LiquidityPlumbingReport(
            as_of_timestamp=ts,
            plumbing_status=plumbing_status,  # type: ignore[arg-type]
            latest_net_liquidity=NetLiquidityPoint(
                observation_date=obs,
                walcl_usd_m=7_000_000.0,
                wdtgal_usd_m=700_000.0,
                rrpontsyd_usd_m=300_000.0,
                net_liquidity_usd_m=6_000_000.0,
                delta_1w_usd_m=-25_000.0,
            ),
            on_rrp_ratio=0.0429,
            sofr_iorb_spread_bps=-9.0,
            srf_20d_max_usd_m=0.0,
            rde_value=None,
            rde_status="DEGRADED_UNAVAILABLE",
        ),
        rates_credit=RatesCreditReport(
            as_of_timestamp=ts,
            dgs10_pct=4.25,
            dgs2_pct=4.10,
            implied_real_10y_pct=1.95,
            acm_tp10_bps=42.0,
            ebp_bps=18.5,
            quadrant_5d=CurveQuadrantResult(horizon_days=5, quadrant="BEAR_STEEPENER"),
            quadrant_20d=CurveQuadrantResult(horizon_days=20, quadrant="BEAR_STEEPENER"),
        ),
        fx_offshore=FxOffshoreReport(
            as_of_timestamp=ts,
            basis=CrossCurrencyBasisResult(
                sofr_price=95.74,
                estr_price=97.71,
                fx_near=1.03525,
                fx_far=1.040425,
                days=91,
                r_usd=0.0426,
                r_eur=0.0229,
                implied_eur_rate=0.022711,
                basis_bps=-1.89,
                quote_source="MOCK",
                is_mock=True,
            ),
            triple_selloff=TripleSelloffDiagnostic(active=False, tag="NONE", basis_stable=True),
        ),
        positioning_flows=PositioningFlowsReport(
            as_of_timestamp=ts,
            spy_tlt_corr_60d=-0.35,
            spy_realized_vol_60d=0.12,
            tlt_realized_vol_60d=0.055,
            current_risk_parity=RiskParityState(
                target_vol=0.10,
                equity_vol=0.12,
                bond_vol=0.055,
                corr=-0.35,
                weight_equity=0.731,
                weight_bond=1.595,
                gross_leverage=2.326,
            ),
        ),
        criticality=CriticalitySummaryReport(
            as_of_timestamp=ts,
            assets={
                "QQQ": CriticalitySignalDetail(
                    series_id="MKT:QQQ",
                    asset_key="QQQ",
                    track_type="ASSET_PRICE",
                    as_of_date=obs,
                    transform_lppls="log_price",
                    transform_bsadf="log_price",
                    bsadf_stat=1.25,
                    bsadf_cv95=2.10,
                    bsadf_cv99=2.85,
                    bsadf_regime="EXPLOSIVE_95" if qqq_alert else "NORMAL",
                    lppls_pos_ci=qqq_pos_ci,
                    lppls_neg_ci=0.03,
                    valid_windows_count=40 if qqq_alert else 2,
                    total_windows_count=100,
                    lppls_alert_confirmed=qqq_alert,
                    lppls_neg_alert_confirmed=False,
                )
            },
        ),
    )


def test_llm_client_factory_and_invalid_json_validation() -> None:
    default_client = create_llm_client(settings=Settings(LLM_PROVIDER="mock"))
    assert isinstance(default_client, MockLLMClient)

    with pytest.raises(LLMClientError):
        create_llm_client(LLMConfig(provider="gemini", api_key=None))
    with pytest.raises(LLMClientError):
        create_llm_client(LLMConfig(provider="openai_compat", api_key=None))

    bad_mock = MockLLMClient(responses={"bull_liquidity_analyst": "{not valid json"})
    with pytest.raises(LLMSchemaValidationError):
        bad_mock.generate_structured(
            system_prompt="sys",
            user_prompt="usr",
            response_model=DebateArgument,
            task_name="bull_liquidity_analyst",
        )


def test_policy_scorer_detects_at_least_removal_and_rejects_fabricated_quote() -> None:
    prev = (
        "Treasury expects to maintain coupon auction sizes for at least the next several quarters. "
        "Economic growth remains solid."
    )
    curr = (
        "Treasury expects to maintain coupon auction sizes for the next several quarters. "
        "Economic growth remains solid."
    )
    diffs = compute_policy_sentence_diffs(prev, curr)
    assert len(diffs) == 1
    assert diffs[0].change_type == "MODIFIED"
    assert "at least" in [p.lower() for p in diffs[0].removed_phrases]
    assert "at least" in diffs[0].highlighted_tokens

    result = score_policy_document(
        source="QRA",
        previous_text=prev,
        current_text=curr,
        document_date=date(2026, 11, 4),
        llm_client=MockLLMClient(),
    )
    assert result.hawk_dove_score == 0.5
    assert result.tier == "MODERATELY_HAWKISH"
    assert len(result.sentence_diffs) == 1

    # Fabricated quote must fail deterministic post-validation
    bad_quote_mock = MockLLMClient(
        responses={
            "policy_scorer": {
                "source": "QRA",
                "hawk_dove_score": 0.5,
                "tier": "MODERATELY_HAWKISH",
                "confidence": 0.8,
                "key_shift_summary": "Summary",
                "policy_backstop_signal": False,
                "transmission_channels": ["term_premium"],
                "sentence_diffs": [
                    {
                        "change_type": "MODIFIED",
                        "previous_sentence": "This sentence never existed in the original text.",
                        "current_sentence": curr.split(". ")[0] + ".",
                        "removed_phrases": [],
                        "added_phrases": [],
                        "signal_direction": "HAWKISH",
                        "semantic_impact": "Fabricated",
                    }
                ],
            }
        }
    )
    with pytest.raises(LLMSchemaValidationError, match="Fabricated previous_sentence"):
        score_policy_document(
            source="QRA",
            previous_text=prev,
            current_text=curr,
            llm_client=bad_quote_mock,
        )

    # Score <-> tier mismatch must fail
    bad_tier_mock = MockLLMClient(
        responses={
            "policy_scorer": {
                "source": "FOMC",
                "hawk_dove_score": -1.0,
                "tier": "STRONGLY_HAWKISH",
                "confidence": 0.9,
                "key_shift_summary": "Mismatch",
                "policy_backstop_signal": False,
                "transmission_channels": [],
                "sentence_diffs": [],
            }
        }
    )
    with pytest.raises(LLMSchemaValidationError, match="mismatch"):
        score_policy_document(source="FOMC", current_text=curr, llm_client=bad_tier_mock)


def test_debate_workflow_happy_paths_and_briefing_render() -> None:
    for tag, plumbing, alert in (
        ("ORDERLY_REPRICING", "GREEN", False),
        ("LIQUIDITY_DRIVEN_MELTUP", "GREEN", True),
        ("HIGH_FRAGILITY_PHASE_TRANSITION", "AMBER", True),
    ):
        facts = _make_facts(
            plumbing_status=plumbing,
            qqq_tag=tag,
            qqq_pos_ci=0.42 if alert else 0.12,
            qqq_alert=alert,
        )
        report = run_macro_debate_workflow(facts, MockLLMClient())
        assert report.status == "APPROVED_FOR_HUMAN_REVIEW"
        assert report.verdict_approved_for_display is True
        assert report.consistency_audit.passed is True
        assert report.judge_verdict is not None
        assert report.judge_verdict.human_approval_required is True

        md = render_macro_briefing_markdown(facts, report, trace_id="mcp_test_001")
        assert "HUMAN-IN-THE-LOOP ADVISORY ONLY" in md
        assert report.facts_sha256 in md
        assert "mcp_test_001" in md


def test_debate_decimal_percent_equiv_word_boundaries_and_policy_allowlist() -> None:
    facts = _make_facts(calm_prob=0.831, qqq_pos_ci=0.42, qqq_alert=True)
    policy = PolicyScoreResult(
        source="QRA",
        document_date=date(2026, 11, 4),
        hawk_dove_score=0.5,
        tier="MODERATELY_HAWKISH",
        confidence=0.8,
        key_shift_summary="Removed 'at least' wording.",
        policy_backstop_signal=False,
        transmission_channels=["term_premium"],
        sentence_diffs=[],
    )
    # Must pass: 83.1% <-> 0.831, 42% <-> 0.42, words "demand"/"remaining"/"small"/"email",
    # and legal citations to policy.QRA.hawk_dove_score / policy.QRA.tier.
    bull_ok = DebateArgument(
        role="BULL_LIQUIDITY_ANALYST",
        thesis_summary="Institutional demand remains resilient with remaining buffer and small email-reported shifts.",
        key_points=["HMM CALM probability stands at 83.1% and LPPLS positive CI is 42%."],
        criticality_assessment="Policy stance QRA hawk_dove_score=0.5.",
        citations=[
            {"metric_key": "regime_probs.CALM", "cited_value": 83.1, "unit": "%"},
            {"metric_key": "criticality.QQQ.lppls_pos_ci", "cited_value": 42.0, "unit": "%"},
            {"metric_key": "policy.QRA.hawk_dove_score", "cited_value": 0.5},
            {"metric_key": "policy.QRA.tier", "cited_value": "MODERATELY_HAWKISH"},
        ],
    )
    mock = MockLLMClient(responses={"bull_liquidity_analyst": bull_ok})
    report = run_macro_debate_workflow(facts, mock, policy_context=[policy])
    assert report.consistency_audit.passed is True, report.consistency_audit.violations


def test_debate_blocks_all_hallucination_and_policy_violation_modes() -> None:
    facts = _make_facts(qqq_pos_ci=0.12, qqq_tag="LIQUIDITY_DRIVEN_MELTUP", qqq_alert=True)

    # 1. Fabricated bubble probability (NUMERIC_MISMATCH)
    bad_ci = DebateArgument(
        role="BULL_LIQUIDITY_ANALYST",
        thesis_summary="Constructive.",
        criticality_assessment="Check CI.",
        citations=[{"metric_key": "criticality.QQQ.lppls_pos_ci", "cited_value": 0.88}],
    )
    r1 = run_macro_debate_workflow(facts, MockLLMClient(responses={"bull_liquidity_analyst": bad_ci}))
    assert r1.status == "BLOCKED_HALLUCINATION_DETECTED"
    assert r1.judge_verdict is None
    assert any(v.code == "NUMERIC_MISMATCH" for v in r1.consistency_audit.violations)

    # 2. Fabricated missing/None metric value (FABRICATED_MISSING_VALUE)
    bad_null = DebateArgument(
        role="BEAR_BALANCE_SHEET_AUDITOR",
        thesis_summary="Dealer capacity tight.",
        criticality_assessment="Audit.",
        citations=[{"metric_key": "liquidity_plumbing.rde_value", "cited_value": 2.4}],
    )
    r2 = run_macro_debate_workflow(
        facts, MockLLMClient(responses={"bear_balance_sheet_auditor": bad_null})
    )
    assert any(v.code == "FABRICATED_MISSING_VALUE" for v in r2.consistency_audit.violations)

    # 3. Unbacked prose bubble probability claim (UNBACKED_PROSE_CLAIM)
    bad_prose = DebateArgument(
        role="BULL_LIQUIDITY_ANALYST",
        thesis_summary="QQQ LPPLS 正泡沫置信度达到 87%，市场进入狂热。",
        criticality_assessment="Elevated.",
        citations=[],
    )
    r3 = run_macro_debate_workflow(
        facts, MockLLMClient(responses={"bull_liquidity_analyst": bad_prose})
    )
    assert any(v.code == "UNBACKED_PROSE_CLAIM" for v in r3.consistency_audit.violations)

    # 4. Unknown metric key (UNKNOWN_METRIC_KEY)
    bad_key = DebateArgument(
        role="BULL_LIQUIDITY_ANALYST",
        thesis_summary="Solid.",
        criticality_assessment="OK.",
        citations=[{"metric_key": "nonexistent.magic_number", "cited_value": 42}],
    )
    r4 = run_macro_debate_workflow(
        facts, MockLLMClient(responses={"bull_liquidity_analyst": bad_key})
    )
    assert any(v.code == "UNKNOWN_METRIC_KEY" for v in r4.consistency_audit.violations)

    # 5. Forbidden technical analysis terms (FORBIDDEN_TA_TERM)
    bad_ta = DebateArgument(
        role="BEAR_BALANCE_SHEET_AUDITOR",
        thesis_summary="RSI shows overbought divergence and price broke 支撑位.",
        criticality_assessment="Watch MACD.",
        citations=[],
    )
    r5 = run_macro_debate_workflow(
        facts, MockLLMClient(responses={"bear_balance_sheet_auditor": bad_ta})
    )
    assert sum(1 for v in r5.consistency_audit.violations if v.code == "FORBIDDEN_TA_TERM") >= 2

    # 6. Risk policy violation: affirmative naked short under LIQUIDITY_DRIVEN_MELTUP
    bad_judge = RiskJudgeVerdict(
        executive_summary="Consider a naked short on QQQ immediately.",
        regime_and_plumbing_synthesis="Funding is green.",
        convex_expression_recommendations=[],
        weekly_watch_redlines=[],
        citations=[],
        human_approval_required=True,
    )
    r6 = run_macro_debate_workflow(facts, MockLLMClient(responses={"risk_judge": bad_judge}))
    assert r6.status == "BLOCKED_HALLUCINATION_DETECTED"
    assert any(v.code == "RISK_POLICY_VIOLATION" for v in r6.consistency_audit.violations)
