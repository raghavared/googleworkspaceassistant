from __future__ import annotations

import json
import logging
import uuid

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_current_user, get_session
from app.api.websocket import manager as ws_manager
from app.core.intent_classifier import classify_intent
from app.core.orchestrator import Orchestrator
from app.core.query_planner import build_execution_plan
from app.core.response_synthesizer import synthesize_response
from app.models.conversation import Conversation
from app.models.user import User
from app.schemas.query import QueryRequest, QueryResponse
from app.services.google_auth import refresh_user_tokens
from app.services.rate_limiter import enforce_rate_limit
from app.services.redis_service import redis_client

logger = logging.getLogger(__name__)

router = APIRouter()


async def _resolve_session(
    conversation_id: uuid.UUID | None,
    user_id: uuid.UUID,
    db: AsyncSession,
) -> tuple[uuid.UUID, list[dict]]:
    """Resolve session_id and load conversation history from DB.

    Returns (session_id, history_entries).
    """
    if not conversation_id:
        return uuid.uuid4(), []

    result = await db.execute(
        select(Conversation).where(Conversation.id == conversation_id, Conversation.user_id == user_id)
    )
    prev_conv = result.scalar_one_or_none()

    if prev_conv is None:
        return uuid.uuid4(), []

    session_id = prev_conv.session_id

    result = await db.execute(
        select(Conversation)
        .where(Conversation.session_id == session_id, Conversation.user_id == user_id)
        .order_by(Conversation.created_at.desc())
        .limit(10)
    )
    session_convs = result.scalars().all()

    history = []
    for conv in reversed(session_convs):
        entry: dict = {
            "query": conv.query,
            "response": (conv.response or "")[:300],
            "intent": conv.intent.get("intent", "") if conv.intent else "",
        }
        if conv.step_results:
            entry["step_results"] = conv.step_results
        history.append(entry)

    return session_id, history


def _serialize_step_results(results: dict) -> dict:
    """Strip embeddings and large fields for storage."""
    serialized = {}
    for step_id, agent_result in results.items():
        if not agent_result.success:
            serialized[step_id] = {"status": "failed", "error": agent_result.error}
            continue
        data = agent_result.data
        if isinstance(data, list):
            serialized[step_id] = {
                "status": "success",
                "items": [
                    {k: v for k, v in item.items() if k not in ("embedding", "similarity_score")}
                    if isinstance(item, dict) else item
                    for item in data[:5]
                ],
            }
        elif isinstance(data, dict):
            serialized[step_id] = {
                "status": "success",
                **{k: v for k, v in data.items() if k not in ("embedding",)},
            }
        else:
            serialized[step_id] = {"status": "success", "data": str(data)[:500]}
    return serialized


@router.post("/query", response_model=QueryResponse)
async def execute_query(
    body: QueryRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_session),
) -> QueryResponse:
    await enforce_rate_limit(user.id)

    session_id, db_history = await _resolve_session(body.conversation_id, user.id, db)

    if db_history:
        conversation_context = db_history
    else:
        conversation_context = await redis_client.get_conversation_context(str(user.id), str(session_id))

    intent = await classify_intent(body.query, user.id, conversation_context)

    if intent.is_ambiguous and intent.clarification_needed:
        conv = Conversation(
            session_id=session_id,
            user_id=user.id,
            query=body.query,
            intent=intent.model_dump(mode="json"),
            response=intent.clarification_needed,
        )
        db.add(conv)
        await db.commit()
        await db.refresh(conv)

        await redis_client.push_conversation(str(user.id), {
            "query": body.query,
            "response": intent.clarification_needed,
            "intent": intent.intent,
        }, session_id=str(session_id))

        return QueryResponse(
            conversation_id=conv.id,
            query=body.query,
            response=intent.clarification_needed,
            is_ambiguous=True,
            clarification_needed=intent.clarification_needed,
        )

    plan = build_execution_plan(intent)
    credentials = await refresh_user_tokens(user, db)

    progress_cb = ws_manager.get_callback(str(user.id))
    orchestrator = Orchestrator(credentials, user.id, db, progress_callback=progress_cb)
    results = await orchestrator.execute(plan)

    response_text, actions_taken, provider_used = await synthesize_response(
        body.query, intent, results
    )

    step_results = _serialize_step_results(results)

    conv = Conversation(
        session_id=session_id,
        user_id=user.id,
        query=body.query,
        intent=intent.model_dump(mode="json"),
        response=response_text,
        actions_taken=[a.model_dump() for a in actions_taken],
        step_results=step_results,
    )
    db.add(conv)
    await db.commit()
    await db.refresh(conv)

    await redis_client.push_conversation(str(user.id), {
        "query": body.query,
        "response": response_text[:300],
        "intent": intent.intent,
        "step_results": step_results,
    }, session_id=str(session_id))

    return QueryResponse(
        conversation_id=conv.id,
        query=body.query,
        response=response_text,
        actions_taken=actions_taken,
        provider_used=provider_used,
    )
