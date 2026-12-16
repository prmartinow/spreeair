"""Fetch the optional English speech model. Run this once before offline use."""

import hashlib
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

NAME = "vosk-model-small-en-us-0.15"
URL = f"https://alphacephei.com/vosk/models/{NAME}.zip"
SHA256 = "30f26242c4eb449f948e42cb302dd7a686cb29a3423a8367f99ff41780942498"
MODELS = Path(__file__).resolve().parents[1] / ".models"


def install():
    target = MODELS / NAME
    if (target / "am/final.mdl").is_file():
        print(f"{NAME} already installed")
        return
    MODELS.mkdir(exist_ok=True)
    with urlopen(URL, timeout=90) as response:
        payload = response.read(42_000_000)
    if hashlib.sha256(payload).hexdigest() != SHA256:
        raise SystemExit("Speech model checksum mismatch. No model was installed.")
    with TemporaryDirectory(dir=MODELS) as staging, ZipFile(BytesIO(payload)) as archive:
        root = Path(staging) / NAME
        for item in archive.infolist():
            if not (Path(staging) / item.filename).resolve().is_relative_to(root):
                raise SystemExit("Unexpected path in speech model archive")
        archive.extractall(staging)
        root.rename(target)
    print(f"Installed {NAME}")


if __name__ == "__main__":
    install()
