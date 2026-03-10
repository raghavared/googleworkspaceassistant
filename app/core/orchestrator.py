from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any, Callable

from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.base import AgentResult, BaseAgent
from app.agents.drive_agent import DriveAgent
from app.agents.gcal_agent import GCalAgent
from app.agents.gmail_agent import GmailAgent
from app.core.query_planner import ExecutionPlan
from app.schemas.intent import ExecutionStep, ServiceType

logger = logging.getLogger(__name__)

STEP_TIMEOUT = 30  # seconds


class Orchestrator:
    def __init__(
        self,
        credentials: Any,
        user_id: uuid.UUID,
        db: AsyncSession,
        progress_callback: Callable[[str, str, dict], Any] | None = None,
    ) -> None:
        self.user_id = user_id
        self.db = db
        self.progress_callback = progress_callback

        self._agents: dict[str, BaseAgent] = {
            ServiceType.GMAIL: GmailAgent(credentials, user_id, db),
            ServiceType.GCAL: GCalAgent(credentials, user_id, db),
            ServiceType.DRIVE: DriveAgent(credentials, user_id, db),
        }

        self._results: dict[str, AgentResult] = {}

    async def execute(self, plan: ExecutionPlan) -> dict[str, AgentResult]:
        if not plan.layers:
            return {}

        for layer_idx, layer in enumerate(plan.layers):
            logger.info("Executing layer %d with %d steps", layer_idx, len(layer))
            await self._notify("layer_start", f"Layer {layer_idx}", {"steps": [s.id for s in layer]})

            tasks = [self._execute_step(step) for step in layer]
            results = await asyncio.gather(*tasks, return_exceptions=True)

            for step, result in zip(layer, results):
                if isinstance(result, Exception):
                    logger.error("Step %s raised exception: %s", step.id, result)
                    self._results[step.id] = AgentResult(
                        success=False,
                        error=str(result),
                        action=step.action,
                        service=step.service.value,
                    )
                else:
                    self._results[step.id] = result

            await self._notify("layer_complete", f"Layer {layer_idx} done", {"layer": layer_idx})

        return self._results

    async def _execute_step(self, step: ExecutionStep) -> AgentResult:
        agent = self._agents.get(step.service)
        if agent is None:
            return AgentResult(success=False, error=f"No agent for service: {step.service}", action=step.action, service=step.service.value)

        await self._notify("step_start", step.id, {"action": step.action, "service": step.service.value})

        dep_context = {}
        for dep_id in step.depends_on:
            dep_result = self._results.get(dep_id)
            if dep_result and dep_result.success:
                dep_context[dep_id] = dep_result.data

        try:
            result = await asyncio.wait_for(
                agent.run(step.action, dict(step.params), context=dep_context or None),
                timeout=STEP_TIMEOUT,
            )
        except asyncio.TimeoutError:
            result = AgentResult(success=False, error=f"Step timed out after {STEP_TIMEOUT}s", action=step.action, service=step.service.value)

        status = "success" if result.success else "failed"
        await self._notify("step_complete", step.id, {"status": status, "error": result.error})
        return result

    async def _notify(self, event: str, step_id: str, data: dict[str, Any]) -> None:
        if self.progress_callback:
            try:
                result = self.progress_callback(event, step_id, data)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:
                logger.warning("Progress callback error: %s", exc)
