import os
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, Iterable, Iterator

import httpx
from openai import OpenAI

VERCEL_AI_GATEWAY_BASE_URL = "https://ai-gateway.vercel.sh/v1"
OPENROUTER_BASE_URL = "https://openrouter.ai/api/v1"
# Hopscotch (KTH AI Society has credit there): an OpenAI-compatible router that serves the Responses API. Its model ids
# name the provider that serves the call, so OpenAI's own models are "openai-main/<model>", not "openai/<model>".
HOPSCOTCH_BASE_URL = "https://api.hopscotchlabs.ai/v1"
HOPSCOTCH_OPENAI_PROVIDER = "openai-main"
_CHAT_PROVIDERS = {"openai", "gateway", "openrouter", "hopscotch"}
# The decision model (TypeSafe Jev): answers fixed questions with probabilities instead of writing text, through
# OpenRouter's System One endpoint with the OpenRouter key. The model to ask is the caller's (CheckOptions.model, #150).
SYSTEM_ONE_URL = f"{OPENROUTER_BASE_URL}/systemone"
DEFAULT_DECISION_MODEL = "typesafe/jev-1.14"
DECISION_TIMEOUT_S = 10.0  # one decision model call; Jev answers in about half a second
_ERROR_CHARS = 500  # of a refused call's body kept in its error
_DECISION_RETRY_STATUS = {429, 500, 502, 503, 504, 529}  # answered once more: rate limit or an overloaded server


# The signed-in user's own OpenRouter key (issue #108, user_keys.py), set for the duration of their request by
# openrouter_key(). A ContextVar so concurrent requests never see each other's key; a new thread starts with an empty
# context, so code that hands model calls to a thread or pool runs them in contextvars.copy_context().
_user_openrouter_key: ContextVar[str | None] = ContextVar("user_openrouter_key", default=None)


@contextmanager
def openrouter_key(api_key: str | None) -> Iterator[None]:
    """Within the block, OpenRouter calls (the chat model with LLM_PROVIDER=openrouter, the decision model) use
    `api_key`; None keeps the shared OPENROUTER_API_KEY. So do question embeddings through OpenRouter
    (embeddings.Embedder._api_key)."""
    token = _user_openrouter_key.set(api_key or None)
    try:
        yield
    finally:
        _user_openrouter_key.reset(token)


def _shared_openrouter_key() -> str:
    return (os.getenv("OPENROUTER_API_KEY") or os.getenv("OPENROUTER_KEY") or "").strip()


def openrouter_api_key() -> str:
    """The OpenRouter key for this call: the user's own (openrouter_key()) if set, else the shared one ("" if none)."""
    return _user_openrouter_key.get() or _shared_openrouter_key()


def using_user_key() -> bool:
    """Whether OpenRouter calls in this context run on the user's own key."""
    return bool(_user_openrouter_key.get())


def public_error(exc: BaseException) -> str:
    """An error's text for the user and the saved message: the keys in use replaced by "…" + their last 4 characters,
    and a clear message when OpenRouter refused the user's own key (401, 402 no credits, 403)."""
    status = getattr(exc, "status_code", None) or getattr(getattr(exc, "response", None), "status_code", None)
    if using_user_key() and status in (401, 402, 403):
        reason = "has no credits left" if status == 402 else "was refused"
        return f"Your OpenRouter API key {reason} (HTTP {status}). Replace or remove it in Settings."
    return redact(str(exc))


def redact(text: str) -> str:
    """`text` without the user's or the shared OpenRouter key, nor the Hopscotch key."""
    for key in {_user_openrouter_key.get(), _shared_openrouter_key(), _get_hopscotch_key()}:
        if key:
            text = text.replace(key, f"…{key[-4:]}")
    return text


def _get_ai_gateway_key() -> str:
    return os.getenv("AI_GATEWAY_API_KEY", "").strip()


def _get_hopscotch_key() -> str:
    return os.getenv("HOPSCOTCH_API_KEY", "").strip()


def _get_openai_api_key() -> str:
    return os.getenv("OPENAI_API_KEY", "").strip()


def chat_provider() -> str:
    """LLM_PROVIDER (openai | gateway | openrouter | hopscotch); defaults to gateway when AI_GATEWAY_API_KEY is set."""
    provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    if provider:
        if provider not in _CHAT_PROVIDERS:
            raise ValueError(f"Unknown LLM_PROVIDER {provider!r}, expected one of {sorted(_CHAT_PROVIDERS)}")
        return provider
    return "gateway" if _get_ai_gateway_key() else "openai"


def chat_client_settings() -> tuple[str, str | None]:
    """(api_key, base_url) for the chat model provider; base_url None means api.openai.com."""
    provider = chat_provider()
    if provider == "openrouter":
        # The user's own key when they set one (openrouter_key()), else the shared one
        api_key, base_url, key_name = openrouter_api_key(), OPENROUTER_BASE_URL, "OPENROUTER_API_KEY"
    elif provider == "hopscotch":
        api_key, key_name = _get_hopscotch_key(), "HOPSCOTCH_API_KEY"
        base_url = os.getenv("HOPSCOTCH_BASE_URL", "").strip() or HOPSCOTCH_BASE_URL
    elif provider == "gateway":
        api_key, base_url, key_name = _get_ai_gateway_key(), VERCEL_AI_GATEWAY_BASE_URL, "AI_GATEWAY_API_KEY"
    else:
        api_key, base_url, key_name = _get_openai_api_key(), os.getenv("OPENAI_BASE_URL") or None, "OPENAI_API_KEY"
    if not api_key:
        raise RuntimeError(f"{key_name} is required for LLM_PROVIDER={provider}")
    return api_key, base_url


def using_ai_gateway() -> bool:
    return chat_provider() == "gateway"


def resolve_model_name(model_name: str) -> str:
    normalized = model_name.strip()
    if not normalized:
        raise ValueError("Model name cannot be empty")

    provider = chat_provider()
    if provider == "hopscotch":
        # "provider/model" ids, where the provider serves the call: our "openai/..." defaults go to OpenAI's own entry.
        # A bare id is refused by Hopscotch (400 model_id_not_pinned), so it is pinned to OpenAI too.
        if normalized.startswith("openai/"):
            normalized = normalized.split("/", 1)[1]
        return normalized if "/" in normalized else f"{HOPSCOTCH_OPENAI_PROVIDER}/{normalized}"

    if provider in {"gateway", "openrouter"}:
        # Both route on "vendor/model" ids
        return normalized if "/" in normalized else f"openai/{normalized}"

    if normalized.startswith("openai/"):
        return normalized.split("/", 1)[1]

    return normalized


def build_responses_input(messages: Iterable[Any]) -> list[dict[str, str]]:
    response_input: list[dict[str, str]] = []

    for message in messages:
        if isinstance(message, dict):
            role = message.get("role")
            content = message.get("content")
        else:
            role = getattr(message, "role", None)
            content = getattr(message, "content", None)

        if role not in {"user", "assistant", "system", "developer"}:
            continue
        if not isinstance(content, str) or not content.strip():
            continue

        response_input.append({"role": role, "content": content})

    return response_input


def get_response_output_text(response: Any) -> str:
    output_text = getattr(response, "output_text", "")
    return output_text if isinstance(output_text, str) else ""


def get_openai_client() -> OpenAI:
    api_key, base_url = chat_client_settings()
    # The SDK default (600 s per read, 2 retries) let a stalled OpenRouter stream block a benchmark worker for
    # 30 min; LLM_TIMEOUT_S bounds the wait for each response / stream chunk, not the whole answer
    return OpenAI(api_key=api_key, base_url=base_url, timeout=float(os.getenv("LLM_TIMEOUT_S", "180")), max_retries=1)


def ask_decision_model(state: Any, questions: dict[str, dict], *, model: str,
                       timeout_s: float = DECISION_TIMEOUT_S) -> dict[str, dict]:
    """Ask the decision model `model` (an OpenRouter System One model id, e.g. DEFAULT_DECISION_MODEL) `questions`
    about `state` (System One format: a question's `instructions` name state fields in backticks; types "noul"
    (yes/no), "choice" and "score") and return its answers by question name, e.g.
    {"supported": {"type": "noul", "noul": 0.87}}. `model` is sent as given: no environment variable overrides it
    (#150; the claim check takes it from CheckOptions.model). A rate limit or server error (429, 5xx) is asked once
    more. Runs on the user's own key inside openrouter_key(), else the shared one. Raises RuntimeError without an
    OpenRouter key and httpx.HTTPError when the call fails (a model the provider does not serve included: its error
    text kept in the exception) or takes longer than `timeout_s`."""
    key = openrouter_api_key()
    if not key:
        raise RuntimeError("OPENROUTER_API_KEY is required for the decision model")
    body = {"model": model, "state": state, "questions": questions}
    response = httpx.post(SYSTEM_ONE_URL, json=body, headers={"Authorization": f"Bearer {key}"}, timeout=timeout_s)
    if response.status_code in _DECISION_RETRY_STATUS:
        response = httpx.post(SYSTEM_ONE_URL, json=body, headers={"Authorization": f"Bearer {key}"}, timeout=timeout_s)
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise httpx.HTTPStatusError(f"{exc}: {_provider_error(response)}", request=exc.request,
                                    response=exc.response) from exc
    return response.json()["answers"]


def _provider_error(response: httpx.Response) -> str:
    """The provider's own error text of a refused call: OpenRouter's error message, else the start of the body."""
    try:
        return str(response.json()["error"]["message"])
    except (ValueError, KeyError, TypeError):
        return response.text[:_ERROR_CHARS]
