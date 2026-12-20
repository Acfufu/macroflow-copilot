"""Pluggable structured-output LLM client abstraction and deterministic MockLLMClient.

Strictly zero calculations performed here — LLM clients only transform provided
deterministic facts and diffs into validated Pydantic JSON structures.
"""

from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from typing import Any, Generic, Literal, TypeVar

import httpx
from pydantic import BaseModel, Field, ValidationError, field_validator

from src.config.settings import Settings

T = TypeVar("T", bound=BaseModel)

LLMProviderLiteral = Literal["mock", "openai_compat", "anthropic_compat", "gemini"]

_PROVIDER_ALIASES: dict[str, str] = {
    "openai": "openai_compat",
    "anthropic": "anthropic_compat",
    "claude": "anthropic_compat",
}
_DEFAULT_ANTHROPIC_MESSAGES_URL = "https://api.anthropic.com/v1/messages"


def normalize_provider_name(provider: str) -> str:
    """Normalize provider aliases (openai/anthropic/claude) to canonical names."""
    norm = provider.strip().lower()
    return _PROVIDER_ALIASES.get(norm, norm)


def resolve_anthropic_messages_url(base_url: str | None) -> str:
    """Resolve an Anthropic-compatible ``/v1/messages`` endpoint from any base URL."""
    if not base_url or not base_url.strip():
        return _DEFAULT_ANTHROPIC_MESSAGES_URL
    cleaned = base_url.strip().rstrip("/")
    if cleaned.endswith("/v1/messages"):
        return cleaned
    if cleaned.endswith("/v1"):
        return f"{cleaned}/messages"
    return f"{cleaned}/v1/messages"


class LLMClientError(RuntimeError):
    """Base error raised on LLM provider transport, auth, or configuration failures."""


class LLMSchemaValidationError(LLMClientError):
    """Raised when an LLM output cannot be parsed or validated against its Pydantic schema."""


class LLMConfig(BaseModel):
    """Runtime configuration for pluggable LLM providers (arbitrary custom model names)."""

    provider: LLMProviderLiteral = "mock"
    model: str = "gpt-4o-mini"
    api_key: str | None = None
    base_url: str | None = None
    temperature: float = Field(default=0.1, ge=0.0, le=1.0)
    max_tokens: int = Field(default=4096, ge=256, le=65536)
    anthropic_version: str = Field(default="2023-06-01", min_length=1)
    timeout_s: float = Field(default=60.0, gt=0.0)

    @field_validator("provider", mode="before")
    @classmethod
    def _normalize_provider(cls, v: object) -> object:
        if isinstance(v, str):
            return normalize_provider_name(v)
        return v

    @field_validator("model")
    @classmethod
    def _non_empty_model(cls, v: str) -> str:
        cleaned = v.strip()
        if not cleaned:
            raise ValueError("LLM model name must not be empty")
        return cleaned


class LLMUsage(BaseModel):
    """Token usage and provenance metadata returned by an LLM call."""

    provider: LLMProviderLiteral
    model: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


class LLMStructuredResponse(BaseModel, Generic[T]):
    """Validated structured response wrapper carrying provider usage metadata."""

    parsed: T
    raw_text: str
    usage: LLMUsage


class BaseLLMClient(ABC):
    """Abstract base class for structured-output LLM clients."""

    @abstractmethod
    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        task_name: str = "",
    ) -> LLMStructuredResponse[T]:
        """Generate and validate a Pydantic ``response_model`` instance."""


def _strip_json_code_fence(raw: str) -> str:
    text = raw.strip()
    match = re.match(r"^```(?:json)?\s*\n(.*?)\n```$", text, flags=re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    fenced = re.search(r"```(?:json)?\s*\n(.*?)\n```", text, flags=re.DOTALL | re.IGNORECASE)
    if fenced:
        return fenced.group(1).strip()
    return text


def _extract_outermost_json_object(text: str) -> str:
    start = text.find("{")
    if start < 0:
        return text
    depth = 0
    in_string = False
    escape = False
    for pos, ch in enumerate(text[start:], start=start):
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return text[start : pos + 1]
    return text


def _validate_structured_json(raw_text: str, response_model: type[T]) -> T:
    cleaned = _strip_json_code_fence(raw_text)
    if not cleaned:
        raise LLMSchemaValidationError(
            f"Empty LLM response when expecting {response_model.__name__}"
        )
    if not cleaned.startswith("{"):
        cleaned = _extract_outermost_json_object(cleaned)
    try:
        return response_model.model_validate_json(cleaned)
    except ValidationError as exc:
        raise LLMSchemaValidationError(
            f"LLM output failed {response_model.__name__} schema validation: {exc}"
        ) from exc


def _extract_embedded_json_block(user_prompt: str, marker: str) -> dict[str, Any]:
    """Extract a JSON object following ``marker`` in structured prompts for grounded mocks."""
    idx = user_prompt.find(marker)
    if idx < 0:
        return {}
    sub = user_prompt[idx + len(marker) :]
    brace_start = sub.find("{")
    if brace_start < 0:
        return {}
    depth = 0
    in_string = False
    escape = False
    for pos, ch in enumerate(sub[brace_start:], start=brace_start):
        if escape:
            escape = False
            continue
        if ch == "\\" and in_string:
            escape = True
            continue
        if ch == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                candidate = sub[brace_start : pos + 1]
                try:
                    parsed = json.loads(candidate)
                    return parsed if isinstance(parsed, dict) else {}
                except json.JSONDecodeError:
                    return {}
    return {}


class GeminiLLMClient(BaseLLMClient):
    """Official ``google-genai`` structured JSON client."""

    def __init__(self, config: LLMConfig) -> None:
        if not config.api_key:
            raise LLMClientError(
                "GeminiLLMClient requires GEMINI_API_KEY (or LLM_API_KEY) to be set."
            )
        self.config = config

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        task_name: str = "",
    ) -> LLMStructuredResponse[T]:
        del task_name
        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise LLMClientError("google-genai package is required for GeminiLLMClient") from exc

        try:
            client = genai.Client(api_key=self.config.api_key)
            resp = client.models.generate_content(
                model=self.config.model,
                contents=user_prompt,
                config=types.GenerateContentConfig(
                    system_instruction=system_prompt,
                    temperature=self.config.temperature,
                    response_mime_type="application/json",
                    response_schema=response_model,
                ),
            )
        except Exception as exc:
            raise LLMClientError(f"Gemini API call failed: {exc}") from exc

        raw_text = getattr(resp, "text", None) or ""
        parsed = _validate_structured_json(raw_text, response_model)
        meta = getattr(resp, "usage_metadata", None)
        usage = LLMUsage(
            provider="gemini",
            model=self.config.model,
            prompt_tokens=getattr(meta, "prompt_token_count", None),
            completion_tokens=getattr(meta, "candidates_token_count", None),
            total_tokens=getattr(meta, "total_token_count", None),
        )
        return LLMStructuredResponse(parsed=parsed, raw_text=raw_text, usage=usage)


class OpenAICompatibleLLMClient(BaseLLMClient):
    """OpenAI / DeepSeek / OpenRouter / vLLM / Ollama compatible structured JSON client."""

    def __init__(self, config: LLMConfig) -> None:
        if not config.api_key:
            raise LLMClientError(
                "OpenAICompatibleLLMClient requires OPENAI_API_KEY (or LLM_API_KEY) to be set."
            )
        self.config = config

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        task_name: str = "",
    ) -> LLMStructuredResponse[T]:
        del task_name
        try:
            import openai
        except ImportError as exc:
            raise LLMClientError(
                "openai package is required for OpenAICompatibleLLMClient"
            ) from exc

        schema_json = json.dumps(response_model.model_json_schema(), ensure_ascii=False)
        augmented_system = (
            f"{system_prompt}\n\n"
            "Return ONLY a valid JSON object strictly matching this JSON Schema:\n"
            f"{schema_json}"
        )
        messages = [
            {"role": "system", "content": augmented_system},
            {"role": "user", "content": user_prompt},
        ]
        try:
            client = openai.OpenAI(
                api_key=self.config.api_key,
                base_url=self.config.base_url,
                timeout=self.config.timeout_s,
            )
            try:
                completion = client.chat.completions.create(
                    model=self.config.model,
                    temperature=self.config.temperature,
                    max_tokens=self.config.max_tokens,
                    response_format={"type": "json_object"},
                    messages=messages,
                )
            except Exception as rf_exc:
                if "response_format" not in str(rf_exc).lower():
                    raise
                completion = client.chat.completions.create(
                    model=self.config.model,
                    temperature=self.config.temperature,
                    max_tokens=self.config.max_tokens,
                    messages=messages,
                )
        except Exception as exc:
            raise LLMClientError(f"OpenAI-compatible API call failed: {exc}") from exc

        choices = getattr(completion, "choices", None) or []
        raw_text = (choices[0].message.content or "") if choices else ""
        parsed = _validate_structured_json(raw_text, response_model)
        usage_obj = getattr(completion, "usage", None)
        usage = LLMUsage(
            provider="openai_compat",
            model=self.config.model,
            prompt_tokens=getattr(usage_obj, "prompt_tokens", None),
            completion_tokens=getattr(usage_obj, "completion_tokens", None),
            total_tokens=getattr(usage_obj, "total_tokens", None),
        )
        return LLMStructuredResponse(parsed=parsed, raw_text=raw_text, usage=usage)


class AnthropicCompatibleLLMClient(BaseLLMClient):
    """Anthropic ``/v1/messages`` compatible client supporting any custom model & base URL."""

    def __init__(
        self,
        config: LLMConfig,
        *,
        http_client: httpx.Client | None = None,
    ) -> None:
        if not config.api_key:
            raise LLMClientError(
                "AnthropicCompatibleLLMClient requires ANTHROPIC_API_KEY (or LLM_API_KEY) to be set."
            )
        self.config = config
        self._http_client = http_client

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        task_name: str = "",
    ) -> LLMStructuredResponse[T]:
        del task_name
        schema_json = json.dumps(response_model.model_json_schema(), ensure_ascii=False)
        augmented_system = (
            f"{system_prompt}\n\n"
            "Return ONLY a valid JSON object strictly matching this JSON Schema:\n"
            f"{schema_json}"
        )
        endpoint = resolve_anthropic_messages_url(self.config.base_url)
        headers = {
            "x-api-key": self.config.api_key or "",
            "anthropic-version": self.config.anthropic_version,
            "content-type": "application/json",
        }
        body = {
            "model": self.config.model,
            "max_tokens": self.config.max_tokens,
            "temperature": self.config.temperature,
            "system": augmented_system,
            "messages": [{"role": "user", "content": user_prompt}],
        }

        try:
            if self._http_client is not None:
                resp = self._http_client.post(endpoint, headers=headers, json=body)
            else:
                with httpx.Client(timeout=self.config.timeout_s) as client:
                    resp = client.post(endpoint, headers=headers, json=body)
        except httpx.HTTPError as exc:
            raise LLMClientError(f"Anthropic-compatible API request failed: {exc}") from exc

        if resp.status_code < 200 or resp.status_code >= 300:
            raise LLMClientError(
                f"Anthropic-compatible API returned HTTP {resp.status_code}: {resp.text[:500]}"
            )

        try:
            data = resp.json()
        except ValueError as exc:
            raise LLMClientError(
                f"Anthropic-compatible API returned invalid JSON envelope: {exc}"
            ) from exc

        content_blocks = data.get("content") if isinstance(data, dict) else None
        text_parts = [
            str(block.get("text", ""))
            for block in (content_blocks or [])
            if isinstance(block, dict) and block.get("type") == "text"
        ]
        raw_text = "".join(text_parts)
        parsed = _validate_structured_json(raw_text, response_model)

        usage_obj = data.get("usage") if isinstance(data, dict) else None
        in_tok = usage_obj.get("input_tokens") if isinstance(usage_obj, dict) else None
        out_tok = usage_obj.get("output_tokens") if isinstance(usage_obj, dict) else None
        total_tok = (
            int(in_tok) + int(out_tok)
            if isinstance(in_tok, int) and isinstance(out_tok, int)
            else None
        )
        usage = LLMUsage(
            provider="anthropic_compat",
            model=self.config.model,
            prompt_tokens=in_tok if isinstance(in_tok, int) else None,
            completion_tokens=out_tok if isinstance(out_tok, int) else None,
            total_tokens=total_tok,
        )
        return LLMStructuredResponse(parsed=parsed, raw_text=raw_text, usage=usage)


MockHandler = Callable[[str, str, str, type[Any]], Any]


class MockLLMClient(BaseLLMClient):
    """Deterministic zero-network mock client for offline unit tests and dry-runs.

    Can be configured with scripted per-task payloads (dict, JSON string,
    Pydantic model, or callable). Otherwise synthesizes grounded, schema-valid
    responses directly from the structured JSON context embedded in ``user_prompt``.
    """

    def __init__(
        self,
        responses: dict[str, Any] | None = None,
        *,
        model: str = "mock-deterministic-v1",
    ) -> None:
        self.responses = dict(responses or {})
        self.model = model
        self.call_history: list[str] = []

    def generate_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        task_name: str = "",
    ) -> LLMStructuredResponse[T]:
        self.call_history.append(task_name)
        usage = LLMUsage(
            provider="mock",
            model=self.model,
            prompt_tokens=len(user_prompt) // 4,
            completion_tokens=128,
            total_tokens=(len(user_prompt) // 4) + 128,
        )

        if task_name in self.responses:
            override = self.responses[task_name]
            payload = (
                override(task_name, system_prompt, user_prompt, response_model)
                if callable(override)
                else override
            )
            if isinstance(payload, response_model):
                raw_text = payload.model_dump_json()
                return LLMStructuredResponse(parsed=payload, raw_text=raw_text, usage=usage)
            if isinstance(payload, BaseModel):
                raw_text = payload.model_dump_json()
                parsed = _validate_structured_json(raw_text, response_model)
                return LLMStructuredResponse(parsed=parsed, raw_text=raw_text, usage=usage)
            if isinstance(payload, str):
                parsed = _validate_structured_json(payload, response_model)
                return LLMStructuredResponse(parsed=parsed, raw_text=payload, usage=usage)
            try:
                parsed = response_model.model_validate(payload)
            except ValidationError as exc:
                raise LLMSchemaValidationError(
                    f"Mock override failed {response_model.__name__} validation: {exc}"
                ) from exc
            return LLMStructuredResponse(
                parsed=parsed, raw_text=parsed.model_dump_json(), usage=usage
            )

        synthesized = self._build_grounded_default(task_name, user_prompt, response_model)
        parsed = response_model.model_validate(synthesized)
        return LLMStructuredResponse(
            parsed=parsed, raw_text=parsed.model_dump_json(), usage=usage
        )

    def _build_grounded_default(
        self,
        task_name: str,
        user_prompt: str,
        response_model: type[T],
    ) -> dict[str, Any]:
        ctx = _extract_embedded_json_block(user_prompt, "CONTEXT_JSON:")
        if task_name == "policy_scorer":
            return self._default_policy_score(ctx)
        if task_name == "bull_liquidity_analyst":
            return self._default_bull_argument(ctx)
        if task_name == "bear_balance_sheet_auditor":
            return self._default_bear_argument(ctx)
        if task_name == "risk_judge":
            return self._default_risk_judge(ctx)
        raise LLMSchemaValidationError(
            f"MockLLMClient has no default generator for task {task_name!r} "
            f"({response_model.__name__}); provide an explicit response override."
        )

    @staticmethod
    def _default_policy_score(ctx: dict[str, Any]) -> dict[str, Any]:
        raw_diffs = ctx.get("raw_diffs", [])
        source = str(ctx.get("source", "FOMC"))
        removed_blob = " ".join(
            " ".join(d.get("removed_phrases", [])) for d in raw_diffs if isinstance(d, dict)
        ).lower()
        added_blob = " ".join(
            " ".join(d.get("added_phrases", [])) for d in raw_diffs if isinstance(d, dict)
        ).lower()
        current_lower = str(ctx.get("current_text", "")).lower()

        backstop = any(k in current_lower for k in ("standing repo", "liquidity facility", "emergency"))
        if "at least" in removed_blob or "additional policy firming" in added_blob:
            score, tier = 0.5, "MODERATELY_HAWKISH"
            summary = f"{source} wording tightened via removed/modified forward guidance phrases."
        elif "additional policy firming" in removed_blob or "cut" in added_blob or backstop:
            score, tier = -0.5, "MODERATELY_DOVISH"
            summary = f"{source} wording shifted more accommodative with reduced tightening bias."
        else:
            score, tier = 0.0, "NEUTRAL_DATA_DEPENDENT"
            summary = f"{source} communication remains data-dependent without decisive guidance shift."

        diff_items = []
        for diff in raw_diffs:
            if not isinstance(diff, dict):
                continue
            rem = " ".join(diff.get("removed_phrases", [])).lower()
            direction = "HAWKISH" if "at least" in rem else ("DOVISH" if backstop else "NEUTRAL")
            diff_items.append(
                {
                    "change_type": diff.get("change_type", "MODIFIED"),
                    "previous_sentence": diff.get("previous_sentence"),
                    "current_sentence": diff.get("current_sentence"),
                    "removed_phrases": list(diff.get("removed_phrases", [])),
                    "added_phrases": list(diff.get("added_phrases", [])),
                    "signal_direction": direction,
                    "semantic_impact": "Deterministic wording diff extracted from official text.",
                }
            )
        return {
            "source": source,
            "document_date": ctx.get("document_date"),
            "hawk_dove_score": score,
            "tier": tier,
            "confidence": 0.7,
            "key_shift_summary": summary,
            "policy_backstop_signal": backstop,
            "transmission_channels": ["funding_rates", "term_premium"],
            "sentence_diffs": diff_items,
        }

    @staticmethod
    def _pick_citations(registry: dict[str, Any], keys: list[str]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for k in keys:
            if k in registry and registry[k] is not None:
                out.append({"metric_key": k, "cited_value": registry[k]})
        return out

    @classmethod
    def _default_bull_argument(cls, ctx: dict[str, Any]) -> dict[str, Any]:
        reg = ctx.get("ground_truth_registry", {})
        plumbing = reg.get("plumbing_status", "GREEN")
        regime = reg.get("regime_state", "CALM")
        cv_tags = {
            k.removeprefix("cross_validation_tag."): v
            for k, v in reg.items()
            if k.startswith("cross_validation_tag.")
        }
        meltup_assets = [a for a, t in cv_tags.items() if t == "LIQUIDITY_DRIVEN_MELTUP"]
        citations = cls._pick_citations(
            reg,
            [
                "plumbing_status",
                "regime_state",
                "liquidity_plumbing.net_liquidity_usd_m",
                "liquidity_plumbing.sofr_iorb_spread_bps",
                "rates_credit.ebp_bps",
                "fx_offshore.basis_bps",
                "positioning_flows.spy_tlt_corr_60d",
            ],
        )
        for asset in meltup_assets:
            citations.extend(
                cls._pick_citations(
                    reg,
                    [f"cross_validation_tag.{asset}", f"criticality.{asset}.lppls_pos_ci"],
                )
            )

        crit_note = (
            f"LIQUIDITY_DRIVEN_MELTUP active for {', '.join(meltup_assets)}; avoid premature naked shorts and favor defined-risk upside convexity."
            if meltup_assets
            else "No liquidity melt-up override triggered; rely on deterministic plumbing and regime state."
        )
        return {
            "role": "BULL_LIQUIDITY_ANALYST",
            "thesis_summary": (
                f"Constructive liquidity thesis anchored to plumbing_status={plumbing} and regime_state={regime}."
            ),
            "key_points": [
                "Evaluate net liquidity trajectory strictly on Wednesday point-in-time alignment.",
                "Monitor money market spread containment and credit resilience before reducing risk.",
            ],
            "criticality_assessment": crit_note,
            "rebuttal_points": [],
            "citations": citations,
        }

    @classmethod
    def _default_bear_argument(cls, ctx: dict[str, Any]) -> dict[str, Any]:
        reg = ctx.get("ground_truth_registry", {})
        plumbing = reg.get("plumbing_status", "AMBER")
        cv_tags = {
            k.removeprefix("cross_validation_tag."): v
            for k, v in reg.items()
            if k.startswith("cross_validation_tag.")
        }
        fragile_assets = [a for a, t in cv_tags.items() if t == "HIGH_FRAGILITY_PHASE_TRANSITION"]
        citations = cls._pick_citations(
            reg,
            [
                "plumbing_status",
                "regime_state",
                "liquidity_plumbing.on_rrp_ratio",
                "liquidity_plumbing.srf_20d_max_usd_m",
                "rates_credit.implied_real_10y_pct",
                "rates_credit.acm_tp10_bps",
                "positioning_flows.risk_parity_gross_leverage",
                "positioning_flows.spy_tlt_corr_60d",
            ],
        )
        for asset in fragile_assets:
            citations.extend(
                cls._pick_citations(
                    reg,
                    [f"cross_validation_tag.{asset}", f"criticality.{asset}.lppls_pos_ci"],
                )
            )
        crit_note = (
            f"HIGH_FRAGILITY_PHASE_TRANSITION active for {', '.join(fragile_assets)}; enforce 50% long cap reduction and convex put-spread hedging."
            if fragile_assets
            else "Audit tail fragility across reserve buffers, term premium, and systematic deleveraging leverage."
        )
        return {
            "role": "BEAR_BALANCE_SHEET_AUDITOR",
            "thesis_summary": (
                f"Balance-sheet fragility audit focusing on dealer capacity and plumbing_status={plumbing}."
            ),
            "key_points": [
                "Inspect ON RRP buffer depletion and any SRF take-up spikes as plumbing stress warnings.",
                "Stress-test risk-parity gross leverage against positive equity-bond correlation shifts.",
            ],
            "criticality_assessment": crit_note,
            "rebuttal_points": [
                "Headline calm conditions can mask non-linear deleveraging risk when reserve buffers thin.",
            ],
            "citations": citations,
        }

    @classmethod
    def _default_risk_judge(cls, ctx: dict[str, Any]) -> dict[str, Any]:
        reg = ctx.get("ground_truth_registry", {})
        plumbing = reg.get("plumbing_status", "GREEN")
        regime = reg.get("regime_state", "CALM")
        cv_tags = {
            k.removeprefix("cross_validation_tag."): v
            for k, v in reg.items()
            if k.startswith("cross_validation_tag.")
        }
        citations = cls._pick_citations(
            reg,
            [
                "plumbing_status",
                "regime_state",
                "liquidity_plumbing.srf_20d_max_usd_m",
                "liquidity_plumbing.sofr_iorb_spread_bps",
                "rates_credit.quadrant_20d",
                "fx_offshore.basis_bps",
                "positioning_flows.spy_tlt_corr_60d",
                "risk_controls.any_kill_switch_triggered",
            ],
        )
        ideas: list[dict[str, Any]] = []
        for asset, tag in cv_tags.items():
            if tag == "LIQUIDITY_DRIVEN_MELTUP":
                ideas.append(
                    {
                        "asset_or_theme": asset,
                        "structure_type": "CALL_OPTION_REPLACEMENT",
                        "rationale": "Liquidity melt-up gate active: forbid naked shorts and replace linear longs with upside calls.",
                        "sizing_guardrail": "Defined-risk premium budget only; strictly forbid naked shorts.",
                        "linked_cross_validation_tag": tag,
                    }
                )
            elif tag == "HIGH_FRAGILITY_PHASE_TRANSITION":
                ideas.append(
                    {
                        "asset_or_theme": asset,
                        "structure_type": "CONVEX_PUT_SPREAD_HEDGE",
                        "rationale": "Fragile positive bubble under tight/crowded plumbing: reduce linear long cap by 50%.",
                        "sizing_guardrail": "Cap linear long at 0.5x baseline volatility budget; forbid chasing highs.",
                        "linked_cross_validation_tag": tag,
                    }
                )
            elif tag == "FORCED_LIQUIDATION_EXHAUSTION":
                ideas.append(
                    {
                        "asset_or_theme": asset,
                        "structure_type": "STAGED_ASYMMETRIC_REBOUND",
                        "rationale": "Short exhaustion circuit breaker triggered under washout/backstop.",
                        "sizing_guardrail": "Staged defined-risk upside structures only.",
                        "linked_cross_validation_tag": tag,
                    }
                )
        if not ideas:
            ideas.append(
                {
                    "asset_or_theme": "CORE_PORTFOLIO",
                    "structure_type": "CASH_OR_WAIT",
                    "rationale": "No confirmed dual-gate phase transition; defer posture to HMM regime and yield curve quadrant.",
                    "sizing_guardrail": "Volatility-scaled notional budget with mandatory human review.",
                    "linked_cross_validation_tag": "ORDERLY_REPRICING",
                }
            )

        redlines = [
            {
                "metric_key": "liquidity_plumbing.srf_20d_max_usd_m",
                "current_value": reg.get("liquidity_plumbing.srf_20d_max_usd_m"),
                "trigger_condition": "Any single-day SRF take-up exceeding 10,000 USD_M signals AMBER/RED funding stress.",
                "linked_kill_switch_layer": "PLUMBING_NORMALIZATION_5D",
                "action_if_breached": "Escalate plumbing review and tighten linear risk caps.",
            },
            {
                "metric_key": "positioning_flows.spy_tlt_corr_60d",
                "current_value": reg.get("positioning_flows.spy_tlt_corr_60d"),
                "trigger_condition": "Sustained positive 60d equity-bond correlation above 0.25 reduces effective independent bets.",
                "linked_kill_switch_layer": None,
                "action_if_breached": "Re-audit portfolio ENB and substitute convex hedges.",
            },
        ]
        return {
            "executive_summary": (
                f"Risk judge synthesis under regime_state={regime} and plumbing_status={plumbing}. "
                "Human-in-the-loop approval is mandatory before any execution."
            ),
            "regime_and_plumbing_synthesis": (
                f"Deterministic snapshot reports regime={regime} and plumbing={plumbing}; "
                "all recommendations strictly obey cross-validation hard constraints."
            ),
            "bull_points_validated": [
                "Arguments anchored to verified Wednesday net liquidity and spread facts.",
            ],
            "bear_points_validated": [
                "Tail stress monitoring of reserve buffers, SRF spikes, and correlation regime shifts.",
            ],
            "rejected_claims": [],
            "convex_expression_recommendations": ideas,
            "weekly_watch_redlines": redlines,
            "citations": citations,
            "human_approval_required": True,
        }


def create_llm_client(
    config: LLMConfig | None = None,
    *,
    settings: Settings | None = None,
) -> BaseLLMClient:
    """Instantiate the configured pluggable LLM client (defaults to offline MockLLMClient)."""
    if config is None:
        cfg_settings = settings or Settings()
        provider = cfg_settings.llm_provider
        api_key = cfg_settings.llm_api_key
        if api_key is None:
            if provider == "openai_compat":
                api_key = cfg_settings.openai_api_key
            elif provider == "anthropic_compat":
                api_key = cfg_settings.anthropic_api_key
            elif provider == "gemini":
                api_key = cfg_settings.gemini_api_key
        config = LLMConfig(
            provider=provider,
            model=cfg_settings.llm_model,
            api_key=api_key,
            base_url=cfg_settings.llm_base_url,
            temperature=cfg_settings.llm_temperature,
            max_tokens=cfg_settings.llm_max_tokens,
            anthropic_version=cfg_settings.anthropic_version,
            timeout_s=cfg_settings.llm_timeout_s,
        )

    if config.provider == "mock":
        return MockLLMClient(model=config.model if config.model else "mock-deterministic-v1")
    if config.provider == "openai_compat":
        return OpenAICompatibleLLMClient(config)
    if config.provider == "anthropic_compat":
        return AnthropicCompatibleLLMClient(config)
    if config.provider == "gemini":
        return GeminiLLMClient(config)
    raise LLMClientError(f"Unsupported LLM provider: {config.provider!r}")
