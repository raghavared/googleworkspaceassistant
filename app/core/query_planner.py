from __future__ import annotations

import logging
from collections import defaultdict, deque
from dataclasses import dataclass, field
from typing import Any

from app.schemas.intent import ClassifiedIntent, ExecutionStep

logger = logging.getLogger(__name__)


@dataclass
class ExecutionPlan:
    """DAG of execution steps, grouped into layers for parallel execution."""

    steps: list[ExecutionStep]
    layers: list[list[ExecutionStep]] = field(default_factory=list)
    step_map: dict[str, ExecutionStep] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.step_map = {s.id: s for s in self.steps}
        self.layers = self._topological_layers()

    def _topological_layers(self) -> list[list[ExecutionStep]]:
        if not self.steps:
            return []

        in_degree: dict[str, int] = {s.id: 0 for s in self.steps}
        dependents: dict[str, list[str]] = defaultdict(list)

        for step in self.steps:
            for dep in step.depends_on:
                if dep in in_degree:
                    in_degree[step.id] += 1
                    dependents[dep].append(step.id)

        queue = deque([sid for sid, deg in in_degree.items() if deg == 0])
        layers: list[list[ExecutionStep]] = []

        while queue:
            layer_ids = list(queue)
            queue.clear()
            layer = [self.step_map[sid] for sid in layer_ids]
            layers.append(layer)

            for sid in layer_ids:
                for dep_id in dependents[sid]:
                    in_degree[dep_id] -= 1
                    if in_degree[dep_id] == 0:
                        queue.append(dep_id)

        scheduled_count = sum(len(layer) for layer in layers)
        if scheduled_count < len(self.steps):
            logger.warning("Cycle detected in execution DAG – %d steps unscheduled", len(self.steps) - scheduled_count)
            unscheduled = [s for s in self.steps if s.id not in {s2.id for layer in layers for s2 in layer}]
            layers.append(unscheduled)

        return layers


def build_execution_plan(intent: ClassifiedIntent) -> ExecutionPlan:
    """Convert a classified intent into an execution plan with topological layers."""
    if not intent.steps:
        logger.info("Intent '%s' has no steps – nothing to execute", intent.intent)
        return ExecutionPlan(steps=[])

    _validate_dependencies(intent.steps)

    plan = ExecutionPlan(steps=intent.steps)

    logger.info(
        "Built execution plan for '%s': %d steps in %d layers",
        intent.intent,
        len(plan.steps),
        len(plan.layers),
    )
    for i, layer in enumerate(plan.layers):
        logger.debug("  Layer %d: %s", i, [s.id for s in layer])

    return plan


def _validate_dependencies(steps: list[ExecutionStep]) -> None:
    step_ids = {s.id for s in steps}
    for step in steps:
        invalid = [d for d in step.depends_on if d not in step_ids]
        if invalid:
            logger.warning("Step '%s' depends on unknown steps: %s – ignoring", step.id, invalid)
            step.depends_on = [d for d in step.depends_on if d in step_ids]
