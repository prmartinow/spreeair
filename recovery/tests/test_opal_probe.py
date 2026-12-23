import asyncio
import time

import aiohttp
import pytest
from aiohttp import web
from deepslate.core.proto import realtime_pb2 as pb

from adapters.opal_probe import PATH, PROMPT, probe


@pytest.mark.parametrize(
    "fault",
    ["none", "loss", "timeout", "redirect", "tool", "wrong_turn", "cancel", "upgrade"],
)
def test_one_trial_consumed_before_dial(tmp_path, fault):
    async def run():
        requests = []
        got_input = asyncio.Event()

        async def mock(req):
            requests.append(req.path_qs)
            assert (
                "Authorization" not in req.headers and (tmp_path / "attempt").exists()
            )
            if fault == "redirect":
                raise web.HTTPFound(PATH)
            if fault == "upgrade":
                req.transport.close()
                return web.Response()
            ws = web.WebSocketResponse()
            await ws.prepare(req)

            async def send(**kw):
                await ws.send_bytes(pb.ClientBoundMessage(**kw).SerializeToString())

            def decode(data):
                return pb.ServiceBoundMessage.FromString(data)

            init = decode(await ws.receive_bytes()).initialize_session_request
            for line in (init.input_audio_line, init.output_audio_line):
                assert (line.sample_rate, line.channel_count, line.sample_format) == (
                    24000,
                    1,
                    1,
                )
            assert not init.HasField("tts_configuration")
            await send(session_ready={})
            req = decode(await ws.receive_bytes()).user_input
            assert req.text_data.data == PROMPT
            got_input.set()
            if fault == "loss":
                await ws.close()
            elif fault in ("timeout", "cancel"):
                await ws.receive()
            elif fault == "tool":
                await send(tool_call_request={"name": "write"})
            else:
                await send(response_begin={"turn_id": 1})
                await send(
                    model_audio_chunk={
                        "turn_id": 2 if fault == "wrong_turn" else 1,
                        "audio": {"data": bytes([20, 1]) * 480},
                    }
                )
                await send(response_end={"turn_id": 1})
            return ws

        app = web.Application()
        app.router.add_get(PATH, mock)
        runner = web.AppRunner(app, access_log=None)
        await runner.setup()
        await web.TCPSite(runner, "127.0.0.1", 0).start()
        port = runner.addresses[0][1]

        def call(seconds=2):
            return probe(tmp_path, time.monotonic() + seconds, None, fixture=port)

        try:
            if fault == "none":
                assert (await call())["samples"] == 480
            elif fault == "cancel":
                job = asyncio.create_task(call())
                await asyncio.wait_for(got_input.wait(), 1)
                job.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await job
            else:
                with pytest.raises(
                    (
                        TimeoutError,
                        ConnectionError,
                        ValueError,
                        PermissionError,
                        aiohttp.ClientError,
                    )
                ):
                    await call(0.2 if fault == "timeout" else 2)
            with pytest.raises(FileExistsError):
                await call()
            assert requests == [PATH]
            if fault not in ("upgrade", "redirect"):
                assert got_input.is_set()
        finally:
            await runner.cleanup()

    asyncio.run(run())
