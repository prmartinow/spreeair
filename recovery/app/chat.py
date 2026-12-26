"""Synthetic chat with an optional, explicitly selected local voice bridge."""

import os
import tempfile
from pathlib import Path

from aiohttp import web

from adapters import journal
from app.server import build, validate_entry_code


def main():
    os.umask(0o077)
    password = Path("/run/secrets/spreeair-demo/password").read_text().rstrip("\r\n")
    validate_entry_code(password)
    voice = None
    if profile := os.getenv("SPREEAIR_VOICE"):
        from app.browser_voice import BrowserVoice

        voice = BrowserVoice(profile)
    with tempfile.TemporaryDirectory(dir="/dev/shm") as directory:
        root = Path(directory)
        journal.setup(root)
        try:
            web.run_app(
                build(root, password, demo=True, browser_voice=voice),
                host="0.0.0.0",
                port=8080,
                access_log=None,
                print=None,
            )
        finally:
            journal.DBOS.destroy()


if __name__ == "__main__":
    main()
