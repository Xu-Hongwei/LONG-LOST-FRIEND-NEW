from __future__ import annotations

import logging
from typing import Any

from .results import ModelResult, value_adapter

import httpx


logger = logging.getLogger(__name__)


class LlmEmbeddingMixin:
    def embedding_configured(self) -> bool:
        return self.embedding_provider is not None

    def embedding_provider_name(self) -> str | None:
        if not self.embedding_provider:
            return None
        return f"{self.embedding_provider['name']}:{self.embedding_provider['model']}"

    @value_adapter
    async def embed_texts(self, texts: list[str]) -> list[list[float]]:
        return (await self.embed_texts_result(texts)).value

    async def embed_texts_result(self, texts: list[str]) -> ModelResult[list[list[float]]]:
        clean_texts = [text.strip() for text in texts if text and text.strip()]
        if not clean_texts:
            return ModelResult([])
        if not self.embedding_provider:
            return ModelResult([], error="not_configured")
        body = {
            "model": self.embedding_provider["model"],
            "input": clean_texts,
        }
        headers = {
            "Authorization": f"Bearer {self.embedding_provider['api_key']}",
            "Content-Type": "application/json",
        }
        timeout = self.embedding_provider["timeout_ms"] / 1000
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                response = await client.post(
                    f"{self.embedding_provider['base_url'].rstrip('/')}/embeddings",
                    headers=headers,
                    json=body,
                )
                response.raise_for_status()
            payload = response.json()
            vectors = [item["embedding"] for item in sorted(payload.get("data", []), key=lambda item: item.get("index", 0))]
            return ModelResult([[float(value) for value in vector] for vector in vectors])
        except Exception as exc:
            logger.warning("embedding failed: %s", exc)
            return ModelResult([], error=type(exc).__name__)
