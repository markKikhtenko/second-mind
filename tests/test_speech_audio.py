from __future__ import annotations

from importlib.metadata import version
from pathlib import Path

import numpy as np
import pytest
from faster_whisper.audio import decode_audio

from second_mind.runtime_info import audio_runtime_info

AUDIO_FIXTURES = Path(__file__).parent / "fixtures" / "audio"


@pytest.mark.parametrize("suffix", ["ogg", "wav", "mp3"])
def test_real_audio_fixture_decodes_through_faster_whisper(suffix: str) -> None:
    audio = decode_audio(AUDIO_FIXTURES / f"russian-voice.{suffix}", sampling_rate=16000)

    assert isinstance(audio, np.ndarray)
    assert audio.dtype == np.float32
    assert 4 * 16000 < audio.size < 15 * 16000
    assert np.isfinite(audio).all()
    assert float(np.abs(audio).max()) > 0.01


def test_audio_dependency_pair_is_locked_and_reported() -> None:
    assert version("faster-whisper") == "1.2.1"
    assert version("av") == "18.1.1"
    runtime = audio_runtime_info()
    assert runtime["faster_whisper"] == "1.2.1"
    assert runtime["pyav"] == "18.1.1"
    assert runtime["ffmpeg"]["libavcodec"]
