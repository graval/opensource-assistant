"""Provider-agnostic LLM contract."""

from __future__ import annotations

from abc import ABC, abstractmethod

class LLMError(RuntimeError):
    """The backend could not produce a completion (unreachable, timeout, ...)."""


def normalize_model_name(model: str) -> str:
    """Repair known-bad model identifiers and strip whitespace."""

    clean = (model or "").strip()
    if clean.startswith("llma") and not clean.startswith("llama"):
        clean = "llama" + clean[4:]
    return clean


class LLMProvider(ABC):
    """A text-completion backend.

    Implementations must raise :class:`LLMError` rather than returning error
    strings so callers can distinguish a real summary from a failure and avoid
    caching failures.
    """

    name = "base"

    def __init__(self, model: str = "") -> None:
        self.model = normalize_model_name(model)

    @abstractmethod
    async def generate(self, prompt: str) -> str:
        """Return the completion text for ``prompt``."""

    async def installed_models(self) -> list:
        """Return locally available model identifiers, if the backend knows."""

        return []
