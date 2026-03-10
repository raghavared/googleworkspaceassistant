from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from dateutil import parser as dateparser
from googleapiclient.discovery import build
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.agents.base import BaseAgent, google_api_retry
from app.models.gcal_cache import GCalCache

logger = logging.getLogger(__name__)

SIMILARITY_THRESHOLD = 0.3


class GCalAgent(BaseAgent):
    service_name = "gcal"

    def _get_service(self):
        return build("calendar", "v3", credentials=self.credentials)

    # ── Search (cache-first, live fallback) ──────────────────────

    async def search_events(self, query: str = "", **kwargs: Any) -> list[dict[str, Any]]:
        kwargs.pop("_context", None)
        if not query:
            query = " ".join(str(v) for k, v in kwargs.items() if k not in ("top_k", "date_from", "date_to", "attendee"))
            if not query:
                query = "events meetings"
        filters = {}
        if "attendee" in kwargs:
            filters["attendee"] = kwargs["attendee"]
        if "date_from" in kwargs:
            filters["date_from"] = kwargs["date_from"]
        if "date_to" in kwargs:
            filters["date_to"] = kwargs["date_to"]

        top_k = kwargs.get("top_k", 5)
        results = await self.embedding_service.semantic_search(
            query=query, service="gcal", user_id=self.user_id, db=self.db,
            top_k=top_k, filters=filters or None,
        )

        if results and results[0].get("similarity_score", 0) >= SIMILARITY_THRESHOLD:
            return results

        logger.info("GCal cache miss for '%s' – fetching live from Google Calendar API", query[:60])
        live = await self._live_search_and_sync(query, kwargs.get("date_from"), kwargs.get("date_to"))
        if not live:
            return results

        return await self.embedding_service.semantic_search(
            query=query, service="gcal", user_id=self.user_id, db=self.db,
            top_k=top_k, filters=filters or None,
        )

    async def search(self, query: str = "", **kwargs: Any) -> list[dict[str, Any]]:
        return await self.search_events(query, **kwargs)

    # ── Live fetch → embed → cache ───────────────────────────────

    @google_api_retry()
    async def _live_search_and_sync(
        self, query: str, date_from: str | None = None, date_to: str | None = None
    ) -> list[dict]:
        service = self._get_service()
        now = datetime.now(timezone.utc)

        if date_from:
            try:
                time_min = dateparser.parse(date_from).isoformat()
            except Exception:
                time_min = now.isoformat()
        else:
            time_min = (now - timedelta(days=7)).isoformat()

        if date_to:
            try:
                time_max = dateparser.parse(date_to).isoformat()
            except Exception:
                time_max = (now + timedelta(days=30)).isoformat()
        else:
            time_max = (now + timedelta(days=30)).isoformat()

        events_result = service.events().list(
            calendarId="primary",
            timeMin=time_min,
            timeMax=time_max,
            maxResults=50,
            singleEvents=True,
            orderBy="startTime",
            q=query if query not in ("events meetings", "events", "meetings") else None,
        ).execute()

        events = events_result.get("items", [])
        if not events:
            return []

        texts_to_embed: list[tuple[str, dict]] = []
        fetched: list[dict] = []

        for event in events:
            start = event.get("start", {}).get("dateTime") or event.get("start", {}).get("date")
            end = event.get("end", {}).get("dateTime") or event.get("end", {}).get("date")

            attendees_list = [
                {"email": a.get("email", ""), "name": a.get("displayName", ""), "response": a.get("responseStatus", "")}
                for a in event.get("attendees", [])
            ]

            row_data = {
                "user_id": self.user_id,
                "event_id": event["id"],
                "title": event.get("summary", ""),
                "description": event.get("description", ""),
                "location": event.get("location", ""),
                "start_time": dateparser.parse(start) if start else None,
                "end_time": dateparser.parse(end) if end else None,
                "attendees": attendees_list,
                "synced_at": now,
            }
            texts_to_embed.append((f"{row_data['title']} {row_data['description'] or ''} {row_data['location'] or ''}", row_data))
            fetched.append(row_data)

        if texts_to_embed:
            texts = [t[0] for t in texts_to_embed]
            embeddings = await self.embedding_service.embed_batch(texts)
            for (_, row_data), emb in zip(texts_to_embed, embeddings):
                row_data["embedding"] = emb
                stmt = pg_insert(GCalCache).values(**row_data).on_conflict_do_update(
                    constraint="uq_gcal_user_event",
                    set_={k: v for k, v in row_data.items() if k not in ("user_id", "event_id")},
                )
                await self.db.execute(stmt)
            await self.db.commit()

        logger.info("GCal live sync: %d events fetched and cached for query '%s'", len(fetched), query[:40])
        return fetched

    # ── Get event ────────────────────────────────────────────────

    @google_api_retry()
    async def get_event(self, event_id: str = "", **kwargs: Any) -> dict[str, Any]:
        ctx = kwargs.pop("_context", None)
        if not event_id:
            event_id = _extract_event_id_from_context(ctx)
        if not event_id:
            raise ValueError("No event_id provided and could not extract one from context")
        service = self._get_service()
        event = service.events().get(calendarId="primary", eventId=event_id).execute()
        return _event_to_dict(event)

    async def get_context(self, resource_id: str) -> dict[str, Any]:
        return await self.get_event(resource_id)

    # ── Create event ─────────────────────────────────────────────

    @google_api_retry()
    async def create_event(
        self,
        title: str,
        start_time: str,
        end_time: str,
        description: str = "",
        attendees: list[str] | None = None,
        location: str = "",
        **kwargs: Any,
    ) -> dict[str, Any]:
        kwargs.pop("_context", None)
        service = self._get_service()

        conflicts = await self._check_conflicts(start_time, end_time)

        body: dict[str, Any] = {
            "summary": title,
            "description": description,
            "location": location,
            "start": {"dateTime": start_time, "timeZone": "UTC"},
            "end": {"dateTime": end_time, "timeZone": "UTC"},
        }
        if attendees:
            body["attendees"] = [{"email": a} for a in attendees]

        event = service.events().insert(calendarId="primary", body=body).execute()
        result = _event_to_dict(event)
        result["conflicts"] = conflicts
        return result

    # ── Update event ─────────────────────────────────────────────

    @google_api_retry()
    async def update_event(self, event_id: str = "", **kwargs: Any) -> dict[str, Any]:
        ctx = kwargs.pop("_context", None)
        if not event_id:
            event_id = _extract_event_id_from_context(ctx)
        if not event_id:
            raise ValueError("No event_id provided and could not extract one from context")
        service = self._get_service()
        event = service.events().get(calendarId="primary", eventId=event_id).execute()

        if "title" in kwargs:
            event["summary"] = kwargs["title"]
        if "description" in kwargs:
            event["description"] = kwargs["description"]
        if "start_time" in kwargs:
            event["start"]["dateTime"] = kwargs["start_time"]
        if "end_time" in kwargs:
            event["end"]["dateTime"] = kwargs["end_time"]
        if "location" in kwargs:
            event["location"] = kwargs["location"]
        if "attendees" in kwargs:
            event["attendees"] = [{"email": a} for a in kwargs["attendees"]]

        updated = service.events().update(calendarId="primary", eventId=event_id, body=event).execute()
        return _event_to_dict(updated)

    # ── Delete event ─────────────────────────────────────────────

    @google_api_retry()
    async def delete_event(self, event_id: str = "", **kwargs: Any) -> dict[str, Any]:
        ctx = kwargs.pop("_context", None)
        if not event_id:
            event_id = _extract_event_id_from_context(ctx)
        if not event_id:
            raise ValueError("No event_id provided and could not extract one from context")
        service = self._get_service()
        service.events().delete(calendarId="primary", eventId=event_id).execute()
        return {"event_id": event_id, "status": "deleted"}

    # ── Conflict detection ───────────────────────────────────────

    async def _check_conflicts(self, start_time: str, end_time: str) -> list[dict[str, Any]]:
        try:
            service = self._get_service()
            body = {
                "timeMin": start_time,
                "timeMax": end_time,
                "items": [{"id": "primary"}],
            }
            result = service.freebusy().query(body=body).execute()
            busy = result.get("calendars", {}).get("primary", {}).get("busy", [])
            return [{"start": b["start"], "end": b["end"]} for b in busy]
        except Exception as exc:
            logger.warning("Conflict check failed: %s", exc)
            return []

    # ── Full Sync ────────────────────────────────────────────────

    async def sync(self) -> int:
        service = self._get_service()
        now = datetime.now(timezone.utc)
        time_min = (now - timedelta(days=30)).isoformat()
        time_max = (now + timedelta(days=90)).isoformat()

        events_result = service.events().list(
            calendarId="primary",
            timeMin=time_min,
            timeMax=time_max,
            maxResults=250,
            singleEvents=True,
            orderBy="startTime",
        ).execute()

        events = events_result.get("items", [])
        synced = 0
        texts_to_embed: list[tuple[str, dict]] = []

        for event in events:
            start = event.get("start", {}).get("dateTime") or event.get("start", {}).get("date")
            end = event.get("end", {}).get("dateTime") or event.get("end", {}).get("date")

            attendees_list = [
                {"email": a.get("email", ""), "name": a.get("displayName", ""), "response": a.get("responseStatus", "")}
                for a in event.get("attendees", [])
            ]

            row_data = {
                "user_id": self.user_id,
                "event_id": event["id"],
                "title": event.get("summary", ""),
                "description": event.get("description", ""),
                "location": event.get("location", ""),
                "start_time": dateparser.parse(start) if start else None,
                "end_time": dateparser.parse(end) if end else None,
                "attendees": attendees_list,
                "synced_at": now,
            }

            text_for_embedding = f"{row_data['title']} {row_data['description'] or ''} {row_data['location'] or ''}"
            texts_to_embed.append((text_for_embedding, row_data))

        if texts_to_embed:
            texts = [t[0] for t in texts_to_embed]
            embeddings = await self.embedding_service.embed_batch(texts)

            for (_, row_data), emb in zip(texts_to_embed, embeddings):
                row_data["embedding"] = emb
                stmt = pg_insert(GCalCache).values(**row_data).on_conflict_do_update(
                    constraint="uq_gcal_user_event",
                    set_={k: v for k, v in row_data.items() if k not in ("user_id", "event_id")},
                )
                await self.db.execute(stmt)
                synced += 1

            await self.db.commit()

        logger.info("GCal sync: %d events synced for user %s", synced, self.user_id)
        return synced


def _event_to_dict(event: dict) -> dict[str, Any]:
    return {
        "event_id": event.get("id", ""),
        "title": event.get("summary", ""),
        "description": event.get("description", ""),
        "location": event.get("location", ""),
        "start_time": event.get("start", {}).get("dateTime") or event.get("start", {}).get("date"),
        "end_time": event.get("end", {}).get("dateTime") or event.get("end", {}).get("date"),
        "attendees": [
            {"email": a.get("email", ""), "name": a.get("displayName", "")}
            for a in event.get("attendees", [])
        ],
        "html_link": event.get("htmlLink", ""),
        "status": event.get("status", ""),
    }


def _extract_event_id_from_context(ctx: dict | None) -> str:
    """Walk through context from dependent steps to find an event_id."""
    if not ctx:
        return ""
    for step_id, data in ctx.items():
        if isinstance(data, dict) and data.get("event_id"):
            return data["event_id"]
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("event_id"):
                    return item["event_id"]
    return ""
