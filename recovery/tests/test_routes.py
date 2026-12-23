"""These tests construct models without launching the network task."""

import asyncio
from unittest.mock import AsyncMock, patch

from deepslate.livekit import RealtimeModel as Opal
from livekit.agents import APIConnectOptions
from livekit.plugins.google.realtime.live_duplex import GeminiLiveDuplexModel
from livekit.plugins.openai.realtime.gpt_live_model import GPTLiveModel, GPTLiveSession
from livekit.plugins.phonic.realtime.realtime_model import RealtimeModel as Phonic


def test_google():
    m = GeminiLiveDuplexModel(
        api_key="offline",
        model="gemini-live-duplex-1",
        conn_options=APIConnectOptions(max_retry=0),
    )
    assert m.model == "gemini-live-duplex-1"
    assert m._opts.conn_options.max_retry == 0


def test_phonic():
    m = Phonic(
        api_key="offline",
        phonic_model="phonic_v1_1",
        conn_options=APIConnectOptions(max_retry=0),
    )
    assert m._opts.phonic_model == "phonic_v1_1"
    assert not m.capabilities.message_truncation


def test_opal():
    m = Opal(
        api_key="offline",
        organization_id="example",
        vendor_id="example",
        model="opal-v3.0-preview",
        max_retries=0,
    )
    assert m.model == "opal-v3.0-preview"
    assert m._opts.max_retries == 0


def test_gpt():
    async def config():
        m = GPTLiveModel(
            api_key="offline",
            model="gpt-live-1.2",
            delegation="responses",
            responses_options={
                "model": "gpt-6.3-astra",
                "reasoning": {"effort": "high"},
            },
            conn_options=APIConnectOptions(max_retry=0),
        )
        with patch.object(GPTLiveSession, "_main_task", new_callable=AsyncMock):
            s = GPTLiveSession(m)
            event = s._session_start_event()
            await s._main_atask
        return event.session

    session = asyncio.run(config())
    assert session.model == "gpt-live-1.2"
    assert session.delegation.responses.model == "gpt-6.3-astra"
    assert session.delegation.responses.reasoning["effort"] == "high"
