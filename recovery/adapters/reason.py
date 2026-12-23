from typing import Literal

from pydantic import BaseModel, ConfigDict
from pydantic_ai import Agent
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: Literal["route", "bags"]
    target: Literal["Berlin", "Hamburg", "bags"]
    revision: int
    preference: Literal["direct", "before connection, no alternate airport"] = "direct"


class Advice(Request):
    evidence: str


def scripted(messages, info):
    req = Request.model_validate_json(messages[0].parts[0].content)
    return ModelResponse(
        parts=[
            ToolCallPart(
                info.output_tools[0].name,
                dict(**req.model_dump(), evidence="fixture-v1"),
            )
        ]
    )


specialist = Agent(FunctionModel(scripted), output_type=Advice, retries=0)


async def compare(req):
    reply = (await specialist.run(req.model_dump_json())).output
    if (
        reply.model_dump(exclude={"evidence"}) != req.model_dump()
        or reply.evidence != "fixture-v1"
    ):
        raise ValueError()
    return reply
