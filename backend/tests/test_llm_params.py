"""
Which request parameters each Claude generation is sent.

Models up to 4.6 accept `temperature` and take a thinking token budget;
models from 4.7 on reject both (400) and are steered with `effort` instead.
Sending the wrong set fails every turn of every conversation, so the mapping
is pinned here.
"""

import pytest

import app.services.llm as llm_module
from app.services.llm import LLMRefused, LLMService, _is_legacy_claude


@pytest.mark.parametrize(
    "model",
    [
        "claude-3-5-sonnet-20241022",
        "claude-3-haiku-20240307",
        "claude-sonnet-4-20250514",
        "claude-opus-4-1",
        "claude-opus-4-1-20250805",
        "claude-sonnet-4-5",
        "claude-haiku-4-5",
        "claude-haiku-4-5-20251001",
        "claude-sonnet-4-6",
        "claude-opus-4-6",
    ],
)
def test_models_through_4_6_are_legacy(model):
    assert _is_legacy_claude(model)


@pytest.mark.parametrize(
    "model",
    [
        "claude-opus-4-7",
        "claude-opus-4-8",
        "claude-sonnet-5",
        "claude-sonnet-5-5",
        "claude-opus-5",
        "claude-opus-5-5",
        "claude-haiku-5-5",
        "claude-fable-5-2",
        "",
    ],
)
def test_models_from_4_7_are_current(model):
    assert not _is_legacy_claude(model)


def _service(monkeypatch, model, effort="low"):
    monkeypatch.setattr(llm_module.settings, "LLM_PROVIDER", "anthropic")
    monkeypatch.setattr(llm_module.settings, "LLM_MODEL", model)
    monkeypatch.setattr(llm_module.settings, "LLM_EFFORT", effort)
    monkeypatch.setattr(llm_module.settings, "ANTHROPIC_API_KEY", "test-key")
    return LLMService()


_MSGS = [{"role": "user", "content": "hi"}]


def test_current_models_get_effort_and_no_sampling_parameters(monkeypatch):
    kwargs = _service(monkeypatch, "claude-sonnet-5-5")._anthropic_kwargs(_MSGS, None)
    assert "temperature" not in kwargs and "top_p" not in kwargs
    assert kwargs["output_config"] == {"effort": "low"}
    assert "thinking" not in kwargs, "the conversational path leaves thinking to the default"


def test_empty_effort_setting_sends_no_effort(monkeypatch):
    kwargs = _service(monkeypatch, "claude-sonnet-5-5", effort="")._anthropic_kwargs(_MSGS, None)
    assert "output_config" not in kwargs


def test_current_models_never_get_a_thinking_budget(monkeypatch):
    kwargs = _service(monkeypatch, "claude-opus-5-5")._anthropic_kwargs(_MSGS, None, thinking=True)
    assert kwargs["thinking"] == {"type": "adaptive"}
    assert kwargs["output_config"] == {"effort": "high"}
    assert "temperature" not in kwargs


def test_legacy_models_get_neither_temperature_nor_effort(monkeypatch):
    svc = _service(monkeypatch, "claude-sonnet-4-6")
    kwargs = svc._anthropic_kwargs(_MSGS, None)
    assert "temperature" not in kwargs
    assert "output_config" not in kwargs

    thinking = svc._anthropic_kwargs(_MSGS, None, thinking=True)
    assert thinking["thinking"]["type"] == "enabled"
    assert thinking["thinking"]["budget_tokens"] < thinking["max_tokens"]
    assert "temperature" not in thinking


@pytest.mark.parametrize("model", ["claude-sonnet-5-5", "claude-sonnet-4-6", "claude-haiku-4-5"])
@pytest.mark.parametrize("thinking", [False, True])
def test_every_parameter_sent_is_one_the_installed_sdk_accepts(monkeypatch, model, thinking):
    """
    The failure this guards against was not an API error but a TypeError: the
    SDK had dropped an argument this module still passed. Check the real
    signatures, so the next removal fails here instead of in production.
    """
    import inspect

    from anthropic.resources.messages import AsyncMessages

    kwargs = _service(monkeypatch, model)._anthropic_kwargs(_MSGS, "sys", thinking=thinking)
    for method in ("stream", "create"):
        accepted = set(inspect.signature(getattr(AsyncMessages, method)).parameters)
        assert set(kwargs) <= accepted, f"{method}() does not accept {set(kwargs) - accepted}"


def test_default_model_is_a_current_one():
    from app.config import Settings

    assert not _is_legacy_claude(Settings.model_fields["LLM_MODEL"].default)


class _FakeStream:
    def __init__(self, texts, stop_reason):
        self._texts, self._stop = texts, stop_reason

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    @property
    def text_stream(self):
        async def gen():
            for t in self._texts:
                yield t

        return gen()

    async def get_final_message(self):
        class Final:
            usage = None

        Final.stop_reason = self._stop
        return Final()


async def test_a_refusal_with_no_text_is_an_error_not_an_empty_reply(monkeypatch):
    svc = _service(monkeypatch, "claude-sonnet-5-5")
    monkeypatch.setattr(svc.client.messages, "stream", lambda **kw: _FakeStream([], "refusal"))
    with pytest.raises(LLMRefused):
        async for _ in svc.stream_response(_MSGS):
            pass


async def test_a_normal_stream_yields_its_text(monkeypatch):
    svc = _service(monkeypatch, "claude-sonnet-5-5")
    seen = {}

    def stream(**kw):
        seen.update(kw)
        return _FakeStream(["Hel", "lo"], "end_turn")

    monkeypatch.setattr(svc.client.messages, "stream", stream)
    out = [t async for t in svc.stream_response(_MSGS, "Be brief.")]
    assert out == ["Hel", "lo"]
    assert "temperature" not in seen and seen["output_config"] == {"effort": "low"}


# ── the OpenAI-compatible path ───────────────────────────────────────────
class _FakeCompletions:
    """Records each request; answers "ok", streamed or not."""

    def __init__(self):
        self.requests = []

    async def create(self, **kw):
        self.requests.append(kw)

        class Part:
            content = "ok"

        class Choice:
            message = delta = Part

        class Reply:
            choices = [Choice]

        if not kw.get("stream"):
            return Reply

        async def gen():
            yield Reply

        return gen()


async def _openai_requests(monkeypatch, model, base_url=None, effort="", provider="openai"):
    """What generate_response and stream_response each send."""
    monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
    monkeypatch.setattr(llm_module.settings, "LLM_PROVIDER", provider)
    monkeypatch.setattr(llm_module.settings, "LLM_MODEL", model)
    monkeypatch.setattr(llm_module.settings, "LLM_REASONING_EFFORT", effort)
    monkeypatch.setattr(llm_module.settings, "OPENAI_API_KEY", "test-key")
    monkeypatch.setattr(llm_module.settings, "OPENAI_BASE_URL", base_url)
    svc = LLMService()
    fake = _FakeCompletions()
    monkeypatch.setattr(svc.client.chat.completions, "create", fake.create)
    assert await svc.generate_response(_MSGS, "sys") == "ok"
    assert [t async for t in svc.stream_response(_MSGS, "sys")] == ["ok"]
    whole, streamed = fake.requests
    assert streamed.pop("stream") is True
    assert streamed == whole, "both paths must send the same parameters"
    assert whole.pop("messages") == [{"role": "system", "content": "sys"}] + _MSGS
    assert whole.pop("model") == model
    return whole


@pytest.mark.parametrize(
    "model",
    ["o1", "o3-mini", "o4-mini", "gpt-5", "gpt-5-mini", "gpt-5.1", "gpt-6-luna", "ft:gpt-6-luna:x"],
)
async def test_openai_reasoning_models_get_the_parameters_they_accept(monkeypatch, model):
    sent = await _openai_requests(monkeypatch, model)
    assert sent == {
        "max_completion_tokens": llm_module.settings.LLM_MAX_TOKENS,
        "extra_body": {"reasoning_effort": "low"},
    }


async def test_a_configured_reasoning_effort_wins(monkeypatch):
    sent = await _openai_requests(monkeypatch, "gpt-5", effort="high")
    assert sent["extra_body"] == {"reasoning_effort": "high"}


async def test_the_gpt_5_chat_variants_are_not_sent_an_effort(monkeypatch):
    sent = await _openai_requests(monkeypatch, "gpt-5-chat-latest")
    assert sent == {"max_completion_tokens": llm_module.settings.LLM_MAX_TOKENS}


@pytest.mark.parametrize(
    "model, base_url, provider",
    [
        ("gpt-4o", None, "openai"),
        ("gpt-4o-mini", None, "openai"),
        ("gpt-4.1", None, "openai"),
        # Someone else's server, whatever its model is called.
        ("gpt-5", "http://localhost:8080/v1", "openai"),
        ("llama3.2", None, "ollama"),
        ("o1-clone", None, "ollama"),
    ],
)
async def test_everything_else_is_sent_what_it_always_was(monkeypatch, model, base_url, provider):
    sent = await _openai_requests(monkeypatch, model, base_url, provider=provider)
    assert sent == {
        "temperature": llm_module.settings.LLM_TEMPERATURE,
        "max_tokens": llm_module.settings.LLM_MAX_TOKENS,
    }


# ── connection reuse ─────────────────────────────────────────────────────
@pytest.mark.parametrize("provider", ["anthropic", "openai", "ollama"])
def test_an_idle_connection_outlives_the_pause_between_turns(monkeypatch, provider):
    """
    The SDKs' 5 s default meant a new TLS handshake before most replies. The
    pool sizes are pinned too: leaving them out of httpx.Limits unbounds them.
    """
    monkeypatch.setattr(llm_module.settings, "LLM_PROVIDER", provider)
    monkeypatch.setattr(llm_module.settings, "ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setattr(llm_module.settings, "OPENAI_API_KEY", "test-key")
    client = LLMService().client._client
    pool = client._transport._pool
    assert pool._keepalive_expiry == 120
    assert pool._max_connections == 1000 and pool._max_keepalive_connections == 100
    # The rest of the SDK's own client is kept: a long read timeout, for one.
    assert client.timeout.read == 600 and client.follow_redirects
