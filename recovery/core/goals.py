"""Domain-independent reducer. Revalidate at publication, even after cancellation."""

from typing import TypedDict


class State(TypedDict, total=False):
    goals: dict
    event: dict
    question: str
    reminded: bool


def reduce(state):
    goals = dict(state.get("goals", {}))
    event = state["event"]
    kind = event["kind"]
    if kind == "question":
        return {"question": event["key"], "reminded": False}
    if kind == "remind":
        return {"reminded": True}
    key = event["key"]
    old = goals.get(key, {})
    if kind == "ask":
        goals[key] = {
            "target": event["target"],
            "revision": old.get("revision", 0) + 1,
            "status": "open",
        }
    elif (
        old
        and old["revision"] == event["revision"]
        and old["status"]
        == {"ready": "open", "sent": "ready", "interrupt": "sent"}[kind]
    ):
        goals[key] = {**old, "status": kind}
    return {"goals": goals}


class Coordinator:
    def __init__(self, backend, thread):
        self.backend = backend
        self.thread = thread

    def apply(self, kind, key="", **data):
        return self.backend.apply(self.thread, dict(kind=kind, key=key, **data))

    def read(self):
        return self.backend.read(self.thread)

    def ask(self, key, target):
        return self.apply("ask", key, target=target)["goals"][key]["revision"]

    def admit(self, key, revision, status, now, expires):
        g = self.read().get("goals", {}).get(key)
        if (
            not g
            or g["revision"] != revision
            or now >= expires
            or g["status"] != status
        ):
            return False
        self.apply({"open": "ready", "ready": "sent"}[status], key, revision=revision)
        return True

    def reminder(self, unexpected):
        s = self.read()
        if unexpected and s.get("question") and not s.get("reminded"):
            self.apply("remind")
            return s["question"]
