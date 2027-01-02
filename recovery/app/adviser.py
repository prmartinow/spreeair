"""Optional, session-local advice. Neither the prompt nor the answer contains free-form caller text."""

import asyncio
import json
import os
import re
import time
from pathlib import Path

import httpx

from app.telemetry import CURRENT, tls_context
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
PLAN_PROMPT = "Rank the next steps for a stranded fictional passenger. Respect all constraints. Address connection risk first, then feasible travel and unresolved needs. Earlier or later means asking before widening the search. Rail is an inquiry only. Return one to three distinct labels from choices in priority order, comma-separated without spaces, or none. Never authorize an action."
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


STEPS = {
    "first": (
        "The first matching flight leaves earliest. Review its terms before deciding.",
        "Prüfen Sie den ersten passenden Abflug.",
    ),
    "compare": (
        "Compare the two departure times before choosing.",
        "Vergleichen Sie vor der Wahl beide Abflugzeiten.",
    ),
    "earlier": (
        "Would you change your constraints to leave earlier?",
        "Wären Sie für einen früheren Abflug flexibel?",
    ),
    "later": (
        "May I widen the search beyond your time or day preference?",
        "Darf ich auch außerhalb Ihrer Zeit- oder Tagesvorgabe suchen?",
    ),
    "rail": (
        "Ask the service desk about rail availability.",
        "Fragen Sie beim Service nach der Bahnverbindung.",
    ),
}


def planning_enabled(model):
    return bool(
        model
        and model in MODELS
        and model in os.getenv("SPREEAIR_PLANNERS", "").split(",")
    )


LUNA_SOCKET = Path("/reasoning/omnigent.sock")
GATEWAY_TLS = Path("/run/spreeair/agentgateway")


def gateway_origin():
    """Only operator configuration can select the private mTLS listener."""
    if os.getenv("SPREEAIR_AGENTGATEWAY_ENABLED") != "1":
        return ""
    origin = os.getenv("SPREEAIR_AGENTGATEWAY_ORIGIN", "")
    match = re.fullmatch(
        r"https://agentgateway[.]vega-agentgateway[.]svc[.]cluster[.]local:([1-9][0-9]{0,4})",
        origin,
    )
    if not match or int(match[1]) > 65535:
        return ""
    return origin


def gateway_context():
    # Use only the dedicated trust bundle. Reload on each request for rotation
    # and withdrawal. Never prompt for a key password in the web process.
    return tls_context(GATEWAY_TLS)


def available():
    enabled = os.getenv("SPREEAIR_ADVISERS", "").split(",")
    active = []
    for model in MODELS:
        if model not in enabled:
            continue
        try:
            if model == LUNA:
                ready = LUNA_SOCKET.is_socket()
            else:
                ready = gateway_origin() and all(
                    (GATEWAY_TLS / name).is_file()
                    for name in ("ca.crt", "tls.crt", "tls.key")
                )
            if ready:
                active.append(model)
        except OSError:
            continue
    return active


def configured():
    """Only the web service chooses a model. An unavailable route stays local."""
    model = os.getenv("SPREEAIR_ADVISER", "")
    return model if model and model in available() else ""


def project(reply, inventory=None):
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
    return _projection(facts, inventory)


def _projection(facts, inventory):
    flags = (
        facts["connection"],
        facts["bags"],
        facts["deadline"],
        facts["day"] != "either",
        facts["complaint"],
    )
    facts["choices"] = [
        key for key, active in zip(QUESTIONS, flags, strict=True) if active
    ]
    if inventory is not None:
        if (
            not isinstance(inventory, dict)
            or set(inventory) != {"matches", "later", "rail", "earlier"}
            or inventory["matches"] not in ("none", "one", "many")
            or any(type(inventory[k]) is not bool for k in ("later", "rail", "earlier"))
        ):
            return None
        choices = facts.pop("choices")
        for key in ("matches", "later", "rail", "earlier"):
            facts[key] = inventory[key]
        if facts["matches"] != "none":
            choices.append("first")
        if facts["matches"] == "many":
            choices.append("compare")
        choices.extend(k for k in ("earlier", "later", "rail") if facts[k])
        facts["choices"] = choices
    return facts if facts["choices"] else None


def recommendations(answer, facts):
    if answer == "none":
        return []
    labels = answer.split(",")
    if (
        not 1 <= len(labels) <= (3 if "matches" in facts else 1)
        or len(set(labels)) != len(labels)
        or not set(labels) <= set(facts["choices"])
    ):
        raise ValueError("Invalid advice")
    return labels


def completion_limit(model, facts):
    """Server policy over the verified projection. Zero keeps routine work local."""
    if model not in MODELS:
        return 0
    if "matches" not in facts:
        return 96  # Legacy single-question interface.
    if len(facts["choices"]) < 2:
        return 0
    if model == LUNA:
        return 96  # Separate Omnigent wire contract, with High configured upstream.
    constrained = facts["day"] != "either" or facts["deadline"]
    conflict = facts["matches"] == "none" and constrained
    if conflict or facts["connection"] or facts["bags"] or facts["complaint"]:
        return 4096
    return 1024


def gateway_transport(model, facts):
    # Recheck at dispatch, even if a session selected the model earlier.
    origin = gateway_origin()
    ranked = "matches" in facts
    if not origin or configured() != model or planning_enabled(model) != ranked:
        raise ValueError("Gateway unavailable")
    fields = ("deadline", "connection", "bags", "complaint")
    if facts["day"] not in ("today", "tomorrow", "either") or any(
        type(facts[k]) is not bool for k in fields
    ):
        raise ValueError("Invalid advice flags")
    base = {k: facts[k] for k in ("day", *fields)}
    inventory = (
        {k: facts[k] for k in ("matches", "later", "rail", "earlier")}
        if ranked
        else None
    )
    if _projection(base, inventory) != facts:
        raise ValueError("Invalid advice projection")
    return (
        origin + "/bifrost/v1/chat/completions",
        httpx.AsyncHTTPTransport(verify=gateway_context(), trust_env=False, retries=0),
    )


async def choose(model, facts):
    diagnostics = CURRENT.get()
    if model in MODELS[:-1] and diagnostics is not None:
        with diagnostics.measure() as attempt:
            return await _choose(model, facts, attempt)
    return await _choose(model, facts, None)


async def _choose(model, facts, attempt):
    limit = completion_limit(model, facts)
    if not limit:
        raise ValueError("No external comparison required")
    if model == LUNA:
        url = "http://localhost/v1/chat/completions"
        transport = httpx.AsyncHTTPTransport(uds=str(LUNA_SOCKET), retries=0)
    else:
        url, transport = gateway_transport(model, facts)
    payload = {
        "model": model,
        "messages": [
            {
                "role": "system",
                "content": PLAN_PROMPT if "matches" in facts else PROMPT,
            },
            {"role": "user", "content": json.dumps(facts, separators=(",", ":"))},
        ],
        "stream": False,
        "max_tokens": limit,
    }
    if attempt:
        attempt.sent = time.monotonic_ns()
    async with (
        asyncio.timeout(15),
        httpx.AsyncClient(
            transport=transport,
            follow_redirects=False,
            timeout=15,
            trust_env=False,
        ) as client,
        client.stream(
            "POST",
            url,
            json=payload,
            headers={"Accept-Encoding": "identity"},
        ) as response,
    ):
        if attempt:
            attempt.response(response)
        response.raise_for_status()
        if response.status_code != 200:
            raise ValueError("Expected complete response")
        if response.headers.get("content-encoding", "identity") != "identity":
            raise ValueError()
        raw = bytearray()
        async for chunk in response.aiter_raw():
            if len(raw) + len(chunk) > 16384:
                raise ValueError()
            raw.extend(chunk)
    if attempt:
        attempt.received = time.monotonic_ns()
    if model != LUNA and configured() != model:
        raise ValueError("Gateway withdrawn")
    result = json.loads(raw, object_pairs_hook=attempt.fields if attempt else None)
    if attempt and isinstance(result, dict) and result.get("model") == model:
        attempt.observe(result.get("usage"))
    (item,) = result["choices"]
    if (
        attempt
        and not attempt.ambiguous
        and isinstance(item, dict)
        and item.get("finish_reason") in ("stop", "length", "content_filter")
    ):
        attempt.finish = item["finish_reason"]
    msg = item["message"]
    answer = msg["content"] if "matches" in facts else msg["content"].strip()
    if (
        result["model"] != model
        or item["finish_reason"] != "stop"
        or msg["role"] != "assistant"
        or msg.get("tool_calls")
        or msg.get("function_call")
        or msg.get("refusal")
    ):
        raise ValueError()
    recommendations(answer, facts)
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

    def start(self, reply, lang, version, publish=None, *, inventory=None):
        if not self.model or self.version != version:
            return
        if planning_enabled(self.model) != (inventory is not None):
            return
        facts = project(reply, inventory)
        if (
            not facts
            or not completion_limit(self.model, facts)
            or self.model not in available()
        ):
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
            approved = recommendations(label, facts)
            # A request to review a connection takes precedence over a simple
            # flight recommendation. External labels never relax a constraint.
            if "matches" in facts and facts["connection"] and approved:
                approved = [
                    "connection",
                    *[k for k in approved if k not in ("connection", "first")][:2],
                ]
            actions = QUESTIONS | STEPS
            question = " ".join(
                phrase(lang, *actions[action]) for action in approved
            ) or phrase(lang, "No additional question.", "Keine weitere Frage.")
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
            approved = []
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
        if self.version == version and approved:
            return question
