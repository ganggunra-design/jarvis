"""Native Gemini Live API (WebSocket bidirectional audio + function calling) controller."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import queue
import threading
import time
import uuid
from collections.abc import Callable
from typing import Any

from google import genai
from google.genai import types

from minevoice.agent.llm import LLMResponse
from minevoice.agent.prompts import build_system_prompt
from minevoice.audio.capture import AudioCapturer, compute_rms_level
from minevoice.config import PROVIDERS, KeyringStore, ProviderId, Settings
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

logger = logging.getLogger("minevoice.agent.gemini_live")

LIVE_OUTPUT_SAMPLE_RATE = 24_000
LIVE_INPUT_MIME_TYPE = "audio/pcm;rate=16000"
DEFAULT_GEMINI_VISION_MODEL = "gemini-2.5-flash"

_SCHEMA_TYPE_MAP: dict[str, types.Type] = {
    "string": types.Type.STRING,
    "number": types.Type.NUMBER,
    "integer": types.Type.INTEGER,
    "boolean": types.Type.BOOLEAN,
    "array": types.Type.ARRAY,
    "object": types.Type.OBJECT,
}


def resolve_gemini_api_key(keyring_store: KeyringStore, provider: ProviderId) -> str | None:
    """Resolve Gemini API key across 'gemini_live' and 'gemini' keyring slots seamlessly."""
    primary = keyring_store.get_api_key(provider)
    if primary:
        return primary
    if provider == "gemini_live":
        return keyring_store.get_api_key("gemini")
    if provider == "gemini":
        return keyring_store.get_api_key("gemini_live")
    return None


_LIVE_CLIENT_LOCK = threading.Lock()
_LIVE_CLIENTS: dict[str, genai.Client] = {}


def build_gemini_live_client(api_key: str) -> genai.Client:
    """Create or reuse a google-genai client pinned to v1beta (required by BidiGenerateContent)."""
    cleaned = api_key.strip()
    if not cleaned:
        raise RuntimeError("کلید API جمینی وارد نشده است. در تنظیمات ← مدل و کلید آن را وارد کنید.")
    with _LIVE_CLIENT_LOCK:
        client = _LIVE_CLIENTS.get(cleaned)
        if client is None:
            client = genai.Client(api_key=cleaned, http_options={"api_version": "v1beta"})
            if len(_LIVE_CLIENTS) >= 8:
                _LIVE_CLIENTS.clear()
            _LIVE_CLIENTS[cleaned] = client
        return client


def list_gemini_live_models(api_key: str) -> list[str]:
    """Validate a Gemini API key and return curated + discovered live audio models."""
    client = build_gemini_live_client(api_key)
    discovered: list[str] = []
    for model in client.models.list():
        raw_name = str(getattr(model, "name", "") or "").strip()
        clean_name = raw_name.removeprefix("models/")
        if not clean_name:
            continue
        lowered = clean_name.lower()
        if "live" in lowered or "native-audio" in lowered:
            discovered.append(clean_name)

    ordered: list[str] = []
    seen: set[str] = set()
    for mid in [*PROVIDERS["gemini_live"].recommended_models, *sorted(discovered)]:
        if mid and mid not in seen:
            ordered.append(mid)
            seen.add(mid)
    return ordered


class GeminiVisionAdapter:
    """Allows screen/vision tools and ComputerUseRunner to work cleanly inside Gemini Live."""

    def __init__(
        self,
        *,
        settings: Settings,
        keyring_store: KeyringStore,
        client_factory: Callable[[str], genai.Client] | None = None,
    ) -> None:
        self.settings = settings
        self.keyring_store = keyring_store
        self._client_factory = client_factory or build_gemini_live_client

    def _resolved_rest_model(self) -> str:
        explicit = self.settings.vision_model_name.strip()
        if explicit and "live" not in explicit.lower() and "native-audio" not in explicit.lower():
            return explicit
        main_m = self.settings.model_name.strip()
        if main_m and "live" not in main_m.lower() and "native-audio" not in main_m.lower():
            return main_m
        return DEFAULT_GEMINI_VISION_MODEL

    def _client(self) -> genai.Client:
        key = resolve_gemini_api_key(self.keyring_store, self.settings.provider)
        if not key:
            raise RuntimeError("کلید API جمینی برای تحلیل صفحه تنظیم نشده است.")
        return self._client_factory(key)

    def describe_image(self, image_base64_png: str, prompt: str) -> str:
        """Analyze a base64 PNG screenshot using Gemini REST vision model."""
        raw_bytes = base64.b64decode(image_base64_png)
        client = self._client()
        contents = [
            types.Part.from_bytes(data=raw_bytes, mime_type="image/png"),
            prompt,
        ]
        try:
            resp = client.models.generate_content(
                model=self._resolved_rest_model(),
                contents=contents,
                config=types.GenerateContentConfig(
                    temperature=0.1,
                    thinking_config=types.ThinkingConfig(thinking_budget=0),
                ),
            )
        except Exception:
            resp = client.models.generate_content(
                model=self._resolved_rest_model(),
                contents=contents,
            )
        return (getattr(resp, "text", None) or "").strip()

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
        on_delta: Callable[[str], None] | None = None,
    ) -> LLMResponse:
        """Fallback text completion for UIA-only planning inside ComputerUseRunner."""
        del tools
        prompt_parts = [f"{m.get('role', 'user')}: {m.get('content', '')}" for m in messages]
        client = self._client()
        contents = "\n\n".join(prompt_parts)
        try:
            resp = client.models.generate_content(
                model=self._resolved_rest_model(),
                contents=contents,
                config=types.GenerateContentConfig(
                    temperature=0.1,
                    thinking_config=types.ThinkingConfig(thinking_budget=0),
                ),
            )
        except Exception:
            resp = client.models.generate_content(
                model=self._resolved_rest_model(),
                contents=contents,
            )
        text = (getattr(resp, "text", None) or "").strip()
        if text and on_delta is not None:
            on_delta(text)
        return LLMResponse(content=text)


def _json_schema_to_genai_schema(node: dict[str, Any]) -> types.Schema:
    """Recursively convert sanitized OpenAI JSON schema dict to google.genai.types.Schema."""
    raw_type = str(node.get("type", "object")).lower()
    genai_type = _SCHEMA_TYPE_MAP.get(raw_type, types.Type.STRING)

    kwargs: dict[str, Any] = {"type": genai_type}
    if node.get("description"):
        kwargs["description"] = str(node["description"])
    if isinstance(node.get("enum"), list) and node["enum"]:
        kwargs["enum"] = [str(v) for v in node["enum"]]

    if genai_type == types.Type.OBJECT:
        raw_props = node.get("properties")
        props: dict[str, types.Schema] = {}
        if isinstance(raw_props, dict):
            for prop_name, prop_schema in raw_props.items():
                if isinstance(prop_schema, dict):
                    props[str(prop_name)] = _json_schema_to_genai_schema(prop_schema)
        if props:
            kwargs["properties"] = props
        raw_req = node.get("required")
        if isinstance(raw_req, list):
            valid_req = [str(r) for r in raw_req if str(r) in props]
            if valid_req:
                kwargs["required"] = valid_req

    elif genai_type == types.Type.ARRAY:
        raw_items = node.get("items")
        if isinstance(raw_items, dict):
            kwargs["items"] = _json_schema_to_genai_schema(raw_items)
        else:
            kwargs["items"] = types.Schema(type=types.Type.STRING)

    return types.Schema(**kwargs)


def build_gemini_function_declarations(registry: ToolRegistry) -> list[types.FunctionDeclaration]:
    """Export all MineVoice registry tools as Gemini Live FunctionDeclaration definitions."""
    declarations: list[types.FunctionDeclaration] = []
    for spec in registry.list_tools():
        schema_dict = spec.openai_schema()["function"]
        params_dict = schema_dict.get("parameters") or {}
        props = params_dict.get("properties") if isinstance(params_dict, dict) else None
        parameters = (
            _json_schema_to_genai_schema(params_dict)
            if isinstance(props, dict) and len(props) > 0
            else None
        )
        declarations.append(
            types.FunctionDeclaration(
                name=spec.name,
                description=schema_dict["description"],
                parameters=parameters,
            )
        )
    return declarations


class _LiveAudioPlayer:
    """Thread-safe 24kHz PCM16 speaker stream with instant barge-in queue clearing."""

    def __init__(self, on_audio_chunk: Callable[[bytes], None] | None = None) -> None:
        self._on_audio_chunk = on_audio_chunk
        self._queue: queue.Queue[bytes | None] = queue.Queue()
        self._thread: threading.Thread | None = None
        self._stop_event = threading.Event()
        self._playing = threading.Event()
        self._lock = threading.Lock()
        self._last_playback_end_ts: float = 0.0

    @property
    def is_playing(self) -> bool:
        return self._playing.is_set()

    @property
    def in_echo_guard(self) -> bool:
        """True while audio is playing or within 150ms speaker echo tail."""
        return self._playing.is_set() or (time.monotonic() - self._last_playback_end_ts) < 0.15

    def ensure_started(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(target=self._run, daemon=True)
            self._thread.start()

    def enqueue(self, pcm_24k: bytes) -> None:
        if not pcm_24k:
            return
        if self._on_audio_chunk is not None:
            self._on_audio_chunk(pcm_24k)
        self.ensure_started()
        self._queue.put(pcm_24k)

    def clear(self) -> None:
        """Drop all queued audio immediately for barge-in or stop."""
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                break
        if self._playing.is_set():
            self._last_playback_end_ts = time.monotonic()
        self._playing.clear()

    def close(self) -> None:
        self.clear()
        self._stop_event.set()
        self._queue.put(None)
        if self._thread is not None:
            self._thread.join(timeout=1.5)
            self._thread = None

    def _run(self) -> None:
        if self._on_audio_chunk is not None:
            while not self._stop_event.is_set():
                item = self._queue.get()
                if item is None:
                    break
            return

        stream = None
        try:
            import sounddevice as sd

            stream = sd.RawOutputStream(
                samplerate=LIVE_OUTPUT_SAMPLE_RATE,
                channels=1,
                dtype="int16",
                blocksize=960,
            )
            stream.start()
            while not self._stop_event.is_set():
                try:
                    chunk = self._queue.get(timeout=0.08)
                except queue.Empty:
                    if self._playing.is_set():
                        self._last_playback_end_ts = time.monotonic()
                    self._playing.clear()
                    continue
                if chunk is None:
                    break
                self._playing.set()
                stream.write(chunk)
                self._last_playback_end_ts = time.monotonic()
        except Exception as exc:
            logger.debug("Live audio output stream unavailable: %s", exc)
        finally:
            self._playing.clear()
            if stream is not None:
                with contextlib.suppress(Exception):
                    stream.stop()
                    stream.close()


class GeminiLiveController:
    """Manages persistent multi-turn Gemini Live audio sessions with tools, vision & safety."""

    def __init__(
        self,
        *,
        registry: ToolRegistry,
        settings: Settings,
        keyring_store: KeyringStore,
        db: MineVoiceDB,
        event_bus: EventBus | None = None,
        confirmation: ConfirmationCoordinator | None = None,
        session_id: str | None = None,
        client_factory: Callable[[str], genai.Client] | None = None,
        on_audio_chunk: Callable[[bytes], None] | None = None,
        on_voice_utterance: Callable[[str], bool] | None = None,
    ) -> None:
        self.registry = registry
        self.settings = settings
        self.keyring_store = keyring_store
        self.db = db
        self.event_bus = event_bus or EventBus()
        self.confirmation = confirmation or get_confirmation_coordinator()
        self.session_id = session_id or f"live-{uuid.uuid4().hex[:10]}"
        self._client_factory = client_factory or build_gemini_live_client
        self._on_voice_utterance = on_voice_utterance
        self._vision_llm = GeminiVisionAdapter(
            settings=settings,
            keyring_store=keyring_store,
            client_factory=self._client_factory,
        )
        self._player = _LiveAudioPlayer(on_audio_chunk=on_audio_chunk)

        self._cancel_event = threading.Event()
        self._session_lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._loop_thread: threading.Thread | None = None
        self._session: Any = None
        self._session_ready = threading.Event()
        self._session_error: Exception | None = None
        self._stop_session_async_event: asyncio.Event | None = None
        self._audio_tx_queue: asyncio.Queue[bytes | None] | None = None
        self._resumption_handle: str | None = None
        self._reconnect_requested = False

        self._mic_streaming = False
        self._mic_thread: threading.Thread | None = None
        self._capturer: AudioCapturer | None = None

    @property
    def is_connected(self) -> bool:
        return self._session is not None and self._loop is not None

    @property
    def is_mic_streaming(self) -> bool:
        return self._mic_streaming

    def _emit(self, event_type: EventType, **data: Any) -> None:
        self.event_bus.emit(event_type, **data)

    def _build_live_config(self, *, minimal: bool = False) -> types.LiveConnectConfig:
        facts = self.db.search_facts("", limit=5)
        desktop_ctx = collect_live_desktop_snapshot()
        system_prompt = build_system_prompt(
            facts,
            desktop_context=desktop_ctx,
            profession_profile=self.settings.profession_profile,
        )
        declarations = build_gemini_function_declarations(self.registry)
        voice_name = (self.settings.live_voice_name or "Zephyr").strip() or "Zephyr"
        tools = [types.Tool(function_declarations=declarations)] if declarations else None
        kwargs: dict[str, Any] = {
            "response_modalities": [types.Modality.AUDIO],
            "speech_config": types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(voice_name=voice_name)
                )
            ),
            "input_audio_transcription": types.AudioTranscriptionConfig(),
            "output_audio_transcription": types.AudioTranscriptionConfig(),
            "system_instruction": system_prompt,
            "tools": tools,
        }
        if not minimal:
            kwargs["realtime_input_config"] = types.RealtimeInputConfig(
                automatic_activity_detection=types.AutomaticActivityDetection(
                    silence_duration_ms=350,
                    prefix_padding_ms=120,
                )
            )
            kwargs["thinking_config"] = types.ThinkingConfig(thinking_budget=0)
            kwargs["context_window_compression"] = types.ContextWindowCompressionConfig(
                sliding_window=types.SlidingWindow()
            )
            kwargs["session_resumption"] = types.SessionResumptionConfig(
                handle=self._resumption_handle
            )
        return types.LiveConnectConfig(**kwargs)

    def warm_connect_async(self) -> None:
        """Pre-connect Gemini Live WebSocket in background so voice clicks feel instant."""
        if self.is_connected:
            return
        if not resolve_gemini_api_key(self.keyring_store, self.settings.provider):
            return

        def _prewarm() -> None:
            with contextlib.suppress(Exception):
                self.ensure_connected(timeout_sec=12.0)

        threading.Thread(target=_prewarm, daemon=True).start()

    def ensure_connected(self, timeout_sec: float = 15.0) -> None:
        """Open a Gemini Live WebSocket session in the background asyncio loop if not active."""
        with self._session_lock:
            if self.is_connected:
                return
            api_key = resolve_gemini_api_key(self.keyring_store, self.settings.provider)
            if not api_key:
                raise RuntimeError(
                    "کلید API جمینی وارد نشده است. در تنظیمات ← مدل و کلید آن را وارد کنید."
                )

            self._cancel_event.clear()
            self._session_ready.clear()
            self._session_error = None
            self._reconnect_requested = False
            self._loop_thread = threading.Thread(
                target=self._run_loop_thread,
                args=(api_key,),
                daemon=True,
            )
            self._loop_thread.start()

        if not self._session_ready.wait(timeout=timeout_sec):
            self.stop_all()
            raise RuntimeError("زمان اتصال به سرویس زنده جمینی (Gemini Live) به پایان رسید.")
        if self._session_error is not None:
            err = self._session_error
            self.stop_all()
            raise err

    def _run_loop_thread(self, api_key: str) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._loop = loop
        try:
            loop.run_until_complete(self._session_lifecycle(api_key))
        finally:
            with contextlib.suppress(Exception):
                loop.close()
            self._loop = None
            self._session = None
            self._audio_tx_queue = None

    async def _audio_sender_loop(
        self, session: Any, tx_queue: asyncio.Queue[bytes | None], stop_ev: asyncio.Event
    ) -> None:
        """Drain outgoing PCM chunks cleanly without blocking the microphone thread."""
        while not self._cancel_event.is_set() and not stop_ev.is_set():
            item = await tx_queue.get()
            if item is None:
                break
            try:
                if item:
                    await session.send_realtime_input(
                        audio=types.Blob(data=item, mime_type=LIVE_INPUT_MIME_TYPE)
                    )
                else:
                    await session.send_realtime_input(audio_stream_end=True)
            except Exception as exc:
                logger.debug("Realtime audio send error: %s", exc)
                break

    async def _connect_and_run_once(
        self, client: genai.Client, model_id: str, *, minimal_config: bool
    ) -> None:
        config = self._build_live_config(minimal=minimal_config)
        stop_ev = asyncio.Event()
        tx_queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=48)
        self._stop_session_async_event = stop_ev
        self._audio_tx_queue = tx_queue

        async with client.aio.live.connect(model=model_id, config=config) as session:
            self._session = session
            self._session_ready.set()
            recv_task = asyncio.create_task(self._receive_loop(session, stop_ev))
            send_task = asyncio.create_task(self._audio_sender_loop(session, tx_queue, stop_ev))
            stop_task = asyncio.create_task(stop_ev.wait())
            done, pending = await asyncio.wait(
                {recv_task, send_task, stop_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            for task in pending:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await task
            for task in done:
                if task is recv_task and not task.cancelled():
                    exc = task.exception()
                    if exc is not None:
                        raise exc

    async def _session_lifecycle(self, api_key: str) -> None:
        client = self._client_factory(api_key)
        model_id = self.settings.model_name.strip() or PROVIDERS["gemini_live"].default_model

        try:
            try:
                await self._connect_and_run_once(client, model_id, minimal_config=False)
            except Exception as exc:
                # Fallback if model/proxy rejects optional resumption/VAD setup fields before setup
                if not self._session_ready.is_set() and not self._cancel_event.is_set():
                    logger.info(
                        "Retrying Gemini Live connect with minimal config after setup rejection: %s",
                        exc,
                    )
                    self._resumption_handle = None
                    await self._connect_and_run_once(client, model_id, minimal_config=True)
                else:
                    raise
        except Exception as exc:
            logger.warning("Gemini Live session closed/failed: %s", exc)
            self._session_error = exc
            if not self._session_ready.is_set():
                self._session_ready.set()
            elif not self._cancel_event.is_set() and not self._mic_streaming:
                # Idle disconnect when mic is NOT streaming doesn't need a loud error popup
                logger.info("Idle Gemini Live session ended silently: %s", exc)
        finally:
            self._session = None
            self._audio_tx_queue = None
            if (
                self._cancel_event.is_set()
                or self._mic_thread is None
                or not self._mic_thread.is_alive()
            ):
                self._mic_streaming = False
                self._emit(EventType.STATE_CHANGED, state="idle")

    async def _receive_loop(self, session: Any, stop_ev: asyncio.Event) -> None:
        user_buf: list[str] = []
        assistant_buf: list[str] = []
        user_committed = False
        has_output_transcript = False
        pending_tool_tasks: dict[str, asyncio.Task[None]] = {}

        def _commit_user_if_needed() -> None:
            nonlocal user_committed
            if user_committed:
                return
            joined = "".join(user_buf).strip()
            if joined:
                self._emit(EventType.STT_FINAL, text="")
                self._emit(EventType.USER_MESSAGE, text=joined)
                self.db.add_message(self.session_id, "user", joined)
                user_committed = True
                if self._on_voice_utterance is not None:
                    with contextlib.suppress(Exception):
                        self._on_voice_utterance(joined)

        async def _handle_tools_async(calls: list[Any]) -> None:
            loop = asyncio.get_running_loop()
            try:
                responses = await loop.run_in_executor(
                    None,
                    self._execute_function_calls,
                    calls,
                )
                if not self._cancel_event.is_set() and not stop_ev.is_set():
                    await session.send_tool_response(function_responses=responses)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Gemini Live tool handler error: %s", exc)
                self._emit(EventType.ERROR, message=f"خطا در اجرای ابزار در حالت زنده: {exc}")
                self._emit(
                    EventType.STATE_CHANGED,
                    state="listening" if self._mic_streaming else "idle",
                )

        # IMPORTANT: google-genai AsyncSession.receive() exits after each turn_complete=True!
        # Looping over session.receive() keeps the WebSocket live across unlimited consecutive turns.
        while not self._cancel_event.is_set() and not stop_ev.is_set():
            got_message = False
            async for message in session.receive():
                got_message = True
                if self._cancel_event.is_set() or stop_ev.is_set():
                    break

                resumption_upd = getattr(message, "session_resumption_update", None)
                if resumption_upd is not None:
                    new_handle = getattr(resumption_upd, "new_handle", None)
                    if new_handle and getattr(resumption_upd, "resumable", True):
                        self._resumption_handle = str(new_handle)

                if getattr(message, "go_away", None) is not None:
                    self._reconnect_requested = True

                sc = getattr(message, "server_content", None)
                if sc is not None:
                    if getattr(sc, "interrupted", False):
                        self._player.clear()
                        self._emit(
                            EventType.STATE_CHANGED,
                            state="listening" if self._mic_streaming else "idle",
                        )

                    in_tx = getattr(sc, "input_transcription", None)
                    if in_tx and getattr(in_tx, "text", None):
                        chunk_txt = str(in_tx.text)
                        user_buf.append(chunk_txt)
                        user_committed = False
                        partial = "".join(user_buf).strip()
                        self._emit(EventType.STT_PARTIAL, text=partial)
                        # Resolve open voice confirmation dialog immediately on 'بله'/'لغو'
                        if self._on_voice_utterance is not None:
                            with contextlib.suppress(Exception):
                                self._on_voice_utterance(partial)

                    out_tx = getattr(sc, "output_transcription", None)
                    if out_tx and getattr(out_tx, "text", None):
                        _commit_user_if_needed()
                        has_output_transcript = True
                        delta = str(out_tx.text)
                        assistant_buf.append(delta)
                        self._emit(EventType.AGENT_DELTA, delta=delta)

                    model_turn = getattr(sc, "model_turn", None)
                    if model_turn and getattr(model_turn, "parts", None):
                        _commit_user_if_needed()
                        for part in model_turn.parts:
                            if getattr(part, "thought", False):
                                continue
                            inline = getattr(part, "inline_data", None)
                            if inline and getattr(inline, "data", None):
                                self._emit(EventType.STATE_CHANGED, state="speaking")
                                self._player.enqueue(bytes(inline.data))
                            elif getattr(part, "text", None) and not has_output_transcript:
                                text_delta = str(part.text)
                                assistant_buf.append(text_delta)
                                self._emit(EventType.AGENT_DELTA, delta=text_delta)

                    if getattr(sc, "turn_complete", False) or getattr(
                        sc, "generation_complete", False
                    ):
                        _commit_user_if_needed()
                        reply_text = "".join(assistant_buf).strip()
                        if reply_text:
                            self._emit(EventType.AGENT_RESPONSE, text=reply_text)
                            self.db.add_message(self.session_id, "assistant", reply_text)
                        elif self._player.is_playing:
                            self._emit(EventType.AGENT_RESPONSE, text="پاسخ صوتی ارسال شد.")
                        user_buf.clear()
                        assistant_buf.clear()
                        user_committed = False
                        has_output_transcript = False
                        self._emit(
                            EventType.STATE_CHANGED,
                            state="listening" if self._mic_streaming else "idle",
                        )

                tool_call = getattr(message, "tool_call", None)
                if tool_call and getattr(tool_call, "function_calls", None):
                    _commit_user_if_needed()
                    self._emit(EventType.STATE_CHANGED, state="thinking")
                    calls = list(tool_call.function_calls)
                    task = asyncio.create_task(_handle_tools_async(calls))
                    for fc in calls:
                        fid = str(getattr(fc, "id", "") or "")
                        if fid:
                            pending_tool_tasks[fid] = task

                    def _cleanup_task(t: asyncio.Task[None]) -> None:
                        del t
                        for k in [key for key, val in pending_tool_tasks.items() if val.done()]:
                            pending_tool_tasks.pop(k, None)

                    task.add_done_callback(_cleanup_task)

                cancellation = getattr(message, "tool_call_cancellation", None)
                if cancellation and getattr(cancellation, "ids", None):
                    for cid in cancellation.ids:
                        task_to_cancel = pending_tool_tasks.pop(str(cid), None)
                        if task_to_cancel is not None and not task_to_cancel.done():
                            task_to_cancel.cancel()

            if not got_message or self._reconnect_requested:
                break

    def _execute_function_calls(
        self,
        function_calls: list[Any],
    ) -> list[types.FunctionResponse]:
        """Run Gemini Live tool calls through MineVoice blacklist, confirmation & audit rules."""
        self._vision_llm.settings = self.settings
        ctx = ToolContext(
            cancel_event=self._cancel_event,
            on_progress=lambda msg: self._emit(EventType.TOOL_PROGRESS, message=msg),
            settings=self.settings,
            db=self.db,
            llm=self._vision_llm,
        )
        responses: list[types.FunctionResponse] = []
        for idx, fc in enumerate(function_calls):
            tool_name = str(getattr(fc, "name", "") or "")
            call_id = str(getattr(fc, "id", "") or f"live_call_{idx}")
            raw_args_obj = getattr(fc, "args", None) or {}
            raw_args_json = json.dumps(raw_args_obj, ensure_ascii=False)

            result = self._execute_single_tool(tool_name, raw_args_json, ctx)
            payload: dict[str, Any]
            if result.ok:
                out_text = (result.output or "انجام شد.")[:6000]
                payload = {"result": out_text}
                if result.data:
                    # Include compact non-image structured fields so model sees paths/tabs/windows
                    compact_data = {k: v for k, v in result.data.items() if k != "image_base64"}
                    if compact_data:
                        payload["data"] = compact_data
            else:
                payload = {"error": (result.error or result.output or "خطای نامشخص")[:2000]}

            responses.append(
                types.FunctionResponse(
                    id=call_id,
                    name=tool_name,
                    response=payload,
                )
            )
        return responses

    def _execute_single_tool(
        self,
        tool_name: str,
        raw_arguments: str,
        ctx: ToolContext,
    ) -> ToolResult:
        """Enforce ToolRegistry lookup, permanent blacklist, confirmation dialog, and audit."""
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

    def start_mic_stream(self) -> None:
        """Start continuous hands-free 16kHz PCM microphone streaming to Gemini Live."""
        if self._mic_streaming:
            return
        self._player.clear()
        self._mic_streaming = True
        self._emit(EventType.STATE_CHANGED, state="listening")
        self._emit(EventType.STT_PARTIAL, text="در حال اتصال صوتی زنده به جمینی…")
        self._mic_thread = threading.Thread(target=self._mic_stream_worker, daemon=True)
        self._mic_thread.start()

    def _mic_stream_worker(self) -> None:
        capturer = AudioCapturer(
            device_name=self.settings.input_device,
            on_level=lambda lvl: self._emit(EventType.AUDIO_LEVEL, level=lvl),
        )
        self._capturer = capturer
        reconnects = 0
        batch_buf = bytearray()
        loud_frames = 0
        pre_connect_buf = bytearray()
        connect_exc: list[Exception] = []
        connect_done = threading.Event()

        def _bg_connect() -> None:
            try:
                self.ensure_connected()
            except Exception as exc:
                connect_exc.append(exc)
            finally:
                connect_done.set()

        try:
            # Start microphone capture immediately while WebSocket connects in parallel
            # so the user's opening words are never lost or delayed.
            capturer.start()
            if not self.is_connected:
                threading.Thread(target=_bg_connect, daemon=True).start()
                while (
                    self._mic_streaming
                    and not self._cancel_event.is_set()
                    and not connect_done.is_set()
                ):
                    frame = capturer.read_frame(timeout=0.05)
                    if frame is not None:
                        pre_connect_buf.extend(frame)
                        # Keep at most ~3 seconds of buffered PCM (96KB) while connecting
                        if len(pre_connect_buf) > 96_000:
                            del pre_connect_buf[: len(pre_connect_buf) - 96_000]
                if connect_exc:
                    raise connect_exc[0]
                if not self._mic_streaming or self._cancel_event.is_set():
                    return
                if pre_connect_buf and self.is_connected:
                    self._send_audio_frame(bytes(pre_connect_buf))
                    pre_connect_buf.clear()

            self._emit(EventType.STT_PARTIAL, text="گفتگوی زنده فعال است — آزادانه صحبت کنید")
            while self._mic_streaming and not self._cancel_event.is_set():
                if not self.is_connected or self._reconnect_requested:
                    if reconnects >= 5:
                        self._emit(
                            EventType.ERROR,
                            message="ارتباط صوتی زنده با سرور قطع شد و بازیابی ناموفق بود.",
                        )
                        break
                    reconnects += 1
                    self._emit(EventType.STT_PARTIAL, text="در حال برقراری مجدد ارتباط صوتی…")
                    time.sleep(min(1.0, 0.25 * reconnects))
                    try:
                        self.ensure_connected()
                    except Exception as recon_exc:
                        logger.warning(
                            "Gemini Live reconnect attempt %d failed: %s", reconnects, recon_exc
                        )
                        continue
                    self._emit(
                        EventType.STT_PARTIAL, text="گفتگوی زنده فعال است — آزادانه صحبت کنید"
                    )
                    batch_buf.clear()

                frame = capturer.read_frame(timeout=0.08)
                if frame is None:
                    continue
                reconnects = 0
                lvl = compute_rms_level(frame)

                # Echo suppression + sustained barge-in: ignore laptop speaker bleed during TTS playback
                if self._player.in_echo_guard:
                    if lvl > 0.22:
                        loud_frames += 1
                        if loud_frames >= 2:
                            self._player.clear()
                    else:
                        loud_frames = 0
                        batch_buf.clear()
                        continue
                else:
                    loud_frames = 0

                batch_buf.extend(frame)
                # Batch 3x20ms = 60ms (1920 bytes) frames for lower WebSocket jitter & latency
                if len(batch_buf) >= 1920:
                    self._send_audio_frame(bytes(batch_buf))
                    batch_buf.clear()
        except Exception as exc:
            logger.warning("Gemini Live mic stream error: %s", exc)
            self._emit(EventType.ERROR, message=f"خطا در ضبط یا ارسال صدای زنده: {exc}")
        finally:
            if batch_buf and self.is_connected:
                self._send_audio_frame(bytes(batch_buf))
            capturer.stop()
            self._capturer = None
            self._mic_streaming = False
            self._send_audio_end()
            self._emit(EventType.STATE_CHANGED, state="idle")

    def _enqueue_audio_tx(self, payload: bytes | None) -> None:
        q = self._audio_tx_queue
        if q is None:
            return
        if q.full():
            with contextlib.suppress(asyncio.QueueEmpty):
                q.get_nowait()
        with contextlib.suppress(asyncio.QueueFull):
            q.put_nowait(payload)

    def _send_audio_frame(self, pcm_bytes: bytes) -> None:
        loop = self._loop
        session = self._session
        if loop is None or session is None or loop.is_closed():
            return
        with contextlib.suppress(Exception):
            if self._audio_tx_queue is not None:
                loop.call_soon_threadsafe(self._enqueue_audio_tx, pcm_bytes)
            else:
                asyncio.run_coroutine_threadsafe(
                    session.send_realtime_input(
                        audio=types.Blob(data=pcm_bytes, mime_type=LIVE_INPUT_MIME_TYPE)
                    ),
                    loop,
                )

    def _send_audio_end(self) -> None:
        loop = self._loop
        session = self._session
        if loop is None or session is None or loop.is_closed():
            return
        with contextlib.suppress(Exception):
            if self._audio_tx_queue is not None:
                loop.call_soon_threadsafe(self._enqueue_audio_tx, b"")
            else:
                asyncio.run_coroutine_threadsafe(
                    session.send_realtime_input(audio_stream_end=True),
                    loop,
                )

    def stop_mic_stream(self) -> None:
        """Pause microphone streaming cleanly while keeping the Live session open."""
        self._mic_streaming = False
        if self._capturer is not None:
            self._capturer.stop()
        self._emit(EventType.STT_PARTIAL, text="")
        self._emit(EventType.STATE_CHANGED, state="idle")

    def toggle_mic_stream(self) -> bool:
        """Toggle continuous live microphone streaming; returns True if now listening."""
        if self._mic_streaming:
            self.stop_mic_stream()
            return False
        self.start_mic_stream()
        return True

    def send_text(self, text: str) -> None:
        """Send a typed Persian message into the active Gemini Live session."""
        cleaned = text.strip()
        if not cleaned:
            return

        def _bg() -> None:
            try:
                self._emit(EventType.STATE_CHANGED, state="thinking")
                self._emit(EventType.USER_MESSAGE, text=cleaned)
                self.db.add_message(self.session_id, "user", cleaned)
                self.ensure_connected()
                loop = self._loop
                session = self._session
                if loop is None or session is None:
                    raise RuntimeError("نشست زنده جمینی برقرار نشد.")
                fut = asyncio.run_coroutine_threadsafe(
                    session.send_client_content(
                        turns=types.Content(
                            role="user",
                            parts=[types.Part(text=cleaned)],
                        ),
                        turn_complete=True,
                    ),
                    loop,
                )
                fut.result(timeout=10.0)
            except Exception as exc:
                self._emit(EventType.ERROR, message=f"خطا در ارسال پیام به Gemini Live: {exc}")
                self._emit(EventType.STATE_CHANGED, state="idle")

        threading.Thread(target=_bg, daemon=True).start()

    def stop_all(self) -> None:
        """Immediately halt mic streaming, 24kHz speaker playback, tools, and Live WebSocket."""
        self._cancel_event.set()
        self._mic_streaming = False
        if self._capturer is not None:
            self._capturer.stop()
        self._player.clear()
        loop = self._loop
        stop_ev = self._stop_session_async_event
        if loop is not None and stop_ev is not None and not loop.is_closed():
            with contextlib.suppress(Exception):
                loop.call_soon_threadsafe(stop_ev.set)
        if self._loop_thread is not None and self._loop_thread is not threading.current_thread():
            self._loop_thread.join(timeout=2.0)
            self._loop_thread = None
        self._emit(EventType.STATE_CHANGED, state="idle")
