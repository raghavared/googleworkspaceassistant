from __future__ import annotations

import asyncio
import logging
import uuid

from app.workers.celery_app import celery_app

logger = logging.getLogger(__name__)


def _run_async(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _sync_service(user_id_str: str, service: str) -> int:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.agents.drive_agent import DriveAgent
    from app.agents.gcal_agent import GCalAgent
    from app.agents.gmail_agent import GmailAgent
    from app.database import async_session_factory
    from app.models.user import User
    from app.services.google_auth import get_user_by_id, refresh_user_tokens

    user_id = uuid.UUID(user_id_str)

    async with async_session_factory() as db:
        user = await get_user_by_id(user_id, db)
        if user is None:
            logger.error("User %s not found for sync", user_id_str)
            return 0

        creds = await refresh_user_tokens(user, db)

        agent_map = {
            "gmail": GmailAgent,
            "gcal": GCalAgent,
            "drive": DriveAgent,
        }

        agent_cls = agent_map.get(service)
        if agent_cls is None:
            logger.error("Unknown service: %s", service)
            return 0

        agent = agent_cls(creds, user_id, db)
        count = await agent.sync()
        return count


@celery_app.task(name="app.workers.tasks.sync_user_gmail", bind=True, max_retries=3)
def sync_user_gmail(self, user_id: str) -> dict:
    try:
        count = _run_async(_sync_service(user_id, "gmail"))
        return {"service": "gmail", "user_id": user_id, "synced": count}
    except Exception as exc:
        logger.exception("Gmail sync failed for %s", user_id)
        self.retry(exc=exc, countdown=60)


@celery_app.task(name="app.workers.tasks.sync_user_gcal", bind=True, max_retries=3)
def sync_user_gcal(self, user_id: str) -> dict:
    try:
        count = _run_async(_sync_service(user_id, "gcal"))
        return {"service": "gcal", "user_id": user_id, "synced": count}
    except Exception as exc:
        logger.exception("GCal sync failed for %s", user_id)
        self.retry(exc=exc, countdown=60)


@celery_app.task(name="app.workers.tasks.sync_user_gdrive", bind=True, max_retries=3)
def sync_user_gdrive(self, user_id: str) -> dict:
    try:
        count = _run_async(_sync_service(user_id, "drive"))
        return {"service": "drive", "user_id": user_id, "synced": count}
    except Exception as exc:
        logger.exception("Drive sync failed for %s", user_id)
        self.retry(exc=exc, countdown=60)


@celery_app.task(name="app.workers.tasks.sync_all_users")
def sync_all_users() -> dict:
    async def _sync_all():
        from sqlalchemy import select

        from app.database import async_session_factory
        from app.models.user import User

        async with async_session_factory() as db:
            result = await db.execute(select(User).where(User.google_refresh_token.isnot(None)))
            users = result.scalars().all()

        total = 0
        for user in users:
            uid = str(user.id)
            sync_user_gmail.delay(uid)
            sync_user_gcal.delay(uid)
            sync_user_gdrive.delay(uid)
            total += 1

        return total

    count = _run_async(_sync_all())
    return {"users_queued": count}
