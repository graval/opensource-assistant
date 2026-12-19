"""Unit tests for the cache repository: keying, TTL and revalidation."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Optional

from backend.repository import (
    EXPIRED,
    HIT,
    INVALID,
    LEGACY,
    MISS,
    UPSTREAM_CHANGED,
    AnalysisRepository,
)

PROMPT_VERSION = "v-test"


def make_repo(tmp_path, ttl_seconds: int = 3600) -> AnalysisRepository:
    return AnalysisRepository(str(tmp_path / "data"), ttl_seconds=ttl_seconds)


def entry(generated_at=None, pushed_at="2026-01-01T00:00:00Z", **cache_overrides) -> dict:
    if isinstance(generated_at, str):
        stamp = generated_at
    else:
        stamp = (generated_at or datetime.now(timezone.utc)).isoformat()
    cache = {
        "schema_version": 2,
        "model": "model-a",
        "level": "entry",
        "prompt_version": PROMPT_VERSION,
        "generated_at": stamp,
        "ttl_seconds": 3600,
        "source_pushed_at": pushed_at,
        "expires_at": None,
    }
    cache.update(cache_overrides)
    return {
        "repo": {"full_name": "octocat/Hello-World"},
        "summary": "hello",
        "last_fetched": {"iso": stamp, "formatted": "now"},
        "cache": cache,
    }


def legacy(summary: str, full_name: str = "octocat/Hello-World") -> dict:
    """A pre-provenance file: no ``cache`` block, only a repository identity."""

    return {
        "summary": summary,
        "repo": {"owner": full_name.split("/")[0], "name": full_name.split("/")[1], "full_name": full_name},
        "last_fetched": {"iso": "", "formatted": "old"},
    }


def write(repo: AnalysisRepository, payload: dict, name: Optional[str] = None) -> str:
    path = os.path.join(
        repo.data_dir,
        name or f"{repo.repo_prefix('octocat', 'Hello-World')}__model-a__entry__{PROMPT_VERSION}.json",
    )
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(payload, handle)
    return path


def load(repo: AnalysisRepository, **kwargs):
    params = {
        "model": "model-a",
        "level": "entry",
        "prompt_version": PROMPT_VERSION,
        "upstream_pushed_at": "2026-01-01T00:00:00Z",
    }
    params.update(kwargs)
    return repo.load("octocat", "Hello-World", **params)


# ----------------------------------------------------------------------- paths
def test_cache_path_is_filesystem_safe(tmp_path):
    repo = make_repo(tmp_path)
    path = repo.path_for("octocat", "Hello-World", "gemma4:12b", "entry", "2026-12-v1")

    filename = os.path.basename(path)
    assert ":" not in filename, "colons are invalid on Windows filesystems"
    assert "/" not in filename
    assert filename.endswith(".json")
    assert "gemma4%3A12b" in filename


def test_distinct_models_never_share_a_cache_path(tmp_path):
    """Slugging was lossy: `foo/bar` and `foo-bar` used to collide."""

    repo = make_repo(tmp_path)
    first = repo.path_for("octocat", "Hello-World", "foo/bar", "entry", "v1")
    second = repo.path_for("octocat", "Hello-World", "foo-bar", "entry", "v1")

    assert first != second


def test_underscore_is_not_a_shared_cache_separator(tmp_path):
    """owner `a_b` + repo `c` must not collide with owner `a` + repo `b_c`."""

    repo = make_repo(tmp_path)
    first = repo.path_for("a_b", "c", "model-a", "entry", "v1")
    second = repo.path_for("a", "b_c", "model-a", "entry", "v1")

    assert first != second


def test_repo_files_only_match_the_requested_repository(tmp_path):
    repo = make_repo(tmp_path)
    repo.save(
        "a_b",
        "c",
        {"summary": "x", "repo": {"full_name": "a_b/c"}},
        model="m",
        level="entry",
        prompt_version=PROMPT_VERSION,
    )
    repo.save(
        "a",
        "b_c",
        {"summary": "y", "repo": {"full_name": "a/b_c"}},
        model="m",
        level="entry",
        prompt_version=PROMPT_VERSION,
    )

    assert len(repo._repo_files("a_b", "c")) == 1
    assert repo.find_latest("a_b", "c")["summary"] == "x"
    assert repo.find_latest("a", "b_c")["summary"] == "y"


def test_ambiguous_legacy_file_is_attributed_by_payload(tmp_path):
    """`a_b_c.json` can belong to `a_b/c` or `a/b_c`: the payload decides."""

    repo = make_repo(tmp_path)
    write(
        repo,
        {
            "summary": "from-a_b/c",
            "repo": {"owner": "a_b", "name": "c", "full_name": "a_b/c"},
            "last_fetched": {"iso": "", "formatted": "old"},
        },
        name="a_b_c.json",
    )

    assert repo.find_valid("a_b", "c", prompt_version=PROMPT_VERSION).data["summary"] == "from-a_b/c"
    assert repo.find_valid("a", "b_c", prompt_version=PROMPT_VERSION).status == MISS


def test_legacy_file_without_repository_block_is_refused(tmp_path):
    """A file that cannot identify its repository is never served."""

    repo = make_repo(tmp_path)
    write(repo, {"summary": "orphan", "last_fetched": {"iso": "", "formatted": "old"}},
          name="octocat_Hello-World.json")

    assert repo.find_valid("octocat", "Hello-World", prompt_version=PROMPT_VERSION).status == MISS


def test_legacy_ownership_check_is_case_insensitive(tmp_path):
    repo = make_repo(tmp_path)
    write(
        repo,
        {
            "summary": "mixed case",
            "repo": {"full_name": "OctoCat/Hello-World"},
            "last_fetched": {"iso": "", "formatted": "old"},
        },
        name="octocat_Hello-World.json",
    )

    result = repo.find_valid("octocat", "Hello-World", prompt_version=PROMPT_VERSION)
    assert result.status == LEGACY
    assert result.data["summary"] == "mixed case"


def test_cache_key_separates_model_level_and_version(tmp_path):
    repo = make_repo(tmp_path)
    paths = {
        repo.path_for("o", "r", "m1", "entry", "v1"),
        repo.path_for("o", "r", "m2", "entry", "v1"),
        repo.path_for("o", "r", "m1", "expert", "v1"),
        repo.path_for("o", "r", "m1", "entry", "v2"),
    }
    assert len(paths) == 4


# ------------------------------------------------------------------ validation
def test_missing_entry_is_a_miss(tmp_path):
    repo = make_repo(tmp_path)
    result = load(repo)
    assert result.status == MISS
    assert result.data is None


def test_fresh_entry_is_a_hit(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, entry())
    result = load(repo)
    assert result.status == HIT
    assert result.data["summary"] == "hello"


def test_expired_entry_is_rejected(tmp_path):
    repo = make_repo(tmp_path, ttl_seconds=60)
    write(repo, entry(generated_at=datetime.now(timezone.utc) - timedelta(hours=2)))
    assert load(repo).status == EXPIRED


def test_ttl_zero_disables_expiry(tmp_path):
    repo = make_repo(tmp_path, ttl_seconds=0)
    write(repo, entry(generated_at=datetime.now(timezone.utc) - timedelta(days=400)))
    assert load(repo).status == HIT


def test_upstream_change_is_rejected(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, entry(pushed_at="2026-01-01T00:00:00Z"))
    result = load(repo, upstream_pushed_at="2026-03-03T00:00:00Z")
    assert result.status == UPSTREAM_CHANGED


def test_missing_upstream_state_does_not_invalidate(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, entry())
    assert load(repo, upstream_pushed_at=None).status == HIT


def test_entry_without_recorded_upstream_state_is_invalid(tmp_path):
    """A v2 entry with no source_pushed_at cannot prove it is current."""

    repo = make_repo(tmp_path)
    write(repo, entry(source_pushed_at=None))
    assert load(repo).status == INVALID


def test_prompt_version_mismatch_is_invalid(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, entry(prompt_version="old-version"))
    assert load(repo).status == INVALID


def test_schema_mismatch_is_invalid(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, entry(schema_version=1))
    assert load(repo).status == INVALID


def test_unparseable_timestamp_is_invalid(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, entry(generated_at="not-a-date"))
    assert load(repo).status == INVALID


def test_corrupt_file_is_ignored(tmp_path):
    repo = make_repo(tmp_path)
    path = repo.path_for("octocat", "Hello-World", "model-a", "entry", PROMPT_VERSION)
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("{not json")
    assert load(repo).status == MISS


# ---------------------------------------------------------------------- writes
def test_save_stamps_provenance(tmp_path):
    repo = make_repo(tmp_path)
    saved = repo.save(
        "octocat",
        "Hello-World",
        {"summary": "hi"},
        model="model-a",
        resolved_model="model-a-quantised",
        level="entry",
        prompt_version=PROMPT_VERSION,
        source_pushed_at="2026-01-01T00:00:00Z",
    )

    assert saved["cache"]["model"] == "model-a"
    assert saved["cache"]["resolved_model"] == "model-a-quantised"
    assert saved["cache"]["prompt_version"] == PROMPT_VERSION
    assert saved["cache"]["source_pushed_at"] == "2026-01-01T00:00:00Z"
    assert load(repo).status == HIT


def test_save_leaves_no_temporary_files(tmp_path):
    repo = make_repo(tmp_path)
    repo.save(
        "octocat",
        "Hello-World",
        {"summary": "hi"},
        model="model-a",
        level="entry",
        prompt_version=PROMPT_VERSION,
    )
    assert [name for name in os.listdir(repo.data_dir) if name.endswith(".tmp")] == []


# --------------------------------------------------------------------- lookups
def test_find_latest_prefers_newest_entry(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, entry(generated_at=datetime.now(timezone.utc) - timedelta(days=1)))
    write(
        repo,
        entry(generated_at=datetime.now(timezone.utc), model="model-b"),
        name="octocat_Hello-World__model-b__entry__v-test.json",
    )

    latest = repo.find_latest("octocat", "Hello-World")
    assert latest["cache"]["model"] == "model-b"


def test_find_latest_ignores_unrelated_repositories(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, entry(), name="other_repo__model-a__entry__v-test.json")
    assert repo.find_latest("octocat", "Hello-World") is None


# ------------------------------------------------------------------- find_valid
def test_find_valid_serves_a_current_entry(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, entry())

    result = repo.find_valid(
        "octocat", "Hello-World",
        prompt_version=PROMPT_VERSION,
        upstream_pushed_at="2026-01-01T00:00:00Z",
    )

    assert result.status == HIT
    assert result.data["summary"] == "hello"


def test_find_valid_rejects_an_expired_entry(tmp_path):
    repo = make_repo(tmp_path, ttl_seconds=60)
    write(repo, entry(generated_at=datetime.now(timezone.utc) - timedelta(hours=2)))

    result = repo.find_valid("octocat", "Hello-World", prompt_version=PROMPT_VERSION)
    assert result.status == MISS
    assert result.data is None


def test_find_valid_rejects_an_upstream_changed_entry(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, entry())

    result = repo.find_valid(
        "octocat", "Hello-World",
        prompt_version=PROMPT_VERSION,
        upstream_pushed_at="2026-03-03T00:00:00Z",
    )
    assert result.status == MISS


def test_find_valid_rejects_an_entry_without_upstream_state(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, entry(source_pushed_at=None))

    result = repo.find_valid(
        "octocat", "Hello-World",
        prompt_version=PROMPT_VERSION,
        upstream_pushed_at="2026-01-01T00:00:00Z",
    )
    assert result.status == MISS


def test_find_valid_rejects_a_stale_prompt_version(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, entry(prompt_version="old-version"))

    assert repo.find_valid(
        "octocat", "Hello-World", prompt_version=PROMPT_VERSION
    ).status == MISS


def test_find_valid_serves_a_recent_legacy_file_as_legacy(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, legacy("old"), name="octocat_Hello-World.json")

    result = repo.find_valid("octocat", "Hello-World", prompt_version=PROMPT_VERSION)

    assert result.status == LEGACY
    assert result.data["summary"] == "old"


def test_find_valid_rejects_an_expired_legacy_file(tmp_path):
    repo = make_repo(tmp_path, ttl_seconds=60)
    path = write(repo, legacy("old"), name="octocat_Hello-World.json")
    # File age, not content, is the only freshness signal for a legacy file.
    stamp = (datetime.now(timezone.utc) - timedelta(hours=2)).timestamp()
    os.utime(path, (stamp, stamp))

    assert repo.find_valid(
        "octocat", "Hello-World", prompt_version=PROMPT_VERSION
    ).status == MISS


def test_find_valid_prefers_current_entries_over_a_legacy_file(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, legacy("legacy"), name="octocat_Hello-World.json")
    write(repo, entry(generated_at=datetime.now(timezone.utc) - timedelta(minutes=1)))

    result = repo.find_valid("octocat", "Hello-World", prompt_version=PROMPT_VERSION)
    assert result.status == HIT
    assert result.data["summary"] == "hello"


def test_delete_removes_every_variant(tmp_path):
    repo = make_repo(tmp_path)
    write(repo, entry())
    write(repo, entry(model="model-b"), name="octocat_Hello-World__model-b__entry__v-test.json")

    assert repo.delete("octocat", "Hello-World") == 2
    assert repo.find_latest("octocat", "Hello-World") is None
