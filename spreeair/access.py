"""Private demo entry point: uvicorn spreeair.access:create_app --factory.

Use one worker behind a trusted HTTPS proxy preserving the public Host.
Set SPREEAIR_PUBLIC_PATH if the proxy strips a path such as /demo/.
Sessions and limits live only in this process. Restart to revoke all access.
"""

from base64 import b64encode
import os
import re
from collections import OrderedDict, deque
from hashlib import sha256
from pathlib import Path
from secrets import compare_digest, token_urlsafe
from time import monotonic
from urllib.parse import parse_qsl

from fastapi import Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from .speech import MAX_BYTES


LIFETIME = 4 * 60 * 60
LOGIN = Path(__file__).with_name("login.html").read_text(encoding="utf-8")
RETRY = {"Retry-After": "60"}


def _allow(events, maximum):
    """Bound each rolling minute of work on the single worker's event loop."""
    now = monotonic()
    while events and events[0] <= now - 60:
        events.popleft()
    if len(events) >= maximum:
        return False
    events.append(now)
    return True


def _length_error(request, limit):
    lengths = request.headers.getlist("content-length")
    if len(lengths) != 1 or "transfer-encoding" in request.headers:
        return Response(status_code=411)
    if not re.fullmatch(r"[0-9]{1,9}", lengths[0]) or int(lengths[0]) > limit:
        return Response(status_code=413)
    return None


class _Gate:
    def __init__(self, host, digest, public_path, *, mount="", template=LOGIN, script=""):
        self.mount = mount
        self.template = template
        self.script_policy = ""
        if script:
            # Only the bundled language picker may execute on the sign-in page.
            script_hash = b64encode(sha256(script.encode()).digest()).decode("ascii")
            self.script_policy = f"script-src 'sha256-{script_hash}'; "
            self.template = template.replace("</body>", f"<script>{script}</script></body>")
        self.host = host
        self.digest = digest
        self.public_path = public_path
        self.cookie = "__Host-spreeair" if public_path == "/" else "__Secure-spreeair"
        self.sessions = OrderedDict()
        self.logins = deque()
        self.failures = deque()
        self.transcriptions = deque()

    def session_expiry(self, headers):
        # The gateway forwards a single cookie name. Browsers scope its values
        # by path and send the more specific path first. A dict loses duplicates.
        for header in headers.getlist("cookie"):
            for pair in header.split(";"):
                name, _, token = pair.strip().partition("=")
                if name != self.cookie:
                    continue
                expiry = self.sessions.get(token, 0)
                if expiry > monotonic():
                    return expiry
                self.sessions.pop(token, None)
        return 0

    def _prompt(self, message="", status=200):
        # Only fixed messages appear here. The entry code is never reflected.
        return HTMLResponse(
            self.template.replace("{{path}}", self.public_path).replace("<!--message-->", message),
            status_code=status,
            headers={
                "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; "
                f"{self.script_policy}form-action 'self'; frame-ancestors 'none'; base-uri 'none'",
                **(RETRY if status == 429 else {}),
            },
        )

    async def login(self, request):
        if request.method != "POST":
            return Response(status_code=405, headers={"Allow": "POST"})
        if not _allow(self.logins, 60):
            return self._prompt("Too many attempts. Try again in a minute.", 429)
        form = request.headers.get("content-type", "").partition(";")[0].strip().lower()
        if request.url.query or form != "application/x-www-form-urlencoded":
            return self._prompt("Please use the entry form.", 400)
        if error := _length_error(request, 1024):
            return error
        body = await request.body()
        peer = request.client.host if request.client else ""
        now = monotonic()
        while self.failures and self.failures[0][0] <= now - 60:
            self.failures.popleft()
        if len(self.failures) >= 30 or sum(ip == peer for _, ip in self.failures) >= 5:
            return self._prompt("Too many attempts. Try again in a minute.", 429)
        try:
            [(field, code)] = parse_qsl(body.decode("ascii"), max_num_fields=1, errors="strict")
        except ValueError:
            field, code = "", ""
        valid = compare_digest(sha256(code.encode()).digest(), self.digest)
        if field != "code" or len(code) > 256 or not valid:
            self.failures.append((now, peer))
            return self._prompt("That code didn’t match. Please try again.", 401)

        token = token_urlsafe(32)
        if len(self.sessions) >= 128:
            self.sessions.popitem(last=False)
        self.sessions[token] = now + LIFETIME
        response = RedirectResponse(self.public_path, status_code=303)
        response.set_cookie(
            self.cookie, token, max_age=LIFETIME, secure=True, httponly=True,
            samesite="strict", path=self.public_path,
        )
        return response

    async def __call__(self, request: Request, call_next):
        # Trust only the ASGI scheme after the server's trusted proxy handling.
        if request.scope["scheme"] != "https" or request.headers.getlist("host") != [self.host]:
            return Response(status_code=400)
        path = request.scope["path"]
        if request.method not in {"GET", "HEAD", "POST"}:
            return Response(status_code=405)
        origins = request.headers.getlist("origin")
        if (origins or request.method == "POST") and origins != [f"https://{self.host}"]:
            return Response(status_code=403)
        if path == self.mount + "/login":
            return await self.login(request)

        if not self.session_expiry(request.headers):
            if path == self.mount + "/" and request.method in {"GET", "HEAD"}:
                return self._prompt()
            return JSONResponse({"detail": "Enter the demo code again."}, status_code=401)

        if request.method == "POST":
            audio = path == "/api/transcribe"
            if error := _length_error(request, MAX_BYTES if audio else 8192):
                return error
            if audio and not _allow(self.transcriptions, 60):
                return JSONResponse({"detail": "Try again in a minute."}, status_code=429, headers=RETRY)
        return await call_next(request)


def configured_gate(*, mount="", template=LOGIN, script=""):
    host = os.environ.get("SPREEAIR_PUBLIC_HOST", "")
    digest = os.environ.get("SPREEAIR_CODE_SHA256", "")
    label = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
    if len(host) > 253 or not re.fullmatch(rf"{label}(?:\.{label})+", host):
        raise RuntimeError("Set SPREEAIR_PUBLIC_HOST to the exact public hostname")
    if not re.fullmatch(r"[0-9a-f]{64}", digest) or digest == sha256(b"").hexdigest():
        raise RuntimeError("Set SPREEAIR_CODE_SHA256 to a lowercase SHA-256 digest")
    path = os.environ.get("SPREEAIR_PUBLIC_PATH", "/")
    if path != "/" and not re.fullmatch(r"/[A-Za-z0-9][A-Za-z0-9_-]{0,62}/", path):
        raise RuntimeError("Set SPREEAIR_PUBLIC_PATH to / or a single segment such as /demo/")
    return _Gate(host, bytes.fromhex(digest), path + mount.lstrip("/") + ("/" if mount else ""),
                 mount=mount, template=template, script=script)


def create_app():
    from .app import create_app as simulator

    gate = configured_gate()
    app = simulator(gate=gate)
    if gate.public_path != "/":
        # The proxy already stripped the prefix. Never redirect into another app.
        app.router.redirect_slashes = False
    return app
