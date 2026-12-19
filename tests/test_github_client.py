"""GitHub client tests: error classification and optional-fetch degradation."""

from __future__ import annotations

import base64

import httpx
import pytest

from backend.github_client import GitHubAPIError, GitHubClient


def transport(handler) -> httpx.MockTransport:
    return httpx.MockTransport(handler)


def client(handler) -> GitHubClient:
    return GitHubClient(token="t", transport=transport(handler))


def rate_limited(status_code: int = 403) -> httpx.Response:
    return httpx.Response(
        status_code,
        headers={"x-ratelimit-remaining": "0", "x-ratelimit-reset": "1767225600"},
        json={"message": "API rate limit exceeded"},
    )


def encoded(text: str) -> dict:
    return {
        "content": base64.b64encode(text.encode("utf-8")).decode("ascii"),
        "html_url": "https://github.com/octocat/Hello-World/blob/main/FILE",
    }


# ---------------------------------------------------------------- classification
async def test_rate_limited_403_is_mapped_to_429():
    def handler(request):
        return rate_limited()

    with pytest.raises(GitHubAPIError) as excinfo:
        await client(handler).get("repos/octocat/Hello-World")

    assert excinfo.value.status_code == 429
    assert "rate limit" in excinfo.value.detail.lower()


async def test_forbidden_without_rate_limit_stays_403():
    def handler(request):
        return httpx.Response(403, text="Resource not accessible by integration")

    with pytest.raises(GitHubAPIError) as excinfo:
        await client(handler).get("repos/octocat/Hello-World")

    assert excinfo.value.status_code == 403


async def test_not_found_is_reported_as_404():
    def handler(request):
        return httpx.Response(404, json={"message": "Not Found"})

    with pytest.raises(GitHubAPIError) as excinfo:
        await client(handler).get("repos/octocat/Hello-World/readme")

    assert excinfo.value.status_code == 404


# ------------------------------------------------------------- optional fetches
async def test_readme_degrades_on_404_but_raises_on_rate_limit():
    async def degrade(request):
        assert request.url.path.endswith("/readme")
        return httpx.Response(404, json={"message": "Not Found"})

    result = await client(degrade).get_readme("octocat", "Hello-World")
    assert result["content"] == ""
    assert result["html_url"].endswith("/blob/main/README.md")

    async def reject(request):
        return rate_limited()

    with pytest.raises(GitHubAPIError) as excinfo:
        await client(reject).get_readme("octocat", "Hello-World")
    assert excinfo.value.status_code == 429


async def test_license_degrades_on_404_but_raises_on_rate_limit():
    async def degrade(request):
        return httpx.Response(404, json={"message": "Not Found"})

    assert await client(degrade).get_license("octocat", "Hello-World") == ""

    async def reject(request):
        return rate_limited()

    with pytest.raises(GitHubAPIError) as excinfo:
        await client(reject).get_license("octocat", "Hello-World")
    assert excinfo.value.status_code == 429


async def test_contributing_rate_limit_is_not_swallowed():
    """A rate limit must abort the candidate loop, not fall through to the next."""

    requests = []

    def handler(request):
        requests.append(request.url.path)
        return rate_limited()

    with pytest.raises(GitHubAPIError) as excinfo:
        await client(handler).get_contributing("octocat", "Hello-World")
    assert excinfo.value.status_code == 429
    assert requests, "the first candidate should have been attempted"


async def test_contributing_missing_candidates_fall_through():
    def handler(request):
        return httpx.Response(404, json={"message": "Not Found"})

    result = await client(handler).get_contributing("octocat", "Hello-World")
    assert result["content"] == ""


async def test_contributing_returns_first_non_empty_candidate():
    seen = []

    def handler(request):
        seen.append(request.url.path)
        if request.url.path.endswith("docs/CONTRIBUTING.md"):
            return httpx.Response(200, json=encoded("Fork and branch off develop."))
        return httpx.Response(404, json={"message": "Not Found"})

    result = await client(handler).get_contributing("octocat", "Hello-World")
    assert result["content"] == "Fork and branch off develop."
    assert not any(path.endswith("contributing.rst") for path in seen)


async def test_issues_degrades_on_404_but_raises_on_rate_limit():
    async def degrade(request):
        return httpx.Response(404, json={"message": "Not Found"})

    assert await client(degrade).get_open_issues("octocat", "Hello-World") == []

    async def reject(request):
        return rate_limited()

    with pytest.raises(GitHubAPIError) as excinfo:
        await client(reject).get_open_issues("octocat", "Hello-World")
    assert excinfo.value.status_code == 429


async def test_latest_commit_degrades_on_404_but_raises_on_rate_limit():
    async def degrade(request):
        return httpx.Response(404, json={"message": "Not Found"})

    assert (await client(degrade).get_latest_commit("octocat", "Hello-World"))["short_sha"] == "N/A"

    async def reject(request):
        return rate_limited()

    with pytest.raises(GitHubAPIError) as excinfo:
        await client(reject).get_latest_commit("octocat", "Hello-World")
    assert excinfo.value.status_code == 429


# ------------------------------------------------------------------- happy paths
async def test_open_issues_skips_pull_requests():
    def handler(request):
        return httpx.Response(
            200,
            json=[
                {"number": 1, "title": "Bug", "labels": [{"name": "bug"}], "html_url": "u1"},
                {
                    "number": 2,
                    "title": "PR",
                    "pull_request": {"url": "u2"},
                    "html_url": "u2",
                },
            ],
        )

    issues = await client(handler).get_open_issues("octocat", "Hello-World")
    assert [issue["number"] for issue in issues] == [1]


async def test_latest_commit_uses_first_commit_fields():
    def handler(request):
        return httpx.Response(
            200,
            json=[
                {
                    "sha": "abcdef1234567",
                    "html_url": "https://github.com/octocat/Hello-World/commit/abcdef1234567",
                    "commit": {
                        "message": "fix: something\n\nbody text",
                        "committer": {"date": "2026-01-01T00:00:00Z"},
                    },
                }
            ],
        )

    commit = await client(handler).get_latest_commit("octocat", "Hello-World")
    assert commit["short_sha"] == "abcdef1"
    assert commit["message"] == "fix: something"
    assert commit["date"] == "2026-01-01T00:00:00Z"


async def test_authorization_header_is_set_only_with_a_token():
    seen = {}

    def handler(request):
        seen["auth"] = request.headers.get("authorization")
        return httpx.Response(200, json={})

    await GitHubClient(token="tok", transport=transport(handler)).get("rate_limit")
    assert seen["auth"] == "Bearer tok"

    await GitHubClient(transport=transport(handler)).get("rate_limit")
    assert seen["auth"] is None