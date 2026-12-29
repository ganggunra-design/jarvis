"""@tool decorator, Pydantic schema generator, and timeout/cancel-aware ToolRegistry."""

from __future__ import annotations

import concurrent.futures
import contextvars
import inspect
import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, get_type_hints

from pydantic import BaseModel, Field, ValidationError, create_model

from minevoice.safety import RiskLevel

logger = logging.getLogger("minevoice.tools.registry")


@dataclass(slots=True)
class ToolContext:
    """Runtime execution context passed to tools that accept `ctx`."""

    cancel_event: threading.Event = field(default_factory=threading.Event)
    on_progress: Callable[[str], None] | None = None
    settings: Any = None
    db: Any = None
    llm: Any = None

    @property
    def is_cancelled(self) -> bool:
        """Return True if the user cancelled the current operation."""
        return self.cancel_event.is_set()


@dataclass(slots=True)
class ToolResult:
    """Standardized output returned by every MineVoice tool."""

    ok: bool
    output: str
    data: dict[str, Any] = field(default_factory=dict)
    error: str | None = None


def _sanitize_json_schema(node: Any, defs: dict[str, Any] | None = None) -> Any:
    """Simplify Pydantic v2 JSON schema for broad OpenAI/Gemini/OpenRouter compatibility."""
    if isinstance(node, list):
        return [_sanitize_json_schema(item, defs) for item in node]
    if not isinstance(node, dict):
        return node

    local_defs = defs if defs is not None else node.get("$defs", {})
    if "$ref" in node and isinstance(local_defs, dict):
        ref_name = str(node["$ref"]).rsplit("/", 1)[-1]
        if ref_name in local_defs:
            return _sanitize_json_schema(dict(local_defs[ref_name]), local_defs)

    if "anyOf" in node and isinstance(node["anyOf"], list):
        non_null = [
            branch
            for branch in node["anyOf"]
            if not (isinstance(branch, dict) and branch.get("type") == "null")
        ]
        if len(non_null) == 1:
            merged = _sanitize_json_schema(dict(non_null[0]), local_defs)
            for keep_key in ("description", "default"):
                if keep_key in node and keep_key not in merged:
                    merged[keep_key] = node[keep_key]
            return merged

    cleaned: dict[str, Any] = {}
    for key, val in node.items():
        if key in ("title", "$defs"):
            continue
        cleaned[key] = _sanitize_json_schema(val, local_defs)
    return cleaned


@dataclass(slots=True)
class ToolSpec:
    """Registered tool metadata, Pydantic argument schema, and callable handler."""

    name: str
    description_fa: str
    description_en: str
    risk: RiskLevel
    tags: tuple[str, ...]
    timeout_sec: float
    args_model: type[BaseModel]
    func: Callable[..., Any]
    takes_context: bool = False
    _cached_compact_schema: dict[str, Any] | None = field(default=None, init=False, repr=False)
    _cached_full_schema: dict[str, Any] | None = field(default=None, init=False, repr=False)

    def openai_schema(self, *, compact: bool = True) -> dict[str, Any]:
        """Export OpenAI-compatible function calling schema (cached)."""
        if compact and self._cached_compact_schema is not None:
            return self._cached_compact_schema
        if not compact and self._cached_full_schema is not None:
            return self._cached_full_schema

        raw_schema = _sanitize_json_schema(self.args_model.model_json_schema())
        if not isinstance(raw_schema, dict):
            raw_schema = {"type": "object", "properties": {}}
        raw_schema.setdefault("type", "object")
        raw_schema.setdefault("properties", {})
        if compact:
            description = self.description_en.strip() or self.description_fa.strip()
        else:
            description = self.description_en
            if self.description_fa:
                description = f"{self.description_en} ({self.description_fa})"
        built = {
            "type": "function",
            "function": {
                "name": self.name,
                "description": description,
                "parameters": raw_schema,
            },
        }
        if compact:
            self._cached_compact_schema = built
        else:
            self._cached_full_schema = built
        return built


def _build_args_model(func: Callable[..., Any], tool_name: str) -> tuple[type[BaseModel], bool]:
    sig = inspect.signature(func)
    try:
        hints = get_type_hints(func, include_extras=True)
    except Exception:
        hints = {}

    fields: dict[str, tuple[Any, Any]] = {}
    takes_context = False
    for param_name, param in sig.parameters.items():
        if param_name == "ctx":
            takes_context = True
            continue
        annotation = hints.get(param_name, Any)
        if param.default is inspect.Parameter.empty:
            fields[param_name] = (annotation, Field(...))
        else:
            fields[param_name] = (annotation, Field(default=param.default))

    model = create_model(f"{tool_name}_Args", **fields)  # type: ignore[call-overload]
    return model, takes_context


def tool(
    *,
    name: str | None = None,
    description_fa: str,
    description_en: str,
    risk: RiskLevel = "read",
    tags: tuple[str, ...] | list[str] = (),
    timeout_sec: float = 30.0,
) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    """Decorator registering Pydantic schema and risk metadata on a tool function."""

    def decorator(func: Callable[..., Any]) -> Callable[..., Any]:
        tool_name = name or func.__name__
        args_model, takes_context = _build_args_model(func, tool_name)
        spec = ToolSpec(
            name=tool_name,
            description_fa=description_fa,
            description_en=description_en,
            risk=risk,
            tags=tuple(tags),
            timeout_sec=timeout_sec,
            args_model=args_model,
            func=func,
            takes_context=takes_context,
        )
        func._minevoice_tool = spec  # type: ignore[attr-defined]
        return func

    return decorator


_CORE_TOOL_TAGS = frozenset(
    {
        "apps",
        "browser",
        "files",
        "installers",
        "media",
        "memory",
        "profile",
        "reminders",
        "system",
        "uia",
        "web",
        "windows",
        "context",
        "zero-vision",
    }
)

_PROFILE_EXTRA_TAGS: dict[str, tuple[str, ...]] = {
    "developer": ("developer", "git", "code", "api", "shell"),
    "data_analyst": ("data", "excel", "finance", "sqlite", "calendar", "documents"),
    "office_docs": ("documents", "writing", "calendar", "docx", "pdf"),
    "designer": ("media_pro", "image", "screen", "computer"),
    "sysadmin": ("network", "developer", "shell", "process"),
    "researcher": ("web", "documents", "data", "writing"),
}

_QUERY_TAG_HINTS: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (
        (
            "اکسل",
            "جدول",
            "csv",
            "xlsx",
            "sql",
            "داده",
            "آمار",
            "فروش",
            "تاریخ",
            "شمسی",
            "پیوت",
            "excel",
        ),
        ("data", "excel", "sqlite", "calendar"),
    ),
    (
        ("ورد", "مقاله", "نامه", "گزارش", "متن", "pdf", "docx", "بنویس", "قرارداد", "word", "تایپ"),
        ("documents", "writing", "calendar"),
    ),
    (
        ("گیت", "کد", "پروژه", "تست", "برنامه", "api", "پورت", "git", "python", "debug", "کامیت"),
        ("developer", "shell", "network"),
    ),
    (
        ("عکس", "تصویر", "سایز", "لوگو", "webp", "png", "اسکرین", "کلیک", "موس", "پنجره"),
        ("image", "screen", "computer"),
    ),
    (
        ("شبکه", "اینترنت", "پینگ", "پورت", "dns", "ssl", "پاورشل", "دستور", "cmd", "terminal"),
        ("network", "shell", "developer"),
    ),
)

_SHARED_TOOL_POOL = concurrent.futures.ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="MineVoiceTool"
)


class ToolRegistry:
    """Registry storing all active tools and executing them safely with timeouts."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

    def register(self, func_or_spec: Callable[..., Any] | ToolSpec) -> ToolSpec:
        """Register a @tool-decorated function or ToolSpec instance."""
        if isinstance(func_or_spec, ToolSpec):
            spec = func_or_spec
        else:
            spec = getattr(func_or_spec, "_minevoice_tool", None)
            if spec is None:
                raise ValueError(f"تابع {func_or_spec!r} با دکوراتور @tool علامت‌گذاری نشده است.")
        self._tools[spec.name] = spec
        return spec

    def register_many(self, items: list[Callable[..., Any] | ToolSpec]) -> None:
        """Register a sequence of tools."""
        for item in items:
            self.register(item)

    def get(self, name: str) -> ToolSpec | None:
        """Look up a registered tool by name."""
        return self._tools.get(name)

    def list_tools(self) -> list[ToolSpec]:
        """Return all registered tool specifications."""
        return list(self._tools.values())

    def openai_tools(self, *, compact: bool = True) -> list[dict[str, Any]]:
        """Return OpenAI tool schemas for every registered tool."""
        return [spec.openai_schema(compact=compact) for spec in self._tools.values()]

    def openai_tools_for_query(
        self,
        query: str,
        *,
        profession_profile: str = "general",
        compact: bool = True,
    ) -> list[dict[str, Any]]:
        """Select core + profession + intent-matched tool schemas to keep LLM latency low."""
        all_specs = list(self._tools.values())
        if len(all_specs) <= 45:
            return [spec.openai_schema(compact=compact) for spec in all_specs]

        allowed_tags: set[str] = set(_CORE_TOOL_TAGS)
        allowed_tags.update(_PROFILE_EXTRA_TAGS.get(profession_profile, ()))
        lowered = query.lower()
        for keywords, matched_tags in _QUERY_TAG_HINTS:
            if any(kw in lowered for kw in keywords):
                allowed_tags.update(matched_tags)

        selected: list[dict[str, Any]] = []
        for spec in all_specs:
            if (
                spec.name
                in (
                    "ask_user",
                    "run_powershell",
                    "dictate",
                    "press_keys",
                    "type_text",
                    "describe_screen",
                )
                or any(tag in allowed_tags for tag in spec.tags)
                or spec.name.replace("_", " ") in lowered
            ):
                selected.append(spec.openai_schema(compact=compact))
        return selected or self.openai_tools(compact=compact)

    def validate_all_schemas(self) -> list[str]:
        """Validate every tool JSON schema; returns list of error strings (empty = valid)."""
        errors: list[str] = []
        for name, spec in self._tools.items():
            try:
                schema = spec.openai_schema()
                fn = schema["function"]
                params = fn["parameters"]
                if params.get("type") != "object":
                    errors.append(f"{name}: parameters.type must be 'object'")
                if not fn.get("description"):
                    errors.append(f"{name}: empty description")
                json.dumps(schema, ensure_ascii=False)
            except Exception as exc:
                errors.append(f"{name}: {exc}")
        return errors

    def execute(
        self,
        name: str,
        raw_arguments: str | dict[str, Any],
        *,
        ctx: ToolContext | None = None,
    ) -> ToolResult:
        """Validate arguments and execute a tool with timeout and cancellation checks."""
        spec = self._tools.get(name)
        if spec is None:
            return ToolResult(ok=False, output="", error=f"ابزار ناشناخته: {name}")

        exec_ctx = ctx or ToolContext()
        if exec_ctx.is_cancelled:
            return ToolResult(ok=False, output="", error="عملیات توسط کاربر لغو شد.")

        try:
            parsed_dict = (
                json.loads(raw_arguments) if isinstance(raw_arguments, str) else dict(raw_arguments)
            )
            if not isinstance(parsed_dict, dict):
                raise ValueError("آرگومان‌ها باید آبجکت JSON باشند.")
        except Exception as exc:
            return ToolResult(ok=False, output="", error=f"خطا در خواندن ورودی ابزار {name}: {exc}")

        try:
            validated = spec.args_model.model_validate(parsed_dict)
        except ValidationError as exc:
            return ToolResult(ok=False, output="", error=f"آرگومان نامعتبر برای {name}: {exc}")

        kwargs = {
            field_name: getattr(validated, field_name)
            for field_name in spec.args_model.model_fields
        }
        if spec.takes_context:
            kwargs["ctx"] = exec_ctx

        start = time.monotonic()
        ctx_copy = contextvars.copy_context()
        done_ev = threading.Event()
        future = _SHARED_TOOL_POOL.submit(ctx_copy.run, spec.func, **kwargs)
        future.add_done_callback(lambda _f: done_ev.set())
        deadline = start + spec.timeout_sec
        while not done_ev.is_set():
            if exec_ctx.is_cancelled:
                future.cancel()
                return ToolResult(ok=False, output="", error=f"اجرای ابزار {name} لغو شد.")
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                future.cancel()
                return ToolResult(
                    ok=False,
                    output="",
                    error=f"مهلت زمانی ابزار {name} ({spec.timeout_sec:.0f} ثانیه) تمام شد.",
                )
            done_ev.wait(timeout=min(0.1, remaining))

        try:
            raw_out = future.result()
        except Exception as exc:
            logger.exception("Tool %s failed", name)
            return ToolResult(ok=False, output="", error=f"خطا در اجرای {name}: {exc}")

        if isinstance(raw_out, ToolResult):
            return raw_out
        if isinstance(raw_out, dict):
            return ToolResult(
                ok=bool(raw_out.get("ok", True)),
                output=str(raw_out.get("output", json.dumps(raw_out, ensure_ascii=False))),
                data=raw_out,
                error=raw_out.get("error"),
            )
        return ToolResult(ok=True, output=str(raw_out))
