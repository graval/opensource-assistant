"""LLM provider interface and implementations.

Route handlers depend only on :class:`LLMProvider`, so adding a backend means
adding a module and registering it in :mod:`backend.llm.factory`; no endpoint
changes are required.
"""

from .base import LLMError, LLMProvider, normalize_model_name
from .factory import LLMProviderFactory

__all__ = ["LLMError", "LLMProvider", "LLMProviderFactory", "normalize_model_name"]
