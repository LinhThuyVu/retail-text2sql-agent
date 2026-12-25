"""Abstract LLM client protocol, Google Gemini & Anthropic Claude structured-output clients, and provider factory."""

from __future__ import annotations

import re
import time
from typing import Any, Protocol, TypeVar, runtime_checkable

from google import genai
from google.genai import types
from pydantic import BaseModel

from backend.app.agent.prompts import (
    ANSWER_SYNTHESIS_SYSTEM_PROMPT,
    SQL_GENERATION_SYSTEM_PROMPT,
    build_answer_synthesis_user_prompt,
    build_sql_generation_user_prompt,
)
from backend.app.core.config import Settings, get_settings
from backend.app.schemas.agent import (
    AnswerSynthesisOutput,
    SQLGenerationOutput,
    TokenUsage,
)

TModel = TypeVar("TModel", bound=BaseModel)

_PLACEHOLDER_KEYS = {
    "",
    "your_gemini_api_key_here",
    "your_anthropic_api_key_here",
    "changeme",
    "none",
}
_DEFAULT_TRANSIENT_MAX_RETRIES = 2
_DEFAULT_TRANSIENT_BACKOFF_SECONDS: tuple[float, ...] = (2.0, 4.0)
_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


class LLMClientError(RuntimeError):
    """Raised when the LLM provider is misconfigured, unreachable, or returns invalid output."""


@runtime_checkable
class BaseLLMClient(Protocol):
    """Protocol for Text-to-SQL LLM clients (enables deterministic mock injection in tests)."""

    def generate_sql(
        self,
        *,
        question: str,
        schema_context: str,
        glossary_context: str,
        previous_sql: str | None = None,
        error_feedback: str | None = None,
        attempt: int = 0,
    ) -> tuple[SQLGenerationOutput, TokenUsage]:
        """Generate structured SQL plan (or repair a previous failed SQL)."""
        ...

    def synthesize_answer(
        self,
        *,
        question: str,
        sql: str,
        columns: list[str],
        rows: list[dict[str, Any]],
        row_count: int,
    ) -> tuple[AnswerSynthesisOutput, TokenUsage]:
        """Synthesize a data-grounded natural language answer and ChartConfig."""
        ...


def _extract_gemini_token_usage(response: Any) -> TokenUsage:
    """Safely extract TokenUsage from google-genai GenerateContentResponse.usage_metadata."""
    usage = getattr(response, "usage_metadata", None)
    if usage is None:
        return TokenUsage()

    input_tokens = int(getattr(usage, "prompt_token_count", None) or 0)
    output_tokens = int(getattr(usage, "candidates_token_count", None) or 0)
    total_raw = getattr(usage, "total_token_count", None)
    total_tokens = int(total_raw) if total_raw is not None else (input_tokens + output_tokens)
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=total_tokens,
    )


def _extract_anthropic_token_usage(response: Any) -> TokenUsage:
    """Safely extract TokenUsage from Anthropic Message.usage."""
    usage = getattr(response, "usage", None)
    if usage is None:
        return TokenUsage()

    input_tokens = int(getattr(usage, "input_tokens", None) or 0)
    output_tokens = int(getattr(usage, "output_tokens", None) or 0)
    return TokenUsage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        total_tokens=input_tokens + output_tokens,
    )


def _is_transient_503_error(exc: Exception) -> bool:
    """Return True ONLY for transient 503 UNAVAILABLE errors; never True for 429 RESOURCE_EXHAUSTED."""
    code = getattr(exc, "code", None)
    status_code = getattr(exc, "status_code", None)
    status_str = str(getattr(exc, "status", "") or "").upper()
    msg_upper = str(exc).upper()

    if code == 429 or status_code == 429 or "429" in msg_upper or "RESOURCE_EXHAUSTED" in msg_upper:
        return False

    if code == 503 or status_code == 503 or status_str == "UNAVAILABLE":
        return True

    return "503" in msg_upper and "UNAVAILABLE" in msg_upper


def _is_unsupported_thinking_error(exc: Exception) -> bool:
    """Return True if Gemini rejected ThinkingConfig / thinking_budget as unsupported for this model."""
    msg_upper = str(exc).upper()
    code = getattr(exc, "code", None)
    status_code = getattr(exc, "status_code", None)
    is_bad_request = (
        code == 400
        or status_code == 400
        or "400" in msg_upper
        or "INVALID_ARGUMENT" in msg_upper
        or isinstance(exc, (TypeError, ValueError))
    )
    return is_bad_request and "THINKING" in msg_upper


def _is_transient_anthropic_error(exc: Exception) -> bool:
    """Return True ONLY for transient Anthropic 529 (overloaded) / 503 errors; fail-fast on 429/401."""
    code = getattr(exc, "code", None)
    status_code = getattr(exc, "status_code", None)
    msg_upper = str(exc).upper()

    # Never retry rate limit (429) or auth failure (401)
    if (
        code in (429, 401)
        or status_code in (429, 401)
        or "429" in msg_upper
        or "401" in msg_upper
        or "RATE_LIMIT" in msg_upper
        or "AUTHENTICATION_ERROR" in msg_upper
    ):
        return False

    if code in (529, 503) or status_code in (529, 503):
        return True

    return (
        "529" in msg_upper
        or "OVERLOADED" in msg_upper
        or ("503" in msg_upper and "UNAVAILABLE" in msg_upper)
    )


class GeminiLLMClient:
    """Production Gemini API client using google-genai with Pydantic Structured Output."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model_name: str | None = None,
        temperature: float = 0.0,
        sql_thinking_budget: int | None = None,
        synthesis_thinking_budget: int | None = None,
        transient_max_retries: int = _DEFAULT_TRANSIENT_MAX_RETRIES,
        transient_backoff_seconds: tuple[float, ...] = _DEFAULT_TRANSIENT_BACKOFF_SECONDS,
        client: Any | None = None,
    ) -> None:
        settings = get_settings()
        if client is None:
            resolved_key = (api_key if api_key is not None else settings.GEMINI_API_KEY).strip()
            if resolved_key.lower() in _PLACEHOLDER_KEYS:
                raise LLMClientError(
                    "GEMINI_API_KEY is missing or still set to placeholder value. "
                    "Please configure a valid GEMINI_API_KEY in your .env file."
                )
            self._client = genai.Client(api_key=resolved_key)
        else:
            self._client = client

        self._model_name = model_name or settings.GEMINI_MODEL
        self._temperature = temperature
        self._sql_thinking_budget = (
            sql_thinking_budget
            if sql_thinking_budget is not None
            else settings.GEMINI_SQL_THINKING_BUDGET
        )
        self._synthesis_thinking_budget = (
            synthesis_thinking_budget
            if synthesis_thinking_budget is not None
            else settings.GEMINI_SYNTHESIS_THINKING_BUDGET
        )
        self._transient_max_retries = max(0, int(transient_max_retries))
        self._transient_backoff_seconds = transient_backoff_seconds

    @property
    def model_name(self) -> str:
        return self._model_name

    def _build_config(
        self,
        *,
        system_prompt: str,
        response_model: type[TModel],
        thinking_budget: int | None = None,
        thinking_level: str | None = None,
    ) -> types.GenerateContentConfig:
        config_kwargs: dict[str, Any] = {
            "system_instruction": system_prompt,
            "temperature": self._temperature,
            "response_mime_type": "application/json",
            "response_schema": response_model,
        }
        if thinking_budget is not None:
            config_kwargs["thinking_config"] = types.ThinkingConfig(
                thinking_budget=thinking_budget
            )
        elif thinking_level is not None:
            config_kwargs["thinking_config"] = types.ThinkingConfig(
                thinking_level=thinking_level
            )
        return types.GenerateContentConfig(**config_kwargs)

    def _call_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[TModel],
        thinking_budget: int | None = None,
    ) -> tuple[TModel, TokenUsage]:
        # Build ordered fallback configs: requested budget -> LOW level (if budget==0) -> no thinking_config
        candidate_configs: list[types.GenerateContentConfig] = [
            self._build_config(
                system_prompt=system_prompt,
                response_model=response_model,
                thinking_budget=thinking_budget,
            )
        ]
        if thinking_budget is not None:
            if thinking_budget == 0:
                candidate_configs.append(
                    self._build_config(
                        system_prompt=system_prompt,
                        response_model=response_model,
                        thinking_level="LOW",
                    )
                )
            candidate_configs.append(
                self._build_config(
                    system_prompt=system_prompt,
                    response_model=response_model,
                )
            )

        response: Any = None
        for cfg_idx, config in enumerate(candidate_configs):
            fallback_triggered = False
            for retry_idx in range(self._transient_max_retries + 1):
                try:
                    response = self._client.models.generate_content(
                        model=self._model_name,
                        contents=user_prompt,
                        config=config,
                    )
                    break
                except Exception as exc:
                    if (
                        cfg_idx < len(candidate_configs) - 1
                        and _is_unsupported_thinking_error(exc)
                    ):
                        fallback_triggered = True
                        break
                    if _is_transient_503_error(exc) and retry_idx < self._transient_max_retries:
                        backoff = (
                            self._transient_backoff_seconds[
                                min(retry_idx, len(self._transient_backoff_seconds) - 1)
                            ]
                            if self._transient_backoff_seconds
                            else 0.0
                        )
                        if backoff > 0:
                            time.sleep(backoff)
                        continue
                    raise LLMClientError(
                        f"Gemini API call failed ({self._model_name}): {exc}"
                    ) from exc

            if not fallback_triggered:
                break

        usage = _extract_gemini_token_usage(response)

        parsed = getattr(response, "parsed", None)
        if isinstance(parsed, response_model):
            return parsed, usage

        raw_text = getattr(response, "text", None)
        if not raw_text:
            raise LLMClientError("Gemini API returned an empty response body.")

        try:
            validated = response_model.model_validate_json(raw_text)
        except Exception as exc:
            raise LLMClientError(
                f"Gemini API returned invalid JSON for {response_model.__name__}: {exc}"
            ) from exc

        return validated, usage

    def generate_sql(
        self,
        *,
        question: str,
        schema_context: str,
        glossary_context: str,
        previous_sql: str | None = None,
        error_feedback: str | None = None,
        attempt: int = 0,
    ) -> tuple[SQLGenerationOutput, TokenUsage]:
        user_prompt = build_sql_generation_user_prompt(
            question=question,
            schema_context=schema_context,
            glossary_context=glossary_context,
            previous_sql=previous_sql,
            error_feedback=error_feedback,
            attempt=attempt,
        )
        return self._call_structured(
            system_prompt=SQL_GENERATION_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=SQLGenerationOutput,
            thinking_budget=self._sql_thinking_budget,
        )

    def synthesize_answer(
        self,
        *,
        question: str,
        sql: str,
        columns: list[str],
        rows: list[dict[str, Any]],
        row_count: int,
    ) -> tuple[AnswerSynthesisOutput, TokenUsage]:
        user_prompt = build_answer_synthesis_user_prompt(
            question=question,
            sql=sql,
            columns=columns,
            rows=rows,
            row_count=row_count,
        )
        return self._call_structured(
            system_prompt=ANSWER_SYNTHESIS_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=AnswerSynthesisOutput,
            thinking_budget=self._synthesis_thinking_budget,
        )


class AnthropicLLMClient:
    """Production Anthropic Claude client using forced Tool Use for Pydantic Structured Output."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        model_name: str | None = None,
        max_tokens: int = 2048,
        transient_max_retries: int = _DEFAULT_TRANSIENT_MAX_RETRIES,
        transient_backoff_seconds: tuple[float, ...] = _DEFAULT_TRANSIENT_BACKOFF_SECONDS,
        client: Any | None = None,
    ) -> None:
        settings = get_settings()
        if client is None:
            resolved_key = (
                api_key if api_key is not None else settings.ANTHROPIC_API_KEY
            ).strip()
            if resolved_key.lower() in _PLACEHOLDER_KEYS:
                raise LLMClientError(
                    "ANTHROPIC_API_KEY is missing or still set to placeholder value. "
                    "Please configure a valid ANTHROPIC_API_KEY in your .env file."
                )
            try:
                import anthropic
            except ImportError as exc:
                raise LLMClientError(
                    "The 'anthropic' package is not installed in the active environment. "
                    "Install dependencies via: pip install -e \".[dev]\""
                ) from exc
            self._client = anthropic.Anthropic(api_key=resolved_key)
        else:
            self._client = client

        self._model_name = model_name or settings.ANTHROPIC_MODEL
        self._max_tokens = max_tokens
        self._transient_max_retries = max(0, int(transient_max_retries))
        self._transient_backoff_seconds = transient_backoff_seconds

    @property
    def model_name(self) -> str:
        return self._model_name

    @staticmethod
    def _build_json_schema(response_model: type[TModel]) -> dict[str, Any]:
        """Build Anthropic-compatible strict JSON schema using anthropic.transform_schema when available."""
        try:
            import anthropic

            if hasattr(anthropic, "transform_schema"):
                return dict(anthropic.transform_schema(response_model))
        except ImportError:
            pass
        schema = response_model.model_json_schema()
        schema.setdefault("additionalProperties", False)
        return schema

    def _call_structured(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        response_model: type[TModel],
    ) -> tuple[TModel, TokenUsage]:
        json_schema = self._build_json_schema(response_model)
        output_config: dict[str, Any] = {
            "format": {
                "type": "json_schema",
                "schema": json_schema,
            }
        }

        response: Any = None
        for retry_idx in range(self._transient_max_retries + 1):
            try:
                response = self._client.messages.create(
                    model=self._model_name,
                    max_tokens=self._max_tokens,
                    system=system_prompt,
                    messages=[{"role": "user", "content": user_prompt}],
                    output_config=output_config,
                )
                break
            except Exception as exc:
                if _is_transient_anthropic_error(exc) and retry_idx < self._transient_max_retries:
                    backoff = (
                        self._transient_backoff_seconds[
                            min(retry_idx, len(self._transient_backoff_seconds) - 1)
                        ]
                        if self._transient_backoff_seconds
                        else 0.0
                    )
                    if backoff > 0:
                        time.sleep(backoff)
                    continue
                raise LLMClientError(
                    f"Anthropic API call failed ({self._model_name}): {exc}"
                ) from exc

        usage = _extract_anthropic_token_usage(response)
        content_blocks = getattr(response, "content", None) or []

        # 1. Preferred path: native structured output JSON text block
        text_parts = [
            str(getattr(block, "text", ""))
            for block in content_blocks
            if getattr(block, "type", None) == "text"
        ]
        raw_text = "\n".join(text_parts).strip()
        if raw_text:
            fence_match = _JSON_FENCE_RE.search(raw_text)
            json_candidate = fence_match.group(1).strip() if fence_match else raw_text
            try:
                return response_model.model_validate_json(json_candidate), usage
            except Exception as exc:
                raise LLMClientError(
                    f"Anthropic API returned invalid JSON for {response_model.__name__}: {exc}"
                ) from exc

        # 2. Fallback path: tool_use block if returned by a custom/mock client
        for block in content_blocks:
            if getattr(block, "type", None) == "tool_use":
                tool_input = getattr(block, "input", None)
                if isinstance(tool_input, dict):
                    try:
                        return response_model.model_validate(tool_input), usage
                    except Exception as exc:
                        raise LLMClientError(
                            f"Anthropic tool_use payload failed {response_model.__name__} validation: {exc}"
                        ) from exc

        raise LLMClientError("Anthropic API returned no structured JSON or tool_use content.")

    def generate_sql(
        self,
        *,
        question: str,
        schema_context: str,
        glossary_context: str,
        previous_sql: str | None = None,
        error_feedback: str | None = None,
        attempt: int = 0,
    ) -> tuple[SQLGenerationOutput, TokenUsage]:
        user_prompt = build_sql_generation_user_prompt(
            question=question,
            schema_context=schema_context,
            glossary_context=glossary_context,
            previous_sql=previous_sql,
            error_feedback=error_feedback,
            attempt=attempt,
        )
        return self._call_structured(
            system_prompt=SQL_GENERATION_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=SQLGenerationOutput,
        )

    def synthesize_answer(
        self,
        *,
        question: str,
        sql: str,
        columns: list[str],
        rows: list[dict[str, Any]],
        row_count: int,
    ) -> tuple[AnswerSynthesisOutput, TokenUsage]:
        user_prompt = build_answer_synthesis_user_prompt(
            question=question,
            sql=sql,
            columns=columns,
            rows=rows,
            row_count=row_count,
        )
        return self._call_structured(
            system_prompt=ANSWER_SYNTHESIS_SYSTEM_PROMPT,
            user_prompt=user_prompt,
            response_model=AnswerSynthesisOutput,
        )


def create_llm_client(
    settings: Settings | None = None,
    *,
    provider: str | None = None,
    model_name: str | None = None,
) -> BaseLLMClient:
    """Provider-agnostic factory returning GeminiLLMClient or AnthropicLLMClient."""
    cfg = settings or get_settings()
    resolved_provider = (provider or cfg.LLM_PROVIDER or "gemini").strip().lower()

    if resolved_provider == "gemini":
        return GeminiLLMClient(
            api_key=cfg.GEMINI_API_KEY,
            model_name=model_name or cfg.GEMINI_MODEL,
            sql_thinking_budget=cfg.GEMINI_SQL_THINKING_BUDGET,
            synthesis_thinking_budget=cfg.GEMINI_SYNTHESIS_THINKING_BUDGET,
        )
    if resolved_provider == "anthropic":
        return AnthropicLLMClient(
            api_key=cfg.ANTHROPIC_API_KEY,
            model_name=model_name or cfg.ANTHROPIC_MODEL,
        )
    raise LLMClientError(
        f"Unsupported LLM_PROVIDER: {resolved_provider!r}. Expected 'gemini' or 'anthropic'."
    )
