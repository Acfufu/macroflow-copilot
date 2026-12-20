"""FOMC / QRA / BOJ policy text hawkish-dovish scorer with deterministic sentence diff.

Architecture:
1. Extract exact sentence- and phrase-level diffs deterministically via ``difflib``
   (catching wording changes such as deleting ``"at least"``).
2. Ask the pluggable LLM client to score policy stance on the 5-tier scale
   ``{-1.0, -0.5, 0.0, +0.5, +1.0}`` and interpret the verified diffs.
3. Deterministically post-validate the ``score <-> tier`` bijection and verify
   every quoted sentence exists verbatim in the input document(s).
"""

from __future__ import annotations

import difflib
import json
import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from src.reasoning.llm_client import (
    BaseLLMClient,
    LLMSchemaValidationError,
    LLMUsage,
)

PolicySourceLiteral = Literal["FOMC", "QRA", "BOJ"]
HawkDoveScoreLiteral = Literal[-1.0, -0.5, 0.0, 0.5, 1.0]
HawkDoveTierLiteral = Literal[
    "STRONGLY_DOVISH",
    "MODERATELY_DOVISH",
    "NEUTRAL_DATA_DEPENDENT",
    "MODERATELY_HAWKISH",
    "STRONGLY_HAWKISH",
]
SignalDirectionLiteral = Literal["HAWKISH", "DOVISH", "NEUTRAL"]
DiffChangeTypeLiteral = Literal["ADDED", "REMOVED", "MODIFIED"]

SCORE_TO_TIER: dict[float, HawkDoveTierLiteral] = {
    -1.0: "STRONGLY_DOVISH",
    -0.5: "MODERATELY_DOVISH",
    0.0: "NEUTRAL_DATA_DEPENDENT",
    0.5: "MODERATELY_HAWKISH",
    1.0: "STRONGLY_HAWKISH",
}

HIGH_SIGNAL_POLICY_PHRASES: tuple[str, ...] = (
    "at least",
    "several quarters",
    "patient",
    "additional policy firming",
    "yield curve control",
    "standing repo",
    "liquidity facility",
    "emergency",
    "balance sheet",
    "quantitative tightening",
    "quantitative easing",
    "data dependent",
    "data-dependent",
    "restrictive",
    "sufficiently restrictive",
)

_ABBREVIATIONS = ("U.S.", "U.K.", "E.U.", "Mr.", "Ms.", "Dr.", "Fed.", "No.", "vs.", "e.g.", "i.e.")
_ABBREV_PLACEHOLDER = "\u0000DOT\u0000"


class RawSentenceDiff(BaseModel):
    """Deterministic sentence- and phrase-level difference extracted via difflib."""

    change_type: DiffChangeTypeLiteral
    previous_sentence: str | None = None
    current_sentence: str | None = None
    removed_phrases: list[str] = Field(default_factory=list)
    added_phrases: list[str] = Field(default_factory=list)
    highlighted_tokens: list[str] = Field(default_factory=list)


class SentenceDiffItem(BaseModel):
    """LLM-annotated policy sentence difference tied to verbatim source quotes."""

    change_type: DiffChangeTypeLiteral
    previous_sentence: str | None = None
    current_sentence: str | None = None
    removed_phrases: list[str] = Field(default_factory=list)
    added_phrases: list[str] = Field(default_factory=list)
    signal_direction: SignalDirectionLiteral
    semantic_impact: str = Field(min_length=1)


class _PolicyScorerLLMOutput(BaseModel):
    source: PolicySourceLiteral
    document_date: date | None = None
    hawk_dove_score: HawkDoveScoreLiteral
    tier: HawkDoveTierLiteral
    confidence: float = Field(ge=0.0, le=1.0)
    key_shift_summary: str = Field(min_length=1)
    policy_backstop_signal: bool = False
    transmission_channels: list[str] = Field(default_factory=list)
    sentence_diffs: list[SentenceDiffItem] = Field(default_factory=list)


class PolicyScoreResult(BaseModel):
    """Validated structured output from the policy hawkish-dovish scorer."""

    source: PolicySourceLiteral
    document_date: date | None = None
    hawk_dove_score: HawkDoveScoreLiteral
    tier: HawkDoveTierLiteral
    confidence: float = Field(ge=0.0, le=1.0)
    key_shift_summary: str = Field(min_length=1)
    policy_backstop_signal: bool = False
    transmission_channels: list[str] = Field(default_factory=list)
    sentence_diffs: list[SentenceDiffItem] = Field(default_factory=list)
    llm_usage: LLMUsage | None = None


def _normalize_ws(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def split_policy_sentences(text: str) -> list[str]:
    """Deterministically split official policy text into sentences."""
    cleaned = text.replace("\r\n", "\n").strip()
    if not cleaned:
        return []
    protected = cleaned
    for abbrev in _ABBREVIATIONS:
        protected = protected.replace(abbrev, abbrev.replace(".", _ABBREV_PLACEHOLDER))
    # Protect decimal numbers such as 4.5% or 1.25
    protected = re.sub(r"(\d)\.(\d)", rf"\1{_ABBREV_PLACEHOLDER}\2", protected)

    parts = re.split(r"(?<=[.!?。！？])\s+|\n{2,}|\n(?=[A-Z0-9•\-])", protected)
    sentences: list[str] = []
    for part in parts:
        restored = _normalize_ws(part.replace(_ABBREV_PLACEHOLDER, "."))
        if restored:
            sentences.append(restored)
    return sentences


def _extract_phrase_diffs(prev_sentence: str, curr_sentence: str) -> tuple[list[str], list[str]]:
    prev_tokens = prev_sentence.split()
    curr_tokens = curr_sentence.split()
    matcher = difflib.SequenceMatcher(a=prev_tokens, b=curr_tokens, autojunk=False)
    removed: list[str] = []
    added: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag in ("delete", "replace") and i2 > i1:
            removed.append(" ".join(prev_tokens[i1:i2]))
        if tag in ("insert", "replace") and j2 > j1:
            added.append(" ".join(curr_tokens[j1:j2]))
    return removed, added


def _find_high_signal_phrases(text_segments: list[str]) -> list[str]:
    blob = " ".join(text_segments).lower()
    hits = [phrase for phrase in HIGH_SIGNAL_POLICY_PHRASES if phrase in blob]
    return hits


def compute_policy_sentence_diffs(
    previous_text: str,
    current_text: str,
) -> list[RawSentenceDiff]:
    """Compute exact sentence- and phrase-level diffs between two policy releases."""
    prev_sents = split_policy_sentences(previous_text)
    curr_sents = split_policy_sentences(current_text)
    matcher = difflib.SequenceMatcher(a=prev_sents, b=curr_sents, autojunk=False)

    diffs: list[RawSentenceDiff] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            continue
        if tag == "delete":
            for s in prev_sents[i1:i2]:
                diffs.append(
                    RawSentenceDiff(
                        change_type="REMOVED",
                        previous_sentence=s,
                        current_sentence=None,
                        removed_phrases=[s],
                        added_phrases=[],
                        highlighted_tokens=_find_high_signal_phrases([s]),
                    )
                )
        elif tag == "insert":
            for s in curr_sents[j1:j2]:
                diffs.append(
                    RawSentenceDiff(
                        change_type="ADDED",
                        previous_sentence=None,
                        current_sentence=s,
                        removed_phrases=[],
                        added_phrases=[s],
                        highlighted_tokens=_find_high_signal_phrases([s]),
                    )
                )
        elif tag == "replace":
            prev_chunk = prev_sents[i1:i2]
            curr_chunk = curr_sents[j1:j2]
            pair_count = min(len(prev_chunk), len(curr_chunk))
            for k in range(pair_count):
                p_sent = prev_chunk[k]
                c_sent = curr_chunk[k]
                rem, add = _extract_phrase_diffs(p_sent, c_sent)
                diffs.append(
                    RawSentenceDiff(
                        change_type="MODIFIED",
                        previous_sentence=p_sent,
                        current_sentence=c_sent,
                        removed_phrases=rem,
                        added_phrases=add,
                        highlighted_tokens=_find_high_signal_phrases(rem + add),
                    )
                )
            for s in prev_chunk[pair_count:]:
                diffs.append(
                    RawSentenceDiff(
                        change_type="REMOVED",
                        previous_sentence=s,
                        current_sentence=None,
                        removed_phrases=[s],
                        added_phrases=[],
                        highlighted_tokens=_find_high_signal_phrases([s]),
                    )
                )
            for s in curr_chunk[pair_count:]:
                diffs.append(
                    RawSentenceDiff(
                        change_type="ADDED",
                        previous_sentence=None,
                        current_sentence=s,
                        removed_phrases=[],
                        added_phrases=[s],
                        highlighted_tokens=_find_high_signal_phrases([s]),
                    )
                )
    return diffs


def _validate_policy_output(
    output: _PolicyScorerLLMOutput,
    *,
    previous_text: str | None,
    current_text: str,
) -> None:
    expected_tier = SCORE_TO_TIER[float(output.hawk_dove_score)]
    if output.tier != expected_tier:
        raise LLMSchemaValidationError(
            f"Policy score/tier mismatch: score={output.hawk_dove_score} "
            f"requires tier={expected_tier!r}, got {output.tier!r}"
        )

    norm_curr = _normalize_ws(current_text)
    norm_prev = _normalize_ws(previous_text) if previous_text is not None else ""

    for idx, item in enumerate(output.sentence_diffs):
        if item.previous_sentence is not None:
            if previous_text is None:
                raise LLMSchemaValidationError(
                    f"sentence_diffs[{idx}].previous_sentence cited without previous_text input."
                )
            if _normalize_ws(item.previous_sentence) not in norm_prev:
                raise LLMSchemaValidationError(
                    f"Fabricated previous_sentence quote detected in sentence_diffs[{idx}]: "
                    f"{item.previous_sentence!r}"
                )
        if item.current_sentence is not None:
            if _normalize_ws(item.current_sentence) not in norm_curr:
                raise LLMSchemaValidationError(
                    f"Fabricated current_sentence quote detected in sentence_diffs[{idx}]: "
                    f"{item.current_sentence!r}"
                )


_POLICY_SYSTEM_PROMPT = (
    "You are an institutional central-bank and Treasury policy text analyst. "
    "Evaluate strictly the wording of the supplied official text and verified difflib "
    "sentence differences. Output ONLY valid JSON matching the requested schema. "
    "Rules: (1) Score must be exactly one of -1.0, -0.5, 0.0, 0.5, 1.0 matching its tier "
    "bijectively; (2) NEVER fabricate quotes — copy previous_sentence and current_sentence "
    "verbatim from the supplied text; (3) Zero technical analysis indicators."
)


def score_policy_document(
    *,
    source: PolicySourceLiteral,
    current_text: str,
    llm_client: BaseLLMClient,
    previous_text: str | None = None,
    document_date: date | None = None,
) -> PolicyScoreResult:
    """Score an FOMC, QRA, or BOJ policy release with deterministic diff extraction."""
    if not current_text.strip():
        raise ValueError("current_text must not be empty")

    raw_diffs = (
        compute_policy_sentence_diffs(previous_text, current_text)
        if previous_text is not None
        else []
    )

    context_payload = {
        "source": source,
        "document_date": document_date.isoformat() if document_date is not None else None,
        "previous_text": previous_text,
        "current_text": current_text,
        "raw_diffs": [d.model_dump(mode="json") for d in raw_diffs],
    }
    user_prompt = (
        f"Score the following {source} policy document on the 5-tier hawkish-dovish scale.\n"
        f"Tier mapping: {json.dumps(SCORE_TO_TIER, ensure_ascii=False)}\n"
        f"CONTEXT_JSON:\n{json.dumps(context_payload, ensure_ascii=False)}"
    )

    response = llm_client.generate_structured(
        system_prompt=_POLICY_SYSTEM_PROMPT,
        user_prompt=user_prompt,
        response_model=_PolicyScorerLLMOutput,
        task_name="policy_scorer",
    )
    parsed = response.parsed
    _validate_policy_output(parsed, previous_text=previous_text, current_text=current_text)

    return PolicyScoreResult(
        source=parsed.source,
        document_date=parsed.document_date or document_date,
        hawk_dove_score=parsed.hawk_dove_score,
        tier=parsed.tier,
        confidence=parsed.confidence,
        key_shift_summary=parsed.key_shift_summary,
        policy_backstop_signal=parsed.policy_backstop_signal,
        transmission_channels=parsed.transmission_channels,
        sentence_diffs=parsed.sentence_diffs,
        llm_usage=response.usage,
    )
