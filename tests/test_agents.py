from __future__ import annotations

import uuid
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from app.agents.base import AgentResult
from app.agents.gmail_agent import GmailAgent
from app.agents.gcal_agent import GCalAgent
from app.agents.drive_agent import DriveAgent


@pytest.fixture
def mock_db():
    db = AsyncMock()
    db.execute = AsyncMock(return_value=MagicMock(all=MagicMock(return_value=[])))
    db.commit = AsyncMock()
    return db


@pytest.fixture
def user_id():
    return uuid.uuid4()


@pytest.fixture
def mock_creds():
    return MagicMock()


class TestGmailAgent:
    @pytest.mark.asyncio
    async def test_run_unknown_action(self, mock_creds, user_id, mock_db):
        agent = GmailAgent(mock_creds, user_id, mock_db)
        result = await agent.run("nonexistent_action", {})
        assert not result.success
        assert "Unknown action" in result.error

    @pytest.mark.asyncio
    async def test_search_emails_delegates_to_embedding(self, mock_creds, user_id, mock_db):
        agent = GmailAgent(mock_creds, user_id, mock_db)
        agent.embedding_service = MagicMock()
        agent.embedding_service.semantic_search = AsyncMock(return_value=[{"subject": "Test", "similarity_score": 0.9}])

        result = await agent.run("search_emails", {"query": "test email"})
        assert result.success
        assert len(result.data) == 1
        agent.embedding_service.semantic_search.assert_called_once()

    @pytest.mark.asyncio
    @patch("app.agents.gmail_agent.build")
    async def test_get_email(self, mock_build, mock_creds, user_id, mock_db):
        mock_service = MagicMock()
        mock_build.return_value = mock_service
        mock_service.users().messages().get().execute.return_value = {
            "payload": {
                "headers": [
                    {"name": "Subject", "value": "Test Subject"},
                    {"name": "From", "value": "sender@test.com"},
                    {"name": "To", "value": "to@test.com"},
                ],
                "body": {},
            },
            "labelIds": ["INBOX"],
        }

        agent = GmailAgent(mock_creds, user_id, mock_db)
        result = await agent.run("get_email", {"email_id": "12345"})
        assert result.success
        assert result.data["subject"] == "Test Subject"


class TestGCalAgent:
    @pytest.mark.asyncio
    async def test_search_events(self, mock_creds, user_id, mock_db):
        agent = GCalAgent(mock_creds, user_id, mock_db)
        agent.embedding_service = MagicMock()
        agent.embedding_service.semantic_search = AsyncMock(return_value=[{"title": "Meeting", "similarity_score": 0.85}])

        result = await agent.run("search_events", {"query": "next week meetings"})
        assert result.success

    @pytest.mark.asyncio
    @patch("app.agents.gcal_agent.build")
    async def test_delete_event(self, mock_build, mock_creds, user_id, mock_db):
        mock_service = MagicMock()
        mock_build.return_value = mock_service
        mock_service.events().delete().execute.return_value = None

        agent = GCalAgent(mock_creds, user_id, mock_db)
        result = await agent.run("delete_event", {"event_id": "evt_123"})
        assert result.success
        assert result.data["status"] == "deleted"


class TestDriveAgent:
    @pytest.mark.asyncio
    async def test_search_files(self, mock_creds, user_id, mock_db):
        agent = DriveAgent(mock_creds, user_id, mock_db)
        agent.embedding_service = MagicMock()
        agent.embedding_service.semantic_search = AsyncMock(return_value=[{"name": "report.pdf", "similarity_score": 0.88}])

        result = await agent.run("search_files", {"query": "PDF report"})
        assert result.success

    @pytest.mark.asyncio
    @patch("app.agents.drive_agent.build")
    async def test_create_folder(self, mock_build, mock_creds, user_id, mock_db):
        mock_service = MagicMock()
        mock_build.return_value = mock_service
        mock_service.files().create().execute.return_value = {"id": "folder_123", "name": "New Folder", "webViewLink": "https://drive.google.com/..."}

        agent = DriveAgent(mock_creds, user_id, mock_db)
        result = await agent.run("create_folder", {"name": "New Folder"})
        assert result.success
        assert result.data["folder_id"] == "folder_123"
