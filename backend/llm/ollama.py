"""Ollama provider (fully local inference)."""

from __future__ import annotations

import logging
from typing import Optional

import httpx

from .base import LLMError, LLMProvider, normalize_model_name

logger = logging.getLogger(__name__)


class OllamaProvider(LLMProvider):
    name = "ollama"

    def __init__(
        self,
        host: str = "http://localhost:11434",
        model: str = "",
        timeout: float = 60.0,
        model_preferences: Optional[tuple] = None,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        super().__init__(model)
        self.host = host.rstrip("/")
        self.timeout = timeout
        self.model_preferences = model_preferences or ()
        self._transport = transport

    def _client(self, timeout: float) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=timeout, transport=self._transport)

    async def installed_models(self) -> list:
        try:
            async with self._client(3.0) as client:
                resp = await client.get(f"{self.host}/api/tags")
        except httpx.HTTPError as exc:
            logger.info("Ollama not reachable at %s: %s", self.host, exc)
            return []
        if resp.status_code != 200:
            return []
        return [m.get("name", "") for m in (resp.json().get("models") or []) if m.get("name")]

    async def _resolve_model(self) -> str:
        if self.model:
            return self.model

        installed = await self.installed_models()
        for preferred in self.model_preferences:
            for name in installed:
                if preferred in name:
                    return normalize_model_name(name)
        if installed:
            return normalize_model_name(installed[0])
        return ""

    async def generate(self, prompt: str) -> str:
        model = await self._resolve_model()
        if not model:
            raise LLMError("No Ollama model is available. Run `ollama pull llama3.2:1b` and retry.")

        try:
            async with self._client(self.timeout) as client:
                resp = await client.post(
                    f"{self.host}/api/generate",
                    json={
                        "model": model,
                        "prompt": prompt,
                        "stream": False,
                        "options": {"temperature": 0.2},
                    },
                )
        except httpx.TimeoutException:
            raise LLMError(
                f"Ollama inference ({model}) timed out after {int(self.timeout)}s. "
                "Try a smaller model or raise LLM_TIMEOUT_SECONDS."
            ) from None
        except httpx.HTTPError as exc:
            raise LLMError(f"Ollama unavailable at {self.host}: {exc!r}") from None

        if resp.status_code != 200:
            raise LLMError(f"Ollama error ({resp.status_code}) using model '{model}': {resp.text}")

        text = (resp.json().get("response") or "").strip()
        if not text:
            raise LLMError(f"Ollama returned an empty completion for model '{model}'.")

        self.model = model
        return text
