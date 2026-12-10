"""Persistence layer for analysis runs.

Each cache entry is keyed by ``(owner, repo, model, level, prompt_version)`` and
stores its own provenance: when it was generated, which upstream commit state it
was built from, and the prompt version that produced it. An entry is only served
when it is unexpired, was produced by the same prompt version, and the upstream
repository has not moved on.
"""

from __future__ import annotations

import json
import logging
import os
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Optional
from urllib.parse import quote

logger = logging.getLogger(__name__)

CACHE_SCHEMA_VERSION = 2

# Statuses returned by :meth:`AnalysisRepository.load`.
HIT = "hit"
MISS = "miss"
EXPIRED = "expired"
UPSTREAM_CHANGED = "upstream-changed"
INVALID = "invalid"
BYPASS = "bypass"


@dataclass(frozen=True)
class CacheLookup:
    data: Optional[dict]
    status: str


def _parse_timestamp(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


class AnalysisRepository:
    """JSON file cache with TTL and upstream revalidation."""

    def __init__(self, data_dir: str, ttl_seconds: int = 86400) -> None:
        self.data_dir = os.path.abspath(data_dir)
        os.makedirs(self.data_dir, exist_ok=True)
        self.ttl_seconds = int(ttl_seconds)

    # ------------------------------------------------------------------ paths
    @staticmethod
    def _encode_component(value: str) -> str:
        """Injective, filesystem-safe encoding for one cache-key component.

        Slugging with a regex is lossy: ``foo/bar`` and ``foo-bar`` would map to
        the same filename, so one model could overwrite or read another model's
        entry. Percent-encoding is reversible and leaves only characters that
        are legal in Windows filenames. GitHub owner/repo names use a safe
        subset, so their encoding is unchanged and legacy files still match.
        """

        return quote(str(value or ""), safe="") or "unknown"

    def repo_prefix(self, owner: str, repo: str) -> str:
        return f"{self._encode_component(owner)}_{self._encode_component(repo)}"

    def path_for(
        self, owner: str, repo: str, model: str, level: str, prompt_version: str
    ) -> str:
        filename = "__".join(
            (
                self.repo_prefix(owner, repo),
                self._encode_component(model),
                self._encode_component(level),
                self._encode_component(prompt_version),
            )
        )
        return os.path.join(self.data_dir, f"{filename}.json")

    def _repo_files(self, owner: str, repo: str) -> list:
        prefix = self.repo_prefix(owner, repo)
        if not os.path.isdir(self.data_dir):
            return []
        matches = []
        for name in os.listdir(self.data_dir):
            if not name.endswith(".json"):
                continue
            if name == f"{prefix}.json" or name.startswith(f"{prefix}__"):
                matches.append(os.path.join(self.data_dir, name))
        return matches

    # ------------------------------------------------------------------- read
    def _read(self, path: str) -> Optional[dict]:
        try:
            with open(path, "r", encoding="utf-8") as handle:
                data = json.load(handle)
        except FileNotFoundError:
            return None
        except (OSError, json.JSONDecodeError) as exc:
            logger.warning("Ignoring unreadable cache file %s: %s", path, exc)
            return None
        return data if isinstance(data, dict) else None

    def load(
        self,
        owner: str,
        repo: str,
        *,
        model: str,
        level: str,
        prompt_version: str,
        upstream_pushed_at: Optional[str] = None,
    ) -> CacheLookup:
        """Return a usable cache entry, or the reason there is none."""

        path = self.path_for(owner, repo, model, level, prompt_version)
        data = self._read(path)
        if data is None:
            return CacheLookup(None, MISS)

        cache = data.get("cache") or {}
        if (
            cache.get("schema_version") != CACHE_SCHEMA_VERSION
            or cache.get("prompt_version") != prompt_version
            or cache.get("model") != model
            or cache.get("level") != level
        ):
            return CacheLookup(None, INVALID)

        generated_at = _parse_timestamp(cache.get("generated_at"))
        if generated_at is None:
            return CacheLookup(None, INVALID)

        age_seconds = (datetime.now(timezone.utc) - generated_at).total_seconds()
        if self.ttl_seconds > 0 and age_seconds > self.ttl_seconds:
            return CacheLookup(None, EXPIRED)

        cached_pushed_at = cache.get("source_pushed_at")
        if upstream_pushed_at:
            # Without a recorded upstream state we cannot prove the entry is
            # current, so it must not be served as a hit.
            if not cached_pushed_at:
                return CacheLookup(None, INVALID)
            if cached_pushed_at != upstream_pushed_at:
                return CacheLookup(None, UPSTREAM_CHANGED)

        return CacheLookup(data, HIT)

    def find_latest(self, owner: str, repo: str) -> Optional[dict]:
        """Newest stored analysis for a repository, regardless of key."""

        newest = None
        newest_at = None
        for path in self._repo_files(owner, repo):
            data = self._read(path)
            if data is None:
                continue
            cache = data.get("cache") or {}
            stamp = _parse_timestamp(cache.get("generated_at")) or _parse_timestamp(
                (data.get("last_fetched") or {}).get("iso")
            )
            if stamp is None:
                stamp = datetime.fromtimestamp(os.path.getmtime(path), tz=timezone.utc)
            if newest_at is None or stamp > newest_at:
                newest, newest_at = data, stamp
        return newest

    # ------------------------------------------------------------------ write
    def save(
        self,
        owner: str,
        repo: str,
        result: dict,
        *,
        model: str,
        level: str,
        prompt_version: str,
        source_pushed_at: Optional[str] = None,
        resolved_model: Optional[str] = None,
    ) -> dict:
        now = datetime.now(timezone.utc)
        data = dict(result)
        data["cache"] = {
            "schema_version": CACHE_SCHEMA_VERSION,
            # ``model`` is the cache-key model (what the caller asked for);
            # ``resolved_model`` is what actually generated the summary.
            "model": model,
            "resolved_model": resolved_model or model,
            "level": level,
            "prompt_version": prompt_version,
            "generated_at": now.isoformat(),
            "ttl_seconds": self.ttl_seconds,
            "source_pushed_at": source_pushed_at,
            "expires_at": (
                (now + timedelta(seconds=self.ttl_seconds)).isoformat()
                if self.ttl_seconds > 0
                else None
            ),
        }
        self._write_atomic(self.path_for(owner, repo, model, level, prompt_version), data)
        return data

    def _write_atomic(self, path: str, data: dict) -> None:
        handle = tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", suffix=".tmp", dir=self.data_dir, delete=False
        )
        try:
            with handle:
                json.dump(data, handle, indent=2, ensure_ascii=False)
            os.replace(handle.name, path)
        except BaseException:
            try:
                os.unlink(handle.name)
            except OSError:
                pass
            raise

    # ---------------------------------------------------------------- cleanup
    def delete(self, owner: str, repo: str) -> int:
        removed = 0
        for path in self._repo_files(owner, repo):
            try:
                os.unlink(path)
                removed += 1
            except OSError as exc:
                logger.warning("Could not delete %s: %s", path, exc)
        return removed
