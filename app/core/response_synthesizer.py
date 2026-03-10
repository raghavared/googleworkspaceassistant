from __future__ import annotations

import json
import logging
from typing import Any

from app.agents.base import AgentResult
from app.core.llm_provider import FallbackLLMProvider, LLMResponse, get_llm_provider
from app.schemas.intent import ClassifiedIntent
from app.schemas.query import ActionTaken

logger = logging.getLogger(__name__)

SYNTHESIS_PROMPT = """\
You are a helpful assistant that summarizes the results of actions taken across Google Workspace services (Gmail, Calendar, Drive).

Given the user's original query and the results from each executed step, create a natural, conversational response that:
1. Clearly states what was found or done
2. Highlights key information (dates, names, file links, etc.)
3. Uses checkmarks or bullet points for clarity
4. If any actions need confirmation (like sending an email), ask the user
5. If some steps failed, mention the failure briefly using the provided user-friendly message — do NOT expose internal error details, stack traces, or API URLs

Be concise but complete. Use a friendly, professional tone.
"""


async def synthesize_response(
    query: str,
    intent: ClassifiedIntent,
    results: dict[str, AgentResult],
    llm: FallbackLLMProvider | None = None,
) -> tuple[str, list[ActionTaken], str]:
    """Returns (response_text, actions_taken, provider_used)."""
    provider = llm or get_llm_provider()

    results_summary = _build_results_summary(intent, results)

    messages = [
        {"role": "system", "content": SYNTHESIS_PROMPT},
        {"role": "user", "content": f"User query: {query}\n\nIntent: {intent.intent}\n\nResults:\n{results_summary}"},
    ]

    resp: LLMResponse = await provider.chat(messages, temperature=0.3)

    actions_taken = _build_actions_taken(results)

    return resp.content, actions_taken, resp.provider


def _build_results_summary(intent: ClassifiedIntent, results: dict[str, AgentResult]) -> str:
    parts = []
    for step in intent.steps:
        result = results.get(step.id)
        if result is None:
            parts.append(f"Step '{step.id}' ({step.description}): NOT EXECUTED")
            continue

        if result.success:
            data_str = json.dumps(_safe_details(result.data), indent=2, default=str)[:1000]
            parts.append(f"Step '{step.id}' ({step.description}): SUCCESS\n{data_str}")
        else:
            friendly = result.user_message or result.error or "Unknown error"
            parts.append(f"Step '{step.id}' ({step.description}): FAILED – {friendly}")

    return "\n\n".join(parts)


def _build_actions_taken(results: dict[str, AgentResult]) -> list[ActionTaken]:
    actions = []
    for r in results.values():
        if r.success:
            details = _safe_details(r.data)
        else:
            details = {
                "error_code": r.error_code or "UNKNOWN_ERROR",
                "error": r.user_message or r.error or "An unexpected error occurred",
            }
        actions.append(ActionTaken(
            service=r.service,
            action=r.action,
            status="success" if r.success else "failed",
            details=details,
        ))
    return actions


def _safe_details(data: Any) -> dict[str, Any]:
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if k != "embedding"}
    if isinstance(data, list):
        return {"items": [{k: v for k, v in item.items() if k != "embedding"} if isinstance(item, dict) else item for item in data[:10]]}
    return {"value": str(data)[:500] if data else None}
