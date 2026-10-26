"""Tests for the worker model-call helper (Task 5).

Pins:
- ``call_model`` adapter-chain semantics: first success wins, failures are
  classified for cooldown, timeouts are cooldown-worthy, ``CancelledError``
  propagates, and the prompt budget is checked before any I/O.
- ``parse_json_lenient``: fences, prose prefixes, think blocks, and braces
  inside JSON strings.
- ``resolve_context_window``: ``num_ctx`` when present, default otherwise.
- ``OpenWebUIChatAdapter`` with injected fakes: payload shape
  (``stream=False``, model id, positive ``max_tokens``, task label), reading
  content from dict / list-of-one / fake-response-object bodies, HTTP-error
  responses, and unknown models.
- ``mark_cooldown`` / ``cooldown_active`` round-trip through
  ``SQLiteLedgerStore``.
- The cooldown classifier ported from pi-blackhole
  ``src/om/retryable-error.ts``.

Async tests are plain sync functions calling ``asyncio.run`` — no
pytest-asyncio dependency.
"""

from __future__ import annotations

import asyncio
import json
import sys
import time
import types
from dataclasses import replace

import pytest

import open_webui_blackhole  # noqa: F401  (core imports cleanly without an OWUI runtime)
from open_webui_blackhole.om import model_call
from open_webui_blackhole.ledger import SQLiteLedgerStore
from open_webui_blackhole.om import (
    AdapterCompletion,
    ChatAdapter,
    ModelCallRequest,
    OpenWebUIChatAdapter,
    call_model,
    cooldown_active,
    create_openwebui_adapter,
    is_cooldown_worthy_error,
    is_reasoning_option_rejection,
    mark_cooldown,
    parse_json_lenient,
    prompt_fits_budget,
    resolve_context_window,
)

# ── Fixtures ─────────────────────────────────────────────────────────────────


@pytest.fixture(autouse=True)
def _clear_reasoning_rejections():
    model_call._reasoning_rejections.clear()
    yield
    model_call._reasoning_rejections.clear()


class _FakeAdapter:
    """Records calls; returns a result, raises an exception, or runs a func."""

    def __init__(self, result: str | None = None, exc: BaseException | None = None, func=None) -> None:
        self.calls: list[tuple[str, object, int, str]] = []
        self._result = result
        self._exc = exc
        self._func = func

    async def complete(
        self,
        model_id: str,
        messages: object,
        max_tokens: int,
        task: str,
    ) -> str:
        self.calls.append((model_id, messages, max_tokens, task))
        if self._func is not None:
            return await self._func(model_id, messages, max_tokens, task)
        if self._exc is not None:
            raise self._exc
        assert self._result is not None
        return self._result


REQUEST = ModelCallRequest(
    model_id="provider/model",
    messages=({"role": "user", "content": "observe this chat"},),
    max_tokens=256,
    context_window=4096,
)


# ── call_model: adapter chain semantics ──────────────────────────────────────


def test_first_adapter_wins_and_second_is_never_called():
    first = _FakeAdapter(result='{"observations": []}')
    second = _FakeAdapter(result='{"observations": ["never"]}')
    result = asyncio.run(call_model(REQUEST, adapters=(first, second)))
    assert result is not None and result.ok is True
    assert result.data == {"observations": []}
    assert result.model_id == "provider/model"
    assert result.raw_text == '{"observations": []}'
    assert len(first.calls) == 1
    assert second.calls == []
    # The adapter receives the model id and the default task label.
    assert first.calls[0][0] == "provider/model"
    assert first.calls[0][3] == "blackhole_worker"


def test_prompt_budget_rejects_before_io():
    request = replace(REQUEST, messages=({"role": "user", "content": "x" * 8000},), context_window=1000)
    adapter = _FakeAdapter(result="{}")
    assert asyncio.run(call_model(request, adapters=(adapter,))) is None
    assert adapter.calls == []
    # The budget math itself: ceil(8000/4) + 256 = 2256 > 1000.
    assert prompt_fits_budget(request) is False
    assert prompt_fits_budget(REQUEST) is True


def test_call_model_skips_malformed_worker_json():
    adapter = _FakeAdapter(result="not { json")
    assert asyncio.run(call_model(REQUEST, adapters=(adapter,))) is None
    assert len(adapter.calls) == 1


def test_all_adapters_failed_429_is_cooldown_worthy():
    adapter = _FakeAdapter(exc=Exception("429 Too Many Requests"))
    result = asyncio.run(call_model(REQUEST, adapters=(adapter,)))
    assert result is not None
    assert result.ok is False
    assert result.data is None
    assert "429 Too Many Requests" in result.error
    assert result.cooldown_worthy is True


def test_all_adapters_failed_plain_error_is_not_cooldown_worthy():
    adapter = _FakeAdapter(exc=Exception("boom"))
    result = asyncio.run(call_model(REQUEST, adapters=(adapter,)))
    assert result is not None
    assert result.ok is False
    assert result.cooldown_worthy is False


def test_timeout_is_cooldown_worthy_failure():
    async def slow(model_id: str, messages: object, max_tokens: int, task: str) -> str:
        await asyncio.sleep(0.5)
        return "{}"

    request = replace(REQUEST, timeout_seconds=0.01)
    result = asyncio.run(call_model(request, adapters=(_FakeAdapter(func=slow),)))
    assert result is not None
    assert result.ok is False
    assert result.cooldown_worthy is True
    assert "timed out" in result.error


def test_cancelled_error_propagates_out_of_call_model():
    async def cancelled(model_id: str, messages: object, max_tokens: int, task: str) -> str:
        raise asyncio.CancelledError()

    with pytest.raises(asyncio.CancelledError):
        asyncio.run(call_model(REQUEST, adapters=(_FakeAdapter(func=cancelled),)))


def test_second_adapter_used_when_first_raises():
    first = _FakeAdapter(exc=Exception("429 Too Many Requests"))
    second = _FakeAdapter(result='{"observations": ["ok"]}')
    result = asyncio.run(call_model(REQUEST, adapters=(first, second)))
    assert result is not None and result.ok is True
    assert result.data == {"observations": ["ok"]}
    assert len(first.calls) == 1
    assert len(second.calls) == 1


def test_non_positive_max_tokens_is_clamped_to_one():
    request = replace(REQUEST, max_tokens=0)
    adapter = _FakeAdapter(result="{}")
    asyncio.run(call_model(request, adapters=(adapter,)))
    assert adapter.calls[0][2] == 1
    # The budget check uses the clamped value too.
    assert prompt_fits_budget(replace(REQUEST, max_tokens=-5, context_window=4)) is False
    assert prompt_fits_budget(replace(REQUEST, max_tokens=-5)) is True


# ── parse_json_lenient ───────────────────────────────────────────────────────


def test_lenient_json_accepts_fences_and_prefix():
    assert parse_json_lenient('Result:\n```json\n{"ids":["abc"]}\n```') == {"ids": ["abc"]}


def test_lenient_json_ignores_thinking_block_with_brace():
    assert parse_json_lenient('<think>{ "draft": 1 }</think>\n{"ids": ["abc"]}') == {"ids": ["abc"]}
    assert (
        parse_json_lenient("<thinking>draft { \"not\": \"json\" }</thinking>\n[1, 2, 3]")
        == [1, 2, 3]
    )


def test_lenient_json_handles_brace_inside_string():
    assert parse_json_lenient('{"note": "a { b", "n": 1}') == {"note": "a { b", "n": 1}
    # An escaped quote inside the string must not close it.
    assert parse_json_lenient('{"s": "a \\" { b", "n": 2}') == {"s": 'a " { b', "n": 2}


def test_lenient_json_returns_none_without_json():
    assert parse_json_lenient("") is None
    assert parse_json_lenient("no json here at all") is None
    assert parse_json_lenient("unbalanced { only") is None


# ── resolve_context_window ───────────────────────────────────────────────────


def test_resolve_context_window_prefers_num_ctx():
    assert resolve_context_window({"info": {"params": {"num_ctx": 32000}}}) == 32000
    assert resolve_context_window(None) == 128_000
    assert resolve_context_window({}) == 128_000
    assert resolve_context_window({"info": {"params": {}}}) == 128_000
    # A bool is not a positive int.
    assert resolve_context_window({"info": {"params": {"num_ctx": True}}}) == 128_000
    assert resolve_context_window({"info": {"params": {"num_ctx": 0}}}) == 128_000
    assert resolve_context_window({"info": {"params": {"num_ctx": -1}}}) == 128_000


# ── OpenWebUIChatAdapter with injected fakes ─────────────────────────────────


class _State:
    def __init__(self) -> None:
        self.MODELS = {"provider/model": {"info": {"params": {"num_ctx": 4096}}}}


class _FakeApp:
    def __init__(self) -> None:
        self.state = _State()


class _FakeRequest:
    def __init__(self) -> None:
        self.state: dict[str, object] = {}


class _FakeResponse:
    def __init__(self, status_code: int, body: bytes) -> None:
        self.status_code = status_code
        self.body = body


def _adapter_with_response(captured: dict[str, object], response: object) -> OpenWebUIChatAdapter:
    async def fake_generate(request: object, form_data: dict, user: object) -> object:
        captured["request"] = request
        captured["form_data"] = form_data
        captured["user"] = user
        return response

    return OpenWebUIChatAdapter(
        app=_FakeApp(),
        user={"id": "u1", "role": "user"},
        generate=fake_generate,
        build_request=_FakeRequest,
    )


def test_openwebui_adapter_sends_expected_payload_and_reads_dict_response():
    captured: dict[str, object] = {}
    adapter = _adapter_with_response(
        captured, {"choices": [{"message": {"content": '{"observations": []}'}}]}
    )
    completion = asyncio.run(
        adapter.complete("provider/model", ({"role": "user", "content": "hi"},), 128, "blackhole_worker")
    )
    assert completion.content == '{"observations": []}'
    payload = captured["form_data"]
    assert isinstance(payload, dict)
    assert payload["model"] == "provider/model"
    assert payload["stream"] is False
    assert payload["max_tokens"] == 128
    assert payload["metadata"] == {"task": "blackhole_worker"}
    assert payload["messages"] == [{"role": "user", "content": "hi"}]


def test_openwebui_adapter_reads_list_of_one_response():
    captured: dict[str, object] = {}
    body = {"choices": [{"message": {"reasoning_content": "thought"}}]}
    adapter = _adapter_with_response(captured, [body])
    completion = asyncio.run(adapter.complete("provider/model", ({"role": "user", "content": "hi"},), 8, "t"))
    # Reasoning is kept apart and is never the answer.
    assert completion.content == ""
    assert completion.reasoning_content == "thought"


def test_openwebui_adapter_reads_fake_response_object_body():
    captured: dict[str, object] = {}
    body = json.dumps({"choices": [{"message": {"content": "x"}}]}).encode("utf-8")
    adapter = _adapter_with_response(captured, _FakeResponse(200, body))
    completion = asyncio.run(adapter.complete("provider/model", ({"role": "user", "content": "hi"},), 8, "t"))
    assert completion.content == "x"


def test_openwebui_adapter_http_error_response_is_cooldown_worthy():
    captured: dict[str, object] = {}
    adapter = _adapter_with_response(captured, _FakeResponse(429, b'{"error": "rate limited"}'))
    with pytest.raises(Exception) as excinfo:
        asyncio.run(adapter.complete("provider/model", ({"role": "user", "content": "hi"},), 8, "t"))
    assert str(excinfo.value).startswith("HTTP 429")
    # Through call_model it is a cooldown-worthy failure.
    result = asyncio.run(call_model(REQUEST, adapters=(adapter,)))
    assert result is not None and result.ok is False
    assert result.cooldown_worthy is True
    assert "HTTP 429" in result.error


def test_openwebui_adapter_unknown_model_is_cooldown_worthy():
    captured: dict[str, object] = {}
    adapter = _adapter_with_response(captured, {"choices": []})
    request = replace(REQUEST, model_id="provider/missing")
    result = asyncio.run(call_model(request, adapters=(adapter,)))
    assert result is not None and result.ok is False
    assert result.cooldown_worthy is True
    assert "Model not found" in result.error
    # The registry check happens before generate is called.
    assert "form_data" not in captured


def test_create_openwebui_adapter_returns_none_without_runtime():
    assert create_openwebui_adapter(_FakeApp(), {"id": "u1", "role": "user"}) is None



def _install_fake_host_modules(monkeypatch) -> None:
    """Fake ``open_webui`` / ``starlette`` in ``sys.modules`` so the factory's
    lazy imports succeed, letting the ``None``-user guard run for real."""

    class _UserModel:
        @classmethod
        def model_validate(cls, data: object) -> object:
            return object()

    users_module = types.ModuleType("open_webui.models.users")
    users_module.UserModel = _UserModel

    async def _generate(*args: object, **kwargs: object) -> object:
        return {}

    chat_module = types.ModuleType("open_webui.utils.chat")
    chat_module.generate_chat_completion = _generate

    class _Request:
        def __init__(self, scope: object) -> None:
            self.state = types.SimpleNamespace()

    requests_module = types.ModuleType("starlette.requests")
    requests_module.Request = _Request

    for name, module in (
        ("open_webui", types.ModuleType("open_webui")),
        ("open_webui.models", types.ModuleType("open_webui.models")),
        ("open_webui.models.users", users_module),
        ("open_webui.utils", types.ModuleType("open_webui.utils")),
        ("open_webui.utils.chat", chat_module),
        ("starlette", types.ModuleType("starlette")),
        ("starlette.requests", requests_module),
    ):
        monkeypatch.setitem(sys.modules, name, module)


def test_create_openwebui_adapter_returns_none_for_none_user(monkeypatch):
    # With the host runtime faked in, a None user must be rejected by the
    # guard itself — before any validation — not by a failed import.
    _install_fake_host_modules(monkeypatch)
    assert create_openwebui_adapter(_FakeApp(), None) is None
    # A non-None user proceeds past the guard.
    adapter = create_openwebui_adapter(_FakeApp(), {"id": "u1", "role": "user"})
    assert isinstance(adapter, OpenWebUIChatAdapter)


def test_non_positive_timeout_is_clamped_and_still_succeeds():
    async def fast(model_id: str, messages: object, max_tokens: int, task: str) -> str:
        return "{}"

    for timeout in (0.0, -5.0):
        request = replace(REQUEST, timeout_seconds=timeout)
        adapter = _FakeAdapter(func=fast)
        result = asyncio.run(call_model(request, adapters=(adapter,)))
        assert result is not None and result.ok is True, timeout
        assert len(adapter.calls) == 1


def test_openwebui_adapter_skips_non_dict_output_items():
    captured: dict[str, object] = {}
    response = {
        "output": [
            "junk",           # non-dict item: skipped
            None,             # non-dict item: skipped
            42,               # non-dict item: skipped
            {
                "content": [
                    {"text": "a"},
                    "more junk",          # non-dict content: skipped
                    7,                    # non-dict content: skipped
                    {"content": "b"},
                ]
            },
        ]
    }
    adapter = _adapter_with_response(captured, response)
    completion = asyncio.run(adapter.complete("provider/model", ({"role": "user", "content": "hi"},), 8, "t"))
    assert completion.content == "a\nb"


# ── Reasoning-model workers: no-think payload, one bare retry, truncation ───

#: The live failure: a reasoning model spent the whole completion budget thinking.
SPARK_TRUNCATED = {
    "choices": [{
        "finish_reason": "length",
        "message": {"content": "", "reasoning_content": "Let me think about the chunk..." * 40},
    }],
    "usage": {"completion_tokens": 4096, "prompt_tokens": 57271,
              "completion_tokens_details": {"reasoning_tokens": 4096, "text_tokens": 0}},
}


def _scripted_adapter(responses: list[object], disable_reasoning: bool = True):
    """An adapter whose generate returns (or raises) each scripted item in turn; records payloads."""
    payloads: list[dict] = []

    async def fake_generate(request: object, form_data: dict, user: object) -> object:
        payloads.append(json.loads(json.dumps(form_data)))
        item = responses[len(payloads) - 1]
        if isinstance(item, BaseException):
            raise item
        return item

    adapter = OpenWebUIChatAdapter(app=_FakeApp(), user={"id": "u1", "role": "user"}, generate=fake_generate,
                                   build_request=_FakeRequest, disable_reasoning=disable_reasoning)
    return adapter, payloads


def _complete(adapter):
    return asyncio.run(adapter.complete("provider/model", ({"role": "user", "content": "hi"},), 64, "t"))


OK_BODY = {"choices": [{"finish_reason": "stop", "message": {"content": '{"observations": []}'}}]}


def test_openwebui_adapter_requests_reasoning_effort_none_by_default():
    adapter, payloads = _scripted_adapter([OK_BODY])
    assert _complete(adapter).content == '{"observations": []}'
    assert len(payloads) == 1 and payloads[0]["reasoning_effort"] == "none"


def test_openwebui_adapter_omits_reasoning_effort_when_disabled():
    adapter, payloads = _scripted_adapter([OK_BODY], disable_reasoning=False)
    _complete(adapter)
    assert len(payloads) == 1 and "reasoning_effort" not in payloads[0]


def test_openwebui_adapter_preserves_finish_reason_and_usage():
    adapter, _ = _scripted_adapter([SPARK_TRUNCATED])
    completion = _complete(adapter)
    assert completion.finish_reason == "length"
    assert completion.content == ""
    assert completion.reasoning_content.startswith("Let me think")
    assert completion.usage is not None and completion.usage["completion_tokens"] == 4096


def test_openwebui_adapter_keeps_content_and_reasoning_separate():
    body = {"choices": [{"finish_reason": "stop", "message": {"content": '{"a": 1}', "reasoning_content": "hmm"}}]}
    adapter, _ = _scripted_adapter([body])
    completion = _complete(adapter)
    assert (completion.content, completion.reasoning_content) == ('{"a": 1}', "hmm")


def _assert_only_reasoning_dropped(payloads):
    assert len(payloads) == 2
    assert payloads[0]["reasoning_effort"] == "none"
    assert "reasoning_effort" not in payloads[1]
    first = {k: v for k, v in payloads[0].items() if k != "reasoning_effort"}
    assert first == payloads[1]


def test_openwebui_adapter_retries_once_without_reasoning_effort_after_reasoning_400():
    # gpt-oss on this proxy rejects reasoning_effort=none with a 400.
    rejected = _FakeResponse(400, b'{"error": "Unsupported value: reasoning_effort none is not supported"}')
    adapter, payloads = _scripted_adapter([rejected, OK_BODY])
    assert _complete(adapter).content == '{"observations": []}'
    _assert_only_reasoning_dropped(payloads)


def test_openwebui_adapter_retries_once_for_reasoning_mandatory_422():
    rejected = _FakeResponse(422, b'{"error": {"message": "Reasoning is mandatory for this endpoint"}}')
    adapter, payloads = _scripted_adapter([rejected, OK_BODY])
    _complete(adapter)
    _assert_only_reasoning_dropped(payloads)


def test_openwebui_adapter_retries_once_when_generate_raises_a_reasoning_400():
    adapter, payloads = _scripted_adapter([RuntimeError("HTTP 400: unknown parameter 'reasoning_effort'"), OK_BODY])
    _complete(adapter)
    _assert_only_reasoning_dropped(payloads)


def test_openwebui_adapter_retries_generic_proxy_400_once():
    # LiteLLM answers an unsupported reasoning_effort with a body that names no field.
    rejected = _FakeResponse(400, b'{"error": {"message": "litellm.BadRequestError: OpenAIException - '
                                  b'Upstream request failed. Received Model Group=openai/gpt-oss-120b"}}')
    adapter, payloads = _scripted_adapter([rejected, OK_BODY])
    assert _complete(adapter).content == '{"observations": []}'
    _assert_only_reasoning_dropped(payloads)


@pytest.mark.parametrize("response", [
    _FakeResponse(429, b'{"error": "rate limited; reasoning not supported"}'),  # never a param rejection
    _FakeResponse(500, b'{"error": "reasoning_effort is invalid"}'),         # 5xx never retried
    _FakeResponse(401, b'{"error": "invalid api key for reasoning models"}'),
    _FakeResponse(403, b'{"error": "forbidden"}'),
    _FakeResponse(404, b'{"error": "no such model"}'),
])
def test_openwebui_adapter_does_not_retry_other_failures(response):
    adapter, payloads = _scripted_adapter([response, OK_BODY])
    with pytest.raises(Exception):
        _complete(adapter)
    assert len(payloads) == 1


def test_openwebui_adapter_does_not_retry_when_reasoning_was_not_sent():
    adapter, payloads = _scripted_adapter([_FakeResponse(400, b'{"error": "bad"}'), OK_BODY], disable_reasoning=False)
    with pytest.raises(Exception):
        _complete(adapter)
    assert len(payloads) == 1


def test_openwebui_adapter_surfaces_second_attempt_failure_without_third_attempt():
    rejected = _FakeResponse(400, b'{"error": "reasoning_effort is not supported"}')
    adapter, payloads = _scripted_adapter([rejected, rejected, OK_BODY])
    with pytest.raises(Exception) as excinfo:
        _complete(adapter)
    assert len(payloads) == 2
    assert str(excinfo.value).startswith("HTTP 400")


@pytest.mark.parametrize("message,expected", [
    ("HTTP 400: reasoning_effort 'none' is not supported for this model", True),
    ("HTTP 400: litellm.BadRequestError: Upstream request failed. Received Model Group=x", True),
    ("HTTP 422: Reasoning is mandatory for this endpoint and cannot be disabled", True),
    ("status: 400 bad request", True),
    ("HTTP 404: model not found (reasoning)", False),
    ("HTTP 429: too many requests; reasoning not supported", False),
    ("HTTP 401: unauthorized", False),
    ("HTTP 500: reasoning_effort invalid", False),
    ("connection reset; reasoning invalid", False),
    ("processed 4000 rows", False),
])
def test_is_reasoning_option_rejection(message, expected):
    assert is_reasoning_option_rejection(RuntimeError(message)) is expected


class _CompletionAdapter:
    def __init__(self, completion):
        self.completion = completion

    async def complete(self, model_id, messages, max_tokens, task):
        return self.completion


def _call(completion):
    return asyncio.run(call_model(REQUEST, [_CompletionAdapter(completion)]))


def test_call_model_length_finish_is_cooldown_worthy_with_usage():
    completion = AdapterCompletion(content="", reasoning_content="thinking...", finish_reason="length",
                                   usage=SPARK_TRUNCATED["usage"])
    result = _call(completion)
    assert result is not None and result.ok is False and result.cooldown_worthy is True
    assert result.finish_reason == "length"
    assert "finish_reason=length" in (result.error or "")
    assert "completion=4096 reasoning=4096 text=0" in (result.error or "")


def test_call_model_length_finish_rejects_even_parseable_partial_json():
    result = _call(AdapterCompletion(content='{"observations": []}', finish_reason="length"))
    assert result is not None and result.ok is False and result.cooldown_worthy is True


def test_call_model_reasoning_only_is_cooldown_worthy():
    result = _call(AdapterCompletion(content="  ", reasoning_content='{"observations": [{"x": 1}]}', finish_reason="stop"))
    assert result is not None and result.ok is False and result.cooldown_worthy is True
    assert "reasoning-only" in (result.error or "")


def test_call_model_prefers_valid_content_when_reasoning_is_also_present():
    result = _call(AdapterCompletion(content='{"a": 1}', reasoning_content="hmm", finish_reason="stop"))
    assert result is not None and result.ok is True and result.data == {"a": 1}
    assert result.finish_reason == "stop"


def test_call_model_malformed_ordinary_content_remains_non_cooldown_skip():
    assert _call(AdapterCompletion(content="not json at all", finish_reason="stop")) is None
    assert _call(AdapterCompletion()) is None  # empty everything: still a plain skip


def test_call_model_still_accepts_plain_string_adapters():
    assert _call('{"b": 2}').data == {"b": 2}

# ── Cooldown bookkeeping ─────────────────────────────────────────────────────


def test_mark_cooldown_and_cooldown_active_round_trip(tmp_path):
    store = SQLiteLedgerStore(str(tmp_path / "db.sqlite"))
    assert cooldown_active(store, "c1", "observer", "provider/model", 1000.0) is False
    mark_cooldown(store, "c1", "observer", "provider/model", 2000.0)
    assert cooldown_active(store, "c1", "observer", "provider/model", 1000.0) is True
    # The deadline itself is not active.
    assert cooldown_active(store, "c1", "observer", "provider/model", 2000.0) is False
    # Worker and chat keys are independent.
    assert cooldown_active(store, "c1", "reflector", "provider/model", 1000.0) is False
    assert cooldown_active(store, "c2", "observer", "provider/model", 1000.0) is False
    # A second worker's cooldown coexists with the first.
    mark_cooldown(store, "c1", "reflector", "provider/other", 3000.0)
    assert store.get_state("c1").cooldowns == {
        "observer": {"provider/model": 2000.0},
        "reflector": {"provider/other": 3000.0},
    }


# ── Cooldown classifier (port of src/om/retryable-error.ts) ──────────────────


def test_classifier_ports_upstream_semantics():
    # Transient / retryable.
    for msg in (
        "provider returned error",
        "rate limit reached",
        "503 Service Unavailable",
        "request timed out",
        "connection refused",
        "websocket closed",
    ):
        assert is_cooldown_worthy_error(Exception(msg)) is True, msg
    # Deterministic client errors.
    for msg in (
        "HTTP 401: unauthorized",
        "status: 404",
        "error: 422",
        "403 RegionError",
    ):
        assert is_cooldown_worthy_error(Exception(msg)) is True, msg
    # "Model not found" is cooldown-worthy (context ruling 3).
    assert is_cooldown_worthy_error(Exception("Model not found: provider/x")) is True
    # Worker framing with a bare code and no signal word must NOT cool:
    # "processed 401 rows" is not a status line.
    assert is_cooldown_worthy_error(Exception("Observer API error: processed 401 rows")) is False
    # Plain text is not cooldown-worthy.
    assert is_cooldown_worthy_error(Exception("boom")) is False


# ── Review follow-ups: isolation, cancellation, rejection memory, Ollama ─────


def _mutating_adapter(responses, models=None):
    """Like the host: rewrites messages[0] in place, as system-prompt injection does."""
    payloads: list[dict] = []

    async def fake_generate(request, form_data, user):
        form_data["messages"][0]["content"] = "SYSTEM\n" + form_data["messages"][0]["content"]
        form_data["messages"][0]["role"] = "developer"
        form_data["messages"].append({"role": "assistant", "content": "junk"})
        payloads.append(json.loads(json.dumps(form_data)))
        item = responses[len(payloads) - 1]
        if isinstance(item, BaseException):
            raise item
        return item

    app = _FakeApp()
    if models is not None:
        app.state.MODELS = models
    return OpenWebUIChatAdapter(app=app, user={"id": "u1"}, generate=fake_generate, build_request=_FakeRequest), payloads


def test_host_message_mutation_does_not_leak_into_retry_or_caller():
    messages = ({"role": "system", "content": "observe"}, {"role": "user", "content": "chat"})
    snapshot = json.loads(json.dumps(messages))
    adapter, payloads = _mutating_adapter([_FakeResponse(400, b'{"error": "bad"}'), OK_BODY])
    asyncio.run(adapter.complete("provider/model", messages, 64, "t"))
    assert json.loads(json.dumps(messages)) == snapshot
    assert len(payloads) == 2
    # Each attempt saw exactly one host prefix, not two.
    assert payloads[1]["messages"][0]["content"] == "SYSTEM\nobserve"
    assert len(payloads[1]["messages"]) == 3


def test_cancelled_first_attempt_is_not_retried():
    adapter, payloads = _scripted_adapter([asyncio.CancelledError(), OK_BODY])
    with pytest.raises(asyncio.CancelledError):
        _complete(adapter)
    assert len(payloads) == 1


def test_retry_shares_call_model_timeout_budget():
    calls = []

    async def slow_generate(request, form_data, user):
        calls.append(form_data)
        if len(calls) == 1:
            await asyncio.sleep(0.15)
            return _FakeResponse(400, b'{"error": "bad"}')
        await asyncio.sleep(5)
        return OK_BODY

    adapter = OpenWebUIChatAdapter(app=_FakeApp(), user={"id": "u1"}, generate=slow_generate, build_request=_FakeRequest)
    req = replace(REQUEST, timeout_seconds=0.4)
    started = time.monotonic()
    result = asyncio.run(call_model(req, [adapter]))
    assert time.monotonic() - started < 2
    assert len(calls) == 2
    assert result is not None and result.ok is False and "timed out" in (result.error or "")


def test_rejection_is_remembered_after_a_successful_bare_retry():
    rejected = _FakeResponse(400, b'{"error": "Upstream request failed"}')
    adapter, payloads = _scripted_adapter([rejected, OK_BODY, OK_BODY])
    _complete(adapter)
    _complete(adapter)
    assert len(payloads) == 3
    assert "reasoning_effort" not in payloads[2]  # went straight to the bare payload


def test_rejection_is_not_remembered_when_the_bare_retry_also_fails():
    rejected = _FakeResponse(400, b'{"error": "bad"}')
    adapter, payloads = _scripted_adapter([rejected, rejected, OK_BODY])
    with pytest.raises(Exception):
        _complete(adapter)
    _complete(adapter)
    assert payloads[2]["reasoning_effort"] == "none"


def test_rejection_memory_expires(monkeypatch):
    rejected = _FakeResponse(400, b'{"error": "Upstream request failed"}')
    adapter, payloads = _scripted_adapter([rejected, OK_BODY, OK_BODY])
    _complete(adapter)
    model_call._reasoning_rejections["provider/model"] -= model_call.REASONING_REJECTION_TTL_SECONDS + 1
    _complete(adapter)
    assert payloads[2]["reasoning_effort"] == "none"


def test_ollama_models_are_sent_think_false_instead_of_reasoning_effort():
    adapter, payloads = _mutating_adapter([OK_BODY], models={"provider/model": {"owned_by": "ollama"}})
    asyncio.run(adapter.complete("provider/model", ({"role": "user", "content": "hi"},), 64, "t"))
    assert payloads[0]["options"] == {"think": False}
    assert "reasoning_effort" not in payloads[0]


def test_content_parts_lists_are_joined_not_repr():
    body = {"choices": [{"finish_reason": "stop",
                         "message": {"content": [{"type": "text", "text": '{"a"'}, {"type": "text", "text": ": 1}"}]}}]}
    adapter, _ = _scripted_adapter([body])
    assert _complete(adapter).content == '{"a": 1}'


def test_incomplete_responses_output_is_reported_as_length():
    body = {"status": "incomplete", "incomplete_details": {"reason": "max_output_tokens"},
            "output": [{"content": [{"type": "output_text", "text": '{"observations": []}'}]}]}
    adapter, _ = _scripted_adapter([body])
    assert _complete(adapter).finish_reason == "length"


def _bare(content="", reasoning="", finish="stop"):
    return {"choices": [{"finish_reason": finish, "message": {"content": content, "reasoning_content": reasoning}}]}


def test_fluke_400_then_thinking_only_bare_answer_does_not_pin():
    rejected = _FakeResponse(400, b'{"error": "Upstream request failed"}')
    adapter, payloads = _scripted_adapter([rejected, _bare(reasoning="thinking", finish="length"), OK_BODY])
    _complete(adapter)
    _complete(adapter)
    assert "provider/model" not in model_call._reasoning_rejections
    assert payloads[2]["reasoning_effort"] == "none"


def test_pinned_model_is_unpinned_when_the_bare_answer_is_unusable():
    rejected = _FakeResponse(400, b'{"error": "Upstream request failed"}')
    adapter, payloads = _scripted_adapter([rejected, OK_BODY, _bare(reasoning="thinking", finish="length"), OK_BODY])
    _complete(adapter)                       # pinned
    _complete(adapter)                       # bare, unusable -> unpinned
    _complete(adapter)                       # option sent again
    assert "reasoning_effort" not in payloads[2]
    assert payloads[3]["reasoning_effort"] == "none"


def test_pin_is_logged_once_at_info(caplog):
    import logging
    caplog.set_level(logging.INFO)
    rejected = _FakeResponse(400, b'{"error": "Upstream request failed"}')
    adapter, _ = _scripted_adapter([rejected, OK_BODY, rejected, OK_BODY])
    _complete(adapter)
    model_call._reasoning_rejections["provider/model"] -= model_call.REASONING_REJECTION_TTL_SECONDS + 1
    _complete(adapter)
    pins = [r for r in caplog.records if "rejected the no-reasoning option; sending" in r.getMessage()]
    assert len(pins) == 1


def test_responses_content_filter_is_not_reported_as_truncation():
    body = {"status": "incomplete", "incomplete_details": {"reason": "content_filter"},
            "output": [{"content": [{"type": "output_text", "text": '{"observations": []}'}]}]}
    result = asyncio.run(call_model(REQUEST, [_CompletionAdapter(model_call._response_text(body))]))
    assert result is not None and result.ok is False and result.finish_reason == "content_filter"
    assert "content_filter" in (result.error or "")


def test_skip_causes_are_logged_at_info(caplog):
    import logging
    caplog.set_level(logging.INFO)
    assert _call(AdapterCompletion(content="prose, not json", finish_reason="stop")) is None
    assert any("without parseable JSON" in r.getMessage() for r in caplog.records)
    huge = replace(REQUEST, context_window=10)
    assert asyncio.run(call_model(huge, [_CompletionAdapter("{}")])) is None
    assert any("over budget" in r.getMessage() for r in caplog.records)
