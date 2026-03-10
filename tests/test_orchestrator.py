from __future__ import annotations

import asyncio
import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.agents.base import AgentResult
from app.core.orchestrator import Orchestrator
from app.core.query_planner import ExecutionPlan
from app.schemas.intent import ExecutionStep, ServiceType


def _mock_agent(service: str, results: dict[str, AgentResult] | None = None):
    agent = MagicMock()
    agent.service_name = service
    default_result = AgentResult(success=True, data={"mock": True}, action="test", service=service)

    async def mock_run(action, params, context=None):
        if results and action in results:
            return results[action]
        return default_result

    agent.run = AsyncMock(side_effect=mock_run)
    return agent


@pytest.mark.asyncio
async def test_execute_empty_plan():
    orch = Orchestrator.__new__(Orchestrator)
    orch._agents = {}
    orch._results = {}
    orch.progress_callback = None

    plan = ExecutionPlan(steps=[])
    results = await orch.execute(plan)
    assert results == {}


@pytest.mark.asyncio
async def test_execute_single_step():
    user_id = uuid.uuid4()
    mock_gmail = _mock_agent("gmail")

    orch = Orchestrator.__new__(Orchestrator)
    orch.user_id = user_id
    orch.db = MagicMock()
    orch._agents = {ServiceType.GMAIL: mock_gmail}
    orch._results = {}
    orch.progress_callback = None

    step = ExecutionStep(id="s1", service=ServiceType.GMAIL, action="search_emails", params={"query": "test"})
    plan = ExecutionPlan(steps=[step])
    results = await orch.execute(plan)

    assert "s1" in results
    assert results["s1"].success


@pytest.mark.asyncio
async def test_execute_parallel_steps():
    user_id = uuid.uuid4()
    mock_gmail = _mock_agent("gmail")
    mock_gcal = _mock_agent("gcal")

    orch = Orchestrator.__new__(Orchestrator)
    orch.user_id = user_id
    orch.db = MagicMock()
    orch._agents = {ServiceType.GMAIL: mock_gmail, ServiceType.GCAL: mock_gcal}
    orch._results = {}
    orch.progress_callback = None

    steps = [
        ExecutionStep(id="s1", service=ServiceType.GMAIL, action="search_emails", params={}),
        ExecutionStep(id="s2", service=ServiceType.GCAL, action="search_events", params={}),
    ]
    plan = ExecutionPlan(steps=steps)
    results = await orch.execute(plan)

    assert len(results) == 2
    assert results["s1"].success
    assert results["s2"].success


@pytest.mark.asyncio
async def test_execute_with_dependency_passes_context():
    user_id = uuid.uuid4()

    search_result = AgentResult(success=True, data=[{"email_id": "123", "subject": "Booking"}], action="search_emails", service="gmail")

    mock_gmail = _mock_agent("gmail", {"search_emails": search_result})

    orch = Orchestrator.__new__(Orchestrator)
    orch.user_id = user_id
    orch.db = MagicMock()
    orch._agents = {ServiceType.GMAIL: mock_gmail}
    orch._results = {}
    orch.progress_callback = None

    steps = [
        ExecutionStep(id="s1", service=ServiceType.GMAIL, action="search_emails", params={"query": "booking"}),
        ExecutionStep(id="s2", service=ServiceType.GMAIL, action="draft_email", params={"to": "test@test.com"}, depends_on=["s1"]),
    ]
    plan = ExecutionPlan(steps=steps)
    results = await orch.execute(plan)

    assert results["s1"].success
    assert results["s2"].success
    s2_call = mock_gmail.run.call_args_list[1]
    # run(action, params, context) – context is the 3rd positional arg
    call_args = s2_call[0]
    call_kwargs = s2_call[1] if len(s2_call) > 1 else {}
    context_passed = call_args[2] if len(call_args) > 2 else call_kwargs.get("context")
    assert context_passed is not None


@pytest.mark.asyncio
async def test_partial_failure():
    user_id = uuid.uuid4()
    fail_result = AgentResult(success=False, error="API error", action="search_events", service="gcal")
    mock_gmail = _mock_agent("gmail")
    mock_gcal = _mock_agent("gcal", {"search_events": fail_result})

    orch = Orchestrator.__new__(Orchestrator)
    orch.user_id = user_id
    orch.db = MagicMock()
    orch._agents = {ServiceType.GMAIL: mock_gmail, ServiceType.GCAL: mock_gcal}
    orch._results = {}
    orch.progress_callback = None

    steps = [
        ExecutionStep(id="s1", service=ServiceType.GMAIL, action="search_emails", params={}),
        ExecutionStep(id="s2", service=ServiceType.GCAL, action="search_events", params={}),
    ]
    plan = ExecutionPlan(steps=steps)
    results = await orch.execute(plan)

    assert results["s1"].success
    assert not results["s2"].success
    assert results["s2"].error == "API error"


@pytest.mark.asyncio
async def test_progress_callback_called():
    user_id = uuid.uuid4()
    mock_gmail = _mock_agent("gmail")
    callback = AsyncMock()

    orch = Orchestrator.__new__(Orchestrator)
    orch.user_id = user_id
    orch.db = MagicMock()
    orch._agents = {ServiceType.GMAIL: mock_gmail}
    orch._results = {}
    orch.progress_callback = callback

    step = ExecutionStep(id="s1", service=ServiceType.GMAIL, action="search_emails", params={})
    plan = ExecutionPlan(steps=[step])
    await orch.execute(plan)

    assert callback.call_count >= 3  # layer_start, step_start, step_complete, layer_complete
