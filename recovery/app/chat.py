"""Single-process synthetic chat. No live endpoints or token broker."""

import os
import tempfile
from pathlib import Path

from aiohttp import web

from adapters import journal
from app.server import build


def main():
    os.umask(0o077)
    password = Path("/run/secrets/spreeair-demo/password").read_text().rstrip("\r\n")
    if len(password) < 12 or not password.isprintable():
        raise ValueError("Invalid demo credential")
    with tempfile.TemporaryDirectory(dir="/dev/shm") as directory:
        root = Path(directory)
        journal.setup(root)
        try:
            web.run_app(
                build(root, password, demo=True),
                host="0.0.0.0",
                port=8080,
                access_log=None,
                print=None,
            )
        finally:
            journal.DBOS.destroy()


if __name__ == "__main__":
    main()
