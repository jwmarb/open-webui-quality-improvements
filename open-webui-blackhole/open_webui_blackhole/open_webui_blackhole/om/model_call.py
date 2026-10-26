"""Worker model-call helper (Task 5 of the pi-blackhole port).

The Observer, Reflector and Dropper workers all need the same primitive:
send a cheap model a JSON-in / JSON-out prompt, get structured data back,
and never block or break the user's chat. This module provides:

- ``ModelCallRequest`` / ``ModelCallResult`` — the request and result
  contracts.
- ``call_model`` — drives an ordered ``ChatAdapter`` chain under a timeout
  and returns at the first success.
- ``OpenWebUIChatAdapter`` / ``create_openwebui_adapter`` — the production
  adapter routing through ``open_webui.utils.chat.generate_chat_completion``
  (the same in-process call Open WebUI's own context compaction makes). All
  ``open_webui`` / ``starlette`` imports happen lazily inside the factory,
  so the module — and the test suite — runs without an OWUI runtime.
- ``parse_json_lenient`` — recovers the first balanced JSON object/array
  from prose, code fences, and think blocks.
- ``prompt_fits_budget`` / ``resolve_context_window`` — budget math,
  reusing ``compile.estimate_tokens``.
- ``mark_cooldown`` / ``cooldown_active`` — per-chat, per-worker, per-model
  cooldown bookkeeping on a ``LedgerStore``.
- ``is_cooldown_worthy_error`` — the cooldown classifier, ported from
  pi-blackhole ``src/om/retryable-error.ts``.
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence, runtime_checkable

from open_webui_blackhole.compile import estimate_tokens
from open_webui_blackhole.ledger import LedgerStore

_log = logging.getLogger(__name__)

__all__ = [
    "AdapterCompletion",
    "ChatAdapter",
    "DEFAULT_CONTEXT_WINDOW",
    "ModelCallError",
    "ModelCallRequest",
    "ModelCallResult",
    "ModelNotFoundError",
    "OpenWebUIChatAdapter",
    "call_model",
    "cooldown_active",
    "create_openwebui_adapter",
    "is_cooldown_worthy_error",
    "is_deterministic_error",
    "is_reasoning_option_rejection",
    "is_retryable_error",
    "mark_cooldown",
    "parse_json_lenient",
    "prompt_fits_budget",
    "resolve_context_window",
]

#: Fallback context window when a model exposes no ``num_ctx`` (ruling 6).
DEFAULT_CONTEXT_WINDOW = 128_000

# ── Cooldown classifier (port of pi-blackhole src/om/retryable-error.ts) ─────
#
# The regexes below are transcribed verbatim from the upstream constants
# (lines 12, 35, 39, 42, 64 of retryable-error.ts); ``.test()`` becomes
# ``re.search`` with the same flags.


#: Transient provider/API failures — retry the same model later.
RETRYABLE_ERROR_RE = re.compile(
    r"overloaded|provider.?returned.?error|rate.?limit|too many requests|"
    r"\b429\b|\b500\b|\b502\b|\b503\b|\b504\b|service.?unavailable|server.?error|"
    r"internal.?error|network.?error|connection.?error|connection.?refused|"
    r"connection.?lost|websocket.?closed|websocket.?error|other side closed|"
    r"fetch failed|upstream.?connect|reset before headers|socket hang up|"
    r"ended without|http2 request did not get a response|timed? out|timeout|"
    r"terminated|retry delay",
    re.IGNORECASE,
)

#: Deterministic client errors — retrying the same model cannot succeed
#: without a config/header fix (unknown model, bad credentials, ...).
DETERMINISTIC_ERROR_RE = re.compile(
    r"MissingSessionID|missing.?session|invalid.?api.?key|unauthorized|"
    r"HTTP\s+40[014]\b|HTTP\s+4(?:03|22)\b|status\s*:?\s*40[014]\b|status\s*:?\s*4(?:03|22)\b|"
    r"error\s*:?\s*40[014]\b|error\s*:?\s*4(?:03|22)\b",
    re.IGNORECASE,
)

#: Bare 4xx status in status position (start, or after whitespace/punctuation).
BARE_DETERMINISTIC_CODE_RE = re.compile(r"(?:^|[\s:([{=\"'])(40[014]|403|422)\b")

#: Error signal word required alongside a bare code (substring match).
DETERMINISTIC_SIGNAL_RE = re.compile(
    r"error|fail|missing|forbidden|denied|bad request|not found|unauthorized|invalid",
    re.IGNORECASE,
)

#: The framing ``workerStreamErrorMessage`` adds upstream, anchored at the start.
WORKER_FRAMING_RE = re.compile(r"^(?:Observer|Reflector|Dropper) API error: ")

#: "Model not found" is cooldown-worthy even though no upstream regex covers
#: it (context ruling 3): a model id missing from ``app.state.MODELS`` must
#: cool the candidate, not burn every worker cycle.
MODEL_NOT_FOUND_RE = re.compile(r"model not found", re.IGNORECASE)


def is_retryable_error(error: BaseException) -> bool:
    """Port of upstream ``isRetryableError``."""
    return bool(RETRYABLE_ERROR_RE.search(str(error)))


def is_deterministic_error(error: BaseException) -> bool:
    """Port of upstream ``isDeterministicError``.

    The worker's ``… API error: `` framing is stripped before the bare-code
    check: leaving it in would let the word "error" satisfy
    ``DETERMINISTIC_SIGNAL_RE`` on every worker message, and a status-shaped
    token anywhere in the body (``processed 401 rows``) would cool the model
    for an hour.
    """
    message = str(error)
    if DETERMINISTIC_ERROR_RE.search(message):
        return True
    provider_text = WORKER_FRAMING_RE.sub("", message, count=1)
    return bool(BARE_DETERMINISTIC_CODE_RE.search(provider_text)) and bool(DETERMINISTIC_SIGNAL_RE.search(provider_text))


def is_cooldown_worthy_error(error: BaseException) -> bool:
    """Port of upstream ``isCooldownWorthyError`` plus the model-not-found rule."""
    return (
        is_retryable_error(error)
        or is_deterministic_error(error)
        or bool(MODEL_NOT_FOUND_RE.search(str(error)))
    )


# ── Request / result contracts ───────────────────────────────────────────────


@dataclass(frozen=True)
class ModelCallRequest:
    """A single worker model call.

    ``task`` rides along as ``payload["metadata"]["task"]`` so the host can
    identify worker traffic (ruling 9). ``timeout_seconds`` bounds each
    adapter call (ruling 4).
    """

    model_id: str
    messages: tuple[dict[str, object], ...]
    max_tokens: int
    context_window: int
    task: str = "blackhole_worker"
    timeout_seconds: float = 120.0


@dataclass(frozen=True)
class ModelCallResult:
    """Outcome of :func:`call_model`.

    - success: ``ok=True`` with ``data`` (the parsed JSON) and ``raw_text``;
    - every adapter failed: ``ok=False`` with ``error`` and
      ``cooldown_worthy`` (classified via :func:`is_cooldown_worthy_error`);
    - the model answered but unusably: ``ok=False``, ``cooldown_worthy=True``
      for a truncated (``finish_reason == "length"``) or reasoning-only
      (empty content) response, so the next candidate is tried;
    - prompt over budget, or malformed/empty JSON from the first usable
      response: :func:`call_model` returns ``None`` (never cooled) instead.

    ``finish_reason`` and ``usage`` carry the provider's metadata when the
    adapter reported it, for diagnostics.
    """

    ok: bool
    model_id: str
    data: object | None = None
    raw_text: str = ""
    error: str | None = None
    cooldown_worthy: bool = False
    finish_reason: str | None = None
    usage: Mapping[str, object] | None = None


@dataclass(frozen=True)
class AdapterCompletion:
    """A completion with the metadata a plain string loses.

    ``content`` is the answer; ``reasoning_content`` is the model's thinking,
    kept apart so it is never parsed as the answer. Adapters may still return
    a bare ``str`` (content only, metadata unknown).
    """

    content: str = ""
    reasoning_content: str = ""
    finish_reason: str | None = None
    usage: Mapping[str, object] | None = None


class ModelCallError(Exception):
    """An in-flight model-call failure (transport/HTTP level); classifiable by message."""


class ModelNotFoundError(ModelCallError):
    """The requested model id is missing from the host model registry."""


# ── Adapter protocol ─────────────────────────────────────────────────────────


@runtime_checkable
class ChatAdapter(Protocol):
    """One way to get a model completion; raises on failure.

    Returns the answer text, or an :class:`AdapterCompletion` when the adapter
    can also report ``finish_reason``, usage and reasoning text.
    """

    async def complete(
        self,
        model_id: str,
        messages: Sequence[Mapping[str, object]],
        max_tokens: int,
        task: str,
    ) -> "str | AdapterCompletion": ...


# ── Budget math ──────────────────────────────────────────────────────────────


def _effective_max_tokens(request: ModelCallRequest) -> int:
    # A non-positive max_tokens is clamped to 1 before use (ruling 5).
    return request.max_tokens if request.max_tokens >= 1 else 1


def prompt_fits_budget(request: ModelCallRequest) -> bool:
    """True iff estimated prompt tokens + completion tokens fit the window."""
    return estimate_tokens(request.messages) + _effective_max_tokens(request) <= request.context_window


def resolve_context_window(model: Mapping[str, object] | None) -> int:
    """The model's context window: ``info.params.num_ctx`` when a positive
    int (not a bool), else :data:`DEFAULT_CONTEXT_WINDOW` (ruling 6).
    """
    if model is None:
        return DEFAULT_CONTEXT_WINDOW
    info = model.get("info")
    if not isinstance(info, Mapping):
        return DEFAULT_CONTEXT_WINDOW
    params = info.get("params")
    if not isinstance(params, Mapping):
        return DEFAULT_CONTEXT_WINDOW
    num_ctx = params.get("num_ctx")
    if isinstance(num_ctx, int) and not isinstance(num_ctx, bool) and num_ctx > 0:
        return num_ctx
    return DEFAULT_CONTEXT_WINDOW


# ── Lenient JSON ─────────────────────────────────────────────────────────────

#: Reasoning models put thinking blocks in content; they must not carry a
#: JSON-looking brace into the scan.
_THINKING_BLOCK_RE = re.compile(r"<think(?:ing)?>.*?</think(?:ing)?>", re.DOTALL)


def parse_json_lenient(text: str) -> object | None:
    """The first balanced JSON object/array in ``text``, or ``None``.

    Strips ``think``/``<thinking>`` blocks, then scans for ``{...}`` /
    ``[...]`` candidates that are balanced outside JSON string literals
    (a brace inside a string does not end the scan; escapes are honoured).
    Fenced (```` ```json ````) and prose-prefixed input both work because
    the scan is position-based, not shape-based.
    """
    if not isinstance(text, str) or not text:
        return None
    cleaned = _THINKING_BLOCK_RE.sub("", text)
    length = len(cleaned)
    i = 0
    while i < length:
        if cleaned[i] not in "{[":
            i += 1
            continue
        depth = 0
        in_string = False
        escaped = False
        j = i
        while j < length:
            char = cleaned[j]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char in "{[":
                depth += 1
            elif char in "}]":
                depth -= 1
                if depth == 0:
                    break
            j += 1
        if depth == 0:
            try:
                parsed: object = json.loads(cleaned[i : j + 1])
                return parsed
            except (json.JSONDecodeError, ValueError):
                pass
        i += 1
    return None


# ── call_model ───────────────────────────────────────────────────────────────


def _usage_summary(usage: Mapping[str, object] | None) -> str:
    """``completion=4096 reasoning=4096 text=0`` from an OpenAI-style usage block."""
    if not isinstance(usage, Mapping):
        return ""
    details = usage.get("completion_tokens_details")
    details = details if isinstance(details, Mapping) else {}
    parts = [
        ("completion", usage.get("completion_tokens")),
        ("reasoning", details.get("reasoning_tokens")),
        ("text", details.get("text_tokens")),
    ]
    return " ".join(f"{name}={value}" for name, value in parts if isinstance(value, int) and not isinstance(value, bool))


def _unusable_completion_reason(completion: AdapterCompletion) -> str | None:
    """Why a completion cannot be a worker answer, or ``None`` when it may be parsed.

    A truncated answer (``finish_reason == "length"``) is rejected even when it
    happens to parse: the JSON may stop mid-list. Reasoning text is never parsed
    as the answer.
    """
    usage = _usage_summary(completion.usage)
    suffix = f" ({usage})" if usage else ""
    if completion.finish_reason == "length":
        return f"output truncated: finish_reason=length{suffix}"
    if completion.finish_reason == "content_filter":
        return f"output blocked: finish_reason=content_filter{suffix}"
    if not completion.content.strip() and completion.reasoning_content.strip():
        return f"empty content; reasoning-only response{suffix}"
    return None


async def call_model(request: ModelCallRequest, adapters: Sequence[ChatAdapter]) -> ModelCallResult | None:
    """Run ``request`` against ``adapters`` in order; return at the first success.

    - Returns ``None`` (never cools) when the prompt does not fit the
      budget — checked before any I/O — or when the first usable response
      cannot be parsed as JSON.
    - Returns ``ok=False`` when every adapter failed; ``error`` and
      ``cooldown_worthy`` describe the last failure. A timeout is
      cooldown-worthy.
    - ``asyncio.CancelledError`` always propagates (``except Exception``
      alone would already let it through; it is caught and re-raised to be
      explicit and to keep ``wait_for`` cancellation tidy).
    """
    if not prompt_fits_budget(request):
        _log.info("blackhole %s: prompt for %s over budget (about %d prompt + %d completion tokens > window %d)",
                  request.task, request.model_id, estimate_tokens(request.messages),
                  _effective_max_tokens(request), request.context_window)
        return None
    max_tokens = _effective_max_tokens(request)
    error = "no adapters available"
    cooldown_worthy = False
    # A non-positive timeout must not time out every call: clamp to 1s.
    timeout = request.timeout_seconds if request.timeout_seconds > 0 else 1.0
    for adapter in adapters:
        try:
            text = await asyncio.wait_for(
                adapter.complete(request.model_id, request.messages, max_tokens, request.task),
                timeout=timeout,
            )
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            error = f"model call timed out after {timeout}s"
            cooldown_worthy = True
        except Exception as exc:
            error = str(exc) or exc.__class__.__name__
            cooldown_worthy = is_cooldown_worthy_error(exc)
        else:
            completion = text if isinstance(text, AdapterCompletion) else AdapterCompletion(content=str(text or ""))
            unusable = _unusable_completion_reason(completion)
            if unusable is not None:
                # The model answered, but not usably: cool it so the chain moves on,
                # instead of a silent skip that retries the same failure forever.
                return ModelCallResult(
                    ok=False,
                    model_id=request.model_id,
                    raw_text=completion.content,
                    error=unusable,
                    cooldown_worthy=True,
                    finish_reason=completion.finish_reason,
                    usage=completion.usage,
                )
            data = parse_json_lenient(completion.content)
            if data is None:
                _log.info("blackhole %s: %s answered without parseable JSON (%d chars, finish_reason=%s)",
                          request.task, request.model_id, len(completion.content), completion.finish_reason)
                return None
            return ModelCallResult(
                ok=True,
                model_id=request.model_id,
                data=data,
                raw_text=completion.content,
                finish_reason=completion.finish_reason,
                usage=completion.usage,
            )
        # Failure: remember it and try the next adapter.
    return ModelCallResult(
        ok=False, model_id=request.model_id, data=None, raw_text="", error=error, cooldown_worthy=cooldown_worthy
    )


# ── Cooldown bookkeeping ─────────────────────────────────────────────────────


def mark_cooldown(store: LedgerStore, chat_id: str, worker: str, model_id: str, until_epoch: float) -> None:
    """Record ``cooldowns[worker][model_id] = until_epoch`` for a chat.

    The loaded state's dicts are copied, not mutated in place (ruling 8).
    """
    state = store.get_state(chat_id)
    cooldowns = {name: dict(models) for name, models in state.cooldowns.items()}
    cooldowns.setdefault(worker, {})[model_id] = float(until_epoch)
    state.cooldowns = cooldowns
    store.save_state(state)


def cooldown_active(store: LedgerStore, chat_id: str, worker: str, model_id: str, now: float) -> bool:
    """True when ``model_id`` is in cooldown for ``worker`` at ``now``."""
    until = store.get_state(chat_id).cooldowns.get(worker, {}).get(model_id)
    return until is not None and until > now


# ── Production adapter ───────────────────────────────────────────────────────


def _is_http_response(response: object) -> bool:
    # No starlette import: any object with an integer status_code and bytes
    # body is treated as an HTTP response (context ruling 2).
    status = getattr(response, "status_code", None)
    body = getattr(response, "body", None)
    return isinstance(status, int) and not isinstance(status, bool) and isinstance(body, (bytes, bytearray))


def _response_text(response: object) -> AdapterCompletion:
    """Extract the assistant completion from a ``generate_chat_completion`` response.

    Port of ``open_webui/utils/context_compaction.py::_response_text`` minus
    the starlette import: list-of-one is unwrapped, HTTP responses are
    decoded from ``body`` (``status_code >= 400`` raises), and the
    ``choices``/``output`` shapes are read the same way the host does.

    Unlike the host helper, ``content`` and ``reasoning_content`` are kept
    apart (reasoning is never the answer), and ``finish_reason`` and
    ``usage`` are carried so a truncated or reasoning-only completion can be
    told apart from a malformed one.
    """
    if isinstance(response, list) and len(response) == 1:
        response = response[0]
    if _is_http_response(response):
        status = getattr(response, "status_code")
        body = getattr(response, "body")
        text = bytes(body).decode("utf-8", "replace")
        if status >= 400:
            raise ModelCallError(f"HTTP {status}: {text[:300]}")
        try:
            response = json.loads(text)
        except (json.JSONDecodeError, ValueError):
            return AdapterCompletion()
    if not isinstance(response, dict):
        return AdapterCompletion()
    usage = response.get("usage")
    usage_copy = dict(usage) if isinstance(usage, Mapping) else None
    choices = response.get("choices") or []
    if choices:
        choice = choices[0] if isinstance(choices[0], Mapping) else {}
        message = choice.get("message") or {}
        if not isinstance(message, Mapping):
            message = {}
        finish = choice.get("finish_reason")
        return AdapterCompletion(
            content=_text_of(message.get("content")),
            reasoning_content=_text_of(message.get("reasoning_content") or message.get("reasoning")),
            finish_reason=finish if isinstance(finish, str) else None,
            usage=usage_copy,
        )
    parts: list[str] = []
    for item in response.get("output") or []:
        if not isinstance(item, dict):
            continue
        for content in item.get("content") or []:
            if isinstance(content, dict):
                parts.append(content.get("text") or content.get("content") or "")
    details = response.get("incomplete_details")
    out_finish: str | None = None
    if response.get("status") == "incomplete" or details:
        reason = details.get("reason") if isinstance(details, Mapping) else None
        out_finish = "content_filter" if reason == "content_filter" else "length"
    return AdapterCompletion(
        content="\n".join(part for part in parts if part),
        finish_reason=out_finish,
        usage=usage_copy,
    )


def _text_of(value: object) -> str:
    """Message text: a string, or the joined ``text`` of a content-parts list."""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        texts = []
        for part in value:
            if isinstance(part, str):
                texts.append(part)
            elif isinstance(part, Mapping) and isinstance(part.get("text"), str):
                texts.append(part["text"])
        return "".join(texts)
    return str(value)


#: A 4xx status in an error message, as ``_response_text`` and the host phrase it.
_HTTP_4XX_RE = re.compile(r"(?:HTTP|status|error)\s*:?\s*(4\d\d)\b|(?:^|[\s:([{=\"'])(4\d\d)\b", re.IGNORECASE)
#: Request-rejected statuses. Proxies (LiteLLM: "Upstream request failed")
#: often do not say which field they refused, so the status is the signal.
#: The bare alternative can also match a stray "400" in free text (e.g.
#: "processed 400 rows"); the cost is one extra bounded call, by design.
_REQUEST_REJECTED = {"400", "422"}


def is_reasoning_option_rejection(error: BaseException) -> bool:
    """True when ``error`` may be the provider refusing the reasoning option.

    Any 400/422 qualifies: providers and proxies frequently answer an
    unsupported ``reasoning_effort`` with a generic bad-request body, so the
    option cannot be identified from the text. The caller retries exactly
    once with the option removed and nothing else changed, so a request that
    was bad for another reason simply fails again. Auth, not-found, timeout,
    conflict, rate-limit and 5xx failures never qualify.
    """
    match = _HTTP_4XX_RE.search(str(error))
    if match is None:
        return False
    return (match.group(1) or match.group(2)) in _REQUEST_REJECTED


class OpenWebUIChatAdapter:
    """Production adapter: an in-process ``generate_chat_completion`` call.

    ``generate`` and ``build_request`` are injected by
    :func:`create_openwebui_adapter` (or by tests, with fakes). The
    request is rebuilt per call from the app — never the chat's own
    request, whose ``request.state`` carries chat metadata and bypass
    flags that ``generate_chat_completion`` would merge into the worker
    call.

    With ``disable_reasoning`` (the default) the payload asks for
    ``reasoning_effort: "none"``, so a reasoning model answers instead of
    spending the whole completion budget thinking. A provider that rejects
    that option (see :func:`is_reasoning_option_rejection`) is retried
    exactly once without it.
    """

    def __init__(
        self,
        app: object,
        user: object,
        generate: Callable[..., Awaitable[object]] | None = None,
        build_request: Callable[[], object] | None = None,
        disable_reasoning: bool = True,
    ) -> None:
        self._app = app
        self._user = user
        self._generate = generate
        self._build_request = build_request
        self._disable_reasoning = disable_reasoning

    async def _generate_once(self, payload: Mapping[str, Any]) -> AdapterCompletion:
        assert self._generate is not None and self._build_request is not None
        # A fresh deep copy per attempt: the host edits ``messages`` in place
        # (system-prompt injection, the developer-role rewrite), which would
        # otherwise leak into the retry and back into the caller's request.
        form_data = copy.deepcopy(dict(payload))
        response = await self._generate(self._build_request(), form_data=form_data, user=self._user)
        return _response_text(response)

    async def complete(
        self,
        model_id: str,
        messages: Sequence[Mapping[str, object]],
        max_tokens: int,
        task: str,
    ) -> AdapterCompletion:
        if self._generate is None or self._build_request is None:
            raise RuntimeError("OpenWebUIChatAdapter was not built by create_openwebui_adapter")
        # A missing model id must cool the candidate, not burn every cycle
        # (context ruling 3); check before calling so the failure is ours,
        # with a stable message.
        models = getattr(getattr(self._app, "state", None), "MODELS", None)
        model = models.get(model_id) if models is not None else None
        if models is not None and model is None:
            raise ModelNotFoundError(f"Model not found: {model_id}")
        payload: dict[str, Any] = {
            "model": model_id,
            "messages": list(messages),
            "stream": False,
            "max_tokens": max_tokens,
            "metadata": {"task": task},
        }
        if not self._disable_reasoning:
            return await self._generate_once(payload)
        if _reasoning_rejected_recently(model_id):
            completion = await self._generate_once(payload)
            if _unusable_completion_reason(completion) is not None:
                # The bare payload is not working either: stop skipping the option.
                _forget_reasoning_rejection(model_id)
            return completion
        try:
            return await self._generate_once({**payload, **_no_reasoning_params(model)})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            if not is_reasoning_option_rejection(exc):
                raise
            _log.debug("blackhole worker: %s rejected the no-reasoning option (%s); retrying without it",
                       model_id, one_line(str(exc), 200))
        # The provider refused the option itself: one bare retry, never more.
        # The bare retry shares call_model's single deadline, so a slow
        # rejection can leave it too little time; that is accepted.
        completion = await self._generate_once(payload)
        if _unusable_completion_reason(completion) is None:
            _remember_reasoning_rejection(model_id)
        return completion


#: How long a model that refused the no-reasoning option is sent the bare
#: payload directly, skipping the wasted rejected round trip.
REASONING_REJECTION_TTL_SECONDS = 3600.0
_reasoning_rejections: dict[str, float] = {}


def _reasoning_rejected_recently(model_id: str) -> bool:
    at = _reasoning_rejections.get(model_id)
    return at is not None and time.monotonic() - at < REASONING_REJECTION_TTL_SECONDS


def _remember_reasoning_rejection(model_id: str) -> None:
    # Only after the bare retry gave a usable answer: a request bad for another
    # reason fails twice, and a fluke 400 followed by a thinking-only bare answer
    # must not pin the model to the payload that makes it think.
    if model_id not in _reasoning_rejections:
        _log.info("blackhole worker: %s rejected the no-reasoning option; sending it without the option for %ds",
                  model_id, int(REASONING_REJECTION_TTL_SECONDS))
    _reasoning_rejections[model_id] = time.monotonic()


def _forget_reasoning_rejection(model_id: str) -> None:
    if _reasoning_rejections.pop(model_id, None) is not None:
        _log.info("blackhole worker: %s gave an unusable answer without the no-reasoning option; "
                  "sending the option again", model_id)


def _no_reasoning_params(model: object) -> dict[str, Any]:
    """The no-reasoning request keys for ``model``.

    Ollama-owned models go through the host's OpenAI-to-Ollama conversion,
    which drops ``reasoning_effort`` but lifts ``options.think`` to the root.
    A ``think`` param set on the Ollama model itself overrides this (the host
    applies model params unconditionally there). For an arena model the host
    picks the sub-model later, so an Ollama sub-model gets ``reasoning_effort``
    (dropped); the truncated/reasoning-only cooldown is the safety net.
    """
    if isinstance(model, Mapping) and model.get("owned_by") == "ollama":
        return {"options": {"think": False}}
    return {"reasoning_effort": "none"}


def one_line(text: str, limit: int) -> str:
    """``text`` with control characters flattened, cut to ``limit`` characters."""
    flat = "".join(ch if ch.isprintable() else " " for ch in text)
    return flat[:limit]


def create_openwebui_adapter(app: object, user: object, disable_reasoning: bool = True) -> OpenWebUIChatAdapter | None:
    """Build the production adapter; ``None`` when the host runtime is absent.

    ``user`` may be the Filter's ``__user__`` dict (``model_dump()`` shape);
    it is converted to a ``UserModel`` as ``generate_chat_completion``
    expects (context: the Filter receives a dict, not a model).
    """
    if user is None:
        return None
    try:
        from open_webui.models.users import UserModel  # type: ignore[import-not-found]
        from open_webui.utils.chat import generate_chat_completion  # type: ignore[import-not-found]
        from starlette.requests import Request  # type: ignore[import-not-found, unused-ignore]
    except Exception:
        return None

    if user is not None and not isinstance(user, UserModel):
        try:
            user = UserModel.model_validate(user)
        except Exception:
            return None

    def build_request() -> object:
        # A fresh minimal ASGI request per call (the utils/automations.py
        # ``_build_request`` pattern) — never the chat's own request.
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.0"},
            "method": "POST",
            "path": "/api/v1/blackhole/internal",
            "query_string": b"",
            "headers": [],
            "client": ("127.0.0.1", 0),
            "server": ("127.0.0.1", 80),
            "scheme": "http",
            "app": app,
        }
        request = Request(scope)
        request.state.token = None
        request.state.enable_api_keys = False
        return request

    return OpenWebUIChatAdapter(
        app, user, generate=generate_chat_completion, build_request=build_request, disable_reasoning=disable_reasoning
    )
