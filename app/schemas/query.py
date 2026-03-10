from __future__ import annotations

import uuid
from typing import Any

from pydantic import BaseModel, Field


class QueryRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000, description="Natural language query")
    conversation_id: uuid.UUID | None = Field(default=None, description="Continue existing conversation")


class ActionTaken(BaseModel):
    service: str
    action: str
    status: str = "success"
    details: dict[str, Any] = Field(default_factory=dict)


class QueryResponse(BaseModel):
    conversation_id: uuid.UUID
    query: str
    response: str
    actions_taken: list[ActionTaken] = Field(default_factory=list)
    is_ambiguous: bool = False
    clarification_needed: str | None = None
    provider_used: str = "openai"
