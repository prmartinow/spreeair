from unittest.mock import Mock, call

import pytest

from spreeair import speech


def test_empty_audio_needs_no_decoder(monkeypatch):
    monkeypatch.setattr(speech, "vosk", None)
    monkeypatch.setattr(speech, "_model", None)
    assert not speech.is_ready()
    assert not speech.preload()
    assert speech.transcribe(b"") == ""
    with pytest.raises(RuntimeError, match="unavailable"):
        speech.transcribe(bytes(1600))


@pytest.mark.parametrize("size", [1, 1001, speech.MAX_BYTES + 2])
def test_bad_pcm_is_rejected_before_decode(size):
    with pytest.raises(ValueError):
        speech.transcribe(bytes(size))


def test_missing_model_never_triggers_download(monkeypatch, tmp_path):
    backend = Mock()
    monkeypatch.setattr(speech, "vosk", backend)
    monkeypatch.setattr(speech, "_model", None)
    monkeypatch.setattr(speech, "_MODEL_DIR", tmp_path)
    assert not speech.preload()
    backend.Model.assert_not_called()


def test_preserve_qualifications_across_pauses_and_isolate_clips(monkeypatch):
    backend = Mock()
    first, second = Mock(), Mock()
    first.AcceptWaveform.side_effect = [True, False]
    first.Result.return_value = '{"text":"yes"}'
    first.FinalResult.return_value = '{"text":"but what about my bags"}'
    second.AcceptWaveform.return_value = False
    second.FinalResult.return_value = '{"text":"no"}'
    backend.KaldiRecognizer.side_effect = [first, second]
    monkeypatch.setattr(speech, "vosk", backend)
    monkeypatch.setattr(speech, "_model", None)
    monkeypatch.setattr(speech, "is_ready", lambda: True)

    assert speech.transcribe(bytes(16_000)) == "yes but what about my bags"
    assert speech.transcribe(bytes(8_000)) == "no"
    backend.Model.assert_called_once_with(model_path=str(speech._MODEL_DIR))
    assert backend.KaldiRecognizer.call_args_list == [
        call(backend.Model.return_value, 16_000),
        call(backend.Model.return_value, 16_000),
    ]


@pytest.mark.skipif(not speech.is_ready(), reason="Optional speech model unavailable")
def test_real_silence():
    assert speech.transcribe(bytes(32_000)) == ""
