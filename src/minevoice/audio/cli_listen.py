"""Temporary Stage 1 CLI loop: `minevoice listen` (capture -> VAD -> STT -> TTS echo)."""

from __future__ import annotations

import logging

from minevoice.audio.capture import AudioCapturer
from minevoice.audio.stt import FasterWhisperSTT
from minevoice.audio.tts import SpeechSynthesizer
from minevoice.audio.vad import VoiceActivityDetector
from minevoice.config import Settings

logger = logging.getLogger("minevoice.audio.cli_listen")


def run_listen_cli(*, settings: Settings, once: bool = False) -> int:
    """Run an interactive listen -> transcribe -> speak echo loop from CLI."""
    vad = VoiceActivityDetector(
        aggressiveness=settings.vad_aggressiveness,
        silence_ms=settings.vad_silence_ms,
    )
    stt = FasterWhisperSTT(
        model_size=settings.stt_model_size,
        compute_type=settings.stt_compute_type,
        idle_unload_seconds=settings.stt_idle_unload_seconds,
    )
    tts = SpeechSynthesizer(
        engine=settings.tts_engine,
        piper_voice=settings.piper_voice,
        edge_voice=settings.edge_voice,
        speed=settings.tts_speed,
    )
    capturer = AudioCapturer(device_name=settings.input_device)

    print("در حال گوش‌دادن… برای خروج Ctrl+C بزنید.")
    try:
        capturer.start()
        while True:
            frame = capturer.read_frame(timeout=0.2)
            if frame is None:
                continue
            res = vad.feed_frame(frame)
            if res.speech_started and tts.is_speaking:
                tts.stop()
            if res.speech_ended and res.segment_pcm:
                text = stt.transcribe(res.segment_pcm)
                if text:
                    print(f"شما: {text}")
                    tts.speak(text)
                if once:
                    break
    except KeyboardInterrupt:
        print("\nخروج از حالت شنیدن.")
    except OSError as exc:
        print(f"خطا در دسترسی به میکروفون: {exc}")
        return 1
    finally:
        tts.stop()
        capturer.stop()
    return 0
