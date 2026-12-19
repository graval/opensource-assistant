"""Provider selection.

This is the single place that knows which concrete backend is active. Adding a
provider means adding a branch here; routes stay untouched.
"""

from __future__ import annotations

from typing import Optional

from ..config import Settings
from .base import LLMProvider, normalize_model_name
from .gemini import GeminiProvider
from .ollama import OllamaProvider


class LLMProviderFactory:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def _backend(self) -> str:
        return (self.settings.llm_backend or "ollama").strip().lower()

    def default_model(self) -> str:
        """Default model for the *active* backend.

        Ollama and Gemini model names are not interchangeable, so a Gemini
        deployment must not inherit ``OLLAMA_MODEL`` (and vice versa).
        """

        if self._backend() == "gemini":
            return normalize_model_name(self.settings.gemini_model)
        return normalize_model_name(self.settings.default_model)

    def backend(self) -> str:
        """Identifier of the active backend (``ollama`` or ``gemini``)."""

        return self._backend()

    def create(self, model: Optional[str] = None) -> LLMProvider:
        backend = self._backend()
        requested = normalize_model_name(model) or self.default_model()

        if backend == "gemini":
            return GeminiProvider(
                api_key=self.settings.gemini_api_key,
                model=requested,
                timeout=self.settings.llm_timeout,
            )

        if backend not in ("ollama", "local"):
            raise ValueError(
                f"Unknown LLM_BACKEND '{backend}'. Supported values: ollama, gemini."
            )

        return OllamaProvider(
            host=self.settings.ollama_host,
            model=requested,
            timeout=self.settings.llm_timeout,
            model_preferences=self.settings.model_preferences,
        )
