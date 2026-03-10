from __future__ import annotations

import hashlib
import json
import logging
from typing import Any

import redis.asyncio as aioredis

from app.config import settings

logger = logging.getLogger(__name__)


class RedisClient:
    def __init__(self) -> None:
        self._redis: aioredis.Redis | None = None

    async def initialize(self) -> None:
        self._redis = aioredis.from_url(settings.REDIS_URL, decode_responses=True)
        await self._redis.ping()

    async def close(self) -> None:
        if self._redis:
            await self._redis.aclose()

    @property
    def r(self) -> aioredis.Redis:
        if self._redis is None:
            raise RuntimeError("Redis not initialized – call initialize() first")
        return self._redis

    # ── generic helpers ──────────────────────────────────────────

    async def get_json(self, key: str) -> Any | None:
        raw = await self.r.get(key)
        if raw is None:
            return None
        return json.loads(raw)

    async def set_json(self, key: str, value: Any, ttl: int = 3600) -> None:
        await self.r.set(key, json.dumps(value, default=str), ex=ttl)

    async def delete(self, key: str) -> None:
        await self.r.delete(key)

    # ── intent cache ─────────────────────────────────────────────

    @staticmethod
    def _intent_key(query: str, user_id: str) -> str:
        h = hashlib.sha256(f"{user_id}:{query}".encode()).hexdigest()[:16]
        return f"intent:{h}"

    async def get_cached_intent(self, query: str, user_id: str) -> dict | None:
        return await self.get_json(self._intent_key(query, user_id))

    async def cache_intent(self, query: str, user_id: str, intent: dict, ttl: int = 3600) -> None:
        await self.set_json(self._intent_key(query, user_id), intent, ttl=ttl)

    # ── embedding cache ──────────────────────────────────────────

    @staticmethod
    def _embedding_key(text: str) -> str:
        h = hashlib.sha256(text.encode()).hexdigest()[:16]
        return f"emb:{h}"

    async def get_cached_embedding(self, text: str) -> list[float] | None:
        return await self.get_json(self._embedding_key(text))

    async def cache_embedding(self, text: str, embedding: list[float], ttl: int = 3600) -> None:
        await self.set_json(self._embedding_key(text), embedding, ttl=ttl)

    # ── conversation context (session-scoped + user-level) ───────

    @staticmethod
    def _session_key(session_id: str) -> str:
        return f"session:{session_id}"

    @staticmethod
    def _conv_key(user_id: str) -> str:
        return f"conv_ctx:{user_id}"

    async def push_conversation(self, user_id: str, entry: dict, session_id: str | None = None, max_entries: int = 5) -> None:
        user_key = self._conv_key(user_id)
        await self.r.lpush(user_key, json.dumps(entry, default=str))
        await self.r.ltrim(user_key, 0, max_entries - 1)
        await self.r.expire(user_key, 86400)

        if session_id:
            sess_key = self._session_key(session_id)
            await self.r.lpush(sess_key, json.dumps(entry, default=str))
            await self.r.ltrim(sess_key, 0, max_entries - 1)
            await self.r.expire(sess_key, 86400)

    async def get_conversation_context(self, user_id: str, session_id: str | None = None) -> list[dict]:
        if session_id:
            sess_key = self._session_key(session_id)
            items = await self.r.lrange(sess_key, 0, -1)
            if items:
                return [json.loads(item) for item in items]

        user_key = self._conv_key(user_id)
        items = await self.r.lrange(user_key, 0, -1)
        return [json.loads(item) for item in items]

    # ── rate limiting (sliding window) ───────────────────────────

    async def check_rate_limit(self, user_id: str, limit: int | None = None, window: int = 3600) -> tuple[bool, int]:
        """Returns (allowed, remaining). Uses sorted-set sliding window."""
        import time

        if limit is None:
            limit = settings.RATE_LIMIT_PER_HOUR
        key = f"rl:{user_id}"
        now = time.time()
        pipe = self.r.pipeline()
        pipe.zremrangebyscore(key, 0, now - window)
        pipe.zcard(key)
        pipe.zadd(key, {str(now): now})
        pipe.expire(key, window)
        results = await pipe.execute()
        count = results[1]
        remaining = max(0, limit - count - 1)
        return count < limit, remaining


redis_client = RedisClient()
