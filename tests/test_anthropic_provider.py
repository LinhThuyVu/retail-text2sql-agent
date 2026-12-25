"""Offline unit tests for AnthropicLLMClient and provider-agnostic create_llm_client factory."""

from __future__ import annotations

import inspect
import sys
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from backend.app.agent.llm_client import (
    AnthropicLLMClient,
    BaseLLMClient,
    GeminiLLMClient,
    LLMClientError,
    create_llm_client,
)
from backend.app.api.deps import is_llm_configured
from backend.app.core.config import Settings


class _ScriptedAnthropicSDKClient:
    """Minimal mock mimicking anthropic.Anthropic().messages.create(...)."""

    def __init__(self, outcomes: list[Any]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[dict[str, Any]] = []
        self.messages = self

    def create(self, **kwargs: Any) -> Any:
        idx = len(self.calls)
        self.calls.append(kwargs)
        outcome = self._outcomes[min(idx, len(self._outcomes) - 1)]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def _make_tool_use_response(
    tool_input: dict[str, Any],
    *,
    input_tokens: int = 310,
    output_tokens: int = 85,
) -> SimpleNamespace:
    return SimpleNamespace(
        content=[SimpleNamespace(type="tool_use", name="emit_output", input=tool_input)],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


def _make_text_json_response(
    raw_text: str,
    *,
    input_tokens: int = 200,
    output_tokens: int = 50,
) -> SimpleNamespace:
    return SimpleNamespace(
        content=[SimpleNamespace(type="text", text=raw_text)],
        usage=SimpleNamespace(input_tokens=input_tokens, output_tokens=output_tokens),
    )


# ---------------------------------------------------------------------------
# 1. Provider Factory & Settings Tests
# ---------------------------------------------------------------------------


def test_factory_selects_gemini_and_anthropic_and_validates_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Default provider is gemini
    default_cfg = Settings(_env_file=None)
    assert default_cfg.LLM_PROVIDER == "gemini"
    assert default_cfg.ANTHROPIC_MODEL == "claude-sonnet-5-6"
    assert default_cfg.active_model_name == default_cfg.GEMINI_MODEL

    # Gemini missing key -> clear LLMClientError
    with pytest.raises(LLMClientError, match="GEMINI_API_KEY"):
        create_llm_client(Settings(LLM_PROVIDER="gemini", GEMINI_API_KEY="", _env_file=None))

    # Gemini valid key -> GeminiLLMClient
    gem_cfg = Settings(
        LLM_PROVIDER="gemini",
        GEMINI_API_KEY="dummy-gemini-key-offline",
        GEMINI_MODEL="gemini-2.5-flash",
        _env_file=None,
    )
    assert is_llm_configured(gem_cfg) is True
    gem_client = create_llm_client(gem_cfg)
    assert isinstance(gem_client, GeminiLLMClient)
    assert gem_client.model_name == "gemini-2.5-flash"

    # Anthropic missing key -> clear LLMClientError
    anth_missing_cfg = Settings(
        LLM_PROVIDER="anthropic",
        ANTHROPIC_API_KEY="",
        _env_file=None,
    )
    assert is_llm_configured(anth_missing_cfg) is False
    assert anth_missing_cfg.active_model_name == "claude-sonnet-5-6"
    with pytest.raises(LLMClientError, match="ANTHROPIC_API_KEY"):
        create_llm_client(anth_missing_cfg)

    # Anthropic valid key (inject stub anthropic module so test runs 100% offline)
    fake_anthropic_mod = ModuleType("anthropic")

    class _DummyAnthropic:
        def __init__(self, api_key: str) -> None:
            self.api_key = api_key

    fake_anthropic_mod.Anthropic = _DummyAnthropic  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "anthropic", fake_anthropic_mod)

    anth_cfg = Settings(
        LLM_PROVIDER="anthropic",
        ANTHROPIC_API_KEY="dummy-anthropic-key-offline",
        ANTHROPIC_MODEL="claude-sonnet-5-6",
        _env_file=None,
    )
    assert is_llm_configured(anth_cfg) is True
    anth_client = create_llm_client(anth_cfg)
    assert isinstance(anth_client, AnthropicLLMClient)
    assert isinstance(anth_client, BaseLLMClient)
    assert anth_client.model_name == "claude-sonnet-5-6"

    # Unsupported provider override -> clear LLMClientError
    with pytest.raises(LLMClientError, match="Unsupported LLM_PROVIDER"):
        create_llm_client(gem_cfg, provider="unknown_provider")


# ---------------------------------------------------------------------------
# 2. AnthropicLLMClient Structured Output & Token Normalization
# ---------------------------------------------------------------------------


def test_anthropic_client_parses_sql_and_synthesis_with_token_usage() -> None:
    sql_resp = _make_tool_use_response(
        {
            "can_answer": True,
            "refusal_reason": None,
            "reasoning": "Count all non-cancelled orders.",
            "sql": "SELECT COUNT(*) AS total_orders FROM orders WHERE status != 'cancelled'",
            "assumptions": ["Excluded cancelled orders."],
        },
        input_tokens=512,
        output_tokens=128,
    )
    synth_resp = _make_text_json_response(
        '```json\n{"answer": "Có 9,238 đơn hàng không hủy.", "chart_config": {"chart_type": "none", "x_col": null, "y_cols": [], "title": null}}\n```',
        input_tokens=220,
        output_tokens=45,
    )
    sdk = _ScriptedAnthropicSDKClient([sql_resp, synth_resp])

    client = AnthropicLLMClient(model_name="claude-sonnet-5-6", client=sdk)

    sql_out, sql_usage = client.generate_sql(
        question="Tổng số đơn không hủy?",
        schema_context="schema",
        glossary_context="glossary",
    )
    assert sql_out.can_answer is True
    assert sql_out.sql == "SELECT COUNT(*) AS total_orders FROM orders WHERE status != 'cancelled'"
    assert sql_usage.input_tokens == 512
    assert sql_usage.output_tokens == 128
    assert sql_usage.total_tokens == 640
    # Verify native Structured Outputs via output_config (no forced tool_choice)
    assert sdk.calls[0]["output_config"]["format"]["type"] == "json_schema"
    assert "tool_choice" not in sdk.calls[0]
    assert sdk.calls[0]["model"] == "claude-sonnet-5-6"

    synth_out, synth_usage = client.synthesize_answer(
        question="Tổng số đơn không hủy?",
        sql=sql_out.sql,
        columns=["total_orders"],
        rows=[{"total_orders": 9238}],
        row_count=1,
    )
    assert "9,238" in synth_out.answer
    assert synth_out.chart_config.chart_type == "none"
    assert synth_usage.input_tokens == 220
    assert synth_usage.output_tokens == 45
    assert synth_usage.total_tokens == 265


# ---------------------------------------------------------------------------
# 3. AnthropicLLMClient Transient 529/503 Retry & 429/401 Fail-Fast
# ---------------------------------------------------------------------------


def test_anthropic_client_retries_transient_529_and_503_then_succeeds() -> None:
    err_529 = RuntimeError("Error code: 529 - {'type': 'overloaded_error', 'message': 'Overloaded'}")
    err_503 = RuntimeError("503 UNAVAILABLE - service temporarily unavailable")
    ok_resp = _make_tool_use_response(
        {
            "can_answer": True,
            "reasoning": "Recovered after transient errors.",
            "sql": "SELECT COUNT(*) FROM regions",
            "assumptions": [],
        },
        input_tokens=150,
        output_tokens=40,
    )
    sdk = _ScriptedAnthropicSDKClient([err_529, err_503, ok_resp])

    client = AnthropicLLMClient(
        model_name="claude-sonnet-5-6",
        transient_max_retries=2,
        transient_backoff_seconds=(0.0, 0.0),
        client=sdk,
    )

    out, usage = client.generate_sql(question="q", schema_context="s", glossary_context="g")
    assert out.can_answer is True
    assert out.sql == "SELECT COUNT(*) FROM regions"
    assert usage.total_tokens == 190
    assert len(sdk.calls) == 3


@pytest.mark.parametrize(
    "fatal_err_msg",
    [
        "Error code: 429 - {'type': 'rate_limit_error', 'message': 'Rate limit exceeded'}",
        "Error code: 401 - {'type': 'authentication_error', 'message': 'Invalid x-api-key'}",
    ],
)
def test_anthropic_client_fails_fast_without_retry_on_429_and_401(fatal_err_msg: str) -> None:
    sdk = _ScriptedAnthropicSDKClient([RuntimeError(fatal_err_msg)])

    client = AnthropicLLMClient(
        model_name="claude-sonnet-5-6",
        transient_max_retries=2,
        transient_backoff_seconds=(0.0, 0.0),
        client=sdk,
    )

    with pytest.raises(LLMClientError):
        client.generate_sql(question="q", schema_context="s", glossary_context="g")

    # Strictly 1 call, 0 retries
    assert len(sdk.calls) == 1


# ---------------------------------------------------------------------------
# 4. Real SDK Signature Compatibility Guard
# ---------------------------------------------------------------------------


def test_anthropic_client_kwargs_match_real_sdk_messages_create_signature() -> None:
    """Verify every kwarg passed by AnthropicLLMClient is accepted by real anthropic Messages.create()."""
    from anthropic.resources.messages import Messages

    sig = inspect.signature(Messages.create)
    valid_params = set(sig.parameters.keys()) - {"self"}

    sql_resp = _make_tool_use_response(
        {
            "can_answer": True,
            "refusal_reason": None,
            "reasoning": "Valid signature test.",
            "sql": "SELECT COUNT(*) AS cnt FROM orders",
            "assumptions": [],
        }
    )
    synth_resp = _make_tool_use_response(
        {
            "answer": "Có 10,000 đơn hàng.",
            "chart_config": {"chart_type": "none", "x_col": None, "y_cols": [], "title": None},
        }
    )
    sdk = _ScriptedAnthropicSDKClient([sql_resp, synth_resp])
    client = AnthropicLLMClient(model_name="claude-sonnet-4-5", client=sdk)

    client.generate_sql(question="q", schema_context="s", glossary_context="g")
    client.synthesize_answer(
        question="q",
        sql="SELECT COUNT(*) AS cnt FROM orders",
        columns=["cnt"],
        rows=[{"cnt": 10000}],
        row_count=1,
    )

    assert len(sdk.calls) == 2
    for call_kwargs in sdk.calls:
        assert "temperature" not in call_kwargs
        assert "tool_choice" not in call_kwargs
        assert call_kwargs["output_config"]["format"]["type"] == "json_schema"
        unknown = set(call_kwargs.keys()) - valid_params
        assert unknown == set(), f"Unexpected kwargs for Messages.create: {unknown}"
        # Bind directly against real signature (raises TypeError if missing required or bad kwargs)
        sig.bind(None, **call_kwargs)
