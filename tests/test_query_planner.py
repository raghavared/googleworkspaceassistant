from __future__ import annotations

import pytest

from app.core.query_planner import ExecutionPlan, build_execution_plan
from app.schemas.intent import ClassifiedIntent, ExecutionStep, ServiceType


def _make_intent(steps: list[ExecutionStep]) -> ClassifiedIntent:
    services = list({s.service for s in steps})
    return ClassifiedIntent(services=services, intent="test", steps=steps)


def test_empty_plan():
    intent = ClassifiedIntent(services=[], intent="empty", steps=[])
    plan = build_execution_plan(intent)
    assert plan.layers == []
    assert plan.steps == []


def test_single_step_plan():
    step = ExecutionStep(id="s1", service=ServiceType.GMAIL, action="search_emails", params={"query": "test"})
    plan = build_execution_plan(_make_intent([step]))
    assert len(plan.layers) == 1
    assert len(plan.layers[0]) == 1
    assert plan.layers[0][0].id == "s1"


def test_parallel_steps():
    steps = [
        ExecutionStep(id="s1", service=ServiceType.GMAIL, action="search_emails", params={"query": "booking"}),
        ExecutionStep(id="s2", service=ServiceType.GCAL, action="search_events", params={"query": "flight"}),
    ]
    plan = build_execution_plan(_make_intent(steps))
    assert len(plan.layers) == 1
    assert len(plan.layers[0]) == 2


def test_sequential_dependency():
    steps = [
        ExecutionStep(id="s1", service=ServiceType.GMAIL, action="search_emails", params={"query": "booking"}),
        ExecutionStep(id="s2", service=ServiceType.GMAIL, action="draft_email", params={"to": "test@test.com"}, depends_on=["s1"]),
    ]
    plan = build_execution_plan(_make_intent(steps))
    assert len(plan.layers) == 2
    assert plan.layers[0][0].id == "s1"
    assert plan.layers[1][0].id == "s2"


def test_diamond_dependency():
    steps = [
        ExecutionStep(id="s1", service=ServiceType.GMAIL, action="search_emails", params={"query": "booking"}),
        ExecutionStep(id="s2", service=ServiceType.GCAL, action="search_events", params={"query": "flight"}),
        ExecutionStep(id="s3", service=ServiceType.GMAIL, action="draft_email", params={}, depends_on=["s1", "s2"]),
    ]
    plan = build_execution_plan(_make_intent(steps))
    assert len(plan.layers) == 2
    layer_0_ids = {s.id for s in plan.layers[0]}
    assert layer_0_ids == {"s1", "s2"}
    assert plan.layers[1][0].id == "s3"


def test_three_layer_chain():
    steps = [
        ExecutionStep(id="s1", service=ServiceType.GMAIL, action="search_emails", params={}),
        ExecutionStep(id="s2", service=ServiceType.GMAIL, action="get_email", params={}, depends_on=["s1"]),
        ExecutionStep(id="s3", service=ServiceType.GMAIL, action="draft_email", params={}, depends_on=["s2"]),
    ]
    plan = build_execution_plan(_make_intent(steps))
    assert len(plan.layers) == 3


def test_invalid_dependency_removed():
    steps = [
        ExecutionStep(id="s1", service=ServiceType.GMAIL, action="search_emails", params={}, depends_on=["nonexistent"]),
    ]
    plan = build_execution_plan(_make_intent(steps))
    assert len(plan.layers) == 1
    assert plan.steps[0].depends_on == []


def test_step_map():
    steps = [
        ExecutionStep(id="s1", service=ServiceType.GMAIL, action="search_emails", params={}),
        ExecutionStep(id="s2", service=ServiceType.GCAL, action="search_events", params={}),
    ]
    plan = build_execution_plan(_make_intent(steps))
    assert "s1" in plan.step_map
    assert "s2" in plan.step_map
    assert plan.step_map["s1"].service == ServiceType.GMAIL
