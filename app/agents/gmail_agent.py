from __future__ import annotations

import base64
import logging
import uuid
from datetime import datetime, timezone
from email.mime.text import MIMEText
from typing import Any

from googleapiclient.discovery import build
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.agents.base import AgentResult, BaseAgent, google_api_retry
from app.models.gmail_cache import GmailCache

logger = logging.getLogger(__name__)

SIMILARITY_THRESHOLD = 0.3


class GmailAgent(BaseAgent):
    service_name = "gmail"

    def _get_service(self):
        return build("gmail", "v1", credentials=self.credentials)

    # ── Search (cache-first, live fallback) ──────────────────────

    async def search_emails(self, query: str = "", **kwargs: Any) -> list[dict[str, Any]]:
        kwargs.pop("_context", None)
        if not query:
            query = " ".join(str(v) for k, v in kwargs.items() if k not in ("top_k", "date_from", "date_to"))
            if not query:
                query = "emails"
        filters = {}
        if "sender" in kwargs:
            filters["sender"] = kwargs["sender"]
        if "date_from" in kwargs:
            filters["date_from"] = kwargs["date_from"]
        if "date_to" in kwargs:
            filters["date_to"] = kwargs["date_to"]

        top_k = kwargs.get("top_k", 5)
        results = await self.embedding_service.semantic_search(
            query=query, service="gmail", user_id=self.user_id, db=self.db,
            top_k=top_k, filters=filters or None,
        )

        if results and results[0].get("similarity_score", 0) >= SIMILARITY_THRESHOLD:
            return results

        logger.info("Gmail cache miss for '%s' – fetching live from Google API", query[:60])
        live = await self._live_search_and_sync(query, max_results=20)
        if not live:
            return results

        return await self.embedding_service.semantic_search(
            query=query, service="gmail", user_id=self.user_id, db=self.db,
            top_k=top_k, filters=filters or None,
        )

    async def search(self, query: str = "", **kwargs: Any) -> list[dict[str, Any]]:
        return await self.search_emails(query, **kwargs)

    # ── Live fetch → embed → cache ───────────────────────────────

    @google_api_retry()
    async def _live_search_and_sync(self, query: str, max_results: int = 20) -> list[dict]:
        service = self._get_service()
        gmail_query = _build_gmail_query(query)
        logger.info("Gmail live search with q='%s' (original: '%s')", gmail_query, query[:60])

        results = service.users().messages().list(userId="me", q=gmail_query, maxResults=max_results).execute()
        messages = results.get("messages", [])

        if not messages:
            broader_query = " ".join(_extract_keywords(query)[:3])
            if broader_query and broader_query != gmail_query:
                logger.info("Gmail: no results for '%s', retrying with broader '%s'", gmail_query, broader_query)
                results = service.users().messages().list(userId="me", q=broader_query, maxResults=max_results).execute()
                messages = results.get("messages", [])

        if not messages:
            return []

        texts_to_embed: list[tuple[str, dict]] = []
        fetched: list[dict] = []

        for msg_stub in messages:
            msg = service.users().messages().get(
                userId="me", id=msg_stub["id"], format="metadata",
                metadataHeaders=["Subject", "From", "To", "Date"],
            ).execute()
            headers = {h["name"]: h["value"] for h in msg.get("payload", {}).get("headers", [])}
            snippet = msg.get("snippet", "")

            row_data = {
                "user_id": self.user_id,
                "email_id": msg_stub["id"],
                "sender": headers.get("From", ""),
                "recipient": headers.get("To", ""),
                "subject": headers.get("Subject", ""),
                "body_preview": snippet[:500],
                "labels": ",".join(msg.get("labelIds", [])),
                "received_at": _parse_date(headers.get("Date")),
                "synced_at": datetime.now(timezone.utc),
            }
            texts_to_embed.append((f"{row_data['subject']} {row_data['body_preview']}", row_data))
            fetched.append(row_data)

        if texts_to_embed:
            texts = [t[0] for t in texts_to_embed]
            embeddings = await self.embedding_service.embed_batch(texts)
            for (_, row_data), emb in zip(texts_to_embed, embeddings):
                row_data["embedding"] = emb
                stmt = pg_insert(GmailCache).values(**row_data).on_conflict_do_update(
                    constraint="uq_gmail_user_email",
                    set_={k: v for k, v in row_data.items() if k not in ("user_id", "email_id")},
                )
                await self.db.execute(stmt)
            await self.db.commit()

        logger.info("Gmail live sync: %d emails fetched and cached for query '%s'", len(fetched), query[:40])
        return fetched

    # ── Get full email ───────────────────────────────────────────

    @google_api_retry()
    async def get_email(self, email_id: str = "", **kwargs: Any) -> dict[str, Any]:
        ctx = kwargs.pop("_context", None)
        if not email_id:
            email_id = _extract_email_id_from_context(ctx)
        if not email_id:
            raise ValueError("No email_id provided and could not extract one from context")
        service = self._get_service()
        msg = service.users().messages().get(userId="me", id=email_id, format="full").execute()
        headers = {h["name"]: h["value"] for h in msg.get("payload", {}).get("headers", [])}
        body = _extract_body(msg.get("payload", {}))
        return {
            "email_id": email_id,
            "subject": headers.get("Subject", ""),
            "sender": headers.get("From", ""),
            "to": headers.get("To", ""),
            "date": headers.get("Date", ""),
            "body": body,
            "labels": msg.get("labelIds", []),
        }

    async def get_context(self, resource_id: str) -> dict[str, Any]:
        return await self.get_email(resource_id)

    # ── Send email ───────────────────────────────────────────────

    @google_api_retry()
    async def send_email(self, to: str, subject: str, body: str, **kwargs: Any) -> dict[str, Any]:
        kwargs.pop("_context", None)
        service = self._get_service()
        message = MIMEText(body)
        message["to"] = to
        message["subject"] = subject
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
        sent = service.users().messages().send(userId="me", body={"raw": raw}).execute()
        return {"message_id": sent["id"], "status": "sent"}

    # ── Draft email ──────────────────────────────────────────────

    @google_api_retry()
    async def draft_email(self, to: str = "", subject: str = "", body: str = "", **kwargs: Any) -> dict[str, Any]:
        ctx = kwargs.pop("_context", {})

        if ctx and not body:
            body = f"Based on the information found:\n\n{_summarize_context(ctx)}"

        service = self._get_service()
        message = MIMEText(body)
        message["to"] = to
        message["subject"] = subject
        raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
        draft = service.users().drafts().create(userId="me", body={"message": {"raw": raw}}).execute()
        return {"draft_id": draft["id"], "status": "drafted", "to": to, "subject": subject}

    # ── Update labels ────────────────────────────────────────────

    @google_api_retry()
    async def update_labels(self, email_id: str, add_labels: list[str] | None = None, remove_labels: list[str] | None = None, **kwargs: Any) -> dict[str, Any]:
        kwargs.pop("_context", None)
        service = self._get_service()
        body: dict[str, Any] = {}
        if add_labels:
            body["addLabelIds"] = add_labels
        if remove_labels:
            body["removeLabelIds"] = remove_labels
        service.users().messages().modify(userId="me", id=email_id, body=body).execute()
        return {"email_id": email_id, "status": "labels_updated"}

    # ── Full Sync ────────────────────────────────────────────────

    async def sync(self) -> int:
        service = self._get_service()
        results = service.users().messages().list(userId="me", maxResults=100).execute()
        messages = results.get("messages", [])

        synced = 0
        texts_to_embed: list[tuple[str, dict]] = []

        for msg_stub in messages:
            msg = service.users().messages().get(userId="me", id=msg_stub["id"], format="metadata", metadataHeaders=["Subject", "From", "To", "Date"]).execute()
            headers = {h["name"]: h["value"] for h in msg.get("payload", {}).get("headers", [])}
            snippet = msg.get("snippet", "")

            row_data = {
                "user_id": self.user_id,
                "email_id": msg_stub["id"],
                "sender": headers.get("From", ""),
                "recipient": headers.get("To", ""),
                "subject": headers.get("Subject", ""),
                "body_preview": snippet[:500],
                "labels": ",".join(msg.get("labelIds", [])),
                "received_at": _parse_date(headers.get("Date")),
                "synced_at": datetime.now(timezone.utc),
            }

            text_for_embedding = f"{row_data['subject']} {row_data['body_preview']}"
            texts_to_embed.append((text_for_embedding, row_data))

        if texts_to_embed:
            texts = [t[0] for t in texts_to_embed]
            embeddings = await self.embedding_service.embed_batch(texts)

            for (_, row_data), emb in zip(texts_to_embed, embeddings):
                row_data["embedding"] = emb
                stmt = pg_insert(GmailCache).values(**row_data).on_conflict_do_update(
                    constraint="uq_gmail_user_email",
                    set_={k: v for k, v in row_data.items() if k not in ("user_id", "email_id")},
                )
                await self.db.execute(stmt)
                synced += 1

            await self.db.commit()

        logger.info("Gmail sync: %d emails synced for user %s", synced, self.user_id)
        return synced


def _extract_body(payload: dict) -> str:
    if payload.get("body", {}).get("data"):
        return base64.urlsafe_b64decode(payload["body"]["data"]).decode("utf-8", errors="replace")
    for part in payload.get("parts", []):
        if part.get("mimeType") == "text/plain" and part.get("body", {}).get("data"):
            return base64.urlsafe_b64decode(part["body"]["data"]).decode("utf-8", errors="replace")
        result = _extract_body(part)
        if result:
            return result
    return ""


def _parse_date(date_str: str | None) -> datetime | None:
    if not date_str:
        return None
    try:
        from email.utils import parsedate_to_datetime
        return parsedate_to_datetime(date_str)
    except Exception:
        return None


def _extract_email_id_from_context(ctx: dict | None) -> str:
    if not ctx:
        return ""
    for step_id, data in ctx.items():
        if isinstance(data, dict) and data.get("email_id"):
            return data["email_id"]
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("email_id"):
                    return item["email_id"]
    return ""


STOP_WORDS = frozenset({
    "i", "me", "my", "the", "a", "an", "is", "are", "was", "were", "be", "been",
    "what", "when", "where", "who", "how", "which", "that", "this", "it", "its",
    "to", "of", "in", "for", "on", "with", "at", "by", "from", "as", "into",
    "about", "get", "find", "show", "check", "look", "search", "tell", "give",
    "and", "or", "but", "not", "no", "do", "does", "did", "have", "has", "had",
    "can", "could", "would", "should", "will", "shall", "may", "might",
    "there", "here", "all", "any", "some", "today", "yesterday", "tomorrow",
    "please", "hi", "hello", "hey", "thanks",
})


def _extract_keywords(query: str) -> list[str]:
    import re
    words = re.findall(r"[a-zA-Z0-9@._-]+", query)
    keywords = [w for w in words if w.lower() not in STOP_WORDS and len(w) > 1]
    return keywords


def _build_gmail_query(query: str) -> str:
    keywords = _extract_keywords(query)
    if not keywords:
        return query
    if len(keywords) <= 4:
        return " ".join(keywords)
    return " ".join(keywords[:5])


def _summarize_context(ctx: dict) -> str:
    parts = []
    for key, value in ctx.items():
        if isinstance(value, list):
            for item in value[:3]:
                if isinstance(item, dict):
                    parts.append(str({k: v for k, v in item.items() if k != "embedding"}))
        elif isinstance(value, dict):
            parts.append(str({k: v for k, v in value.items() if k != "embedding"}))
    return "\n".join(parts) if parts else str(ctx)
