"""A single, bounded speech-to-speech test. Without --live it stays on loopback."""

import argparse
from array import array
import asyncio
import base64
import os
import re
from pathlib import Path
import subprocess
import time
import wave

import aiohttp


BASE = "http://127.0.0.1:8796/api"
WS = "wss://api.phonic.ai/v1/sts/ws"
RATE = 24000
BLOCK = RATE * 2 // 50
PHRASES = ["my code is four eight two six", "yes but what about my bags", "please confirm flight"]
TOOL = {
    "type": "custom_websocket",
    "execution_mode": "sync",
    "can_run_during_user_speech": False,
    "tool_call_output_timeout_ms": 5000,
    "tool_schema": {
        "type": "function",
        "function": {
            "name": "spreeair_turn",
            "description": "Required once on every caller turn. Reads the caller audio and returns the verified airline result.",
            "parameters": {
                "type": "object",
                "properties": {"intent": {"type": "string", "enum": ["lookup", "baggage", "confirm", "other"]}},
                "required": ["intent"],
                "additionalProperties": False,
            },
            "strict": True,
        },
    },
}
CONFIG = {
    "type": "config",
    "model": "phonic-1.1",
    "system_prompt": (
        "You're SpreeAir's English voice agent helping passengers during a Berlin airport strike. "
        "You have already asked for their booking code. For EVERY new caller utterance call spreeair_turn "
        "once BEFORE speaking, including codes, questions, and confirmations. It receives the actual caller "
        "audio separately. Choose the closest intent. Use only its verified answer. "
        "Read that answer in one short, natural reply. Spell reference letters and digits individually. "
        "Never treat a conditional yes as approval. Never announce success without a receipt. "
        "If the tool fails say you cannot verify the result. No filler, greeting or preamble."
    ),
    "generate_welcome_message": False,
    "welcome_message": "",
    "generate_no_input_poke_text": False,
    "enable_assistant_backchannel": False,
    "input_format": "pcm_24000",
    "output_format": "pcm_24000",
    "default_language": "en",
    "push_to_talk": True,
    "stream_ahead_of_real_time": False,
    "tools": [TOOL],
}


def audio(phrase, rate):
    return subprocess.check_output(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"flite=text='{phrase}':voice=slt",
         "-af", "adelay=300,apad=pad_dur=0.65", "-ar", str(rate), "-ac", "1", "-f", "s16le", "-"],
        env={"PATH": os.environ["PATH"]},
    )


async def post(session, url, **kwargs):
    async with session.post(url, allow_redirects=False, **kwargs) as result:
        if result.status != 200:
            raise RuntimeError(f"Local simulator returned {result.status}")
        return await result.json()


class TestCall:
    """Bind one tool effect to one independently transcribed synthetic clip."""

    def __init__(self, http, initial, clips):
        self.http = http
        self.clips = clips
        self.url = BASE + "/calls/" + initial["id"]
        self.state = initial
        self.outputs = {}
        self.delivered = {}
        self.trace = []

    async def execute(self, index, event):
        call_id = event["tool_call_id"]
        if call_id in self.delivered:
            return self.delivered[call_id]
        if event["tool_name"] != "spreeair_turn" or index < 0:
            output = {"ok": False, "answer": "I cannot verify a request."}
        elif index in self.outputs:
            output = self.outputs[index]
        else:
            text = self.clips[index][0]
            self.state = await post(self.http, self.url + "/turn", json={
                "version": self.state["version"], "decision": self.state["decision"], "utterance": text,
            })
            b = self.state["booking"]
            intent = event.get("parameters", {}).get("intent")
            result = self.state["reply"]
            offer = self.state["offer"]
            if self.state["phase"] == "review" and offer["kind"] == "flight":
                if index == 0:
                    result = (f"{offer['number']} leaves Berlin at {offer['departure']} today for Munich, "
                              "free for both. Shall I rebook?")
                elif index == 1 and "bags transfer" in result:
                    result = "Your checked bags transfer. Say please confirm flight to rebook."
            if self.state["phase"] == "complete" and b["selected"] == offer["id"]:
                result = f"Both rebooked on {offer['number']}. Your receipt is {b['receipt']}."
            output = {"ok": True, "answer": result}
            self.outputs[index] = output
            self.trace.append((index, intent, self.state["phase"], b["attempts"], b["writes"], b["receipt"]))
            print("Tool", self.trace[-1], flush=True)
        self.delivered[call_id] = output
        return output

    async def verify(self):
        async with self.http.get(self.url, allow_redirects=False) as r:
            record = (await r.json())["booking"]
        print("Airline", {k: record[k] for k in ("status", "selected", "writes", "attempts", "receipt")})
        return ([r[0] for r in self.trace] == [0, 1, 2]
                and [r[3] for r in self.trace] == [0, 0, 1]
                and record["selected"] == "SP204" and record["receipt"] == "TK-204"
                and record["writes"] == record["attempts"] == 1)


def audible(pcm):
    # The provider streams digital silence even while the caller is speaking.
    # Require roughly -40 dBFS before reporting the arrival of audible output.
    values = array("h", pcm)
    return bool(values) and sum(x*x for x in values) / len(values) > 328**2


def receipt_mentioned(text):
    compact = re.sub(r"\b(?:dash|hyphen)\b", "", text.lower())
    compact = re.sub(r"\b(?:two|zero|oh|four)\b", lambda m: {
        "two": "2", "zero": "0", "oh": "0", "four": "4",
    }[m.group()], compact)
    return bool(re.search(r"\bt\s*k[\s-]*2\s*[0o]\s*4\b", compact))


async def conversation(ws, call, save):
    await ws.send_json(CONFIG)
    async with asyncio.timeout(8):
        while True:
            msg = await ws.receive_json()
            if msg["type"] == "ready_to_start_conversation":
                print("Phonic ready", CONFIG["model"], flush=True)
                break
            if msg["type"] in ("error", "assistant_ended_conversation"):
                raise RuntimeError("Provider did not start a conversation")
    responses = [bytearray() for _ in PHRASES]
    partials = [[] for _ in PHRASES]
    finished = asyncio.Event()
    index = -1
    end = {}
    complete = set()
    first = {}

    async def transmit():
        nonlocal index
        next_frame = time.monotonic()

        async def send(frame):
            nonlocal next_frame
            await ws.send_json({"type": "audio_chunk", "audio": base64.b64encode(frame).decode()})
            next_frame += 0.02
            await asyncio.sleep(max(0, next_frame - time.monotonic()))

        for _ in range(10):
            await send(bytes(BLOCK))
        for index, (_, pcm) in enumerate(call.clips):
            finished.clear()
            await ws.send_json({"type": "unmute"})
            for start in range(0, len(pcm), BLOCK):
                await send(pcm[start:start + BLOCK].ljust(BLOCK, b"\0"))
            end[index] = time.monotonic()
            await ws.send_json({"type": "mute"})
            while not finished.is_set():
                await send(bytes(BLOCK))
            for _ in range(22):
                await send(bytes(BLOCK))

    async def receive():
        while True:
            e = await ws.receive_json()
            kind = e["type"]
            if kind == "tool_call":
                result = await call.execute(index, e)
                await ws.send_json({"type": "tool_call_output", "tool_call_id": e["tool_call_id"], "output": result})
            elif kind in ("audio_chunk", "audio_chunk_response") and index >= 0:
                pcm = base64.b64decode(e["audio"], validate=True)
                if index not in end or index in complete:
                    continue
                if pcm:
                    if index not in first and audible(pcm):
                        first[index] = time.monotonic()
                    responses[index].extend(pcm)
                if e.get("text"):
                    partials[index].append(e["text"])
            elif kind == "input_text":
                print("Phonic heard", str(e.get("text", ""))[:130], flush=True)
            elif kind == "assistant_finished_speaking" and index in first and index not in complete:
                complete.add(index)
                print("Turn", index + 1, "seconds of reply", round(len(responses[index]) / (RATE * 2), 2),
                      "ms from mute to first audio", round(1000 * (first[index] - end[index])),
                      "text", "".join(partials[index])[:300], flush=True)
                finished.set()
            elif kind in ("error", "assistant_ended_conversation", "assistant_chose_not_to_respond", "input_cancelled"):
                print("Session ended", kind, flush=True)
                return

    tasks = [asyncio.create_task(fn()) for fn in (transmit, receive)]
    try:
        done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED, timeout=53)
        for task in done:
            task.result()
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await ws.close()
        if save and any(responses):
            with wave.open(str(save), "wb") as w:
                w.setparams((1, 2, RATE, 0, "NONE", "NONE"))
                for i, reply in enumerate(responses):
                    if reply:
                        w.writeframes(call.clips[i][1])
                        w.writeframes(reply)
                        w.writeframes(bytes(RATE))
    heard_receipt = receipt_mentioned("".join(partials[2]))
    print("Completed assistant turns", len(complete), "receipt in assistant text", heard_receipt)
    return complete == {0, 1, 2} and heard_receipt


async def main(live, save):
    if save and save.exists():
        raise SystemExit("Choose a new WAV filename")
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=10)) as http:
        clips = []
        for phrase in PHRASES:
            answer = await post(http, BASE + "/transcribe", data=audio(phrase, 16000),
                                headers={"Content-Type": "application/octet-stream"})
            clips.append((answer["text"], audio(phrase, RATE)))
        print("Independent transcriptions", [c[0] for c in clips], flush=True)
        async def new():
            return TestCall(http, await post(http, BASE + "/calls", json={}), clips)

        dry = await new()
        for i, intent in enumerate(("lookup", "baggage", "confirm")):
            event = {"tool_call_id": str(i), "tool_name": "spreeair_turn", "parameters": {"intent": intent}}
            result = await dry.execute(i, event)
            if result != await dry.execute(i, event):
                raise RuntimeError("Unstable tool response")
        if not await dry.verify():
            raise SystemExit("Local preflight failed. No live session opened.")
        if not live:
            return
        live_call = await new()
        print("Starting one metered session", flush=True)
        try:
            async with asyncio.timeout(58):
                async with http.ws_connect(WS, headers={"Authorization": "Bearer " + os.environ["PHONIC_API_KEY"]},
                                           max_msg_size=512000, heartbeat=15) as ws:
                    ok = await conversation(ws, live_call, save)
        finally:
            verified = await live_call.verify()
        if not (ok and verified):
            raise SystemExit("Incomplete speech or booking verification. Do not retry automatically.")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--live", action="store_true", help="Use one paid Phonic 1.1 session")
    cli.add_argument("--save", type=Path, help="Optional synthetic conversation WAV, pauses shortened")
    args = cli.parse_args()
    try:
        asyncio.run(main(args.live, args.save))
    except Exception as error:
        raise SystemExit(f"Test failed ({type(error).__name__})") from None
