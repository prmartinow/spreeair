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
