from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest

from app.core.llm_provider import LLMResponse
from app.schemas.intent import ServiceType


@pytest.mark.asyncio
async def test_classify_single_service_query(mock_redis, mock_llm, sample_user_id):
    intent_json = json.dumps({
        "services": ["gcal"],
        "intent": "check_calendar",
        "entities": {"time_range": "next week"},
        "steps": [
            {
                "id": "step_1",
                "service": "gcal",
                "action": "search_events",
                "params": {"query": "next week events"},
                "depends_on": [],
                "description": "Search calendar for next week",
            }
        ],
        "is_ambiguous": False,
        "clarification_needed": None,
        "confidence": 0.95,
    })

    mock_llm.chat = AsyncMock(return_value=LLMResponse(content=intent_json, provider="mock", model="mock"))

    with patch("app.core.intent_classifier.redis_client", mock_redis):
        from app.core.intent_classifier import classify_intent
        result = await classify_intent("What's on my calendar next week?", sample_user_id, llm=mock_llm)

    assert result.intent == "check_calendar"
    assert ServiceType.GCAL in result.services
    assert len(result.steps) == 1
    assert result.steps[0].action == "search_events"
    assert not result.is_ambiguous


@pytest.mark.asyncio
async def test_classify_multi_service_query(mock_redis, mock_llm, sample_user_id):
    intent_json = json.dumps({
        "services": ["gmail", "gcal"],
        "intent": "cancel_flight",
        "entities": {"airline": "Turkish Airlines"},
        "steps": [
            {"id": "step_1", "service": "gmail", "action": "search_emails", "params": {"query": "Turkish Airlines booking"}, "depends_on": [], "description": "Search Gmail"},
            {"id": "step_2", "service": "gcal", "action": "search_events", "params": {"query": "Turkish Airlines flight"}, "depends_on": [], "description": "Search Calendar"},
            {"id": "step_3", "service": "gmail", "action": "draft_email", "params": {"to": "support@turkishairlines.com", "subject": "Cancel"}, "depends_on": ["step_1", "step_2"], "description": "Draft cancellation"},
        ],
        "is_ambiguous": False,
        "clarification_needed": None,
        "confidence": 0.9,
    })

    mock_llm.chat = AsyncMock(return_value=LLMResponse(content=intent_json, provider="mock", model="mock"))

    with patch("app.core.intent_classifier.redis_client", mock_redis):
        from app.core.intent_classifier import classify_intent
        result = await classify_intent("Cancel my Turkish Airlines flight", sample_user_id, llm=mock_llm)

    assert result.intent == "cancel_flight"
    assert ServiceType.GMAIL in result.services
    assert ServiceType.GCAL in result.services
    assert len(result.steps) == 3
    assert result.steps[2].depends_on == ["step_1", "step_2"]


@pytest.mark.asyncio
async def test_classify_ambiguous_query(mock_redis, mock_llm, sample_user_id):
    intent_json = json.dumps({
        "services": ["gcal"],
        "intent": "move_meeting",
        "entities": {"person": "John"},
        "steps": [],
        "is_ambiguous": True,
        "clarification_needed": "Which John? And which meeting do you want to move?",
        "confidence": 0.3,
    })

    mock_llm.chat = AsyncMock(return_value=LLMResponse(content=intent_json, provider="mock", model="mock"))

    with patch("app.core.intent_classifier.redis_client", mock_redis):
        from app.core.intent_classifier import classify_intent
        result = await classify_intent("Move the meeting with John", sample_user_id, llm=mock_llm)

    assert result.is_ambiguous
    assert result.clarification_needed is not None
    assert "John" in result.clarification_needed


@pytest.mark.asyncio
async def test_classify_with_conversation_context(mock_redis, mock_llm, sample_user_id):
    intent_json = json.dumps({
        "services": ["gmail"],
        "intent": "find_email",
        "entities": {},
        "steps": [{"id": "step_1", "service": "gmail", "action": "search_emails", "params": {"query": "proposal"}, "depends_on": [], "description": "Search for proposal email"}],
        "is_ambiguous": False,
        "clarification_needed": None,
        "confidence": 0.85,
    })

    mock_llm.chat = AsyncMock(return_value=LLMResponse(content=intent_json, provider="mock", model="mock"))

    context = [{"query": "Find emails about proposals", "response": "Found 3 emails", "intent": "find_email"}]

    with patch("app.core.intent_classifier.redis_client", mock_redis):
        from app.core.intent_classifier import classify_intent
        result = await classify_intent("That email about the proposal", sample_user_id, context, llm=mock_llm)

    assert result.intent == "find_email"
    assert mock_llm.chat.call_count == 1
    call_messages = mock_llm.chat.call_args[0][0]
    user_msgs = [msg["content"].lower() for msg in call_messages if msg["role"] == "user"]
    assert any("conversation" in m or "history" in m or "context" in m for m in user_msgs)
