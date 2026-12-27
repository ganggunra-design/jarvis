"""OpenAI-compatible LLM client with streaming, function calling, vision, and model discovery."""

from __future__ import annotations

import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

import httpx
from openai import APIConnectionError, APITimeoutError, BadRequestError, OpenAI, RateLimitError

from minevoice.config import PROVIDERS, KeyringStore, ProviderId, Settings

logger = logging.getLogger("minevoice.agent.llm")


@dataclass(frozen=True, slots=True)
class LLMToolCall:
    """Normalized tool call returned by an LLM turn."""

    id: str
    name: str
    arguments: str


@dataclass(slots=True)
class LLMResponse:
    """Normalized response from a chat completion turn."""

    content: str = ""
    tool_calls: list[LLMToolCall] = field(default_factory=list)


class LLMBackend(Protocol):
    """Protocol implemented by OpenAICompatibleLLM and test fakes."""

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse: ...

    def describe_image(self, image_base64_png: str, prompt: str) -> str: ...


def build_openai_client(
    *,
    provider: ProviderId,
    base_url: str,
    api_key: str | None,
    timeout: float = 60.0,
) -> OpenAI:
    """Construct an OpenAI SDK client configured for OpenAI, Gemini, OpenRouter, or Ollama."""
    resolved_url = base_url.strip() or PROVIDERS[provider].default_base_url
    cleaned_key = (api_key or "").strip()
    if not cleaned_key:
        if PROVIDERS[provider].requires_api_key:
            raise RuntimeError(
                f"کلید API برای {PROVIDERS[provider].label_fa} وارد نشده است. "
                "در تنظیمات ← مدل و کلید آن را وارد کنید."
            )
        # Ollama / LM Studio do not require real keys, but OpenAI SDK requires a non-empty string.
        cleaned_key = "ollama"

    extra_headers: dict[str, str] = {}
    if provider == "openrouter" or "openrouter.ai" in resolved_url.lower():
        extra_headers = {
            "HTTP-Referer": "https://github.com/minevoice/minevoice",
            "X-Title": "MineVoice",
        }

    return OpenAI(
        base_url=resolved_url,
        api_key=cleaned_key,
        timeout=timeout,
        default_headers=extra_headers or None,
    )


def test_connection_and_list_models(
    *,
    provider: ProviderId,
    base_url: str,
    api_key: str | None,
) -> tuple[bool, list[str], str]:
    """Verify API connectivity and fetch available model IDs from the provider."""
    if provider == "gemini_live":
        from minevoice.agent.gemini_live import list_gemini_live_models

        try:
            live_models = list_gemini_live_models(api_key or "")
            return (
                True,
                live_models,
                f"اتصال Gemini Live برقرار شد ({len(live_models)} مدل صوتی زنده).",
            )
        except Exception as exc:
            return (
                False,
                list(PROVIDERS["gemini_live"].recommended_models),
                f"خطا در اتصال Gemini Live: {exc}",
            )

    resolved_url = base_url.strip() or PROVIDERS[provider].default_base_url
    try:
        client = build_openai_client(
            provider=provider,
            base_url=resolved_url,
            api_key=api_key,
            timeout=15.0,
        )
        models_page = client.models.list()
        ids = sorted({str(m.id).strip() for m in models_page.data if getattr(m, "id", None)})
        # Gemini returns 'models/gemini-2.5-flash'; strip prefix for clean model selector IDs.
        cleaned_ids = [mid.removeprefix("models/") for mid in ids]
        if cleaned_ids:
            return True, cleaned_ids, f"اتصال برقرار شد ({len(cleaned_ids)} مدل دریافت شد)."
    except Exception as exc:
        err_msg = str(exc)
        # Ollama native /api/tags fallback when /v1/models is unavailable
        if provider == "ollama" or "11434" in resolved_url:
            native_ids = _fetch_ollama_tags(resolved_url)
            if native_ids is not None:
                return True, native_ids, f"اتصال به Ollama برقرار شد ({len(native_ids)} مدل)."
        return False, list(PROVIDERS[provider].recommended_models), f"خطا در اتصال: {err_msg}"

    if provider == "ollama" or "11434" in resolved_url:
        native_ids = _fetch_ollama_tags(resolved_url)
        if native_ids is not None:
            return True, native_ids, f"اتصال به Ollama برقرار شد ({len(native_ids)} مدل)."
    fallback = list(PROVIDERS[provider].recommended_models)
    return True, fallback, "اتصال برقرار شد."


def _fetch_ollama_tags(base_url: str) -> list[str] | None:
    """Query Ollama's native /api/tags endpoint to list locally pulled models."""
    root = base_url.rstrip("/")
    if root.endswith("/v1"):
        root = root[:-3]
    with contextlib.suppress(Exception):
        resp = httpx.get(f"{root}/api/tags", timeout=8.0)
        resp.raise_for_status()
        payload = resp.json()
        models = payload.get("models", [])
        names = [
            str(item["name"]) for item in models if isinstance(item, dict) and item.get("name")
        ]
        return sorted(set(names))
    return None


class OpenAICompatibleLLM:
    """OpenAI SDK client configured dynamically from Settings and KeyringStore."""

    def __init__(
        self,
        settings: Settings,
        keyring_store: KeyringStore,
        *,
        max_retries: int = 3,
    ) -> None:
        self.settings = settings
        self.keyring_store = keyring_store
        self.max_retries = max_retries

    def _build_client(self) -> OpenAI:
        api_key = self.keyring_store.get_api_key(self.settings.provider)
        if not api_key and self.settings.provider in ("gemini", "gemini_live"):
            from minevoice.agent.gemini_live import resolve_gemini_api_key

            api_key = resolve_gemini_api_key(self.keyring_store, self.settings.provider)
        return build_openai_client(
            provider=self.settings.provider,
            base_url=self.settings.resolved_base_url(),
            api_key=api_key,
            timeout=60.0,
        )

    def _with_backoff(self, fn: Callable[[], Any]) -> Any:
        delay = 0.8
        last_exc: Exception | None = None
        for attempt in range(self.max_retries):
            try:
                return fn()
            except (APIConnectionError, APITimeoutError, RateLimitError) as exc:
                last_exc = exc
                if attempt + 1 >= self.max_retries:
                    break
                logger.warning("Transient LLM error (attempt %d): %s", attempt + 1, exc)
                time.sleep(delay)
                delay *= 2.0
        assert last_exc is not None
        raise last_exc

    def _prefer_non_streaming(self, tools: list[dict[str, Any]] | None) -> bool:
        # Gemini's OpenAI-compat endpoint drops finish_reason/index during streamed tool calls.
        base = self.settings.resolved_base_url().lower()
        is_gemini = (
            self.settings.provider == "gemini" or "generativelanguage.googleapis.com" in base
        )
        return bool(tools and is_gemini)

    def _call_non_streaming(
        self,
        client: OpenAI,
        kwargs: dict[str, Any],
        on_delta: Callable[[str], None] | None,
    ) -> LLMResponse:
        call_kwargs = dict(kwargs)
        call_kwargs["stream"] = False
        resp = client.chat.completions.create(**call_kwargs)
        if not resp.choices:
            return LLMResponse()
        msg = resp.choices[0].message
        content = (msg.content or "").strip()
        if content and on_delta is not None:
            on_delta(content)
        tool_calls: list[LLMToolCall] = []
        if msg.tool_calls:
            for idx, tc in enumerate(msg.tool_calls):
                fn = tc.function
                if fn and fn.name:
                    tool_calls.append(
                        LLMToolCall(
                            id=tc.id or f"call_{idx}",
                            name=fn.name,
                            arguments=fn.arguments or "{}",
                        )
                    )
        return LLMResponse(content=content, tool_calls=tool_calls)

    def _call_streaming(
        self,
        client: OpenAI,
        kwargs: dict[str, Any],
        on_delta: Callable[[str], None] | None,
    ) -> LLMResponse:
        call_kwargs = dict(kwargs)
        call_kwargs["stream"] = True
        content_parts: list[str] = []
        tc_accum: dict[int, dict[str, str]] = {}
        stream = client.chat.completions.create(**call_kwargs)
        for chunk in stream:
            if not chunk.choices:
                continue
            delta = chunk.choices[0].delta
            if delta.content:
                content_parts.append(delta.content)
                if on_delta is not None:
                    on_delta(delta.content)
            if delta.tool_calls:
                for tc in delta.tool_calls:
                    idx = int(tc.index) if tc.index is not None else 0
                    entry = tc_accum.setdefault(
                        idx,
                        {"id": f"call_{idx}", "name": "", "arguments": ""},
                    )
                    if tc.id:
                        entry["id"] = tc.id
                    if tc.function:
                        if tc.function.name:
                            entry["name"] += tc.function.name
                        if tc.function.arguments:
                            entry["arguments"] += tc.function.arguments

        tool_calls = [
            LLMToolCall(
                id=tc_accum[idx]["id"],
                name=tc_accum[idx]["name"],
                arguments=tc_accum[idx]["arguments"] or "{}",
            )
            for idx in sorted(tc_accum)
            if tc_accum[idx]["name"]
        ]
        return LLMResponse(content="".join(content_parts).strip(), tool_calls=tool_calls)

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        """Execute a chat completion with streaming, non-stream fallback, and tool safety."""
        client = self._build_client()
        model_id = (
            self.settings.model_name.strip() or PROVIDERS[self.settings.provider].default_model
        )
        kwargs: dict[str, Any] = {
            "model": model_id,
            "messages": messages,
            "temperature": self.settings.temperature,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        def _execute() -> LLMResponse:
            if self._prefer_non_streaming(tools):
                return self._call_non_streaming(client, kwargs, on_delta)
            try:
                return self._call_streaming(client, kwargs, on_delta)
            except BadRequestError:
                raise
            except Exception as stream_exc:
                logger.warning("Streaming failed, falling back to non-streaming: %s", stream_exc)
                return self._call_non_streaming(client, kwargs, on_delta)

        try:
            return self._with_backoff(_execute)
        except BadRequestError as exc:
            # Some local/open models reject tool definitions; retry gracefully as plain chat.
            if tools and any(k in str(exc).lower() for k in ("tool", "function", "schema")):
                logger.warning("Model rejected tool schema, retrying without tools: %s", exc)
                plain_kwargs = {
                    k: v for k, v in kwargs.items() if k not in ("tools", "tool_choice")
                }
                return self._with_backoff(
                    lambda: self._call_non_streaming(client, plain_kwargs, on_delta)
                )
            raise

    def describe_image(self, image_base64_png: str, prompt: str) -> str:
        """Send a base64 PNG image to the configured vision model and return its description."""
        vision_model = self.settings.resolved_vision_model()
        if not vision_model:
            raise RuntimeError(
                "مدل فعلی از بینایی (Vision) پشتیبانی نمی‌کند. در تنظیمات یک مدل بینایی انتخاب کنید."
            )
        client = self._build_client()

        def _call() -> str:
            resp = client.chat.completions.create(
                model=vision_model,
                messages=[
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": prompt},
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/png;base64,{image_base64_png}"},
                            },
                        ],
                    }
                ],
                temperature=0.1,
            )
            return (resp.choices[0].message.content or "").strip()

        return self._with_backoff(_call)
