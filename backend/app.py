"""FastAPI wiring: dependency providers, routes and the static frontend mount.

Run either way:

    python backend/app.py
    python -m uvicorn backend.app:app --host 127.0.0.1 --port 8001
"""

from __future__ import annotations

import os
import sys

# `python backend/app.py` executes this file as a top-level module, so the
# repository root must be importable for the `backend.*` package imports below.
if __package__ in (None, ""):
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import logging
from typing import Callable, Optional

import httpx
from fastapi import Body, Depends, FastAPI, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

from backend.analysis_service import AnalysisService
from backend.config import Settings, get_settings
from backend.credentials import resolve_credential_async
from backend.github_client import GitHubAPIError, GitHubClient
from backend.llm import LLMProviderFactory
from backend.models import RepoRequest, TokenRequest
from backend.repository import AnalysisRepository

logger = logging.getLogger(__name__)

# A token sent as a header never lands in URLs, history, logs or Referer.
TOKEN_HEADER = "x-github-token"

settings = get_settings()

app = FastAPI(title="OSS Contributor Assistant", version="1.1.0")

# Local-only origins by default: the served UI and any localhost dev port. The
# UI is same-origin because this app serves it. Override with
# ALLOWED_ORIGIN_REGEX when deploying.
app.add_middleware(
    CORSMiddleware,
    allow_origin_regex=settings.allowed_origin_regex,
    allow_credentials=False,
    allow_methods=["GET", "POST", "OPTIONS"],
    allow_headers=["*"],
)


# --------------------------------------------------------------------- errors
@app.exception_handler(GitHubAPIError)
async def github_error_handler(_request, exc: GitHubAPIError) -> JSONResponse:
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


# ---------------------------------------------------------------- dependencies
def get_github_client_factory(
    config: Settings = Depends(get_settings),
) -> Callable[[Optional[str]], GitHubClient]:
    """Return a factory so each request can use its own token."""

    def factory(token: Optional[str] = None) -> GitHubClient:
        return GitHubClient(token=token, timeout=config.github_timeout)

    return factory


def get_llm_factory(config: Settings = Depends(get_settings)) -> LLMProviderFactory:
    return LLMProviderFactory(config)


def get_repository(config: Settings = Depends(get_settings)) -> AnalysisRepository:
    return AnalysisRepository(config.data_dir, ttl_seconds=config.cache_ttl_seconds)


def get_analysis_service(
    github_factory: Callable = Depends(get_github_client_factory),
    llm_factory: LLMProviderFactory = Depends(get_llm_factory),
    repository: AnalysisRepository = Depends(get_repository),
    config: Settings = Depends(get_settings),
) -> AnalysisService:
    return AnalysisService(
        github_factory=github_factory,
        llm_factory=llm_factory,
        repository=repository,
        settings=config,
    )


# ---------------------------------------------------------------------- routes
@app.post("/analyze")
async def analyze(
    request: RepoRequest,
    service: AnalysisService = Depends(get_analysis_service),
) -> dict:
    try:
        return await service.analyze(request)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/analyze/{owner}/{repo}")
async def get_cached(
    owner: str,
    repo: str,
    service: AnalysisService = Depends(get_analysis_service),
) -> dict:
    try:
        return await service.get_cached(owner, repo)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/github/rate-limit")
async def github_rate_limit(
    github_token: Optional[str] = Header(default=None, alias=TOKEN_HEADER),
    github_factory: Callable = Depends(get_github_client_factory),
) -> dict:
    return await _rate_limit_payload(github_token, github_factory)


@app.post("/github/rate-limit")
async def github_rate_limit_with_token(
    payload: TokenRequest = Body(default=None),
    github_factory: Callable = Depends(get_github_client_factory),
) -> dict:
    """Same quota check, for clients that prefer to send the token in a body."""

    return await _rate_limit_payload(
        payload.github_token if payload else None, github_factory
    )


async def _rate_limit_payload(
    token: Optional[str], github_factory: Callable
) -> dict:
    credential = await resolve_credential_async(token)
    client = github_factory(credential.token)
    try:
        rate = await client.get_rate_limit()
    except (GitHubAPIError, httpx.HTTPError) as exc:
        logger.info("Rate limit check failed: %s", exc)
        return {
            "authenticated": credential.authenticated,
            "limit": 60,
            "remaining": 0,
            "source": credential.source,
            "error": str(exc),
        }
    return {
        "authenticated": credential.authenticated,
        "limit": rate.get("limit", 60),
        "remaining": rate.get("remaining", 0),
        "reset": rate.get("reset"),
        "source": credential.source,
    }


@app.get("/health")
async def health() -> dict:
    return {"status": "ok"}


@app.get("/config")
async def public_config(config: Settings = Depends(get_settings)) -> dict:
    """Read-only backend info so the UI only offers models the backend accepts."""

    backend = (config.llm_backend or "ollama").strip().lower()
    factory = LLMProviderFactory(config)
    return {
        "llm_backend": backend,
        "default_model": factory.default_model(),
        "model_options": (
            list(config.model_options) if backend in ("ollama", "local") else []
        ),
    }


FRONTEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "frontend"))
if os.path.exists(FRONTEND_DIR):
    app.mount("/", StaticFiles(directory=FRONTEND_DIR, html=True), name="frontend")


if __name__ == "__main__":
    import uvicorn

    port = int(os.getenv("PORT", "8001"))
    # Import string keeps --reload working; the repository root is already on
    # sys.path from the bootstrap above.
    uvicorn.run("backend.app:app", host="127.0.0.1", port=port, reload=True)
