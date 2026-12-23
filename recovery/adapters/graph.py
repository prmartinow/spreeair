import sqlite3

from langgraph.checkpoint.sqlite import SqliteSaver
from langgraph.graph import START, StateGraph
from langgraph.store.sqlite import SqliteStore

from core.goals import State, reduce


class Graph:
    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        graph = StateGraph(State)
        graph.add_node("update", reduce)
        graph.add_edge(START, "update")
        self.graph = graph.compile(checkpointer=SqliteSaver(self.db))

    def apply(self, thread, event):
        return self.graph.invoke(
            {"event": event}, {"configurable": {"thread_id": thread}}
        )

    def read(self, thread):
        return self.graph.get_state({"configurable": {"thread_id": thread}}).values


class Summaries:
    def __init__(self, path):
        self.db = sqlite3.connect(path, check_same_thread=False)
        self.store = SqliteStore(self.db)
        self.store.setup()
        self.db.commit()

    def read(self, case):
        item = self.store.get(("cases", case), "v1")
        return (
            item.value
            if item
            else {"revision": 0, "goals": {}, "question": "", "history": []}
        )

    def update(self, case, revision, **fields):
        # Serialized by the single application event loop. Never accept arbitrary transcripts.
        if set(fields) - {
            "goals",
            "question",
            "history",
            "operation",
            "constraint",
            "escalation",
        }:
            raise ValueError()
        state = self.read(case)
        if revision != state["revision"]:
            raise ValueError("outdated case")
        self.store.put(
            ("cases", case), "v1", dict(state, **fields, revision=revision + 1)
        )
        self.db.commit()
        return revision + 1
