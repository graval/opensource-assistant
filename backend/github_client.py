"""GitHub REST API adapter.

The client is deliberately framework agnostic: it raises :class:`GitHubAPIError`
instead of FastAPI's ``HTTPException`` so the transport layer can be reused by a
future GitLab/Gitea adapter and tested without the web stack.
"""

from __future__ import annotations

import base64
import logging
from typing import Any, Optional

import httpx

logger = logging.getLogger(__name__)

API_ROOT = "https://api.github.com"
USER_AGENT = "OSS-Contributor-Assistant/1.0"

CONTRIBUTING_CANDIDATES = (
    "CONTRIBUTING.md",
    ".github/CONTRIBUTING.md",
    "docs/CONTRIBUTING.md",
    "contributing.md",
    "CONTRIBUTING.rst",
    "docs/contributing.rst",
    "oss-contributor-assistant/CONTRIBUTING.md",
)


class GitHubAPIError(Exception):
    """A non-successful GitHub API response."""

    def __init__(self, status_code: int, detail: str) -> None:
        super().__init__(detail)
        self.status_code = status_code
        self.detail = detail


class _RateLimitInfo:
    """Parsed ``x-ratelimit-*`` headers, if present."""

    def __init__(self, headers: httpx.Headers) -> None:
        self.remaining = headers.get("x-ratelimit-remaining")
        self.reset = headers.get("x-ratelimit-reset")


def _decode_content(payload: Any) -> str:
    if not isinstance(payload, dict):
        return ""
    raw = payload.get("content") or ""
    if not raw:
        return ""
    try:
        return base64.b64decode(raw).decode("utf-8", errors="ignore")
    except (ValueError, TypeError):
        return ""


def _is_optional_failure(exc: Exception) -> bool:
    """Whether a supporting-document failure may be treated as "absent".

    Only a missing resource (404) or a transport error is genuinely optional.
    Rate limits and other API errors must surface, otherwise an analysis built
    from incomplete signals could be cached as if it were complete.
    """

    if isinstance(exc, GitHubAPIError):
        return exc.status_code == 404
    return isinstance(exc, httpx.HTTPError)


class GitHubClient:
    """Thin async wrapper around the GitHub REST endpoints the app needs."""

    def __init__(
        self,
        token: Optional[str] = None,
        timeout: float = 25.0,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        self.token = token
        self.timeout = timeout
        self._transport = transport

    # ------------------------------------------------------------------ HTTP
    def _headers(self) -> dict:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        return headers

    async def get(self, path: str) -> Any:
        """GET ``path`` relative to the GitHub API root."""

        async with httpx.AsyncClient(
            timeout=self.timeout, transport=self._transport
        ) as client:
            resp = await client.get(f"{API_ROOT}/{path}", headers=self._headers())
        return self._handle(resp, path)

    def _handle(self, resp: httpx.Response, path: str) -> Any:
        if resp.status_code == 404:
            raise GitHubAPIError(404, f"GitHub resource not found: {path}")

        if resp.status_code in (403, 429):
            rate = _RateLimitInfo(resp.headers)
            if resp.status_code == 429 or rate.remaining == "0" or "rate limit" in resp.text.lower():
                reset_msg = ""
                if rate.reset:
                    try:
                        from datetime import datetime, timezone

                        reset_dt = datetime.fromtimestamp(int(rate.reset), tz=timezone.utc)
                        reset_msg = f" Rate limit resets at {reset_dt.strftime('%H:%M:%S UTC')}."
                    except (TypeError, ValueError):
                        pass
                raise GitHubAPIError(
                    429,
                    "GitHub API rate limit exceeded."
                    f"{reset_msg} Authenticated requests provide 5,000 requests/hour.",
                )
            raise GitHubAPIError(403, f"GitHub access forbidden: {resp.text}")

        if resp.status_code != 200:
            raise GitHubAPIError(resp.status_code, f"GitHub API error: {resp.text}")

        return resp.json()

    # -------------------------------------------------------------- resources
    async def get_repo(self, owner: str, repo: str) -> dict:
        data = await self.get(f"repos/{owner}/{repo}")
        if not isinstance(data, dict):
            raise GitHubAPIError(502, f"Unexpected GitHub payload for {owner}/{repo}")
        return data

    async def get_readme(self, owner: str, repo: str, default_branch: str = "main") -> dict:
        fallback_url = f"https://github.com/{owner}/{repo}/blob/{default_branch}/README.md"
        try:
            data = await self.get(f"repos/{owner}/{repo}/readme")
        except (GitHubAPIError, httpx.HTTPError) as exc:
            if not _is_optional_failure(exc):
                raise
            logger.info("README unavailable for %s/%s: %s", owner, repo, exc)
            return {"content": "", "html_url": fallback_url}
        return {
            "content": _decode_content(data),
            "html_url": data.get("html_url") or fallback_url,
        }

    async def get_contributing(
        self, owner: str, repo: str, default_branch: str = "main"
    ) -> dict:
        fallback_url = (
            f"https://github.com/{owner}/{repo}/blob/{default_branch}/CONTRIBUTING.md"
        )
        for path in CONTRIBUTING_CANDIDATES:
            try:
                data = await self.get(f"repos/{owner}/{repo}/contents/{path}")
            except (GitHubAPIError, httpx.HTTPError) as exc:
                if not _is_optional_failure(exc):
                    raise
                logger.debug("CONTRIBUTING candidate %s missing: %s", path, exc)
                continue
            content = _decode_content(data)
            if content:
                return {
                    "content": content,
                    "html_url": data.get("html_url") or f"https://github.com/{owner}/{repo}/blob/{default_branch}/{path}",
                }
        return {"content": "", "html_url": fallback_url}

    async def get_license(self, owner: str, repo: str) -> str:
        try:
            data = await self.get(f"repos/{owner}/{repo}/license")
        except (GitHubAPIError, httpx.HTTPError) as exc:
            if not _is_optional_failure(exc):
                raise
            logger.info("License unavailable for %s/%s: %s", owner, repo, exc)
            return ""
        return _decode_content(data)

    async def get_open_issues(self, owner: str, repo: str, per_page: int = 25) -> list:
        try:
            data = await self.get(
                f"repos/{owner}/{repo}/issues?state=open&per_page={per_page}"
            )
        except (GitHubAPIError, httpx.HTTPError) as exc:
            if not _is_optional_failure(exc):
                raise
            logger.info("Issues unavailable for %s/%s: %s", owner, repo, exc)
            return []
        if not isinstance(data, list):
            return []
        issues = []
        for item in data:
            if not isinstance(item, dict) or "pull_request" in item:
                continue
            issues.append(
                {
                    "number": item.get("number"),
                    "title": item.get("title"),
                    "body": (item.get("body") or "")[:500],
                    "labels": [
                        label.get("name")
                        for label in item.get("labels", [])
                        if isinstance(label, dict)
                    ],
                    "html_url": item.get("html_url"),
                }
            )
        return issues

    async def get_latest_commit(
        self, owner: str, repo: str, default_branch: str = "main"
    ) -> dict:
        try:
            data = await self.get(f"repos/{owner}/{repo}/commits?per_page=1")
        except (GitHubAPIError, httpx.HTTPError) as exc:
            if not _is_optional_failure(exc):
                raise
            logger.info("Latest commit unavailable for %s/%s: %s", owner, repo, exc)
            data = None

        if isinstance(data, list) and data:
            commit = data[0] or {}
            sha = commit.get("sha", "") or ""
            info = commit.get("commit", {}) or {}
            committer = info.get("committer") or info.get("author") or {}
            return {
                "sha": sha,
                "short_sha": sha[:7] if sha else "N/A",
                "html_url": commit.get("html_url")
                or f"https://github.com/{owner}/{repo}/commit/{sha}",
                "date": committer.get("date", ""),
                "message": (info.get("message", "") or "").split("\n")[0],
            }

        return {
            "sha": "",
            "short_sha": "N/A",
            "html_url": f"https://github.com/{owner}/{repo}/commits/{default_branch}",
            "date": "",
            "message": "",
        }

    async def get_rate_limit(self) -> dict:
        """Return ``/rate_limit`` core quota (raises on transport failure)."""

        data = await self.get("rate_limit")
        return (data or {}).get("rate", {}) or {}
