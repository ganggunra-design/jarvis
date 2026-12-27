"""Versioned configuration model, atomic persistence, and Windows Credential Manager keyring."""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import keyring
from keyring.errors import KeyringError
from pydantic import BaseModel, Field

from minevoice.paths import AppPaths, get_paths

SETTINGS_SCHEMA_VERSION = 1
KEYRING_SERVICE_NAME = "MineVoice"

SafetyMode = Literal["always_ask", "danger_only", "auto"]
ProviderId = Literal["openai", "openrouter", "gemini", "gemini_live", "ollama", "custom"]
TtsEngine = Literal["piper", "edge"]
SttModelSize = Literal["large-v3-turbo", "small", "medium", "base"]


@dataclass(frozen=True, slots=True)
class ProviderSpec:
    """Definition of an LLM or Gemini Live provider."""

    id: ProviderId
    label_fa: str
    default_base_url: str
    default_model: str
    requires_api_key: bool
    supports_vision: bool
    recommended_models: tuple[str, ...] = ()


PROVIDERS: dict[ProviderId, ProviderSpec] = {
    "openai": ProviderSpec(
        id="openai",
        label_fa="اوپن‌ای‌آی (OpenAI)",
        default_base_url="https://api.openai.com/v1",
        default_model="gpt-4o-mini",
        requires_api_key=True,
        supports_vision=True,
        recommended_models=("gpt-4o-mini", "gpt-4o", "gpt-4.1-mini", "gpt-4.1", "o4-mini"),
    ),
    "openrouter": ProviderSpec(
        id="openrouter",
        label_fa="اوپن‌روتر (OpenRouter)",
        default_base_url="https://openrouter.ai/api/v1",
        default_model="google/gemini-2.5-flash",
        requires_api_key=True,
        supports_vision=True,
        recommended_models=(
            "google/gemini-2.5-flash",
            "google/gemini-2.5-pro",
            "openai/gpt-4o-mini",
            "anthropic/claude-3.5-sonnet",
            "meta-llama/llama-3.3-70b-instruct",
        ),
    ),
    "gemini": ProviderSpec(
        id="gemini",
        label_fa="جمینی (Gemini OpenAI-Compatible)",
        default_base_url="https://generativelanguage.googleapis.com/v1beta/openai/",
        default_model="gemini-2.5-flash",
        requires_api_key=True,
        supports_vision=True,
        recommended_models=(
            "gemini-2.5-flash",
            "gemini-2.5-pro",
            "gemini-2.0-flash",
            "gemini-2.5-flash-lite",
        ),
    ),
    "gemini_live": ProviderSpec(
        id="gemini_live",
        label_fa="جمینی لایو صوتی (Gemini Live — بدون نیاز به STT/TTS)",
        default_base_url="https://generativelanguage.googleapis.com",
        default_model="gemini-4-live",
        requires_api_key=True,
        supports_vision=True,
        recommended_models=(
            "gemini-4-live",
            "gemini-live-1",
            "gemini-2.5-flash-native-audio-preview-12-2025",
        ),
    ),
    "ollama": ProviderSpec(
        id="ollama",
        label_fa="اولاما محلی (Ollama - آفلاین)",
        default_base_url="http://localhost:11434/v1",
        default_model="qwen2.5:7b",
        requires_api_key=False,
        supports_vision=False,
        recommended_models=("qwen2.5:7b", "qwen2.5:14b", "llama3.1:8b", "gemma3:12b", "mistral"),
    ),
    "custom": ProviderSpec(
        id="custom",
        label_fa="سرویس‌دهنده‌ی سازگار دلخواه",
        default_base_url="http://localhost:1234/v1",
        default_model="local-model",
        requires_api_key=False,
        supports_vision=True,
        recommended_models=("local-model", "gpt-4o-mini"),
    ),
}


class Settings(BaseModel):
    """Persistent user configuration for MineVoice."""

    schema_version: int = Field(default=SETTINGS_SCHEMA_VERSION)
    first_run_completed: bool = False

    # LLM provider & model (never hardcoded in agent code)
    provider: ProviderId = "openai"
    base_url: str = PROVIDERS["openai"].default_base_url
    model_name: str = PROVIDERS["openai"].default_model
    vision_model_name: str = ""
    live_voice_name: str = "Zephyr"
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)

    # Audio / STT / VAD
    input_device: str | None = None
    stt_model_size: SttModelSize = "large-v3-turbo"
    stt_compute_type: Literal["auto", "int8", "float16", "float32"] = "auto"
    stt_idle_unload_seconds: int = Field(default=600, ge=0, le=7200)
    vad_silence_ms: int = Field(default=900, ge=400, le=2500)
    vad_aggressiveness: int = Field(default=2, ge=0, le=3)

    # TTS
    tts_engine: TtsEngine = "piper"
    piper_voice: str = "fa_IR-amir-medium"
    edge_voice: str = "fa-IR-DilaraNeural"
    tts_speed: float = Field(default=1.0, ge=0.6, le=1.8)

    # Hotkeys & wake word
    ptt_hotkey: str = "Ctrl+Space"
    type_hotkey: str = "Ctrl+Shift+Space"
    dictate_hotkey: str = "Ctrl+Alt+Space"
    always_listen: bool = False
    wake_word_model: str = "hey_jarvis"

    # Behavior & safety
    safety_mode: SafetyMode = "danger_only"
    browser_channel: Literal["msedge", "chrome"] = "msedge"
    start_minimized: bool = False
    autostart_windows: bool = False
    check_updates_on_startup: bool = True
    github_repo: str = "minevoice/minevoice"

    def is_live_audio_mode(self) -> bool:
        """Return True when Gemini Live native audio mode should bypass local STT/TTS."""
        if self.provider == "gemini_live":
            return True
        if self.provider == "gemini":
            lowered = self.model_name.lower()
            return "live" in lowered or "native-audio" in lowered
        return False

    def resolved_base_url(self) -> str:
        """Return the configured base URL or the provider's default."""
        if self.base_url.strip():
            return self.base_url.strip()
        return PROVIDERS[self.provider].default_base_url

    def resolved_vision_model(self) -> str:
        """Return the vision-capable model name if configured or supported by provider."""
        if self.vision_model_name.strip():
            return self.vision_model_name.strip()
        if PROVIDERS[self.provider].supports_vision:
            return self.model_name
        return ""


def load_settings(paths: AppPaths | None = None) -> Settings:
    """Load settings from JSON on disk, returning defaults if missing or corrupt."""
    active_paths = paths or get_paths()
    settings_path = active_paths.settings_file
    if not settings_path.exists():
        return Settings()
    try:
        raw: Any = json.loads(settings_path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            return Settings()
        return Settings.model_validate(raw)
    except Exception:
        return Settings()


def save_settings(settings: Settings, paths: AppPaths | None = None) -> Path:
    """Atomically write settings JSON to disk using temp-file + os.replace."""
    active_paths = paths or get_paths()
    active_paths.ensure_dirs()
    target = active_paths.settings_file
    payload = json.dumps(settings.model_dump(mode="json"), ensure_ascii=False, indent=2)

    fd, tmp_name = tempfile.mkstemp(
        prefix=".settings-",
        suffix=".tmp",
        dir=str(target.parent),
        text=True,
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(payload)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        if tmp_path.exists():
            tmp_path.unlink(missing_ok=True)
        raise
    return target


class KeyringStore:
    """Abstraction over Windows Credential Manager / OS keyring with safe test fallback."""

    def __init__(self, service_name: str = KEYRING_SERVICE_NAME) -> None:
        self.service_name = service_name
        self._memory_fallback: dict[str, str] = {}

    def _entry_name(self, provider: str) -> str:
        return f"api_key:{provider}"

    def set_api_key(self, provider: str, api_key: str) -> None:
        """Store an API key in the OS credential store."""
        cleaned = api_key.strip()
        if not cleaned:
            self.delete_api_key(provider)
            return
        entry = self._entry_name(provider)
        try:
            keyring.set_password(self.service_name, entry, cleaned)
        except KeyringError:
            self._memory_fallback[entry] = cleaned

    def get_api_key(self, provider: str) -> str | None:
        """Retrieve an API key from the OS credential store without exposing it."""
        entry = self._entry_name(provider)
        try:
            value = keyring.get_password(self.service_name, entry)
            if value:
                return value
        except KeyringError:
            pass
        return self._memory_fallback.get(entry)

    def has_api_key(self, provider: str) -> bool:
        """Return True when an API key is stored for the given provider."""
        return bool(self.get_api_key(provider))

    def delete_api_key(self, provider: str) -> None:
        """Delete a stored API key from the OS credential store."""
        entry = self._entry_name(provider)
        self._memory_fallback.pop(entry, None)
        with contextlib.suppress(KeyringError):
            keyring.delete_password(self.service_name, entry)
