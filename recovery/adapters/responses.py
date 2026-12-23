"""One private structured reasoning operation on a mock network boundary."""

import asyncio
import json
from dataclasses import asdict

import httpx
from openai import AsyncOpenAI
from pydantic_ai import Agent, NativeOutput, UsageLimits
from pydantic_ai.models.openai import OpenAIResponsesModel
from pydantic_ai.providers.openai import OpenAIProvider

from adapters.reason import Advice, Request, checked
from domains.spreeair.options import CONNECTION, OPTIONS


async def investigate(req: Request, transport, current):
    if not isinstance(transport, httpx.MockTransport) or not current():
        raise PermissionError()
    model_id = "offline-comparison"
    payload = {"request": req.model_dump(), "evidence": "fixture-v1"}
    if req.target == "Hamburg":
        payload.update(options=[asdict(o) for o in OPTIONS], connection=CONNECTION)

    async def once(request):
        if (
            request.method != "POST"
            or request.url.path != "/bifrost/openai/spreeair/v1/responses"
            or not current()
        ):
            raise PermissionError()
        request.headers.pop("authorization", None)

    async with httpx.AsyncClient(
        transport=transport,
        trust_env=False,
        follow_redirects=False,
        event_hooks={"request": [once]},
    ) as client:
        sdk = AsyncOpenAI(
            api_key="offline",
            base_url="https://gateway.invalid/bifrost/openai/spreeair/v1",
            http_client=client,
            max_retries=0,
        )
        model = OpenAIResponsesModel(
            model_id, provider=OpenAIProvider(openai_client=sdk)
        )
        agent = Agent(
            model,
            output_type=NativeOutput(Advice, strict=True),
            retries=0,
            instructions="Echo request and evidence. Choose the cheapest in-stock exact destination arriving before the connection, list missed exact matches in conflicts. Without options return target as choice with no conflicts.",
            model_settings={"openai_store": False, "max_tokens": 512},
        )
        async with asyncio.timeout(6):
            result = await agent.run(
                json.dumps(payload), usage_limits=UsageLimits(request_limit=1)
            )
        if not current() or result.response.model_name != model_id:
            raise PermissionError()
        return checked(req, result.output)
