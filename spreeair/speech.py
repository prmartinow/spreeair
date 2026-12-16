"""Offline utterance recognition. Audio stays in memory on this server."""

import json
from pathlib import Path
from threading import Lock

try:
    import vosk
except (ImportError, OSError):
    vosk = None

SAMPLE_RATE = 16_000
MAX_BYTES = 30 * SAMPLE_RATE * 2
_MODEL_DIR = Path(__file__).resolve().parents[1] / ".models/vosk-model-small-en-us-0.15"
_model = None
_load_lock = Lock()


def is_ready() -> bool:
    return vosk is not None and (_MODEL_DIR / "am/final.mdl").is_file()


def preload() -> bool:
    """Load shared acoustic weights once. Each clip gets a fresh decoder."""
    global _model
    with _load_lock:
        if _model is None:
            if not is_ready():
                return False
            vosk.SetLogLevel(-1)
            try:
                # An explicit local path prevents Vosk's automatic model download.
                _model = vosk.Model(model_path=str(_MODEL_DIR))
            except Exception as exc:
                raise RuntimeError("Could not load the speech model") from exc
    return True


def transcribe(pcm: bytes) -> str:
    """Recognize up to 30 seconds of raw 16 kHz, mono signed 16-bit LE PCM."""
    if not isinstance(pcm, bytes) or len(pcm) % 2 or len(pcm) > MAX_BYTES:
        raise ValueError("Expected up to 30 seconds of 16 kHz mono PCM16")
    if not pcm:
        return ""
    if not preload():
        raise RuntimeError("Offline speech recognition is unavailable")
    decoder = vosk.KaldiRecognizer(_model, SAMPLE_RATE)
    # Keep every phrase across pauses, including qualifications after a 'yes'.
    phrases = []
    for start in range(0, len(pcm), 8000):
        if decoder.AcceptWaveform(pcm[start : start + 8000]):
            phrases.append(json.loads(decoder.Result())["text"])
    phrases.append(json.loads(decoder.FinalResult())["text"])
    return " ".join(filter(None, phrases)).strip()
