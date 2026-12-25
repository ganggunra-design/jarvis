"""Stage 1 tests: Persian normalization, VAD on synthetic WAVs, TTS splitting, and optional STT."""

from __future__ import annotations

import os
from pathlib import Path

import numpy as np
import pytest

from minevoice.agent.normalize import (
    apply_vocabulary_map,
    normalize_persian_chars,
    normalize_transcript,
)
from minevoice.audio.capture import SAMPLE_RATE, compute_rms_level
from minevoice.audio.stt import FasterWhisperSTT, detect_compute_backend
from minevoice.audio.tts import split_sentences
from minevoice.audio.vad import VoiceActivityDetector, read_wav_pcm16, write_wav_pcm16


def test_normalize_arabic_letters_and_spacing() -> None:
    raw = "  سلام   علـيكم  ،  كتاب   جاوا   اسكريپت   ۱۲۳  "
    norm = normalize_persian_chars(raw, normalize_digits=True)
    assert "ي" not in norm
    assert "ك" not in norm
    assert "ـ" not in norm
    assert norm == "سلام علیکم، کتاب جاوا اسکریپت 123"


def test_normalize_vocabulary_replacements(tmp_path: Path) -> None:
    custom = tmp_path / "vocab.yaml"
    custom.write_text('replacements:\n  "ماین ویس": "MineVoice"\n', encoding="utf-8")

    assert apply_vocabulary_map("برنامه ویس کد را باز کن") == "برنامه VS Code را باز کن"
    assert normalize_transcript("برو گيت هاب و يو تيوب") == "برو GitHub و YouTube"
    assert normalize_transcript("ماين ويس رو اجرا کن", custom_vocab_path=custom) == (
        "MineVoice رو اجرا کن"
    )


def test_vad_detects_speech_start_and_silence_end_from_wav(tmp_path: Path) -> None:
    wav_path = tmp_path / "synthetic.wav"
    # 200ms silence + 500ms 440Hz tone + 1000ms silence
    silence_lead = np.zeros(int(SAMPLE_RATE * 0.2), dtype=np.int16)
    t = np.linspace(0, 0.5, int(SAMPLE_RATE * 0.5), endpoint=False)
    tone = (np.sin(2 * np.pi * 440 * t) * 16000).astype(np.int16)
    silence_tail = np.zeros(int(SAMPLE_RATE * 1.0), dtype=np.int16)
    audio = np.concatenate([silence_lead, tone, silence_tail])
    write_wav_pcm16(wav_path, audio.tobytes(), sample_rate=SAMPLE_RATE)

    rate, pcm = read_wav_pcm16(wav_path)
    assert rate == SAMPLE_RATE
    assert compute_rms_level(tone.tobytes()) > 0.2
    assert compute_rms_level(silence_lead.tobytes()) == 0.0

    vad = VoiceActivityDetector(silence_ms=700, min_speech_ms=200)
    frame_bytes = vad.frame_bytes
    started = False
    segments: list[bytes] = []
    for i in range(0, len(pcm) - frame_bytes + 1, frame_bytes):
        res = vad.feed_frame(pcm[i : i + frame_bytes])
        if res.speech_started:
            started = True
        if res.speech_ended and res.segment_pcm:
            segments.append(res.segment_pcm)

    assert started is True
    assert len(segments) == 1
    assert len(segments[0]) > len(tone.tobytes()) // 2


def test_tts_sentence_splitting_and_backend_detection() -> None:
    sentences = split_sentences("سلام! حالت چطوره؟ الان وی‌اس‌کد رو باز می‌کنم.")
    assert len(sentences) == 3
    device, ctype = detect_compute_backend("auto")
    assert device in ("cpu", "cuda")
    assert ctype in ("int8", "float16")


@pytest.mark.skipif(
    not os.environ.get("MINEVOICE_TEST_WAV"),
    reason="No sample Persian WAV provided via MINEVOICE_TEST_WAV",
)
def test_optional_stt_integration(tmp_path: Path) -> None:
    wav_path = Path(os.environ["MINEVOICE_TEST_WAV"])
    rate, pcm = read_wav_pcm16(wav_path)
    stt = FasterWhisperSTT(model_size="small", compute_type="int8")
    text = stt.transcribe(pcm, sample_rate=rate)
    assert isinstance(text, str) and len(text) > 0
