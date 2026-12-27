"""Loopback-only tests of the password-protected public prefix."""

import asyncio
import secrets

import pytest
from aiohttp.test_utils import TestClient, TestServer

from app.server import build, validate_entry_code


@pytest.mark.parametrize("value", ["", "1234567", " " * 8, "abcdefgh\x00", "abcd\nefg"])
def test_invalid_code(value):
    with pytest.raises(ValueError):
        validate_entry_code(value)


@pytest.mark.parametrize("length", [8, 64])
def test_demo(tmp_path, length):
    async def verify():
        password = secrets.token_hex(length // 2)
        app = build(tmp_path, password, demo=True)
        headers = {"Host": "demo.p12w.xyz", "Origin": "https://demo.p12w.xyz"}
        async with TestClient(TestServer(app)) as client:

            async def post(op, page="", status=200, **payload):
                response = await client.post(
                    "/spreeair/api/" + op,
                    headers={**headers, "X-Page": page},
                    json=payload,
                )
                assert response.status == status
                return await response.json()

            assert (await client.get("/healthz")).status == 200
            assert (await client.get("/spreeair/")).status == 403
            page = await client.get("/spreeair/", headers=headers)
            assert "livekit.js" not in await page.text()
            assert "microphone=()" in page.headers["Permissions-Policy"]
            assert (
                await client.get("/spreeair/assets/livekit.js", headers=headers)
            ).status == 404
            assert (
                await client.post(
                    "/spreeair/api/entry",
                    headers={"Host": headers["Host"]},
                    json={"password": password},
                )
            ).status == 403
            await post("entry", password="wrong", status=403)
            await post("directory", generation=0, status=403)
            a, b = [(await post("entry", password=password))["page"] for _ in range(2)]
            assert a != b
            assert await post("directory", a, generation=0)
            for mode in ("voice", "opal"):
                await post(
                    "start",
                    a,
                    generation=0,
                    mode=mode,
                    lang="en",
                    consent=True,
                    status=403,
                )
            await post(
                "start",
                a,
                generation=0,
                mode="chat",
                lang="en",
                consent=False,
                status=403,
            )
            for override in ("", "gpt-6-luna"):
                await post(
                    "start",
                    a,
                    generation=0,
                    mode="chat",
                    lang="en",
                    consent=True,
                    adviser=override,
                    status=403,
                )
            chat = await post(
                "start", a, generation=0, mode="chat", lang="en", consent=True
            )
            assert "ticket" not in chat
            await post("rejoin", a, generation=chat["generation"], status=403)
            await post("events", b, generation=0, status=403)
            await post("logout", a, generation=chat["generation"])
            await post("directory", a, generation=0, status=403)
            assert await post("directory", b, generation=0)
            await post("logout", b, generation=0)

    asyncio.run(verify())


def test_entry_limit_and_recovery(tmp_path, monkeypatch):
    import time
    from types import SimpleNamespace

    from app import server

    async def verify():
        clock = 100
        monkeypatch.setattr(
            server, "time", SimpleNamespace(monotonic=lambda: clock, time=time.time)
        )
        password = secrets.token_hex(16)
        headers = {"Host": "demo.p12w.xyz", "Origin": "https://demo.p12w.xyz"}
        async with TestClient(
            TestServer(build(tmp_path, password, demo=True))
        ) as client:

            async def submit(value):
                return await client.post(
                    "/spreeair/api/entry", headers=headers, json={"password": value}
                )

            for _ in range(10):
                assert (await submit("incorrect")).status == 403
            for clock, expected in [(100, "60"), (159.7, "1")]:
                res = await submit(password)
                assert res.status == 429 and res.headers["Retry-After"] == expected
                assert res.headers["Cache-Control"] == "no-store"
                assert await res.json() == {"error": "wait"}
            clock = 160
            for _ in range(12):
                assert (await submit(password)).status == 200
            assert (await submit(password)).status == 503
            assert (await submit("incorrect")).status == 503

    asyncio.run(verify())


def test_private_directory(tmp_path, monkeypatch):
    import json

    from app import server
    from domains.spreeair.cases import ROLES

    source = tmp_path / "passengers.json"
    monkeypatch.setattr(server, "DIRECTORY", source)
    monkeypatch.setenv("SPREEAIR_COMPETITION", "read")
    role = ROLES[0]
    sample = {
        "name": role.name,
        "year": role.year,
        "city": role.city,
        "flight": role.original,
        "destination": role.destination,
    }
    other = {**sample, "city": "Kiel", "birthplace": "Bremen"}

    def write(rows, total=2):
        source.write_text(json.dumps({"total": total, "rows": rows}))

    async def verify():
        password = secrets.token_hex(16)
        headers = {"Host": "demo.p12w.xyz", "Origin": "https://demo.p12w.xyz"}
        async with TestClient(
            TestServer(build(tmp_path, password, demo=True))
        ) as client:

            async def post(op, code=200, **body):
                res = await client.post(
                    "/spreeair/api/" + op, headers=headers, json=body
                )
                assert res.status == code
                assert "no-store" in res.headers["Cache-Control"]
                return await res.json()

            write([other, sample])
            await post("directory", 403, generation=0)
            page = await post("entry", password=password)
            headers["X-Page"] = page["page"]
            rows = await post("directory", generation=0)
            assert rows[0] == dict(other, status="directory", history=[])
            assert rows[1] == dict(sample, status="exercise", history=[])
            await post("directory", 403, generation=0, passenger=1)
            write([sample, sample])
            assert all(
                row["status"] == "directory"
                for row in await post("directory", generation=0)
            )
            partial = {k: v for k, v in sample.items() if k != "year"}
            write([partial, partial])
            views = await post("directory", generation=0)
            assert (
                views["passengers"]
                == [dict(partial, status="directory", history=[])] * 2
            )
            assert len(views["exercises"]) == len(ROLES)
            assert views["exercises"][0] == dict(sample, status="exercise", history=[])
            write([partial, sample])
            views = await post("directory", generation=0)
            assert all(row["status"] == "directory" for row in views["passengers"])
            for invalid in ("", "199", None, 1991):
                write([dict(sample, year=invalid), partial])
                assert len(await post("directory", generation=0)) == len(ROLES)
            write([other], total=2)
            assert len(await post("directory", generation=0)) == len(ROLES)
            write([dict(sample, id="excluded"), other])
            assert len(await post("directory", generation=0)) == len(ROLES)
            source.unlink()
            assert len(await post("directory", generation=0)) == len(ROLES)
            await post("logout", generation=0)
            await post("directory", 403, generation=0)

    asyncio.run(verify())
