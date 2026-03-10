from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class ServiceType(str, Enum):
    GMAIL = "gmail"
    GCAL = "gcal"
    DRIVE = "drive"


class ExecutionStep(BaseModel):
    id: str = Field(..., description="Unique step identifier, e.g. 'search_gmail_booking'")
    service: ServiceType
    action: str = Field(..., description="Agent method to call, e.g. 'search_emails'")
    params: dict[str, Any] = Field(default_factory=dict)
    depends_on: list[str] = Field(default_factory=list, description="Step IDs this step depends on")
    description: str = ""


class ClassifiedIntent(BaseModel):
    services: list[ServiceType] = Field(..., description="Services involved")
    intent: str = Field(..., description="High-level intent, e.g. 'cancel_flight'")
    entities: dict[str, Any] = Field(default_factory=dict, description="Extracted entities")
    steps: list[ExecutionStep] = Field(default_factory=list)
    is_ambiguous: bool = False
    clarification_needed: str | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
