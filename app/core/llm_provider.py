from __future__ import annotations

import json
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

import google.generativeai as genai
import openai

from app.config import settings

logger = logging.getLogger(__name__)


@dataclass
class LLMResponse:
    content: str
    provider: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)
    raw: Any = None


class LLMProvider(ABC):
    name: str

    @abstractmethod
    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        response_format: dict | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse: ...

    @abstractmethod
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


# ─── OpenAI ──────────────────────────────────────────────────────

class OpenAIProvider(LLMProvider):
    name = "openai"

    def __init__(self) -> None:
        self._client = openai.AsyncOpenAI(api_key=settings.OPENAI_API_KEY)

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        response_format: dict | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        kwargs: dict[str, Any] = {
            "model": settings.OPENAI_CHAT_MODEL,
            "messages": messages,
            "temperature": temperature,
        }
        if response_format:
            kwargs["response_format"] = response_format

        resp = await self._client.chat.completions.create(**kwargs)
        choice = resp.choices[0]
        return LLMResponse(
            content=choice.message.content or "",
            provider=self.name,
            model=resp.model,
            usage={
                "prompt_tokens": resp.usage.prompt_tokens if resp.usage else 0,
                "completion_tokens": resp.usage.completion_tokens if resp.usage else 0,
            },
            raw=resp,
        )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        resp = await self._client.embeddings.create(
            model=settings.OPENAI_EMBEDDING_MODEL,
            input=texts,
        )
        return [item.embedding for item in resp.data]


# ─── Google Gemini ───────────────────────────────────────────────

class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(self) -> None:
        genai.configure(api_key=settings.GOOGLE_GEMINI_API_KEY)

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        response_format: dict | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        model = genai.GenerativeModel(settings.GEMINI_CHAT_MODEL)

        gemini_history = []
        system_instruction = None
        for msg in messages:
            role = msg["role"]
            content = msg["content"]
            if role == "system":
                system_instruction = content
            elif role == "user":
                gemini_history.append({"role": "user", "parts": [content]})
            elif role == "assistant":
                gemini_history.append({"role": "model", "parts": [content]})

        if system_instruction:
            model = genai.GenerativeModel(
                settings.GEMINI_CHAT_MODEL,
                system_instruction=system_instruction,
            )

        generation_config = genai.types.GenerationConfig(temperature=temperature)
        if response_format and response_format.get("type") == "json_object":
            generation_config = genai.types.GenerationConfig(
                temperature=temperature,
                response_mime_type="application/json",
            )

        response = await model.generate_content_async(
            gemini_history,
            generation_config=generation_config,
        )

        text = response.text or ""
        usage = {}
        if hasattr(response, "usage_metadata") and response.usage_metadata:
            usage = {
                "prompt_tokens": getattr(response.usage_metadata, "prompt_token_count", 0),
                "completion_tokens": getattr(response.usage_metadata, "candidates_token_count", 0),
            }

        return LLMResponse(
            content=text,
            provider=self.name,
            model=settings.GEMINI_CHAT_MODEL,
            usage=usage,
            raw=response,
        )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        results = []
        for text in texts:
            result = genai.embed_content(
                model=f"models/{settings.GEMINI_EMBEDDING_MODEL}",
                content=text,
                task_type="retrieval_document",
            )
            results.append(result["embedding"])
        return results


# ─── Fallback wrapper ────────────────────────────────────────────

class FallbackLLMProvider(LLMProvider):
    """Tries the primary provider first; on any error falls back to secondary."""

    name = "fallback"

    def __init__(
        self,
        primary: LLMProvider | None = None,
        secondary: LLMProvider | None = None,
    ) -> None:
        self._primary = primary or OpenAIProvider()
        self._secondary = secondary or GeminiProvider()

    async def chat(
        self,
        messages: list[dict[str, str]],
        *,
        response_format: dict | None = None,
        temperature: float = 0.0,
    ) -> LLMResponse:
        try:
            resp = await self._primary.chat(messages, response_format=response_format, temperature=temperature)
            logger.debug("LLM chat served by %s", self._primary.name)
            return resp
        except Exception as exc:
            logger.warning("Primary LLM (%s) failed: %s – falling back to %s", self._primary.name, exc, self._secondary.name)
            resp = await self._secondary.chat(messages, response_format=response_format, temperature=temperature)
            return resp

    async def embed(self, texts: list[str]) -> list[list[float]]:
        try:
            result = await self._primary.embed(texts)
            logger.debug("Embedding served by %s", self._primary.name)
            return result
        except Exception as exc:
            logger.warning("Primary embedder (%s) failed: %s – falling back to %s", self._primary.name, exc, self._secondary.name)
            return await self._secondary.embed(texts)


def get_llm_provider() -> FallbackLLMProvider:
    return FallbackLLMProvider()
