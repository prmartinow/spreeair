import asyncio
import time
from types import SimpleNamespace
from unittest.mock import patch

import pytest

import worker
from adapters.native import OPAL, OneConnection

BINDING = {
    "DEEPSLATE_API_KEY": "test-key",
    "DEEPSLATE_VENDOR_ID": "vendor",
    "DEEPSLATE_ORGANIZATION_ID": "org",
    "DEEPSLATE_HOSTED_VOICE_ID": "voice",
}


def test_trial_binding_and_lease(monkeypatch):
    monkeypatch.setattr(worker, "TRIAL", True)
    monkeypatch.setattr(worker, "MODEL", OPAL)
    with patch.dict(worker.os.environ, BINDING, clear=True):
        assert worker.opal_binding() == BINDING
    for changes in (
        {"DEEPSLATE_API_KEY": "offline"},
        {"DEEPSLATE_VENDOR_ID": "x/y"},
        {"DEEPSLATE_HOSTED_VOICE_ID": " "},
        {"DEEPSLATE_BASE_URL": "http://example.invalid"},
    ):
        with (
            patch.dict(worker.os.environ, BINDING | changes, clear=True),
            pytest.raises((ValueError, PermissionError)),
        ):
            worker.opal_binding()
    lease = worker.Lease(
        "gen",
        "attempt",
        "room",
        "RM1",
        "guest",
        "PA1",
        "voice",
        int(time.time() * 1000) + 30000,
        1,
        "opal-trial",
        worker.SIGNAL,
        "",
    )
    lease.validate()
    from dataclasses import replace

    for changes in (
        {"mode": "mock"},
        {"mock_url": worker.MOCK},
        {"livekit_url": "ws://untrusted"},
    ):
        with pytest.raises(PermissionError):
            replace(lease, **changes).validate()


def test_upgrade_rechecks_permission_and_exact_target():
    async def run():
        for allowed, url in [(False, "wss://exact"), (True, "wss://elsewhere")]:
            edge = OneConnection(
                time.monotonic() + 1,
                current=lambda allowed=allowed: allowed,
                target="wss://exact",
            )
            try:
                with pytest.raises(PermissionError):
                    await edge.claim(SimpleNamespace(method="GET", url=url))
                assert edge.accepted == 0
            finally:
                await edge.client.close()

    asyncio.run(run())


def test_language_and_issuer_deadline(monkeypatch):
    from dataclasses import replace

    monkeypatch.setattr(worker, "TRIAL", True)
    monkeypatch.setattr(worker, "MODEL", OPAL)
    monkeypatch.setattr(worker.time, "time", lambda: 100)
    lease = worker.Lease(
        "gen",
        "attempt",
        "room",
        "RM1",
        "guest",
        "PA1",
        "voice",
        175000,
        1,
        "opal-preview",
        worker.SIGNAL,
        "",
        lang="de",
    )
    extended = replace(lease, expires_ms=1900000)
    assert extended.validate().media_seconds(1900000) == 1800
    assert extended.media_seconds(160001) > 60
    with pytest.raises(PermissionError):
        replace(extended, mode="opal-trial").validate()
    with pytest.raises(PermissionError):
        replace(extended, expires_ms=2**53).validate()
    assert replace(lease, mode="opal-trial").validate().media_seconds(110000) == 10
    for invalid in ("", "fr", None):
        with pytest.raises(PermissionError):
            replace(lease, lang=invalid).validate()
    for current, until in [
        (lease, 175001),
        (lease, 100000),
        (replace(lease, mode="opal-trial"), 110001),
        (replace(lease, expires_ms=130000), 130001),
    ]:
        with pytest.raises(PermissionError):
            current.media_seconds(until)
