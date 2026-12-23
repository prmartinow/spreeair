"""Extract the audited Linux/amd64 worker subset from the full hashed lock."""

import re
import sys
from pathlib import Path

root = Path(__file__).resolve().parents[1]
pins = {}
for row in (
    (root / "requirements.lock").read_text().replace(chr(92) + "\n", " ").splitlines()
):
    if row.strip() and not row.startswith("#"):
        name, *hashes = row.split()
        pins[name.lower().replace("_", "-")] = set(hashes)

manifest = {
    ("chat",): "chat-wheels.sha256",
    (): "wheels.sha256",
    ("openai",): "wheels.sha256",
    ("opal-trial",): "opal-wheels.sha256",
    ("opal",): "opal-wheels.sha256",
}[tuple(sys.argv[1:])]
seen = set()
for line in (root / "packaging" / manifest).read_text().splitlines():
    digest, wheel = line.split()
    package, version, _ = wheel.split("-", 2)
    name = package.lower().replace("_", "-") + "==" + version
    check = "--hash=sha256:" + digest
    if (
        not re.fullmatch("[0-9a-f]{64}", digest)
        or check not in pins.get(name, ())
        or name in seen
    ):
        raise ValueError(f"unlocked or duplicate wheel: {wheel}")
    seen.add(name)
    print(name, check)
