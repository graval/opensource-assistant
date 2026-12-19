"""Orchestration of a single repository analysis.

The service composes the GitHub adapter, the insight helpers, the LLM provider
and the cache. It contains no HTTP or FastAPI specifics.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from typing import Callable, Optional

import httpx

from .credentials import resolve_credential_async
from .github_client import GitHubClient
from .insights import (
    detect_branching_and_conventions,
    evaluate_ai_policy,
    generate_custom_guide,
    parse_github_url,
    select_easy_issue,
)
from .llm import LLMError, LLMProvider, LLMProviderFactory, normalize_model_name
from .models import RepoRequest
from .prompting import PROMPT_VERSION, build_prompt
from .repository import AnalysisRepository, BYPASS, HIT, MISS

logger = logging.getLogger(__name__)

SUMMARY_OK = "ok"
SUMMARY_UNAVAILABLE = "unavailable"


def _timestamp() -> dict:
    now = datetime.now(timezone.utc)
    return {
        "iso": now.isoformat(),
        "formatted": now.strftime("%b %d, %Y, %I:%M %p UTC"),
    }


class AnalysisService:
    def __init__(
        self,
        *,
        github_factory: Callable[[Optional[str]], GitHubClient],
        llm_factory: LLMProviderFactory,
        repository: AnalysisRepository,
        settings,
    ) -> None:
        self.github_factory = github_factory
        self.llm_factory = llm_factory
        self.repository = repository
        self.settings = settings

    # ----------------------------------------------------------------- public
    async def analyze(self, request: RepoRequest) -> dict:
        owner, repo = parse_github_url(request.repo_url)
        requested_model = normalize_model_name(request.model)
        # A blank model means "auto": the provider decides (Ollama probes the
        # installed models, Gemini falls back to GEMINI_MODEL). The cache key
        # therefore records the explicitly requested model, the configured
        # default, or a backend-scoped "auto" marker. It is derived from the
        # factory, not the provider instance, so it stays stable across runs.
        # The model that actually generated the summary is persisted separately
        # as ``resolved_model``.
        default_model = normalize_model_name(self.llm_factory.default_model())
        model = requested_model or default_model or f"auto-{self.llm_factory.backend()}"
        provider = self.llm_factory.create(requested_model or None)
        level = "expert" if request.expert else "entry"

        credential = await resolve_credential_async(request.github_token)
        github = self.github_factory(credential.token)

        # Repository metadata is fetched on every request: it is a single call
        # and supplies the upstream state used to revalidate the cache.
        repo_info = await github.get_repo(owner, repo)
        upstream_pushed_at = repo_info.get("pushed_at")

        cache_status = BYPASS if request.refresh else MISS
        cached = None
        if not request.refresh:
            lookup = self.repository.load(
                owner,
                repo,
                model=model,
                level=level,
                prompt_version=PROMPT_VERSION,
                upstream_pushed_at=upstream_pushed_at,
            )
            cached, cache_status = lookup.data, lookup.status
            if cache_status != HIT and cache_status != MISS:
                logger.info("Cache %s for %s/%s; regenerating", cache_status, owner, repo)

        if cached is not None:
            return self._as_cached(cached)

        default_branch = repo_info.get("default_branch") or "main"
        readme, contributing, license_text, issues, latest_commit = await asyncio.gather(
            github.get_readme(owner, repo, default_branch),
            github.get_contributing(owner, repo, default_branch),
            github.get_license(owner, repo),
            github.get_open_issues(owner, repo),
            github.get_latest_commit(owner, repo, default_branch),
        )

        user_level = "intermediate/expert" if request.expert else "entry"
        prompt = build_prompt(
            readme.get("content", ""),
            license_text,
            issues,
            repo_info,
            user_level=user_level,
            contributing_text=contributing.get("content", ""),
        )

        summary, summary_status, model_used = await self._generate(prompt, provider, model)

        conventions = detect_branching_and_conventions(
            readme.get("content", ""),
            contributing.get("content", ""),
            default_branch=default_branch,
            repo_info=repo_info,
        )
        license_info = repo_info.get("license") or {}

        result = {
            "repo": {
                "owner": owner,
                "name": repo,
                "full_name": repo_info.get("full_name") or f"{owner}/{repo}",
                "html_url": repo_info.get("html_url") or f"https://github.com/{owner}/{repo}",
                "default_branch": default_branch,
            },
            "description": repo_info.get("description"),
            "stars": repo_info.get("stargazers_count", 0),
            "license": license_info.get("spdx_id") or "N/A",
            "last_fetched": _timestamp(),
            "latest_commit": latest_commit,
            "ai_policy": evaluate_ai_policy(
                readme.get("content", ""), contributing.get("content", "")
            ),
            "easy_issue": select_easy_issue(issues),
            "conventions": conventions,
            "contribution_steps": generate_custom_guide(
                conventions,
                default_branch=default_branch,
                repo_full_name=repo_info.get("full_name") or f"{owner}/{repo}",
            ),
            "auth_status": {
                "authenticated": credential.authenticated,
                "source": credential.source,
            },
            "readme": readme,
            "contributing": contributing,
            "open_issues": issues,
            "summary": summary,
            "summary_status": summary_status,
            "model_used": model_used,
            "cached": False,
            "cache_status": cache_status,
        }

        # Only successful runs are persisted; a provider outage must not poison
        # the cache with an error message.
        if summary_status == SUMMARY_OK:
            result = self.repository.save(
                owner,
                repo,
                result,
                model=model,
                resolved_model=model_used,
                level=level,
                prompt_version=PROMPT_VERSION,
                source_pushed_at=upstream_pushed_at,
            )
            result["cached"] = False
            result["cache_status"] = cache_status

        return result

    async def get_cached(self, owner: str, repo: str) -> dict:
        """Serve the newest cached analysis that still satisfies the contract.

        A cached read must not bypass TTL, prompt-version or upstream checks, so
        the entry goes through ``AnalysisRepository.find_valid`` and is revalidated
        against the live repository metadata (best effort: if GitHub is
        unreachable the local checks still apply).
        """

        upstream_pushed_at = await self._current_pushed_at(owner, repo)
        lookup = self.repository.find_valid(
            owner,
            repo,
            prompt_version=PROMPT_VERSION,
            upstream_pushed_at=upstream_pushed_at,
        )
        if lookup.data is None:
            raise LookupError(
                f"No current cached analysis for {owner}/{repo}; "
                "POST /analyze to generate one"
            )
        return self._as_cached(backfill_analysis(lookup.data, owner, repo), lookup.status)

    async def _current_pushed_at(self, owner: str, repo: str) -> Optional[str]:
        """Latest upstream commit timestamp, or ``None`` when it cannot be reached.

        A GitHub API failure is information, not unavailability: a 404 means the
        repository is gone or private, and a 429 means the quota is spent. Both
        propagate (matching ``POST /analyze``) instead of silently serving cached
        data for a repository that may no longer be accessible. Only a transport
        failure - offline, DNS, timeout - degrades to the local checks.
        """

        credential = await resolve_credential_async(None)
        github = self.github_factory(credential.token)
        try:
            repo_info = await github.get_repo(owner, repo)
        except httpx.HTTPError as exc:
            logger.info("Skipping upstream revalidation for %s/%s: %s", owner, repo, exc)
            return None
        return repo_info.get("pushed_at")

    # ---------------------------------------------------------------- private
    @staticmethod
    def _as_cached(data: dict, status: str = HIT) -> dict:
        payload = dict(data)
        payload["cached"] = True
        payload["cache_status"] = status
        return payload

    async def _generate(
        self, prompt: str, provider: LLMProvider, fallback_model: str
    ) -> tuple:
        """Return ``(summary, status, model_used)``; never raises for outages."""

        try:
            summary = await provider.generate(prompt)
        except LLMError as exc:
            logger.warning("LLM generation failed with %s: %s", provider.name, exc)
            return str(exc), SUMMARY_UNAVAILABLE, fallback_model

        return summary, SUMMARY_OK, provider.model or fallback_model


def backfill_analysis(data: dict, owner: str, repo: str) -> dict:
    """Normalise old cache files so the UI never sees a missing field."""

    data = dict(data)

    readme = data.get("readme")
    readme_content = readme.get("content", "") if isinstance(readme, dict) else (readme or "")
    contributing = data.get("contributing")
    contributing_content = contributing.get("content", "") if isinstance(contributing, dict) else ""

    repo_block = data.get("repo") or {}
    default_branch = repo_block.get("default_branch") or "main"
    full_name = repo_block.get("full_name") or f"{owner}/{repo}"

    if "conventions" not in data:
        data["conventions"] = detect_branching_and_conventions(
            readme_content, contributing_content, default_branch=default_branch, repo_info={}
        )
    if not isinstance(data.get("contribution_steps"), list) or not data["contribution_steps"]:
        data["contribution_steps"] = generate_custom_guide(
            data["conventions"], default_branch=default_branch, repo_full_name=full_name
        )
    if "ai_policy" not in data:
        data["ai_policy"] = evaluate_ai_policy(readme_content, contributing_content)
    if "easy_issue" not in data:
        data["easy_issue"] = select_easy_issue(data.get("open_issues", []))
    if "last_fetched" not in data:
        data["last_fetched"] = {"iso": "", "formatted": "Cached locally"}
    if "latest_commit" not in data:
        data["latest_commit"] = {
            "sha": "",
            "short_sha": "N/A",
            "html_url": "",
            "date": "",
            "message": "",
        }
    if not isinstance(data.get("readme"), dict):
        data["readme"] = {
            "content": readme_content,
            "html_url": f"https://github.com/{owner}/{repo}",
        }
    if not isinstance(data.get("contributing"), dict):
        data["contributing"] = {
            "content": contributing_content,
            "html_url": f"https://github.com/{owner}/{repo}",
        }
    if "model_used" not in data:
        data["model_used"] = (data.get("cache") or {}).get("model") or "Unknown"
    if "summary_status" not in data:
        data["summary_status"] = SUMMARY_OK
    return data
