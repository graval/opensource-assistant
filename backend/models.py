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
