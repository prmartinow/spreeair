import io
import wave

import pytest

from spreeair import playback


@pytest.mark.parametrize(("reply", "spoken"), [
    ("SP 204 at 18:30.", "S P two zero four at 6:30 PM."),
    ("SP318 at 21:20.", "S P three one eight at 9:20 PM."),
    ("Your receipt is TK-204.", "Your receipt is T K two zero four."),
    ("RV-4826 and CS-4826.", "R V four eight two six and C S four eight two six."),
    ("At 00:00 and 12:00.", "At 12 AM and 12 PM."),
    ("December 16, 07:05", "December 16, 7:05 AM"),
])
def test_spoken_readback(reply, spoken):
    assert playback._spoken(reply) == spoken


def test_optional_dependency_missing(monkeypatch):
    monkeypatch.setattr(playback, "PiperVoice", None)
    assert not playback.is_ready()
    with pytest.raises(RuntimeError, match="unavailable"):
        playback.synthesize("Hello")


def test_voice_missing(monkeypatch, tmp_path):
    monkeypatch.setattr(playback, "_MODEL", tmp_path / "missing.onnx")
    assert not playback.is_ready()
    with pytest.raises(RuntimeError, match="unavailable"):
        playback.synthesize("Hello")


def test_unreadable_voice(monkeypatch):
    def fail():
        raise ValueError("Invalid voice")

    monkeypatch.setattr(playback, "_voice", None)
    monkeypatch.setattr(playback, "is_ready", lambda: True)
    monkeypatch.setattr(playback, "_load", fail)
    with pytest.raises(RuntimeError, match="synthesize"):
        playback.synthesize("Hello")


@pytest.mark.skipif(not playback.is_ready(), reason="Optional voice unavailable")
def test_local_wav_and_reuse():
    greeting = playback.synthesize("SP 204 at 18:30.")
    voice = playback._voice
    receipt = playback.synthesize("Your receipt is TK-204.")
    assert playback._voice is voice
    for data in (greeting, receipt):
        with wave.open(io.BytesIO(data)) as audio:
            assert audio.getnchannels() == 1
            assert audio.getframerate() == 22050
            assert audio.getsampwidth() == 2
            assert audio.getnframes() > audio.getframerate()
            assert any(audio.readframes(audio.getnframes()))
