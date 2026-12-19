"""GitHub credential discovery.

Resolution order, highest priority first:

1. Token explicitly supplied with the request.
2. ``GITHUB_TOKEN`` / ``GH_TOKEN`` environment variables.
3. Git Credential Manager via ``git credential fill``.

The Git Credential Manager lookup shells out, so its result is cached briefly
to avoid spawning a subprocess on every request. The cache lives in memory only;
tokens are never persisted.
"""

from __future__ import annotations

import asyncio
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Optional

_TOKEN_CACHE_TTL_SECONDS = 300.0

_cached_token: Optional[str] = None
_cached_at: float = 0.0
_gcm_checked = False
_lock = threading.Lock()


@dataclass(frozen=True)
class Credential:
    """A resolved GitHub credential plus where it came from."""

    token: Optional[str] = None
    source: str = "Unauthenticated (60/hr)"

    @property
    def authenticated(self) -> bool:
        return bool(self.token)


def clear_token_cache() -> None:
    """Reset the cached Git Credential Manager lookup (used by tests)."""

    global _cached_token, _cached_at, _gcm_checked
    with _lock:
        _cached_token = None
        _cached_at = 0.0
        _gcm_checked = False


def _query_git_credential_manager() -> Optional[str]:
    env = dict(os.environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    try:
        proc = subprocess.run(
            ["git", "credential", "fill"],
            input="protocol=https\nhost=github.com\n\n",
            capture_output=True,
            text=True,
            timeout=3.0,
            env=env,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    if proc.returncode != 0:
        return None

    for line in proc.stdout.splitlines():
        if line.startswith("password="):
            token = line.split("=", 1)[1].strip()
            if token:
                return token
    return None


def _cached_gcm_token() -> Optional[str]:
    global _cached_token, _cached_at, _gcm_checked

    now = time.monotonic()
    with _lock:
        if _gcm_checked and now - _cached_at < _TOKEN_CACHE_TTL_SECONDS:
            return _cached_token

    token = _query_git_credential_manager()
    with _lock:
        _cached_token = token
        _cached_at = now
        _gcm_checked = True
    return token


def resolve_credential(request_token: Optional[str] = None) -> Credential:
    """Resolve the credential to use, synchronously (may spawn a subprocess)."""

    if request_token and request_token.strip():
        return Credential(request_token.strip(), "Provided Token")

    env_token = os.getenv("GITHUB_TOKEN") or os.getenv("GH_TOKEN")
    if env_token and env_token.strip():
        return Credential(env_token.strip(), "Environment Variable")

    gcm_token = _cached_gcm_token()
    if gcm_token:
        return Credential(gcm_token, "Git Credential Manager")

    return Credential(None, "Unauthenticated (60/hr)")


async def resolve_credential_async(request_token: Optional[str] = None) -> Credential:
    """Async wrapper so the subprocess call never blocks the event loop."""

    return await asyncio.to_thread(resolve_credential, request_token)
