from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class SyncTriggerRequest(BaseModel):
    services: list[str] = Field(default=["gmail", "gcal", "drive"], description="Services to sync")


class ServiceSyncStatus(BaseModel):
    service: str
    last_synced_at: datetime | None = None
    items_count: int = 0
    status: str = "idle"


class SyncStatusResponse(BaseModel):
    services: list[ServiceSyncStatus] = Field(default_factory=list)


class SyncTriggerResponse(BaseModel):
    message: str = "Sync triggered"
    task_ids: dict[str, str] = Field(default_factory=dict)
