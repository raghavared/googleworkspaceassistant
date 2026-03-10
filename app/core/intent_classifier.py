from __future__ import annotations

import json
import logging
import uuid

from app.core.llm_provider import FallbackLLMProvider, get_llm_provider
from app.schemas.intent import ClassifiedIntent, ExecutionStep, ServiceType
from app.services.redis_service import redis_client

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You are an intent classifier for a Google Workspace assistant. Given a user query, classify it into a structured intent.

Return JSON with these fields:
- "services": list of services involved. Values: "gmail", "gcal", "drive"
- "intent": short snake_case description, e.g. "cancel_flight", "prepare_for_meeting", "find_emails"
- "entities": dict of extracted entities (airline, person, date, file_type, etc.)
- "steps": list of execution steps. Each step has:
  - "id": unique step id like "step_1"
  - "service": "gmail" | "gcal" | "drive"
  - "action": agent method name. Gmail: search_emails, get_email, send_email, draft_email, update_labels. GCal: search_events, get_event, create_event, update_event, delete_event. Drive: search_files, get_file, share_file, create_folder, move_file
  - "params": dict of parameters for the action
  - "depends_on": list of step IDs this step depends on (empty for first steps)
  - "description": human-readable description
- "is_ambiguous": true if the query is ambiguous and needs clarification
- "clarification_needed": string explaining what clarification is needed (null if not ambiguous)
- "confidence": float 0-1

Rules for step ordering:
- Steps that can run in parallel should NOT depend on each other
- Steps that need results from a previous step must list that step in depends_on
- Search operations usually come first, then actions based on search results

Example for "Cancel my Turkish Airlines flight":
{
  "services": ["gmail", "gcal"],
  "intent": "cancel_flight",
  "entities": {"airline": "Turkish Airlines"},
  "steps": [
    {"id": "step_1", "service": "gmail", "action": "search_emails", "params": {"query": "Turkish Airlines booking confirmation"}, "depends_on": [], "description": "Search Gmail for Turkish Airlines booking"},
    {"id": "step_2", "service": "gcal", "action": "search_events", "params": {"query": "Turkish Airlines flight"}, "depends_on": [], "description": "Search calendar for flight event"},
    {"id": "step_3", "service": "gmail", "action": "draft_email", "params": {"subject": "Flight cancellation request", "to": "support@turkishairlines.com"}, "depends_on": ["step_1", "step_2"], "description": "Draft cancellation email with booking details"}
  ],
  "is_ambiguous": false,
  "clarification_needed": null,
  "confidence": 0.95
}
"""


async def classify_intent(
    query: str,
    user_id: uuid.UUID,
    conversation_context: list[dict] | None = None,
    llm: FallbackLLMProvider | None = None,
) -> ClassifiedIntent:
    cached = await redis_client.get_cached_intent(query, str(user_id))
    if cached is not None:
        logger.debug("Intent cache hit for query: %s", query[:50])
        return ClassifiedIntent(**cached)

    provider = llm or get_llm_provider()

    messages: list[dict[str, str]] = [{"role": "system", "content": SYSTEM_PROMPT}]

    if conversation_context:
        context_parts = []
        for c in conversation_context[-5:]:
            line = f"User: {c.get('query', '')}\nAssistant: {c.get('response', '')[:200]}"
            sr = c.get("step_results")
            if sr:
                items_summary = []
                for step_id, step_data in (sr.items() if isinstance(sr, dict) else []):
                    if isinstance(step_data, dict) and step_data.get("status") == "success":
                        items = step_data.get("items", [])
                        if items:
                            for item in items[:2]:
                                if isinstance(item, dict):
                                    brief = {k: v for k, v in item.items() if k in ("event_id", "email_id", "file_id", "title", "subject", "name", "start_time", "sender")}
                                    if brief:
                                        items_summary.append(str(brief))
                        else:
                            brief = {k: v for k, v in step_data.items() if k in ("event_id", "email_id", "file_id", "draft_id", "title", "subject", "status")}
                            if brief:
                                items_summary.append(str(brief))
                if items_summary:
                    line += f"\nResults: {'; '.join(items_summary)}"
            context_parts.append(line)

        context_text = "\n---\n".join(context_parts)
        messages.append({"role": "user", "content": f"Conversation history (use this to resolve references like 'that event', 'delete it', 'the email'):\n{context_text}"})
        messages.append({"role": "assistant", "content": "I'll use the conversation history and any referenced IDs (event_id, email_id, file_id) to resolve follow-up queries."})

    messages.append({"role": "user", "content": query})

    resp = await provider.chat(
        messages,
        response_format={"type": "json_object"},
        temperature=0.0,
    )

    try:
        data = json.loads(resp.content)
    except json.JSONDecodeError:
        logger.error("Failed to parse intent JSON: %s", resp.content[:200])
        data = {
            "services": ["gmail"],
            "intent": "unknown",
            "entities": {},
            "steps": [],
            "is_ambiguous": True,
            "clarification_needed": "I couldn't understand your request. Could you rephrase it?",
            "confidence": 0.0,
        }

    intent = ClassifiedIntent(
        services=[ServiceType(s) for s in data.get("services", [])],
        intent=data.get("intent", "unknown"),
        entities=data.get("entities", {}),
        steps=[
            ExecutionStep(
                id=step.get("id", f"step_{i}"),
                service=ServiceType(step["service"]),
                action=step["action"],
                params=step.get("params", {}),
                depends_on=step.get("depends_on", []),
                description=step.get("description", ""),
            )
            for i, step in enumerate(data.get("steps", []))
        ],
        is_ambiguous=data.get("is_ambiguous", False),
        clarification_needed=data.get("clarification_needed"),
        confidence=data.get("confidence", 1.0),
    )

    await redis_client.cache_intent(query, str(user_id), intent.model_dump(mode="json"))
    return intent
