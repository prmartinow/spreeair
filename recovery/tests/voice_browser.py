"""Loopback TLS/WSS on the production origin in a networkless namespace."""

import asyncio
import os
import secrets
import socket
import ssl
import subprocess
import tempfile
from pathlib import Path

from aiohttp import web

from adapters import journal
from app.server import build
from tests.test_browser_voice import mock


async def run(root):
    if {n for _, n in socket.if_nameindex()} != {"lo"}:
        raise RuntimeError("Run in a private loopback namespace")
    password = secrets.token_urlsafe(24)
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    await asyncio.to_thread(
        subprocess.run,
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "ec",
            "-pkeyopt",
            "ec_paramgen_curve:prime256v1",
            "-nodes",
            "-days",
            "1",
            "-subj",
            "/CN=demo.p12w.xyz",
            "-addext",
            "subjectAltName=DNS:demo.p12w.xyz",
            "-out",
            root / "cert",
            "-keyout",
            root / "key",
        ],
        check=True,
    )
    tls.load_cert_chain(root / "cert", root / "key")
    duration = 60 if os.getenv("FULL_PREVIEW") == "1" else 12
    async with mock(root, duration=duration, profile="preview") as (voice, seen):
        app = build(root, password, demo=True, browser_voice=voice)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 443, ssl_context=tls).start()
        try:
            process = await asyncio.create_subprocess_exec(
                "node",
                "tests/voice_browser.cjs",
                env={
                    **os.environ,
                    "REHEARSAL_PASSWORD": password,
                    "NODE_PATH": str(Path("../.cache/.browser/node_modules").resolve()),
                    "PLAYWRIGHT_BROWSERS_PATH": str(
                        Path("../.cache/.browser/pw").resolve()
                    ),
                },
            )
            assert not await process.wait()
            assert (
                len(seen) == 1
                and duration * 50 - 50 <= len(seen[0]) <= duration * 50
                and max(seen[0]) > 200
            )
            print("Single bidirectional synthetic channel. Input packets", len(seen[0]))
        finally:
            await runner.cleanup()


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        journal.setup(Path(work))
        try:
            asyncio.run(run(Path(work)))
        finally:
            journal.DBOS.destroy()
