from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Query, status
from fastapi.responses import RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.services.google_auth import exchange_code, get_authorization_url

logger = logging.getLogger(__name__)

router = APIRouter()


@router.get("/google")
async def google_auth_redirect():
    url, state = get_authorization_url()
    return RedirectResponse(url=url)


@router.get("/google/callback")
async def google_auth_callback(
    code: str = Query(...),
    state: str = Query(...),
    db: AsyncSession = Depends(get_session),
):
    try:
        user = await exchange_code(code, state, db)
    except Exception as exc:
        logger.exception("OAuth callback failed")
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=f"OAuth error: {exc}")

    return {
        "message": "Authentication successful",
        "user_id": str(user.id),
        "email": user.email,
    }
