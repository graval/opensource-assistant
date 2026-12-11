"""Request/response schemas shared by the API layer."""

from __future__ import annotations

from typing import Optional

from pydantic import BaseModel


class RepoRequest(BaseModel):
    repo_url: str
    expert: Optional[bool] = False
    github_token: Optional[str] = None
    model: Optional[str] = None
    # Explicit cache bypass. ``expert`` no longer doubles as a refresh flag.
    refresh: Optional[bool] = False


class TokenRequest(BaseModel):
    """Token submission for the rate-limit endpoint.

    A body, not a query parameter: query strings end up in browser history,
    proxy and access logs, monitoring tooling and ``Referer`` headers.
    """

    github_token: Optional[str] = None
