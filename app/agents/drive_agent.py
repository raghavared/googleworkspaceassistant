from __future__ import annotations

import io
import logging
import uuid
from datetime import datetime, timezone
from typing import Any

from dateutil import parser as dateparser
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.agents.base import BaseAgent, google_api_retry
from app.models.gdrive_cache import GDriveCache

logger = logging.getLogger(__name__)

EXPORTABLE_MIME_TYPES = {
    "application/vnd.google-apps.document": "text/plain",
    "application/vnd.google-apps.spreadsheet": "text/csv",
    "application/vnd.google-apps.presentation": "text/plain",
}

SIMILARITY_THRESHOLD = 0.3


class DriveAgent(BaseAgent):
    service_name = "drive"

    def _get_service(self):
        return build("drive", "v3", credentials=self.credentials)

    # ── Search (cache-first, live fallback) ──────────────────────

    async def search_files(self, query: str = "", **kwargs: Any) -> list[dict[str, Any]]:
        kwargs.pop("_context", None)
        if not query:
            query = " ".join(str(v) for k, v in kwargs.items() if k not in ("top_k", "date_from", "date_to", "mime_type"))
            if not query:
                query = "files documents"
        filters = {}
        if "mime_type" in kwargs:
            filters["mime_type"] = kwargs["mime_type"]
        if "date_from" in kwargs:
            filters["date_from"] = kwargs["date_from"]
        if "date_to" in kwargs:
            filters["date_to"] = kwargs["date_to"]

        top_k = kwargs.get("top_k", 5)
        results = await self.embedding_service.semantic_search(
            query=query, service="drive", user_id=self.user_id, db=self.db,
            top_k=top_k, filters=filters or None,
        )

        if results and results[0].get("similarity_score", 0) >= SIMILARITY_THRESHOLD:
            return results

        logger.info("Drive cache miss for '%s' – fetching live from Google Drive API", query[:60])
        live = await self._live_search_and_sync(query)
        if not live:
            return results

        return await self.embedding_service.semantic_search(
            query=query, service="drive", user_id=self.user_id, db=self.db,
            top_k=top_k, filters=filters or None,
        )

    async def search(self, query: str = "", **kwargs: Any) -> list[dict[str, Any]]:
        return await self.search_files(query, **kwargs)

    # ── Live fetch → embed → cache ───────────────────────────────

    @google_api_retry()
    async def _live_search_and_sync(self, query: str, max_results: int = 30) -> list[dict]:
        service = self._get_service()
        safe_q = query.replace("'", "\\'")
        drive_query = f"name contains '{safe_q}' or fullText contains '{safe_q}'"

        results = service.files().list(
            q=drive_query,
            pageSize=max_results,
            fields="files(id,name,mimeType,modifiedTime,webViewLink,parents)",
            orderBy="modifiedTime desc",
        ).execute()

        files = results.get("files", [])
        if not files:
            return []

        texts_to_embed: list[tuple[str, dict]] = []
        fetched: list[dict] = []

        for f in files:
            content_preview = ""
            mime = f.get("mimeType", "")
            if mime in EXPORTABLE_MIME_TYPES:
                try:
                    export_mime = EXPORTABLE_MIME_TYPES[mime]
                    resp = service.files().export(fileId=f["id"], mimeType=export_mime).execute()
                    content_preview = (resp.decode("utf-8", errors="replace") if isinstance(resp, bytes) else str(resp))[:500]
                except Exception:
                    pass

            row_data = {
                "user_id": self.user_id,
                "file_id": f["id"],
                "name": f.get("name", ""),
                "mime_type": mime,
                "content_preview": content_preview,
                "parent_folder_id": (f.get("parents") or [None])[0],
                "web_view_link": f.get("webViewLink", ""),
                "modified_at": dateparser.parse(f["modifiedTime"]) if f.get("modifiedTime") else None,
                "synced_at": datetime.now(timezone.utc),
            }
            texts_to_embed.append((f"{row_data['name']} {content_preview}", row_data))
            fetched.append(row_data)

        if texts_to_embed:
            texts = [t[0] for t in texts_to_embed]
            embeddings = await self.embedding_service.embed_batch(texts)
            for (_, row_data), emb in zip(texts_to_embed, embeddings):
                row_data["embedding"] = emb
                stmt = pg_insert(GDriveCache).values(**row_data).on_conflict_do_update(
                    constraint="uq_gdrive_user_file",
                    set_={k: v for k, v in row_data.items() if k not in ("user_id", "file_id")},
                )
                await self.db.execute(stmt)
            await self.db.commit()

        logger.info("Drive live sync: %d files fetched and cached for query '%s'", len(fetched), query[:40])
        return fetched

    # ── Get file ─────────────────────────────────────────────────

    @google_api_retry()
    async def get_file(self, file_id: str = "", **kwargs: Any) -> dict[str, Any]:
        ctx = kwargs.pop("_context", None)
        if not file_id:
            file_id = _extract_file_id_from_context(ctx)
        if not file_id:
            raise ValueError("No file_id provided and could not extract one from context")
        service = self._get_service()
        file_meta = service.files().get(fileId=file_id, fields="id,name,mimeType,webViewLink,modifiedTime,parents").execute()

        content = ""
        mime = file_meta.get("mimeType", "")
        if mime in EXPORTABLE_MIME_TYPES:
            try:
                export_mime = EXPORTABLE_MIME_TYPES[mime]
                resp = service.files().export(fileId=file_id, mimeType=export_mime).execute()
                content = resp.decode("utf-8", errors="replace")[:2000] if isinstance(resp, bytes) else str(resp)[:2000]
            except Exception as exc:
                logger.warning("Failed to export file %s: %s", file_id, exc)

        return {
            "file_id": file_id,
            "name": file_meta.get("name", ""),
            "mime_type": mime,
            "web_view_link": file_meta.get("webViewLink", ""),
            "modified_at": file_meta.get("modifiedTime", ""),
            "content_preview": content[:500],
        }

    async def get_context(self, resource_id: str) -> dict[str, Any]:
        return await self.get_file(resource_id)

    # ── Share file ───────────────────────────────────────────────

    @google_api_retry()
    async def share_file(self, file_id: str = "", email: str = "", role: str = "reader", **kwargs: Any) -> dict[str, Any]:
        ctx = kwargs.pop("_context", None)
        if not file_id:
            file_id = _extract_file_id_from_context(ctx)
        if not file_id:
            raise ValueError("No file_id provided and could not extract one from context")
        service = self._get_service()
        permission = {"type": "user", "role": role, "emailAddress": email}
        service.permissions().create(fileId=file_id, body=permission, sendNotificationEmail=True).execute()
        return {"file_id": file_id, "shared_with": email, "role": role, "status": "shared"}

    # ── Create folder ────────────────────────────────────────────

    @google_api_retry()
    async def create_folder(self, name: str, parent_id: str | None = None, **kwargs: Any) -> dict[str, Any]:
        kwargs.pop("_context", None)
        service = self._get_service()
        body: dict[str, Any] = {"name": name, "mimeType": "application/vnd.google-apps.folder"}
        if parent_id:
            body["parents"] = [parent_id]
        folder = service.files().create(body=body, fields="id,name,webViewLink").execute()
        return {"folder_id": folder["id"], "name": folder["name"], "web_view_link": folder.get("webViewLink", "")}

    # ── Move file ────────────────────────────────────────────────

    @google_api_retry()
    async def move_file(self, file_id: str = "", new_parent_id: str = "", **kwargs: Any) -> dict[str, Any]:
        ctx = kwargs.pop("_context", None)
        if not file_id:
            file_id = _extract_file_id_from_context(ctx)
        if not file_id:
            raise ValueError("No file_id provided and could not extract one from context")
        service = self._get_service()
        file_meta = service.files().get(fileId=file_id, fields="parents").execute()
        previous_parents = ",".join(file_meta.get("parents", []))
        service.files().update(
            fileId=file_id,
            addParents=new_parent_id,
            removeParents=previous_parents,
            fields="id,parents",
        ).execute()
        return {"file_id": file_id, "new_parent_id": new_parent_id, "status": "moved"}

    # ── Full Sync ────────────────────────────────────────────────

    async def sync(self) -> int:
        service = self._get_service()
        results = service.files().list(
            pageSize=100,
            fields="files(id,name,mimeType,modifiedTime,webViewLink,parents)",
            orderBy="modifiedTime desc",
        ).execute()

        files = results.get("files", [])
        synced = 0
        texts_to_embed: list[tuple[str, dict]] = []

        for f in files:
            content_preview = ""
            mime = f.get("mimeType", "")
            if mime in EXPORTABLE_MIME_TYPES:
                try:
                    export_mime = EXPORTABLE_MIME_TYPES[mime]
                    resp = service.files().export(fileId=f["id"], mimeType=export_mime).execute()
                    content_preview = (resp.decode("utf-8", errors="replace") if isinstance(resp, bytes) else str(resp))[:500]
                except Exception:
                    pass

            row_data = {
                "user_id": self.user_id,
                "file_id": f["id"],
                "name": f.get("name", ""),
                "mime_type": mime,
                "content_preview": content_preview,
                "parent_folder_id": (f.get("parents") or [None])[0],
                "web_view_link": f.get("webViewLink", ""),
                "modified_at": dateparser.parse(f["modifiedTime"]) if f.get("modifiedTime") else None,
                "synced_at": datetime.now(timezone.utc),
            }

            text_for_embedding = f"{row_data['name']} {content_preview}"
            texts_to_embed.append((text_for_embedding, row_data))

        if texts_to_embed:
            texts = [t[0] for t in texts_to_embed]
            embeddings = await self.embedding_service.embed_batch(texts)

            for (_, row_data), emb in zip(texts_to_embed, embeddings):
                row_data["embedding"] = emb
                stmt = pg_insert(GDriveCache).values(**row_data).on_conflict_do_update(
                    constraint="uq_gdrive_user_file",
                    set_={k: v for k, v in row_data.items() if k not in ("user_id", "file_id")},
                )
                await self.db.execute(stmt)
                synced += 1

            await self.db.commit()

        logger.info("Drive sync: %d files synced for user %s", synced, self.user_id)
        return synced


def _extract_file_id_from_context(ctx: dict | None) -> str:
    if not ctx:
        return ""
    for step_id, data in ctx.items():
        if isinstance(data, dict) and data.get("file_id"):
            return data["file_id"]
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and item.get("file_id"):
                    return item["file_id"]
    return ""
