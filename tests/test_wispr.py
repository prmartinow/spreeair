"""Use an isolated fake adapter. These tests never contact a transcription service."""

import wave
from email import policy
from email.parser import BytesParser
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from threading import Thread

import pytest

from spreeair import speech

CLIP = b"\x00\x05\x00\xfb" * 800


@pytest.fixture
def adapter(monkeypatch):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_GET(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.server.received.append((self.command, self.path, self.headers, body))
            self.send_response(self.server.code)
            if self.server.code == 307:
                self.send_header("Location", "/elsewhere")
            self.end_headers()
            self.wfile.write(self.server.reply)

        do_POST = do_GET

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        server.received = []
        server.code = 200
        server.reply = b'{"text":"  Please confirm flight.  "}'
        monkeypatch.setenv("SPREEAIR_WISPR_PORT", str(server.server_port))
        thread = Thread(target=server.serve_forever, args=(0.02,))
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def test_byte_exact_wav_over_loopback(adapter, monkeypatch):
    monkeypatch.setattr(speech, "vosk", None)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:1")
    assert speech.is_ready()
    assert speech.transcribe(CLIP) == "Please confirm flight."
    ready, upload = adapter.received
    assert ready[:2] == ("GET", "/readyz")
    method, path, headers, body = upload
    assert (method, path) == ("POST", "/transcribe")
    assert headers["Host"] == f"127.0.0.1:{adapter.server_port}"
    assert "Authorization" not in headers
    msg = BytesParser(policy=policy.default).parsebytes(
        f"Content-Type: {headers['Content-Type']}\r\n\r\n".encode() + body
    )
    audio, = msg.iter_parts()
    assert audio.get_param("name", header="content-disposition") == "audio"
    assert audio.get_content_type() == "audio/wav"
    with wave.open(BytesIO(audio.get_payload(decode=True))) as wav:
        assert wav.getparams()[:3] == (1, 2, 16000)
        assert wav.readframes(wav.getnframes()) == CLIP


def test_silence_and_bad_clips_stay_local(adapter):
    assert speech.transcribe(b"") == speech.transcribe(bytes(32_000)) == ""
    with pytest.raises(ValueError):
        speech.transcribe(b"!")
    assert not adapter.received


@pytest.mark.parametrize("port", ["cat", "80", "65536", "127.0.0.1:8000", "8000/path"])
def test_accept_port_only(port, monkeypatch):
    monkeypatch.setenv("SPREEAIR_WISPR_PORT", port)
    assert not speech.is_ready()
    with pytest.raises(RuntimeError, match="port"):
        speech.transcribe(CLIP)


@pytest.mark.parametrize("status, reply", [
    (307, b""), (409, b"busy"), (503, b"unavailable"),
    (200, b"malformed"), (200, b'{"text":123}'),
])
def test_fail_closed_without_retry_or_fallback(status, reply, adapter):
    adapter.code, adapter.reply = status, reply
    if status != 200:
        assert not speech.is_ready()
    with pytest.raises(RuntimeError, match="wispr"):
        speech.transcribe(CLIP)
    assert sum(r[0] == "POST" for r in adapter.received) == 1
