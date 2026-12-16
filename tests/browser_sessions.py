"""Opt-in Chromium integration over a loopback-only HTTPS server."""

import hashlib
import os
from pathlib import Path
import secrets
import socket
import subprocess
import threading
import time

import pytest
import uvicorn

from spreeair.live_app import make_app


@pytest.fixture
def browser_run(tmp_path, monkeypatch):
    # Exercise the real origin checks, secure cookie and CSP on a reserved test host.
    code = secrets.token_urlsafe(24)
    monkeypatch.setenv("SPREEAIR_PUBLIC_HOST", "hotline.test")
    monkeypatch.setenv("SPREEAIR_CODE_SHA256", hashlib.sha256(code.encode()).hexdigest())
    monkeypatch.setenv("SPREEAIR_PUBLIC_PATH", "/")
    monkeypatch.setenv("SPREEAIR_MAX_CALLS", "5")
    key, cert = tmp_path / "key", tmp_path / "cert"
    subprocess.run([
        "openssl", "req", "-x509", "-nodes", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1",
        "-subj", "/CN=hotline.test", "-addext", "subjectAltName=DNS:hotline.test",
        "-days", "1", "-keyout", key, "-out", cert,
    ], check=True, stderr=subprocess.PIPE)

    def run(app, case):
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            server = uvicorn.Server(uvicorn.Config(
                app, access_log=False, log_level="error", proxy_headers=False,
                ssl_keyfile=str(key), ssl_certfile=str(cert), ws="websockets-sansio",
            ))
            thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
            thread.start()
            try:
                for _ in range(150):
                    if server.started or not thread.is_alive():
                        break
                    time.sleep(.02)
                assert server.started
                subprocess.run([
                    "node", Path(__file__).with_suffix(".cjs"), str(sock.getsockname()[1]), case,
                ], env={**os.environ, "FIXTURE_CODE": code}, check=True, timeout=100)
            finally:
                server.should_exit = True
                thread.join(timeout=5)
                assert not thread.is_alive()

    return run


def test_language_across_sign_in(browser_run):
    browser_run(make_app(None, None), "language")
