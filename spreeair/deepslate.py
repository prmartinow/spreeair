"""Opt-in hosted tool for a simulated call. Model text cannot authorize a booking."""

import os
from collections.abc import Callable
from hashlib import sha256
from secrets import compare_digest
from typing import Literal
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from pydantic import BaseModel, ConfigDict, Field


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    utterance: str = Field(strict=True, min_length=1, max_length=1000)


class Transport(BaseModel):
    type: Literal["sip", "websocket"]


class ToolRequest(BaseModel):
    type: Literal["tool_webhook"]
    name: Literal["spreeair_turn"]
    callId: UUID
    sessionId: str = Field(max_length=256, pattern=r"\S")
    transport: Transport
    parameters: Parameters


def install(app: FastAPI, handle: Callable[[str, str], dict]) -> None:
    """Pass an isolated rehearsal handler that rejects model-provided consent."""
    secret = os.environ.get("SPREEAIR_WEBHOOK_SECRET", "").strip()
    if not secret:
        return

    def authenticate(auth: HTTPAuthorizationCredentials | None = Depends(HTTPBearer(auto_error=False))):
        if not auth or not compare_digest(auth.credentials.encode(), secret.encode()):
            raise HTTPException(401, "Unauthorized", headers={"WWW-Authenticate": "Bearer"})

    @app.post(
        "/integrations/deepslate",
        dependencies=[Depends(authenticate)],
        response_class=PlainTextResponse,
        include_in_schema=False,
    )
    def turn(request: ToolRequest) -> str:
        identity = f"{request.callId}/{request.sessionId}"
        call_key = "deepslate:" + sha256(identity.encode()).hexdigest()
        return handle(call_key, request.parameters.utterance)["reply"]
