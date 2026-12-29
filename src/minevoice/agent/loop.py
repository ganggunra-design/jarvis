"""Agent state machine: User -> LLM -> Multi-tool execution with safety, audit & cancel."""

from __future__ import annotations

import contextlib
import json
import logging
import threading
import uuid
from typing import Any

from minevoice.agent.llm import LLMBackend, LLMResponse
from minevoice.agent.prompts import build_system_prompt
from minevoice.config import Settings
from minevoice.events import EventBus, EventType
from minevoice.safety import (
    ConfirmationCoordinator,
    check_blacklist,
    get_confirmation_coordinator,
    requires_confirmation,
    scoped_safety_mode,
)
from minevoice.store.db import MineVoiceDB
from minevoice.tools.registry import ToolContext, ToolRegistry, ToolResult
from minevoice.tools.system import collect_live_desktop_snapshot

logger = logging.getLogger("minevoice.agent.loop")


class AgentLoop:
    """Executes multi-turn tool-calling agent conversations up to max_turns."""

    def __init__(
        self,
        *,
        llm: LLMBackend,
        registry: ToolRegistry,
        settings: Settings,
        db: MineVoiceDB,
        event_bus: EventBus | None = None,
        confirmation: ConfirmationCoordinator | None = None,
        max_turns: int = 24,
        session_id: str | None = None,
    ) -> None:
        self.llm = llm
        self.registry = registry
        self.settings = settings
        self.db = db
        self.event_bus = event_bus or EventBus()
        self.confirmation = confirmation or get_confirmation_coordinator()
        self.max_turns = max_turns
        self.session_id = session_id or f"session-{uuid.uuid4().hex[:10]}"

        self._cancel_event = threading.Event()
        self._running_lock = threading.Lock()

    def cancel(self) -> None:
        """Cancel any active agent turn or tool execution immediately."""
        self._cancel_event.set()

    def _emit(self, event_type: EventType, **data: Any) -> None:
        self.event_bus.emit(event_type, **data)

    def _build_messages(self, user_text: str) -> list[dict[str, Any]]:
        relevant_facts = self.db.search_facts(user_text, limit=5)
        desktop_ctx = collect_live_desktop_snapshot()
        system_prompt = build_system_prompt(
            relevant_facts,
            desktop_context=desktop_ctx,
            profession_profile=self.settings.profession_profile,
        )

        history = self.db.get_messages(self.session_id, limit=18)
        summary_notes: list[str] = []
        raw_turns: list[dict[str, Any]] = []
        for msg in history:
            if msg.role == "system":
                if msg.content.strip():
                    summary_notes.append(msg.content.strip())
                continue
            item: dict[str, Any] = {"role": msg.role, "content": msg.content}
            if msg.tool_calls_json:
                with contextlib.suppress(Exception):
                    parsed_tc = json.loads(msg.tool_calls_json)
                    if isinstance(parsed_tc, list) and parsed_tc:
                        item["tool_calls"] = parsed_tc
            if msg.tool_call_id:
                item["tool_call_id"] = msg.tool_call_id
            raw_turns.append(item)

        # Repair truncated tool_calls <-> tool pairs so OpenAI/Gemini REST never raises 400
        cleaned_turns: list[dict[str, Any]] = []
        idx = 0
        while idx < len(raw_turns):
            cur = raw_turns[idx]
            if cur["role"] == "tool":
                idx += 1
                continue
            tcs = cur.get("tool_calls")
            if cur["role"] == "assistant" and isinstance(tcs, list) and tcs:
                expected_ids = {str(tc.get("id", "")) for tc in tcs if isinstance(tc, dict)}
                responses: list[dict[str, Any]] = []
                look = idx + 1
                while look < len(raw_turns) and raw_turns[look]["role"] == "tool":
                    responses.append(raw_turns[look])
                    look += 1
                got_ids = {str(r.get("tool_call_id", "")) for r in responses}
                if expected_ids and expected_ids.issubset(got_ids):
                    cleaned_turns.append(cur)
                    cleaned_turns.extend(responses)
                idx = look
                continue
            cleaned_turns.append(cur)
            idx += 1

        if summary_notes:
            system_prompt = f"{system_prompt}\n\n" + "\n".join(summary_notes[-2:])

        messages: list[dict[str, Any]] = [{"role": "system", "content": system_prompt}]
        messages.extend(cleaned_turns)
        messages.append({"role": "user", "content": user_text})
        return messages

    def run_turn(self, user_text: str) -> str:
        """Process one user request across up to max_turns LLM/tool iterations."""
        cleaned = user_text.strip()
        if not cleaned:
            return ""

        with self._running_lock:
            self._cancel_event.clear()
            self._emit(EventType.STATE_CHANGED, state="thinking")
            self._emit(EventType.USER_MESSAGE, text=cleaned)

            messages = self._build_messages(cleaned)
            self.db.add_message(self.session_id, "user", cleaned)

            tool_schemas = self.registry.openai_tools_for_query(
                cleaned,
                profession_profile=self.settings.profession_profile,
                compact=True,
            )
            ctx = ToolContext(
                cancel_event=self._cancel_event,
                on_progress=lambda msg: self._emit(EventType.TOOL_PROGRESS, message=msg),
                settings=self.settings,
                db=self.db,
                llm=self.llm,
            )

            final_text = ""
            try:
                for _turn in range(self.max_turns):
                    if self._cancel_event.is_set():
                        final_text = "عملیات متوقف شد."
                        break

                    response: LLMResponse = self.llm.complete(
                        messages,
                        tools=tool_schemas or None,
                        on_delta=lambda delta: self._emit(EventType.AGENT_DELTA, delta=delta),
                    )

                    if not response.tool_calls:
                        final_text = response.content or "انجام شد."
                        self.db.add_message(self.session_id, "assistant", final_text)
                        break

                    raw_tool_calls = [
                        {
                            "id": tc.id,
                            "type": "function",
                            "function": {"name": tc.name, "arguments": tc.arguments},
                        }
                        for tc in response.tool_calls
                    ]
                    messages.append(
                        {
                            "role": "assistant",
                            "content": response.content or "",
                            "tool_calls": raw_tool_calls,
                        }
                    )
                    self.db.add_message(
                        self.session_id,
                        "assistant",
                        response.content or "",
                        tool_calls=raw_tool_calls,
                    )

                    for tc in response.tool_calls:
                        if self._cancel_event.is_set():
                            tool_msg = "عملیات توسط کاربر لغو شد."
                            messages.append(
                                {"role": "tool", "tool_call_id": tc.id, "content": tool_msg}
                            )
                            continue

                        result = self._execute_single_tool(tc.name, tc.arguments, ctx)
                        payload = (
                            result.output if result.ok else f"خطا: {result.error or result.output}"
                        )
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc.id,
                                "content": payload,
                            }
                        )
                        self.db.add_message(
                            self.session_id,
                            "tool",
                            payload,
                            tool_call_id=tc.id,
                        )
                else:
                    final_text = "تعداد مراحل مجاز این کار به پایان رسید؛ اگر لازم است ادامه بدهم دوباره بگویید."
                    self.db.add_message(self.session_id, "assistant", final_text)

                threading.Thread(
                    target=lambda: self.db.compact_session(self.session_id), daemon=True
                ).start()
            except Exception as exc:
                logger.exception("AgentLoop error")
                final_text = f"در انجام درخواست خطا رخ داد: {exc}"
                self._emit(EventType.ERROR, message=final_text)
            finally:
                self._emit(EventType.AGENT_RESPONSE, text=final_text)
                self._emit(EventType.STATE_CHANGED, state="idle")

            return final_text

    def _execute_single_tool(
        self,
        tool_name: str,
        raw_arguments: str,
        ctx: ToolContext,
    ) -> ToolResult:
        spec = self.registry.get(tool_name)
        if spec is None:
            result = ToolResult(ok=False, output="", error=f"ابزار ناشناخته: {tool_name}")
            self.db.log_audit(
                tool_name=tool_name,
                args=raw_arguments,
                risk="unknown",
                approved=False,
                status="error",
                output_summary=result.error or "",
            )
            return result

        # Check permanent blacklist across arguments
        blocked, reason = check_blacklist(f"{tool_name} {raw_arguments}")
        if blocked:
            result = ToolResult(ok=False, output="", error=reason)
            self.db.log_audit(
                tool_name=tool_name,
                args=raw_arguments,
                risk=spec.risk,
                approved=False,
                status="blocked",
                output_summary=reason,
            )
            return result

        approved = True
        if requires_confirmation(spec.risk, self.settings.safety_mode):
            approved = self.confirmation.request_confirmation(
                action=f"{spec.description_fa} ({tool_name})",
                details=raw_arguments,
                risk=spec.risk,
            )
            if not approved:
                result = ToolResult(
                    ok=False,
                    output="",
                    error="کاربر انجام این کار را تأیید نکرد (لغو شد).",
                )
                self.db.log_audit(
                    tool_name=tool_name,
                    args=raw_arguments,
                    risk=spec.risk,
                    approved=False,
                    status="rejected",
                    output_summary=result.error or "",
                )
                return result

        self._emit(EventType.TOOL_START, name=tool_name, args=raw_arguments, risk=spec.risk)
        with scoped_safety_mode(self.settings.safety_mode):
            result = self.registry.execute(tool_name, raw_arguments, ctx=ctx)
        self.db.log_audit(
            tool_name=tool_name,
            args=raw_arguments,
            risk=spec.risk,
            approved=approved,
            status="ok" if result.ok else "error",
            output_summary=result.output if result.ok else (result.error or ""),
        )
        self._emit(
            EventType.TOOL_END,
            name=tool_name,
            ok=result.ok,
            summary=(result.output if result.ok else result.error) or "",
        )
        return result
