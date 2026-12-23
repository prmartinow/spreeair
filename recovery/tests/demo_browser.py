"""Loopback-only Chromium fixture. Simulate the external TLS authority locally."""

import asyncio
import os
import secrets
import socket
import tempfile
from pathlib import Path

from aiohttp import web
from aiohttp.test_utils import TestServer

from adapters import journal
from app.server import build


async def run(root):
    if {n for _, n in socket.if_nameindex()} != {"lo"}:
        raise RuntimeError("Run in a private loopback namespace")
    password = secrets.token_hex(18)
    app = build(root, password, demo=True)

    @web.middleware
    async def proxy(req, handler):
        headers = req.headers.copy()
        headers["Host"] = "demo.p12w.xyz"
        if req.headers.get("Origin") == "http://" + req.host:
            headers["Origin"] = "https://demo.p12w.xyz"
        return await handler(req.clone(headers=headers))

    app.middlewares.insert(0, proxy)
    async with TestServer(app) as server:
        process = await asyncio.create_subprocess_exec(
            "node",
            "tests/browser.cjs",
            env={
                **os.environ,
                "REHEARSAL_PASSWORD": password,
                "CHAT_FIXTURE": str(server.make_url("/spreeair")),
                "NODE_PATH": str(Path("../.cache/.browser/node_modules").resolve()),
                "PLAYWRIGHT_BROWSERS_PATH": str(
                    Path("../.cache/.browser/pw").resolve()
                ),
            },
        )
        if await process.wait():
            raise SystemExit(1)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as work:
        journal.setup(Path(work))
        try:
            asyncio.run(run(Path(work)))
        finally:
            journal.DBOS.destroy()
