"""Runtime configuration.

All environment coupling lives here so the rest of the codebase receives plain
values through a single ``Settings`` object instead of reading ``os.environ``
in every module.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Optional

# Unset means "auto": the Ollama provider probes `/api/tags` and picks an
# installed model using MODEL_PREFERENCES instead of failing on a model that is
# not installed.
DEFAULT_MODEL = ""

# Order in which auto-detection prefers locally installed Ollama models.
MODEL_PREFERENCES = ("gemma4:12b", "gemma", "llama3.2:1b", "llama3.2")

# Concrete model names offered in the UI when the Ollama backend is active.
# (MODEL_PREFERENCES includes substring preferences that are not model names.)
MODEL_OPTIONS = ("gemma4:12b", "llama3.2:1b", "llama3.2:3b")

# Local development origins only. The frontend is served by this same app, so
# the UI is same-origin; the localhost entries exist for dev servers and the
# `file://`-free workflow. Override with ALLOWED_ORIGIN_REGEX if you serve the
# frontend from somewhere else. Deliberately excludes the `null` origin, which
# any local file or sandboxed page can claim.
DEFAULT_ALLOWED_ORIGIN_REGEX = r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$"


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, "").strip() or default)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    """Immutable view of the runtime environment."""

    data_dir: str
    ollama_host: str = "http://localhost:11434"
    default_model: str = DEFAULT_MODEL
    llm_backend: str = "ollama"
    gemini_api_key: Optional[str] = None
    gemini_model: str = "gemini-2.0-flash"
    github_timeout: float = 25.0
    llm_timeout: float = 60.0
    cache_ttl_seconds: int = 86400
    allowed_origin_regex: str = DEFAULT_ALLOWED_ORIGIN_REGEX
    model_preferences: tuple = field(default=MODEL_PREFERENCES)
    model_options: tuple = field(default=MODEL_OPTIONS)

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = os.getenv("DATA_DIR") or os.path.abspath(
            os.path.join(os.path.dirname(__file__), "..", "data")
        )
        os.makedirs(data_dir, exist_ok=True)
        return cls(
            data_dir=data_dir,
            ollama_host=os.getenv("OLLAMA_HOST", "http://localhost:11434"),
            default_model=(os.getenv("OLLAMA_MODEL") or "").strip(),
            llm_backend=(os.getenv("LLM_BACKEND") or "ollama").strip().lower(),
            gemini_api_key=(os.getenv("GEMINI_API_KEY") or "").strip() or None,
            gemini_model=os.getenv("GEMINI_MODEL", "gemini-2.0-flash"),
            github_timeout=_env_float("GITHUB_TIMEOUT_SECONDS", 25.0),
            llm_timeout=_env_float("LLM_TIMEOUT_SECONDS", 60.0),
            cache_ttl_seconds=_env_int("CACHE_TTL_SECONDS", 86400),
            allowed_origin_regex=os.getenv(
                "ALLOWED_ORIGIN_REGEX", DEFAULT_ALLOWED_ORIGIN_REGEX
            ),
        )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """FastAPI dependency returning the process-wide settings."""

    return Settings.from_env()
