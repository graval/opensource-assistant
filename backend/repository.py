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

# A file written before provenance existed. It cannot be validated against the
# prompt version or the upstream state, so it is only served while its file age
# is inside the TTL window and is reported with its own status.
LEGACY = "legacy"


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

        Two things make the encoding unambiguous:

        * Slugging with a regex is lossy (``foo/bar`` and ``foo-bar`` used to map
          to the same filename), and percent-encoding is reversible while only
          leaving characters that are legal in Windows filenames.
        * ``quote`` leaves ``_`` untouched, but ``_`` is the component separator
          below, so owner ``a_b`` + repo ``c`` would collide with owner ``a`` +
          repo ``b_c``. Escaping it keeps the whole filename injective.
        """

        encoded = quote(str(value or ""), safe="").replace("_", "%5F")
        return encoded or "unknown"

    def repo_prefix(self, owner: str, repo: str) -> str:
        return f"{self._encode_component(owner)}_{self._encode_component(repo)}"

    def _legacy_repo_prefix(self, owner: str, repo: str) -> str:
        """Prefix used by cache files whose ``_`` separators were not escaped.

        Only needed to keep reading files written before the owner/repo pair was
        encoded unambiguously.
        """

        return f"{quote(str(owner or ''), safe='')}_{quote(str(repo or ''), safe='')}"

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
        if not os.path.isdir(self.data_dir):
            return []
        prefixes = (self.repo_prefix(owner, repo), self._legacy_repo_prefix(owner, repo))
        matches = []
        for name in sorted(os.listdir(self.data_dir)):
            if not name.endswith(".json"):
                continue
            if any(
                name == f"{prefix}.json" or name.startswith(f"{prefix}__")
                for prefix in prefixes
            ):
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

        entries = self._repo_entries(owner, repo)
        return entries[0][1] if entries else None

    def find_valid(
        self,
        owner: str,
        repo: str,
        *,
        prompt_version: str,
        upstream_pushed_at: Optional[str] = None,
    ) -> CacheLookup:
        """Newest entry for a repository that still satisfies the cache contract.

        ``find_latest`` answers "what do we have stored", which is not enough for
        a read path: an expired or upstream-changed entry would otherwise be
        served as ``cached: true`` forever. Entries are therefore checked here
        exactly as :meth:`load` checks them, so the GET endpoint cannot bypass
        TTL, prompt version or upstream revalidation.
        """

        for _, data in self._repo_entries(owner, repo):
            if self._entry_is_current(
                data, prompt_version=prompt_version, upstream_pushed_at=upstream_pushed_at
            ):
                return CacheLookup(data, HIT)

        # Compatibility: pre-provenance files carry no schema, prompt version or
        # upstream stamp, so the only signal left is file age.
        for path, data in self._repo_entries(owner, repo):
            if not self._is_legacy(data) or not self._file_is_fresh(path):
                continue
            return CacheLookup(data, LEGACY)

        return CacheLookup(None, MISS)

    # -------------------------------------------------------------- internals
    def _repo_entries(self, owner: str, repo: str) -> list:
        """Stored analyses for this repository, newest first."""

        entries = []
        for path in self._repo_files(owner, repo):
            data = self._read(path)
            # A matching filename is not proof of ownership: files written
            # before the owner/repo pair was escaped share a prefix with other
            # repositories, so the payload's own repository block decides.
            if data is None or not self._belongs_to(data, owner, repo):
                continue
            entries.append((self._stamp(path, data), path, data))
        entries.sort(key=lambda item: item[0], reverse=True)
        return [(path, data) for _, path, data in entries]

    @staticmethod
    def _belongs_to(data: dict, owner: str, repo: str) -> bool:
        """Whether a stored entry records the requested repository.

        ``a_b_c`` can be the pre-escape name of ``a_b``/``c`` or of ``a``/``b_c``,
        so the filename alone cannot attribute a legacy file. A file that does
        not record which repository it belongs to cannot be attributed at all
        and is never served.
        """

        block = data.get("repo")
        if not isinstance(block, dict):
            return False

        full_name = block.get("full_name")
        if full_name:
            return str(full_name).casefold() == f"{owner}/{repo}".casefold()

        stored_owner = block.get("owner")
        stored_repo = block.get("name")
        if stored_owner and stored_repo:
            return (
                str(stored_owner).casefold() == owner.casefold()
                and str(stored_repo).casefold() == repo.casefold()
            )
        return False

    def _stamp(self, path: str, data: dict) -> datetime:
        cache = data.get("cache") or {}
        stamp = _parse_timestamp(cache.get("generated_at")) or _parse_timestamp(
            (data.get("last_fetched") or {}).get("iso")
        )
        return stamp or datetime.fromtimestamp(os.path.getmtime(path), tz=timezone.utc)

    def _entry_is_current(
        self,
        data: dict,
        *,
        prompt_version: str,
        upstream_pushed_at: Optional[str] = None,
    ) -> bool:
        cache = data.get("cache") or {}
        if cache.get("schema_version") != CACHE_SCHEMA_VERSION:
            return False
        if cache.get("prompt_version") != prompt_version:
            return False

        generated_at = _parse_timestamp(cache.get("generated_at"))
        if generated_at is None:
            return False
        age_seconds = (datetime.now(timezone.utc) - generated_at).total_seconds()
        if self.ttl_seconds > 0 and age_seconds > self.ttl_seconds:
            return False

        if upstream_pushed_at and cache.get("source_pushed_at") != upstream_pushed_at:
            # Missing or different upstream state: the entry cannot be proven
            # current, so it must not be served.
            return False
        return True

    @staticmethod
    def _is_legacy(data: dict) -> bool:
        cache = data.get("cache") or {}
        return not cache.get("schema_version")

    def _file_is_fresh(self, path: str) -> bool:
        if self.ttl_seconds <= 0:
            return True
        age_seconds = datetime.now(timezone.utc) - datetime.fromtimestamp(
            os.path.getmtime(path), tz=timezone.utc
        )
        return age_seconds.total_seconds() <= self.ttl_seconds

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
