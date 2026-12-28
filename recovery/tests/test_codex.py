"""Offline wire comparison only. Never load a CLI identity or contact a provider."""

import asyncio
import json
from typing import Literal

import httpx
import pytest
from app import adviser
from openai import AsyncOpenAI
from pydantic import BaseModel, ConfigDict
from pydantic_ai import Agent, NativeOutput, UsageLimits
from pydantic_ai.exceptions import ModelHTTPError, UnexpectedModelBehavior
from pydantic_ai.models.openai_codex import OpenAICodexModel
from pydantic_ai.providers.openai_codex import OpenAICodexProvider


class Question(BaseModel):
    model_config = ConfigDict(extra="forbid")
    choice: Literal["baggage", "timing", "day", "none"]


@pytest.mark.parametrize("case", ["ok", "extra", "action", "busy", "stream", "cancel"])
def test_codex_question(case):
    facts = adviser.project(
        {
            "state": "context",
            "held": False,
            "stranded": True,
            "goals": {"day": "today", "before": "12:30", "bags": True},
            "resume": "private-marker",
        }
    )
    calls = []
    started = asyncio.Event()

    async def mock(request):
        calls.append(request)
        body = json.loads(request.content)
        assert request.url.host == "offline.invalid"
        assert body["model"] == adviser.LUNA and body["reasoning"]["effort"] == "high"
        assert not body.get("tools") and body["store"] is False
        assert body["stream"] is True
        # Codex strips the requested ceiling. Reassess admission if this changes.
        assert "max_output_tokens" not in body and "max_tokens" not in body
        fmt = body["text"]["format"]
        assert fmt["strict"] and fmt["schema"]["additionalProperties"] is False
        assert (
            b"private-marker" not in request.content and b"12:30" not in request.content
        )
        assert b"baggage" in request.content
        if case == "cancel":
            started.set()
            await asyncio.Event().wait()
        if case in ("busy", "stream"):
            return httpx.Response(429, json={"error": "capacity"})
        answer = {"choice": "book" if case == "action" else "timing"}
        if case == "extra":
            answer["authorize"] = True
        response = {
            "id": "resp_fixture",
            "object": "response",
            "created_at": 1,
            "model": adviser.LUNA,
            "status": "completed",
            "output": [
                {
                    "type": "message",
                    "id": "msg_fixture",
                    "role": "assistant",
                    "status": "completed",
                    "content": [
                        {
                            "type": "output_text",
                            "text": json.dumps(answer),
                            "annotations": [],
                        }
                    ],
                }
            ],
        }
        item = response["output"][0]
        events = [
            {
                "type": "response.created",
                "response": {**response, "status": "in_progress", "output": []},
            },
            {
                "type": "response.output_item.added",
                "output_index": 0,
                "item": {**item, "content": []},
            },
            {
                "type": "response.output_text.delta",
                "output_index": 0,
                "content_index": 0,
                "item_id": item["id"],
                "delta": json.dumps(answer),
            },
            {"type": "response.output_item.done", "output_index": 0, "item": item},
            {"type": "response.completed", "response": response},
        ]
        data = "".join(
            f"data: {json.dumps(dict(event, sequence_number=i))}\n\n"
            for i, event in enumerate(events)
        )
        return httpx.Response(
            200, headers={"Content-Type": "text/event-stream"}, text=data
        )

    async def run():
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(mock), trust_env=False
        ) as client:
            sdk = AsyncOpenAI(
                api_key="offline",
                base_url="https://offline.invalid/v1",
                max_retries=0,
                http_client=client,
            )
            model = OpenAICodexModel(
                adviser.LUNA, provider=OpenAICodexProvider(openai_client=sdk)
            )
            agent = Agent(
                model,
                output_type=NativeOutput(Question, strict=True),
                retries=0,
                instructions=adviser.PROMPT,
                model_settings={
                    "openai_store": False,
                    "openai_reasoning_effort": "high",
                    "max_tokens": 96,
                },
            )
            prompt = json.dumps(facts)
            limits = UsageLimits(request_limit=1)
            if case in ("stream", "cancel"):

                async def stream():
                    async with agent.run_stream(prompt, usage_limits=limits) as result:
                        await result.get_output()

                if case == "stream":
                    with pytest.raises(ModelHTTPError):
                        await stream()
                else:
                    async with asyncio.timeout(3):
                        task = asyncio.create_task(stream())
                        await started.wait()
                        task.cancel()
                        with pytest.raises(asyncio.CancelledError):
                            await task
            elif case == "ok":
                result = await agent.run(prompt, usage_limits=limits)
                assert result.response.model_name == adviser.LUNA
                assert adviser.recommendations(result.output.choice, facts) == [
                    "timing"
                ]
            else:
                with pytest.raises(
                    ModelHTTPError if case == "busy" else UnexpectedModelBehavior
                ):
                    await agent.run(prompt, usage_limits=limits)

    asyncio.run(run())
    assert len(calls) == 1
