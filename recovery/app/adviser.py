"""Optional, session-local advice. Neither the prompt nor the answer contains free-form caller text."""

import asyncio
import json
import os
import time
from pathlib import Path

import httpx

from core.session import Denied
from domains.spreeair.assistance import valid_goals
from domains.spreeair.service import phrase

LUNA = "gpt-6-luna"
MODELS = (
    "z-ai/glm-5.3-flash",
    "meta/muse-glimmer-1.5",
    "meta/muse-ember-1.1",
    "deepseek/deepseek-v4.1-flash-1214",
    "tencent/hy4-flash",
    "tencent/hy4.1-flash",
    "mistralai/mistral-5-flash",
    "moonshotai/kimi-k3.2-flash",
    LUNA,
)
PROMPT = "Choose the most useful next question for a stranded fictional passenger. Prioritize a risky connection, then unresolved concerns or restrictive timing. Return only one of the supplied choices, or none if no clarification is useful."
QUESTIONS = {
    "connection": (
        "How much time do you need for the onward connection?",
        "Wie viel Zeit brauchst du für den Anschluss?",
    ),
    "baggage": (
        "Should a specialist check your baggage allowance before you switch?",
        "Soll der Service vor dem Wechsel dein Freigepäck prüfen?",
    ),
    "timing": (
        "Is the departure deadline flexible?",
        "Ist die späteste Abflugzeit flexibel?",
    ),
    "day": (
        "Would the other day work if it offered a better departure time?",
        "Wäre der andere Tag mit einer besseren Abflugzeit möglich?",
    ),
    "specialist": (
        "Would you like to discuss the complaint with a specialist?",
        "Möchtest du die Beschwerde mit dem Service besprechen?",
    ),
}


def socket(model):
    return "/reasoning/omnigent.sock" if model == LUNA else "/reasoning/bifrost.sock"


def available():
    enabled = os.getenv("SPREEAIR_ADVISERS", "").split(",")
    active = []
    for model in MODELS:
        try:
            if model in enabled and Path(socket(model)).is_socket():
                active.append(model)
        except OSError:
            continue
    return active


def selected(value):
    if value != "" and value not in available():
        raise Denied()
    return value


def project(reply):
    goals = reply.get("goals")
    if (
        reply.get("state") != "context"
        or reply.get("held") is not False
        or reply.get("stranded") is not True
        or not valid_goals(goals)
    ):
        return None
    day = goals.get("day", "either")
    facts = {
        "day": day,
        "deadline": bool(goals.get("before")),
        "connection": reply.get("onward") is True or goals.get("connection", False),
        "bags": goals.get("bags", False),
        "complaint": goals.get("complaint", False),
    }
    flags = (
        facts["connection"],
        facts["bags"],
        facts["deadline"],
        day != "either",
        facts["complaint"],
    )
    facts["choices"] = [
        key for key, active in zip(QUESTIONS, flags, strict=True) if active
    ]
    return facts if facts["choices"] else None


async def choose(model, facts):
    payload = {
        "model": model,
        "messages": [
            {"role": "system", "content": PROMPT},
            {"role": "user", "content": json.dumps(facts, separators=(",", ":"))},
        ],
        "stream": False,
        "max_tokens": 96,
    }
    async with (
        asyncio.timeout(25),
        httpx.AsyncClient(
            transport=httpx.AsyncHTTPTransport(uds=socket(model), retries=0),
            timeout=25,
            trust_env=False,
        ) as client,
        client.stream(
            "POST",
            "http://localhost/v1/chat/completions",
            json=payload,
            headers={"Accept-Encoding": "identity"},
        ) as response,
    ):
        response.raise_for_status()
        if response.headers.get("content-encoding", "identity") != "identity":
            raise ValueError()
        raw = bytearray()
        async for chunk in response.aiter_raw():
            if len(raw) + len(chunk) > 16384:
                raise ValueError()
            raw.extend(chunk)
    result = json.loads(raw)
    (item,) = result["choices"]
    msg = item["message"]
    answer = msg["content"].strip()
    if (
        result["model"] != model
        or item["finish_reason"] != "stop"
        or msg["role"] != "assistant"
        or msg.get("tool_calls")
        or msg.get("function_call")
        or msg.get("refusal")
        or answer not in [*facts["choices"], "none"]
    ):
        raise ValueError()
    return answer


class Adviser:
    """One optional read per distinct set of constraints per interaction."""

    def __init__(self, model=""):
        self.model = model
        self.seen = set()
        self.task = None
        self.note = ""
        self.version = 0

    def clear(self):
        self.version += 1
        self.note = ""
        if self.task:
            self.task.cancel()
            self.task = None

    def start(self, reply, lang, version, publish=None):
        if not self.model or self.version != version:
            return
        facts = project(reply)
        if not facts or self.model not in available():
            return
        key = json.dumps(facts)
        if key in self.seen:
            return
        self.seen.add(key)
        self.task = asyncio.create_task(self.run(facts, lang, version, publish))

    async def run(self, facts, lang, version, publish):
        t = time.monotonic()
        try:
            label = await choose(self.model, facts)
            question = (
                phrase(lang, *QUESTIONS[label])
                if label != "none"
                else phrase(lang, "No additional question.", "Keine weitere Frage.")
            )
        except (
            httpx.HTTPError,
            OSError,
            TimeoutError,
            KeyError,
            AttributeError,
            TypeError,
            ValueError,
            RecursionError,
        ):
            question = phrase(
                lang,
                "Unavailable. Local checks continue.",
                "Nicht verfügbar. Lokale Prüfung läuft weiter.",
            )
        if self.version != version:
            return
        self.note = (
            f"{self.model} · {round((time.monotonic() - t) * 1000)} ms · {question}"
        )
        if publish:
            try:
                await publish(self.note)
            except (ConnectionError, RuntimeError):
                return
