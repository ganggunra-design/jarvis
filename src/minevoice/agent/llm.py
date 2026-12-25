"""OpenAI-compatible LLM client with streaming, function calling, vision, and retries."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from openai import APIConnectionError, APITimeoutError, OpenAI, RateLimitError

from minevoice.config import KeyringStore, Settings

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
        if not api_key:
            # Ollama / LM Studio do not require real keys, but OpenAI SDK requires non-empty string.
            api_key = "ollama"
        return OpenAI(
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

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        """Stream a chat completion with optional OpenAI function-calling tools."""
        client = self._build_client()
        kwargs: dict[str, Any] = {
            "model": self.settings.model_name,
            "messages": messages,
            "temperature": self.settings.temperature,
            "stream": True,
        }
        if tools:
            kwargs["tools"] = tools
            kwargs["tool_choice"] = "auto"

        def _run_stream() -> LLMResponse:
            content_parts: list[str] = []
            tc_accum: dict[int, dict[str, str]] = {}
            stream = client.chat.completions.create(**kwargs)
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
                        idx = int(tc.index)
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

        return self._with_backoff(_run_stream)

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
