from __future__ import annotations

import uuid

from fastapi import HTTPException, status

from app.services.redis_service import redis_client


async def enforce_rate_limit(user_id: uuid.UUID) -> None:
    allowed, remaining = await redis_client.check_rate_limit(str(user_id))
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=f"Rate limit exceeded. Try again later. Remaining: {remaining}",
        )
