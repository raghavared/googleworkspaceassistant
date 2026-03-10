from __future__ import annotations

import logging
from datetime import datetime, timezone

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_session
from app.models.gcal_cache import GCalCache
from app.models.gdrive_cache import GDriveCache
from app.models.gmail_cache import GmailCache
from app.models.user import User
from app.schemas.sync import ServiceSyncStatus, SyncStatusResponse, SyncTriggerRequest, SyncTriggerResponse
from app.workers.tasks import sync_user_gcal, sync_user_gdrive, sync_user_gmail

logger = logging.getLogger(__name__)

router = APIRouter()

SERVICE_MODELS = {
    "gmail": GmailCache,
    "gcal": GCalCache,
    "drive": GDriveCache,
}


@router.post("/trigger", response_model=SyncTriggerResponse)
async def trigger_sync(
    body: SyncTriggerRequest = SyncTriggerRequest(),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
):
    task_ids = {}
    uid = str(user.id)

    task_map = {
        "gmail": sync_user_gmail,
        "gcal": sync_user_gcal,
        "drive": sync_user_gdrive,
    }

    for svc in body.services:
        task_fn = task_map.get(svc)
        if task_fn:
            result = task_fn.delay(uid)
            task_ids[svc] = result.id

    return SyncTriggerResponse(message="Sync triggered", task_ids=task_ids)


@router.get("/status", response_model=SyncStatusResponse)
async def sync_status(
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
):
    statuses = []
    for svc_name, model in SERVICE_MODELS.items():
        result = await db.execute(
            select(
                func.max(model.synced_at).label("last_synced"),
                func.count(model.id).label("total"),
            ).where(model.user_id == user.id)
        )
        row = result.one()
        statuses.append(ServiceSyncStatus(
            service=svc_name,
            last_synced_at=row.last_synced,
            items_count=row.total or 0,
            status="synced" if row.last_synced else "never",
        ))

    return SyncStatusResponse(services=statuses)
