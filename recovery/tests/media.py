import asyncio

from livekit import rtc

from adapters.voice import Studio, Voice


async def run():
    studio = Studio()
    await studio.start()
    voice = Voice(studio, "demo")
    try:
        await voice.start()
        for _ in range(2):
            remote = rtc.Room()
            queue = asyncio.Queue()
            remote.on(
                "track_subscribed", lambda t, *_, queue=queue: queue.put_nowait(t)
            )
            info = voice.ticket()
            await remote.connect(info["url"], info["ticket"])
            track = await asyncio.wait_for(queue.get(), 5)
            stream = rtc.AudioStream(track)
            task = asyncio.create_task(voice.speak("Hamburg", "en"))
            async with asyncio.timeout(6):
                async for event in stream:
                    if max(event.frame.data) > 500:
                        break
                else:
                    raise AssertionError()
                await task
            await stream.aclose()
            await remote.disconnect()
            print("Decoded audio")
    finally:
        try:
            await voice.close()
        finally:
            await studio.stop()


asyncio.run(asyncio.wait_for(run(), 30))
