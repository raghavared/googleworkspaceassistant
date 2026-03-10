from __future__ import annotations

import asyncio
import functools
import logging
import random
import re
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.embedding import EmbeddingService

logger = logging.getLogger(__name__)


@dataclass
class AgentError:
    code: str
    message: str
    user_message: str
    recoverable: bool = False


ERROR_PATTERNS: list[tuple[str, AgentError]] = [
    (
        "has not been used in project .* before or it is disabled",
        AgentError(
            code="API_NOT_ENABLED",
            message="Google API is not enabled for this project",
            user_message="The required Google API is not enabled. Please ask your administrator to enable it in the Google Cloud Console.",
            recoverable=False,
        ),
    ),
    (
        "request had insufficient authentication scopes",
        AgentError(
            code="INSUFFICIENT_SCOPES",
            message="OAuth scopes are insufficient",
            user_message="The app doesn't have permission to access this service. Please re-authenticate with the required permissions.",
            recoverable=False,
        ),
    ),
    (
        "invalid_grant|token.*expired|token.*revoked",
        AgentError(
            code="TOKEN_EXPIRED",
            message="OAuth token expired or revoked",
            user_message="Your Google session has expired. Please re-authenticate at /api/v1/auth/google.",
            recoverable=False,
        ),
    ),
    (
        "rate limit|rateLimitExceeded|userRateLimitExceeded|429",
        AgentError(
            code="RATE_LIMITED",
            message="Google API rate limit exceeded",
            user_message="Google's rate limit was hit. Please try again in a few seconds.",
            recoverable=True,
        ),
    ),
    (
        "quota.*exceeded|dailyLimitExceeded",
        AgentError(
            code="QUOTA_EXCEEDED",
            message="Google API quota exceeded",
            user_message="The daily API quota has been exceeded. Please try again tomorrow.",
            recoverable=False,
        ),
    ),
    (
        "not found|404",
        AgentError(
            code="NOT_FOUND",
            message="The requested resource was not found",
            user_message="The requested item was not found. It may have been deleted or you may not have access.",
            recoverable=False,
        ),
    ),
    (
        "forbidden|403.*access",
        AgentError(
            code="FORBIDDEN",
            message="Access denied",
            user_message="You don't have permission to access this resource.",
            recoverable=False,
        ),
    ),
    (
        "backend error|500|503|internal error",
        AgentError(
            code="GOOGLE_SERVER_ERROR",
            message="Google server error",
            user_message="Google is experiencing issues right now. Please try again shortly.",
            recoverable=True,
        ),
    ),
    (
        "timeout|timed out|deadline exceeded",
        AgentError(
            code="TIMEOUT",
            message="Request timed out",
            user_message="The request took too long. Please try again.",
            recoverable=True,
        ),
    ),
    (
        "connection.*refused|connection.*reset|network",
        AgentError(
            code="NETWORK_ERROR",
            message="Network error",
            user_message="Could not connect to Google services. Please check your internet connection.",
            recoverable=True,
        ),
    ),
]


def classify_error(exc: Exception) -> AgentError:
    exc_str = str(exc).lower()
    for pattern, error in ERROR_PATTERNS:
        if re.search(pattern, exc_str, re.IGNORECASE):
            return AgentError(
                code=error.code,
                message=error.message,
                user_message=error.user_message,
                recoverable=error.recoverable,
            )
    return AgentError(
        code="UNKNOWN_ERROR",
        message=str(exc)[:200],
        user_message="An unexpected error occurred. Please try again.",
        recoverable=False,
    )


@dataclass
class AgentResult:
    success: bool
    data: Any = None
    error: str | None = None
    error_code: str | None = None
    user_message: str | None = None
    action: str = ""
    service: str = ""


def google_api_retry(max_retries: int = 3, base_delay: float = 1.0):
    """Decorator for Google API calls with exponential backoff + jitter."""

    def decorator(func):
        @functools.wraps(func)
        async def wrapper(*args, **kwargs):
            last_exc = None
            for attempt in range(max_retries + 1):
                try:
                    return await func(*args, **kwargs)
                except Exception as exc:
                    last_exc = exc
                    classified = classify_error(exc)
                    if not classified.recoverable or attempt == max_retries:
                        raise
                    delay = base_delay * (2**attempt) + random.uniform(0, 0.5)
                    logger.warning(
                        "Google API retry %d/%d for %s [%s]: %s (waiting %.1fs)",
                        attempt + 1,
                        max_retries,
                        func.__name__,
                        classified.code,
                        classified.message,
                        delay,
                    )
                    await asyncio.sleep(delay)
            raise last_exc  # type: ignore[misc]

        return wrapper

    return decorator


class BaseAgent(ABC):
    """Abstract agent interface for Gmail / GCal / Drive."""

    service_name: str = ""

    def __init__(self, credentials: Any, user_id: uuid.UUID, db: AsyncSession) -> None:
        self.credentials = credentials
        self.user_id = user_id
        self.db = db
        self.embedding_service = EmbeddingService()

    async def run(self, action: str, params: dict[str, Any], context: dict[str, Any] | None = None) -> AgentResult:
        method = getattr(self, action, None)
        if method is None:
            return AgentResult(
                success=False,
                error=f"Unknown action: {action}",
                error_code="INVALID_ACTION",
                user_message=f"The action '{action}' is not supported for {self.service_name}.",
                action=action,
                service=self.service_name,
            )
        try:
            if context:
                params["_context"] = context
            result = await method(**params)
            return AgentResult(success=True, data=result, action=action, service=self.service_name)
        except Exception as exc:
            classified = classify_error(exc)
            logger.error(
                "Agent %s.%s failed [%s]: %s",
                self.service_name, action, classified.code, classified.message,
            )
            return AgentResult(
                success=False,
                error=classified.message,
                error_code=classified.code,
                user_message=classified.user_message,
                action=action,
                service=self.service_name,
            )

    @abstractmethod
    async def search(self, query: str = "", **kwargs: Any) -> list[dict[str, Any]]:
        """Semantic search using embeddings + metadata filters."""

    @abstractmethod
    async def get_context(self, resource_id: str) -> dict[str, Any]:
        """Retrieve full content for LLM reasoning."""

    @abstractmethod
    async def sync(self) -> int:
        """Sync data from Google API into local cache. Returns items synced."""
