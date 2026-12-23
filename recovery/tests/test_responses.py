import asyncio
import json

import httpx
import pytest

from adapters.reason import Request
from adapters.responses import investigate


@pytest.mark.parametrize(
    "condition", ["ok", "stale", "wrong", "substitution", "unreachable"]
)
def test_one_structured_read(condition):
    req = Request(
        goal="route",
        target="Hamburg",
        revision=2,
        preference="before connection, no alternate airport",
    )
    calls = []

    def mock(request):
        calls.append(request)
        assert not request.headers.get("authorization")
        body = json.loads(request.content)
        assert not body["store"] and not body.get("tools") and not body.get("stream")
        assert body["text"]["format"]["type"] == "json_schema"
        assert b"direct-rail" in request.content
        if condition == "unreachable":
            return httpx.Response(503, json={"error": "offline"})
        reply = dict(
            **req.model_dump(),
            evidence="fixture-v1",
            choice="nearby" if condition == "wrong" else "direct-rail",
            conflicts=["SPR204"],
        )
        return httpx.Response(
            200,
            json={
                "id": "resp_fake",
                "object": "response",
                "created_at": 1,
                "model": "other" if condition == "substitution" else body["model"],
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "id": "msg_demo",
                        "role": "assistant",
                        "status": "completed",
                        "content": [
                            {
                                "type": "output_text",
                                "text": json.dumps(reply),
                                "annotations": [],
                            }
                        ],
                    }
                ],
            },
        )

    def run():
        return asyncio.run(
            investigate(
                req,
                httpx.MockTransport(mock),
                lambda: not (calls and condition == "stale"),
            )
        )

    if condition == "ok":
        assert run().choice == "direct-rail"
    else:
        from pydantic_ai.exceptions import ModelHTTPError

        with pytest.raises(
            {"unreachable": ModelHTTPError, "wrong": ValueError}.get(
                condition, PermissionError
            )
        ):
            run()
    assert len(calls) == 1
