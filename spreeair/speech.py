"""Local Vosk by default. Opt in to wispr through a loopback adapter."""

import json
import os
import wave
from contextlib import closing
from http.client import HTTPConnection, HTTPException
from io import BytesIO
from pathlib import Path
from secrets import token_hex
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


def _wispr(port: str, pcm: bytes | None = None) -> str:
    """Only the operator's adapter handles authentication and upstream transport."""
    if not (port.isascii() and port.isdecimal() and len(port) <= 5 and 1024 <= int(port) <= 65535):
        raise RuntimeError("Invalid wispr adapter port")
    # HTTPConnection does not use ambient proxies or follow redirects.
    conn = HTTPConnection("127.0.0.1", int(port), timeout=2 if pcm is None else 50)
    try:
        with closing(conn):
            if pcm is None:
                conn.request("GET", "/readyz")
                if conn.getresponse().status not in (200, 204):
                    raise RuntimeError("wispr adapter is unavailable")
                return ""
            boundary = token_hex(24)
            wav = BytesIO()
            with wave.open(wav, "wb") as recording:
                recording.setparams((1, 2, SAMPLE_RATE, 0, "NONE", ""))
                recording.writeframes(pcm)
            body = (
                f'--{boundary}\r\n'
                'Content-Disposition: form-data; name="audio"; filename="turn.wav"\r\n'
                'Content-Type: audio/wav\r\n\r\n'
            ).encode() + wav.getvalue() + f"\r\n--{boundary}--\r\n".encode()
            conn.request("POST", "/transcribe", body, {
                "Content-Type": f"multipart/form-data; boundary={boundary}"
            })
            response = conn.getresponse()
            if response.status != 200:
                raise RuntimeError("wispr transcription is unavailable")
            result = json.loads(response.read(16_384))
    except (OSError, HTTPException, ValueError):
        raise RuntimeError("wispr transcription is unavailable") from None
    if not isinstance(result, dict) or not isinstance(result.get("text"), str):
        raise RuntimeError("Invalid wispr response")
    return result["text"].strip()


def is_ready() -> bool:
    if port := os.getenv("SPREEAIR_WISPR_PORT"):
        try:
            _wispr(port)
            return True
        except RuntimeError:
            return False
    return vosk is not None and (_MODEL_DIR / "am/final.mdl").is_file()


def preload() -> bool:
    """Load shared acoustic weights once. Each clip gets a fresh decoder."""
    global _model
    if os.getenv("SPREEAIR_WISPR_PORT"):
        return is_ready()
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
    if port := os.getenv("SPREEAIR_WISPR_PORT"):
        return _wispr(port, pcm) if any(pcm) else ""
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
