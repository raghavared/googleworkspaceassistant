from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.core.llm_provider import FallbackLLMProvider, LLMResponse


class MockRedisClient:
    """In-memory mock that fully replaces RedisClient for tests."""

    def __init__(self):
        self._store: dict[str, str] = {}
        self._lists: dict[str, list] = {}
        self._zsets: dict[str, dict] = {}

    async def initialize(self):
        pass

    async def close(self):
        pass

    @property
    def r(self):
        return self

    # Fake Redis primitives used by RedisClient methods
    async def get(self, key):
        return self._store.get(key)

    async def set(self, key, value, ex=None):
        self._store[key] = value

    async def delete(self, key):
        self._store.pop(key, None)

    async def lpush(self, key, *values):
        if key not in self._lists:
            self._lists[key] = []
        for v in values:
            self._lists[key].insert(0, v)

    async def ltrim(self, key, start, stop):
        if key in self._lists:
            self._lists[key] = self._lists[key][start : stop + 1]

    async def lrange(self, key, start, stop):
        lst = self._lists.get(key, [])
        if stop == -1:
            return lst[start:]
        return lst[start : stop + 1]

    async def expire(self, key, ttl):
        pass

    async def ping(self):
        return True

    def pipeline(self):
        return MockPipeline(self)

    # RedisClient high-level methods (replicated from service)
    import hashlib, json

    async def get_json(self, key):
        import json
        raw = self._store.get(key)
        if raw is None:
            return None
        return json.loads(raw)

    async def set_json(self, key, value, ttl=3600):
        import json
        self._store[key] = json.dumps(value, default=str)

    async def get_cached_intent(self, query, user_id):
        import hashlib
        h = hashlib.sha256(f"{user_id}:{query}".encode()).hexdigest()[:16]
        return await self.get_json(f"intent:{h}")

    async def cache_intent(self, query, user_id, intent, ttl=3600):
        import hashlib
        h = hashlib.sha256(f"{user_id}:{query}".encode()).hexdigest()[:16]
        await self.set_json(f"intent:{h}", intent, ttl=ttl)

    async def get_cached_embedding(self, text):
        import hashlib
        h = hashlib.sha256(text.encode()).hexdigest()[:16]
        return await self.get_json(f"emb:{h}")

    async def cache_embedding(self, text, embedding, ttl=3600):
        import hashlib
        h = hashlib.sha256(text.encode()).hexdigest()[:16]
        await self.set_json(f"emb:{h}", embedding, ttl=ttl)

    async def push_conversation(self, user_id, entry, max_entries=5):
        import json
        key = f"conv_ctx:{user_id}"
        await self.lpush(key, json.dumps(entry, default=str))
        await self.ltrim(key, 0, max_entries - 1)

    async def get_conversation_context(self, user_id):
        import json
        key = f"conv_ctx:{user_id}"
        items = await self.lrange(key, 0, -1)
        return [json.loads(item) for item in items]

    async def check_rate_limit(self, user_id, limit=None, window=3600):
        return True, 99

    async def aclose(self):
        pass


class MockPipeline:
    def __init__(self, redis):
        self._redis = redis
        self._ops = []

    def zremrangebyscore(self, key, min_score, max_score):
        self._ops.append(("zremrangebyscore", key, min_score, max_score))
        return self

    def zcard(self, key):
        self._ops.append(("zcard", key))
        return self

    def zadd(self, key, mapping):
        self._ops.append(("zadd", key, mapping))
        return self

    def expire(self, key, ttl):
        self._ops.append(("expire", key, ttl))
        return self

    async def execute(self):
        results = []
        for op in self._ops:
            if op[0] == "zremrangebyscore":
                results.append(0)
            elif op[0] == "zcard":
                results.append(0)
            elif op[0] == "zadd":
                results.append(1)
            elif op[0] == "expire":
                results.append(True)
        return results


@pytest.fixture
def mock_redis():
    mock = MockRedisClient()
    with patch("app.services.redis_service.redis_client", mock):
        yield mock


@pytest.fixture
def mock_llm():
    provider = MagicMock(spec=FallbackLLMProvider)
    provider.name = "mock"

    async def mock_chat(messages, *, response_format=None, temperature=0.0):
        return LLMResponse(content='{"test": true}', provider="mock", model="mock-model")

    async def mock_embed(texts):
        return [[0.1] * 1536 for _ in texts]

    provider.chat = AsyncMock(side_effect=mock_chat)
    provider.embed = AsyncMock(side_effect=mock_embed)
    return provider


@pytest.fixture
def sample_user_id():
    return uuid.UUID("12345678-1234-1234-1234-123456789012")


@pytest_asyncio.fixture
async def async_client(mock_redis):
    with patch("app.services.redis_service.redis_client", mock_redis):
        from app.main import app
        transport = ASGITransport(app=app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
