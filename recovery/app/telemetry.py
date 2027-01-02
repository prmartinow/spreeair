"""Fixed private OTLP and CloudEvents contracts. No global instrumentation."""

import asyncio
import json
import os
import re
import secrets
import ssl
import time
from collections import Counter, deque
from contextlib import contextmanager
from contextvars import Context, ContextVar
from dataclasses import dataclass
from pathlib import Path

import httpx

from adapters.metrics import SERVICE, encode, opaque

ORIGIN = "https://agentgateway.vega.internal:18492"
TRACE = "/langfuse/spreeair-pilot/api/public/otel/v1/traces"
DURATION = "/openmeter/internal/spreeair-pilot/events"
CURRENT = ContextVar("spreeair_telemetry", default=None)


def trace(start, elapsed, offset, operation):
    """Build from clocks alone. Never forward a resource, span or attribute map."""
    if (
        any(type(t) is not int for t in (start, elapsed, offset, operation))
        or not 0 <= offset <= offset + operation <= elapsed <= 300_000
        or not 10**18 <= start < 10**19 - elapsed * 1_000_000
    ):
        raise ValueError()
    ident = opaque(16)
    root, child = opaque(8), opaque(8)
    if root == child:
        raise ValueError()

    def attr(key, value):
        return {"key": key, "value": {"stringValue": value}}

    def span(sid, name, begin, ms):
        return {
            "traceId": ident,
            "spanId": sid,
            "name": "vega.internal." + name,
            "kind": 1,
            "startTimeUnixNano": str(start + begin * 1_000_000),
            "endTimeUnixNano": str(start + (begin + ms) * 1_000_000),
            "attributes": [attr("langfuse.observation.type", "span")],
        }

    spans = [
        span(root, "request", 0, elapsed),
        dict(span(child, "operation", offset, operation), parentSpanId=root),
    ]
    resource = {
        "resource": {"attributes": [attr("service.name", SERVICE)]},
        "scopeSpans": [{"scope": {"name": "vega.internal"}, "spans": spans}],
    }
    return ident, encode({"resourceSpans": [resource]})


def tls_context(directory):
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cafile=str(directory / "ca.crt"))
    ctx.load_cert_chain(directory / "tls.crt", directory / "tls.key", password=b"")
    return ctx


class Sender:
    """One bounded, independently withdrawable role. No retry or response logging."""

    def __init__(self, path):
        if path not in (TRACE, DURATION):
            raise ValueError()
        self.path = path
        self.role = "trace" if path == TRACE else "duration"
        self.directory = Path("/run/spreeair") / self.role
        self.flag = f"SPREEAIR_{self.role.upper()}_ENABLED"
        self.enabled = os.getenv(self.flag) == "1"
        self.tasks = set()
        self.counts = Counter()
        self.receipts = deque(maxlen=256)
        self.lock = asyncio.Lock()

    def submit_trace(self, start, elapsed, offset, operation):
        if self.path != TRACE:
            raise ValueError()
        ident, body = trace(start, elapsed, offset, operation)
        self._submit(ident, body, None)
        return ident

    def submit_duration(self, ident, body, outbox):
        if self.path != DURATION or not outbox:
            raise ValueError()
        self._submit(ident, body, outbox)

    def _submit(self, ident, body, outbox):
        if not self.enabled or len(self.tasks) >= 128:
            self.counts["dropped"] += 1
            return
        # Do not inherit request context, baggage or active spans.
        task = asyncio.get_running_loop().create_task(
            self._send(ident, body, outbox), context=Context()
        )
        self.tasks.add(task)
        task.add_done_callback(self.tasks.discard)

    async def _send(self, ident, body, outbox):
        async with self.lock:
            if os.getenv(self.flag) != "1":
                self.enabled = False
            if not self.enabled:
                self.counts["dropped"] += 1
                return
            state = "unknown"
            try:
                if outbox and not outbox.transition(ident, body, "local", "unknown"):
                    state = "dropped"
                    return
                async with asyncio.timeout(3):
                    state = await self._post(body)
                if state == "denied":
                    self.enabled = False
                if outbox:
                    outbox.transition(ident, body, "unknown", state)
            except Exception:  # noqa: BLE001 - isolate diagnostics from the conversation
                # A failed claim, lost response or withdrawal cannot affect the desk.
                state = "unknown"
            finally:
                self.counts[state] += 1
                self.receipts.append((ident, state))

    async def _post(self, body):
        # Fresh dedicated mTLS binding on every attempt. No proxy or pooled session.
        try:
            context = await asyncio.to_thread(tls_context, self.directory)
        except OSError:
            self.enabled = False
            raise
        if not self.enabled:
            return "unknown"
        media = (
            "application/json" if self.path == TRACE else "application/cloudevents+json"
        )
        async with (
            httpx.AsyncClient(
                transport=httpx.AsyncHTTPTransport(
                    verify=context, trust_env=False, retries=0
                ),
                trust_env=False,
                follow_redirects=False,
                timeout=3,
            ) as client,
            client.stream(
                "POST",
                ORIGIN + self.path,
                content=body,
                headers={"Content-Type": media, "Accept-Encoding": "identity"},
            ) as response,
        ):
            if response.status_code in (400, 401, 403, 413):
                return "denied"
            if self.path == DURATION:
                return "accepted" if response.status_code == 204 else "unknown"
            if (
                response.status_code != 200
                or response.headers.get("content-encoding", "identity") != "identity"
            ):
                return "unknown"
            raw = bytearray()
            async for chunk in response.aiter_raw():
                if len(raw) + len(chunk) > 4096:
                    return "unknown"
                raw.extend(chunk)
            result = json.loads(raw)
            if result == {} or result == {"partialSuccess": {}}:
                return "accepted"
            return (
                "partial"
                if isinstance(result, dict) and "partialSuccess" in result
                else "unknown"
            )

    async def close(self):
        self.enabled = False
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)


@dataclass(slots=True)
class Attempt:
    # Private observation only. Gateway + Bifrost own attribution and settlement.
    sent: int | None = None
    received: int | None = None
    request_id: str | None = None
    status: int | None = None
    tokens: tuple[int, int, int] | None = None
    finish: str | None = None
    ambiguous: bool = False
    trace_id: str | None = None
    elapsed_ms: int | None = None
    outcome: str = "unavailable"

    def response(self, response):
        self.status = response.status_code
        if self.status in (401, 403):
            return
        value = response.headers.get("x-request-id", "")
        if re.fullmatch(
            r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
            value,
        ):
            self.request_id = value

    def fields(self, pairs):
        # Preserve normal JSON decoding for advice. Never attribute ambiguous counters.
        obj = dict(pairs)
        if len(obj) != len(pairs):
            self.ambiguous = True
        return obj

    def observe(self, usage):
        if self.ambiguous:
            return
        if not self.request_id or self.status != 200 or type(usage) is not dict:
            return
        values = tuple(
            usage.get(k) for k in ("prompt_tokens", "completion_tokens", "total_tokens")
        )
        if (
            all(type(n) is int and 0 <= n < 2**63 for n in values)
            and sum(values[:2]) == values[2]
        ):
            self.tokens = values


class Diagnostics:
    def __init__(self):
        self.traces = Sender(TRACE)
        self.attempts = deque(maxlen=256)

    @contextmanager
    def measure(self):
        attempt = Attempt()
        wall, start = time.time_ns(), time.monotonic_ns()
        try:
            yield attempt
            attempt.outcome = "validated"
        except asyncio.CancelledError:
            attempt.outcome = "cancelled"
            raise
        finally:
            end = time.monotonic_ns()
            elapsed = (end - start) // 1_000_000
            attempt.elapsed_ms = elapsed
            self.attempts.append(attempt)
            try:
                if (
                    attempt.sent is not None
                    and self.traces.enabled
                    and secrets.randbelow(10) == 0
                ):
                    offset = (attempt.sent - start) // 1_000_000
                    operation = ((attempt.received or end) - attempt.sent) // 1_000_000
                    attempt.trace_id = self.traces.submit_trace(
                        wall, elapsed, offset, operation
                    )
            except Exception:  # noqa: BLE001 - isolate diagnostics from the conversation
                self.traces.counts["dropped"] += 1
