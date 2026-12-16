"""Offline spoken replies for the simulator. No audio or text is written to disk."""

import io
import json
import re
import wave
from pathlib import Path
from threading import Lock

try:
    import onnxruntime as ort
    from piper_tts import PiperConfig, PiperVoice, SynthesisConfig
except (ImportError, OSError):
    PiperVoice = None


_NAME = "en_US-ljspeech-medium"
_MODEL = Path(__file__).resolve().parents[1] / ".models" / _NAME / f"{_NAME}.onnx"
_CONFIG = _MODEL.with_suffix(".onnx.json")
_DIGITS = "zero one two three four five six seven eight nine".split()
_lock = Lock()
_voice = None


def is_ready() -> bool:
    return PiperVoice is not None and _MODEL.is_file() and _CONFIG.is_file()


def _spoken(text: str) -> str:
    """Spell references and read local 24-hour times as unambiguous AM/PM."""
    def reference(match):
        prefix, digits = match.groups()
        return " ".join([*prefix, *(_DIGITS[int(digit)] for digit in digits)])

    def clock(match):
        hour, minute = match.groups()
        h = int(hour)
        minutes = f":{minute}" if minute != "00" else ""
        return f"{h % 12 or 12}{minutes} {'AM' if h < 12 else 'PM'}"

    text = re.sub(r"\b(SP|TK|RV|CS)[ -]?([0-9]{3,4})\b", reference, text)
    return re.sub(r"\b([01]?[0-9]|2[0-3]):([0-5][0-9])\b", clock, text)


def _load():
    # Bound CPU use while the same host is listening for an interruption.
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.inter_op_num_threads = 1
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    session = ort.InferenceSession(str(_MODEL), options, providers=["CPUExecutionProvider"])
    return PiperVoice(session=session, config=PiperConfig.from_dict(json.loads(_CONFIG.read_text())))


def synthesize(text: str) -> bytes:
    """Render a controller-authored reply to mono PCM16 WAV bytes."""
    global _voice
    with _lock:
        if not is_ready():
            raise RuntimeError("Offline playback is unavailable")
        try:
            if _voice is None:
                _voice = _load()
            output = io.BytesIO()
            with wave.open(output, "wb") as wav:
                _voice.synthesize_wav(_spoken(text), wav, SynthesisConfig(sentence_silence=0.15))
            return output.getvalue()
        except Exception as exc:
            raise RuntimeError("Could not synthesize the reply") from exc
