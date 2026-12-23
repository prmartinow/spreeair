"""Correlate browser signal observations. They never authorize an action."""

import asyncio
import secrets


class Playout:
    def __init__(self):
        self.current = None
        self.observed = asyncio.Event()

    def begin(self):
        self.current = secrets.token_hex(16)
        self.observed.clear()
        return self.current

    def observe(self, speech):
        if not self.current or speech != self.current or self.observed.is_set():
            return False
        self.observed.set()
        return True

    def clear(self):
        self.current = None
        self.observed.set()

    async def finish(self, speech, timeout=1.0):
        try:
            await asyncio.wait_for(self.observed.wait(), timeout)
            return self.current == speech
        except TimeoutError:
            return False
        finally:
            if self.current == speech:
                self.clear()
