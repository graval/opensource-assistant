"""Google Gemini provider (optional, opt-in via ``LLM_BACKEND=gemini``)."""

from __future__ import annotations

from typing import Optional

import httpx

from .base import LLMError, LLMProvider

_ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class GeminiProvider(LLMProvider):
    name = "gemini"

    def __init__(
        self,
        api_key: Optional[str],
        model: str = "gemini-2.0-flash",
        timeout: float = 60.0,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        super().__init__(model)
        self.api_key = api_key
        self.timeout = timeout
        self._transport = transport

    async def generate(self, prompt: str) -> str:
        if not self.api_key:
            raise LLMError("Gemini backend selected but GEMINI_API_KEY is not set.")

        payload = {
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2},
        }

        try:
            async with httpx.AsyncClient(timeout=self.timeout, transport=self._transport) as client:
                resp = await client.post(
                    _ENDPOINT.format(model=self.model),
                    headers={"x-goog-api-key": self.api_key},
                    json=payload,
                )
        except httpx.TimeoutException:
            raise LLMError(
                f"Gemini inference ({self.model}) timed out after {int(self.timeout)}s."
            ) from None
        except httpx.HTTPError as exc:
            raise LLMError(f"Gemini unavailable: {exc!r}") from None

        if resp.status_code != 200:
            raise LLMError(f"Gemini error ({resp.status_code}): {resp.text}")

        candidates = (resp.json() or {}).get("candidates") or []
        try:
            parts = candidates[0]["content"]["parts"]
            text = "".join(part.get("text", "") for part in parts).strip()
        except (IndexError, KeyError, TypeError):
            text = ""

        if not text:
            raise LLMError(f"Gemini returned an empty completion for model '{self.model}'.")
        return text
