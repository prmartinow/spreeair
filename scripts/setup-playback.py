"""Download and verify the optional Piper US English LJ Speech voice once."""

import hashlib
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

REVISION = "58a8b9408e89ae616f72cdef2df05ebce43aa58d"
URL = f"https://huggingface.co/rhasspy/piper-voices/resolve/{REVISION}/en/en_US/ljspeech/medium"
NAME = "en_US-ljspeech-medium"
MODELS = Path(__file__).resolve().parents[1] / ".models"
HASHES = {
    NAME + ".onnx": "6f52a751e2349abe7a76735eb09dc1875298c77ea2342ffd2fef79ff81b87f22",
    NAME + ".onnx.json": "141d612cc0a95ed7efc1ca936b845c2364967f2e9217c5dbfcf69fc4d6c65860",
    "MODEL_CARD": "fbee1529c89d36b3fe76d7e9f3f832dce17f44900a52d76a9bda735654766b4d",
}


def install():
    target = MODELS / NAME
    MODELS.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=MODELS) as staging:
        folder = target if target.exists() else Path(staging) / NAME
        if folder != target:
            folder.mkdir()
        for filename, digest in HASHES.items():
            path = folder / filename
            if folder != target:
                with urlopen(f"{URL}/{filename}", timeout=90) as response:
                    path.write_bytes(response.read(64_000_000))
            if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != digest:
                raise SystemExit(f"Invalid voice file {filename}. No changes installed.")
        if folder != target:
            folder.rename(target)
    print(f"Verified {NAME}")


if __name__ == "__main__":
    install()
