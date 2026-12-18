"""Shared fixtures: a fake GitHub API, a fake LLM provider and an isolated cache."""

from __future__ import annotations

import base64
import sys
from pathlib import Path
from typing import Optional

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import credentials
from backend.app import (
    app,
    get_github_client_factory,
    get_llm_factory,
    get_repository,
)
from backend.config import Settings, get_settings
from backend.github_client import GitHubClient
from backend.llm.base import LLMError, LLMProvider
from backend.repository import AnalysisRepository


def encoded(text: str) -> dict:
    return {
        "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
        "html_url": "https://github.com/octocat/Hello-World/blob/main/README.md",
    }


class FakeGitHub:
    """In-memory stand-in for the GitHub REST API."""

    def __init__(self) -> None:
        self.repo = {
            "full_name": "octocat/Hello-World",
            "html_url": "https://github.com/octocat/Hello-World",
            "description": "My first repository on GitHub!",
            "stargazers_count": 1234,
            "default_branch": "main",
            "pushed_at": "2026-01-01T00:00:00Z",
            "license": {"spdx_id": "MIT"},
            "language": "Python",
        }
        self.readme = "# Hello World\n\nRun `pytest` before opening a PR."
        self.contributing = "Please target main and use Conventional Commits."
        self.license_text = "MIT License"
        self.issues = [
            {
                "number": 7,
                "title": "Fix typo in README",
                "body": "Small docs fix.",
                "labels": [{"name": "good first issue"}],
                "html_url": "https://github.com/octocat/Hello-World/issues/7",
            }
        ]
        self.commit = {
            "sha": "abc1234def5678",
            "html_url": "https://github.com/octocat/Hello-World/commit/abc1234def5678",
            "commit": {
                "message": "docs: fix typo\n\nbody",
                "committer": {"date": "2026-01-01T00:00:00Z"},
            },
        }
        self.rate = {"limit": 5000, "remaining": 4999, "reset": 1767225600}
        self.overrides: dict = {}
        self.calls: list = []
        self.requests: list = []

    def calls_to(self, needle: str) -> list:
        return [path for path in self.calls if needle in path]

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        self.calls.append(path)
        self.requests.append({"path": path, "headers": dict(request.headers)})

        if path in self.overrides:
            # Either a ready-made response or a coroutine the test wants the
            # transport to raise from (transport-failure simulation).
            return self.overrides[path]
        if path == "/rate_limit":
            return httpx.Response(200, json={"rate": self.rate})
        if path.endswith("/readme"):
            if self.readme is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json=encoded(self.readme))
        if "/contents/" in path:
            if self.contributing is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json=encoded(self.contributing))
        if path.endswith("/license"):
            if self.license_text is None:
                return httpx.Response(404, json={"message": "Not Found"})
            return httpx.Response(200, json=encoded(self.license_text))
        if path.endswith("/issues"):
            return httpx.Response(200, json=self.issues)
        if path.endswith("/commits"):
            return httpx.Response(200, json=[self.commit] if self.commit else [])
        if path.count("/") == 3:
            return httpx.Response(200, json=self.repo)
        return httpx.Response(404, json={"message": "Not Found"})

    @property
    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)


class FakeProvider(LLMProvider):
    """Records prompts and can simulate an outage."""

    name = "fake"

    def __init__(self, summary: str = "FAKE SUMMARY", resolved_model: str = "fake:1b") -> None:
        super().__init__(model="")
        self.summary = summary
        self.resolved_model = resolved_model
        self.error: Optional[LLMError] = None
        self.prompts: list = []

    async def generate(self, prompt: str) -> str:
        self.prompts.append(prompt)
        if self.error is not None:
            raise self.error
        self.model = self.resolved_model
        return self.summary


class FakeLLMFactory:
    def __init__(self, provider: FakeProvider, default: str = "") -> None:
        self.provider = provider
        self.default = default
        self.requested_models: list = []

    def default_model(self) -> str:
        return self.default

    def backend(self) -> str:
        return "fake"

    def create(self, model: Optional[str] = None) -> FakeProvider:
        self.requested_models.append(model)
        return self.provider


@pytest.fixture(autouse=True)
def _offline_credentials(monkeypatch):
    """Never touch the real Git Credential Manager or ambient tokens."""

    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.setattr(credentials, "_query_git_credential_manager", lambda: None)
    credentials.clear_token_cache()
    yield
    credentials.clear_token_cache()


@pytest.fixture
def fake_github() -> FakeGitHub:
    return FakeGitHub()


@pytest.fixture
def provider() -> FakeProvider:
    return FakeProvider()


@pytest.fixture
def llm(provider: FakeProvider) -> FakeLLMFactory:
    return FakeLLMFactory(provider)


@pytest.fixture
def repository(tmp_path) -> AnalysisRepository:
    return AnalysisRepository(str(tmp_path / "data"), ttl_seconds=3600)


@pytest.fixture
async def client(fake_github, llm, repository, tmp_path):
    app.dependency_overrides[get_settings] = lambda: Settings(
        data_dir=str(tmp_path / "data"),
        llm_backend="ollama",
        default_model="",
    )
    app.dependency_overrides[get_github_client_factory] = lambda: (
        lambda token=None: GitHubClient(token=token, transport=fake_github.transport)
    )
    app.dependency_overrides[get_llm_factory] = lambda: llm
    app.dependency_overrides[get_repository] = lambda: repository

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as async_client:
        yield async_client

    app.dependency_overrides.clear()


def analyze_body(**overrides) -> dict:
    body = {"repo_url": "https://github.com/octocat/Hello-World", "expert": False}
    body.update(overrides)
    return body
