from __future__ import annotations

import logging
import uuid
from datetime import datetime
from typing import Any

from pgvector.sqlalchemy import Vector
from sqlalchemy import and_, cast, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.llm_provider import FallbackLLMProvider, get_llm_provider
from app.models.gcal_cache import GCalCache
from app.models.gdrive_cache import GDriveCache
from app.models.gmail_cache import GmailCache
from app.services.redis_service import redis_client

logger = logging.getLogger(__name__)

TABLE_MAP = {
    "gmail": GmailCache,
    "gcal": GCalCache,
    "drive": GDriveCache,
}


class EmbeddingService:
    def __init__(self, llm: FallbackLLMProvider | None = None) -> None:
        self._llm = llm or get_llm_provider()

    async def embed_text(self, text: str) -> list[float]:
        cached = await redis_client.get_cached_embedding(text)
        if cached is not None:
            return cached
        embeddings = await self._llm.embed([text])
        vec = embeddings[0]
        await redis_client.cache_embedding(text, vec)
        return vec

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        results: list[list[float] | None] = [None] * len(texts)
        uncached_indices: list[int] = []
        uncached_texts: list[str] = []

        for i, t in enumerate(texts):
            cached = await redis_client.get_cached_embedding(t)
            if cached is not None:
                results[i] = cached
            else:
                uncached_indices.append(i)
                uncached_texts.append(t)

        if uncached_texts:
            batch_size = 512
            for start in range(0, len(uncached_texts), batch_size):
                batch = uncached_texts[start : start + batch_size]
                vecs = await self._llm.embed(batch)
                for j, vec in enumerate(vecs):
                    idx = uncached_indices[start + j]
                    results[idx] = vec
                    await redis_client.cache_embedding(batch[j], vec)

        return results  # type: ignore[return-value]

    async def semantic_search(
        self,
        query: str,
        service: str,
        user_id: uuid.UUID,
        db: AsyncSession,
        *,
        top_k: int = 5,
        filters: dict[str, Any] | None = None,
    ) -> list[dict[str, Any]]:
        model = TABLE_MAP.get(service)
        if model is None:
            raise ValueError(f"Unknown service: {service}")

        query_vec = await self.embed_text(query)

        conditions = [model.user_id == user_id, model.embedding.isnot(None)]

        if filters:
            conditions.extend(_build_filters(model, filters))

        query_vector_literal = str(query_vec)
        stmt = (
            select(
                model,
                model.embedding.cosine_distance(cast(text(f"'{query_vector_literal}'"), Vector(1536))).label("distance"),
            )
            .where(and_(*conditions))
            .order_by(text("distance"))
            .limit(top_k)
        )

        result = await db.execute(stmt)
        rows = result.all()

        items = []
        for row_obj, distance in rows:
            item = _row_to_dict(row_obj, service)
            item["similarity_score"] = 1.0 - distance
            items.append(item)

        return items


def _build_filters(model: type, filters: dict[str, Any]) -> list:
    conditions = []
    if "sender" in filters and hasattr(model, "sender"):
        conditions.append(model.sender.ilike(f"%{filters['sender']}%"))
    if "date_from" in filters:
        date_col = getattr(model, "received_at", None) or getattr(model, "start_time", None) or getattr(model, "modified_at", None)
        if date_col is not None:
            conditions.append(date_col >= filters["date_from"])
    if "date_to" in filters:
        date_col = getattr(model, "received_at", None) or getattr(model, "start_time", None) or getattr(model, "modified_at", None)
        if date_col is not None:
            conditions.append(date_col <= filters["date_to"])
    if "attendee" in filters and hasattr(model, "attendees"):
        conditions.append(model.attendees.contains([{"email": filters["attendee"]}]))
    if "mime_type" in filters and hasattr(model, "mime_type"):
        conditions.append(model.mime_type == filters["mime_type"])
    return conditions


def _row_to_dict(row: Any, service: str) -> dict[str, Any]:
    base = {"service": service, "id": str(row.id)}
    if service == "gmail":
        base.update({
            "email_id": row.email_id,
            "sender": row.sender,
            "recipient": row.recipient,
            "subject": row.subject,
            "body_preview": row.body_preview,
            "labels": row.labels,
            "received_at": row.received_at.isoformat() if row.received_at else None,
        })
    elif service == "gcal":
        base.update({
            "event_id": row.event_id,
            "title": row.title,
            "description": row.description,
            "location": row.location,
            "start_time": row.start_time.isoformat() if row.start_time else None,
            "end_time": row.end_time.isoformat() if row.end_time else None,
            "attendees": row.attendees,
        })
    elif service == "drive":
        base.update({
            "file_id": row.file_id,
            "name": row.name,
            "mime_type": row.mime_type,
            "content_preview": row.content_preview,
            "web_view_link": row.web_view_link,
            "modified_at": row.modified_at.isoformat() if row.modified_at else None,
        })
    return base
