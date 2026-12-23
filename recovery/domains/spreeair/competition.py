"""Competition read contract. The rehearsal only permits a supplied mock transport."""

import asyncio
import re
import time

import httpx


class Unavailable(Exception):
    pass


class CompetitionReads:
    def __init__(self, transport, clock=time.monotonic, sleep=asyncio.sleep):
        if not isinstance(transport, httpx.MockTransport):
            raise TypeError("unqualified transport")
        self.transport = transport
        self.clock = clock
        self.sleep = sleep

    async def get(self, path, deadline, current, params=None):
        async with httpx.AsyncClient(
            base_url="https://competition.invalid/api/v1/",
            transport=self.transport,
            trust_env=False,
            follow_redirects=False,
        ) as client:
            for attempt in range(2):
                if not current() or self.clock() >= deadline:
                    raise Unavailable()
                try:
                    async with asyncio.timeout(deadline - self.clock()):
                        r = await client.get(path, params=params)
                    if not current() or self.clock() >= deadline:
                        raise Unavailable()
                    if r.status_code == 200:
                        body = r.json()
                        if (
                            not isinstance(body, dict)
                            or body.get("error")
                            or body.get("fehler")
                        ):
                            raise Unavailable()
                        return body
                    if r.status_code not in (429, 503):
                        raise Unavailable()
                    delay = float(r.headers.get("Retry-After", "0.1"))
                except (httpx.TimeoutException, TimeoutError):
                    delay = 0.1
                except (httpx.HTTPError, ValueError, TypeError) as e:
                    raise Unavailable() from e
                if attempt or not 0 <= delay < deadline - self.clock():
                    raise Unavailable()
                await self.sleep(delay)
        raise Unavailable()

    async def verify(self, *args, **kwargs):
        return (await self.match(*args, **kwargs))["id"]

    async def match(self, first, last, year, city, flight, current):
        deadline = self.clock() + 3
        result = await self.get(
            "passagiere", deadline, current, {"vorname": first, "nachname": last}
        )
        candidates = result.get("treffer")
        if not isinstance(candidates, list) or not 1 <= len(candidates) <= 6:
            raise Unavailable()
        match = []
        for candidate in candidates:
            if not isinstance(candidate, dict):
                raise Unavailable()
            pid = candidate.get("id")
            if not isinstance(pid, str) or not re.fullmatch(
                r"[a-zA-Z0-9_-]{1,80}", pid
            ):
                raise Unavailable()
            p = await self.get("passagiere/" + pid, deadline, current)
            if p.get("id") != pid or not p.get("ziel") or not p.get("status"):
                raise Unavailable()
            if (
                p.get("vorname"),
                p.get("nachname"),
                str(p.get("geburtsjahr")),
                p.get("wohnort"),
                p.get("ursprungsflug"),
            ) == (first, last, year, city, flight):
                match.append(p)
        if len(match) != 1:
            raise Unavailable()
        rules = await self.get("regeln", deadline, current)
        if rules.get("version") != "v3" or not rules.get("regeln"):
            raise Unavailable()
        return match[0]
