"""Worker model-call helpers (Task 5 of the pi-blackhole port).

Public API:

- ``ModelCallRequest`` / ``ModelCallResult`` — the request and result
  contracts.
- ``call_model`` — the adapter-chain driver (budget check, timeout,
  failure classification).
- ``ChatAdapter`` / ``OpenWebUIChatAdapter`` /
  ``create_openwebui_adapter`` — the adapter protocol and the production
  in-process Open WebUI adapter (lazy host imports).
- ``parse_json_lenient`` — JSON recovery from prose / fences / think blocks.
- ``prompt_fits_budget`` / ``resolve_context_window`` — budget math.
- ``mark_cooldown`` / ``cooldown_active`` — cooldown bookkeeping.
- ``is_cooldown_worthy_error`` (plus ``is_retryable_error`` /
  ``is_deterministic_error``) — ported from pi-blackhole
  ``src/om/retryable-error.ts``.
"""

from __future__ import annotations

from open_webui_blackhole.om.model_call import (
    AdapterCompletion,
    ChatAdapter,
    DEFAULT_CONTEXT_WINDOW,
    ModelCallError,
    ModelCallRequest,
    ModelCallResult,
    ModelNotFoundError,
    OpenWebUIChatAdapter,
    call_model,
    cooldown_active,
    create_openwebui_adapter,
    is_cooldown_worthy_error,
    is_deterministic_error,
    is_reasoning_option_rejection,
    is_retryable_error,
    mark_cooldown,
    parse_json_lenient,
    prompt_fits_budget,
    resolve_context_window,
)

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
