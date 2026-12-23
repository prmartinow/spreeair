import asyncio
import time
from types import SimpleNamespace

import pytest

from adapters.native import OPAL, PHONIC, NativeSession, OneConnection, model_for


def test_reject_reconnect_redirect_and_expiry():
    async def run():
        for remaining in [1, -1]:
            edge = OneConnection(time.monotonic() + remaining)
            try:
                request = SimpleNamespace(method="GET")
                if remaining > 0:
                    await edge.claim(None, None, request)
                with pytest.raises(PermissionError):
                    await edge.claim(None, None, request)
                assert edge.accepted == int(remaining > 0)
                with pytest.raises(PermissionError):
                    await edge.deny()
            finally:
                await edge.client.close()

    asyncio.run(run())


def test_no_fallback_or_implicit_voice():
    for model in [OPAL, PHONIC, "other"]:
        with pytest.raises(ValueError):
            model_for(model, "offline", None)
    with pytest.raises(ValueError):
        model_for(OPAL, "example", None, fixture=1000)


def test_closed_or_foreign_session_cannot_open():
    async def run():
        x = NativeSession(time.monotonic() + 5, lambda: False, lambda *_: None)
        with pytest.raises(PermissionError):
            await x.start(None, "caller", OPAL, "offline", None, "en")
        assert not x.boundary

    asyncio.run(run())


def test_previous_demo_binding_without_airline_or_new_key():
    from adapters.opal import OpalSettings

    values = {
        "DEEPSLATE_API_KEY": "example-only",
        "DEEPSLATE_VENDOR_ID": "vendor",
        "DEEPSLATE_ORGANIZATION_ID": "org",
        "DEEPSLATE_HOSTED_VOICE_ID": "voice",
    }
    cfg = OpalSettings.from_binding(values)
    assert "example-only" not in repr(cfg)
    assert cfg.hosted == ("vendor", "org", "voice")
    assert model_for(OPAL, cfg.key, None, opal=cfg.hosted).model == OPAL
    for missing in values:
        with pytest.raises(ValueError):
            OpalSettings.from_binding({**values, missing: ""})
    with pytest.raises(ValueError):
        OpalSettings.from_binding({**values, "DEEPSLATE_MODEL": "default"})
