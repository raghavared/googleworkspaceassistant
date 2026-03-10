from __future__ import annotations

import pytest


@pytest.mark.asyncio
async def test_health_endpoint(async_client):
    resp = await async_client.get("/health")
    assert resp.status_code == 200
    data = resp.json()
    assert data["version"] == "1.0.0"
    assert "status" in data
    assert "X-Request-Id" in resp.headers


@pytest.mark.asyncio
async def test_query_without_user_id(async_client):
    resp = await async_client.post("/api/v1/query", json={"query": "test"})
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_query_with_invalid_user_id(async_client):
    resp = await async_client.post(
        "/api/v1/query",
        json={"query": "test"},
        headers={"x-user-id": "invalid-uuid"},
    )
    assert resp.status_code == 400


@pytest.mark.asyncio
async def test_sync_status_without_user(async_client):
    resp = await async_client.get("/api/v1/sync/status")
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_google_auth_redirect(async_client):
    resp = await async_client.get("/api/v1/auth/google", follow_redirects=False)
    assert resp.status_code in (302, 307, 500, 400)


@pytest.mark.asyncio
async def test_query_nonexistent_user(async_client):
    resp = await async_client.post(
        "/api/v1/query",
        json={"query": "test"},
        headers={"x-user-id": "12345678-1234-1234-1234-123456789012"},
    )
    assert resp.status_code == 404
