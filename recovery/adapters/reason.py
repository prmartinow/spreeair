from typing import Literal

from dbos import DBOS, SetWorkflowID
from pydantic import BaseModel, ConfigDict
from pydantic_ai import Agent
from pydantic_ai.durable_exec.dbos import DBOSDurability
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from domains.spreeair.options import advice


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    goal: Literal["route", "bags"]
    target: Literal["Berlin", "Hamburg", "bags"]
    revision: int
    preference: Literal["direct", "before connection, no alternate airport"] = "direct"


class Advice(Request):
    evidence: str
    choice: str
    conflicts: list[str]


def scripted(messages, info):
    req = Request.model_validate_json(messages[0].parts[0].content)
    return ModelResponse(
        parts=[
            ToolCallPart(
                info.output_tools[0].name,
                dict(**req.model_dump(), evidence="fixture-v1", **advice(req.target)),
            )
        ]
    )


specialist = Agent(
    FunctionModel(scripted),
    name="trip_options",
    output_type=Advice,
    retries=0,
    capabilities=[DBOSDurability()],
)


async def compare(req):
    reply = (await specialist.run(req.model_dump_json())).output
    return checked(req, reply)


def checked(req, reply):
    if (
        reply.model_dump(exclude={"evidence", "choice", "conflicts"})
        != req.model_dump()
        or reply.evidence != "fixture-v1"
        or {"choice": reply.choice, "conflicts": reply.conflicts} != advice(req.target)
    ):
        raise ValueError()
    return reply


@DBOS.workflow()
async def investigate(req):
    return await compare(req)


async def durable(thread, req):
    with SetWorkflowID(f"lookup-{thread}-{req.goal}-{req.revision}"):
        return await investigate(req)
