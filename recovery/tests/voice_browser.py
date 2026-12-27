"""Loopback TLS/WSS on the production origin in a networkless namespace."""

import asyncio
import json
import os
import secrets
import socket
import ssl
import subprocess
import tempfile
from pathlib import Path

import aiohttp
from aiohttp import web

from adapters import journal
from app import adviser, browser_voice, rebooking, server
from app.server import build
from domains.spreeair.cases import ROLES
from tests.test_browser_voice import mock


async def exercise_offer(ready, rendered, offered, audible):
    async with aiohttp.ClientSession(
        connector=aiohttp.UnixConnector(path=browser_voice.DESK)
    ) as client:

        async def send(**fields):
            response = await client.post(
                "http://localhost/turn",
                json={"lang": "en", "sids": ["PA_123", "PA_456"], **fields},
            )
            assert response.status == 200
            return await response.json()

        await ready.wait()
        await send(event="caller", value="<b>fictional caller</b>")
        await send(event="assistant", value="I can check your fictional trip.")
        await send(event="goals", value="MUC · bags")
        await send(event="case", value="SPR81 · Callback pending")
        ctx = await send(role="role2", number="context")
        plan = await send(
            plan={"matches": "many", "later": False, "rail": False, "earlier": False},
            version=ctx["planning_version"],
        )
        assert "Compare" in plan["guidance"]
        await rendered.wait()
        offer = await send(role="role2", number="SPR23")
        # Model the worker finishing its readback only after audible offer frames.
        offered.set()
        await audible.wait()
        assert (await send(spoken=offer["id"]))["rendered"] is True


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
    duration = 100 if os.getenv("FULL_PREVIEW") == "1" else 12
    spoken = os.getenv("SPREEAIR_VOICE_REBOOK") == "1"
    ready, rendered = asyncio.Event(), asyncio.Event()

    offered, audible = asyncio.Event(), asyncio.Event()
    voiced = 0

    def observer(count):
        nonlocal voiced
        if offered.is_set() and seen[0][-1] > 300:
            voiced += 1
            if voiced >= 20:
                audible.set()
        # Exercise the private offer socket after both former cutoffs.
        first = 4600 if duration > 90 else 5
        if count == first:
            ready.set()
        if count == first + 105:
            rendered.set()

    if spoken:
        browser_voice.DESK = str(root / "voice.sock")

        rows = [
            {
                "name": r.name,
                "year": r.year,
                "city": r.city,
                "flight": r.original,
                "destination": r.destination,
            }
            for r in ROLES
        ]
        rows.extend(
            {
                "name": f"Sample {i}",
                "year": "1995",
                "city": "Kiel",
                "flight": "SPR 81",
                "destination": "PMI",
                "birthplace": "Bremen",
            }
            for i in range(235)
        )
        server.DIRECTORY = root / "passengers.json"
        server.DIRECTORY.write_text(json.dumps({"total": len(rows), "rows": rows}))
        os.environ["SPREEAIR_ADVISER"] = adviser.LUNA
        os.environ["SPREEAIR_ADVISERS"] = adviser.LUNA
        os.environ["SPREEAIR_PLANNERS"] = adviser.LUNA
        adviser.socket = lambda model: browser_voice.DESK

        async def choose(model, facts):
            assert model == adviser.LUNA and facts["choices"] == [
                "baggage",
                "first",
                "compare",
            ]
            return "compare,baggage"

        adviser.choose = choose

        async def ask(session, lang, **data):
            if data.get("number") == "history":
                if data["role"] != "role5":
                    return {"state": "history", "history": []}
                return {
                    "state": "history",
                    "history": [{"at": 1798323663, "change": "callback_requested"}],
                }
            if data.get("number") == "context":
                return {
                    "state": "context",
                    "stranded": True,
                    "held": False,
                    "goals": {"bags": True},
                }
            assert data == {"role": "role2", "number": "SPR23"}
            return {
                "state": "offer",
                "question": "Shall I rebook you free of charge on flight SPR 23 to Copenhagen on 17 December 2026 at 11:00?",
                "operation": "offline",
            }

        rebooking.ask = ask
    async with mock(
        root, duration=duration, profile="preview", observer=observer, ready_delay=0.4
    ) as (
        voice,
        seen,
    ):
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
                    "TEST_SECONDS": str(duration),
                    "NODE_PATH": str(Path("../.cache/.browser/node_modules").resolve()),
                    "PLAYWRIGHT_BROWSERS_PATH": str(
                        Path("../.cache/.browser/pw").resolve()
                    ),
                },
            )
            if spoken:
                async with asyncio.timeout(duration + 9):
                    code, _ = await asyncio.gather(
                        process.wait(),
                        exercise_offer(ready, rendered, offered, audible),
                    )
                assert code == 0
            else:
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
