"""Unit tests for the pure analysis helpers (no network, no filesystem)."""

from __future__ import annotations

import pytest

from backend.insights import (
    detect_branching_and_conventions,
    evaluate_ai_policy,
    generate_custom_guide,
    parse_github_url,
    select_easy_issue,
)


# ------------------------------------------------------------------- url parsing
@pytest.mark.parametrize(
    "url,expected",
    [
        ("https://github.com/pallets/flask", ("pallets", "flask")),
        ("http://github.com/pallets/flask/", ("pallets", "flask")),
        ("https://www.github.com/pallets/flask.git", ("pallets", "flask")),
        ("github.com/pallets/flask", ("pallets", "flask")),
        ("pallets/flask", ("pallets", "flask")),
        ("https://github.com/pallets/flask?tab=readme#intro", ("pallets", "flask")),
        ("  https://github.com/pallets/flask  ", ("pallets", "flask")),
        ("https://github.com/pallets/flask/tree/main/src", ("pallets", "flask")),
    ],
)
def test_parse_github_url_accepts_valid_input(url, expected):
    assert parse_github_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "",
        "   ",
        "not a url",
        "https://github.com/pallets",
        "https://gitlab.com/pallets/flask",
        "https://evil.example.com/github.com/pallets/flask",
        "https://github.com/pallets/fla sk",
    ],
)
def test_parse_github_url_rejects_invalid_input(url):
    with pytest.raises(ValueError):
        parse_github_url(url)


# -------------------------------------------------------------------- conventions
def test_detects_develop_as_target_branch():
    result = detect_branching_and_conventions("", "Please open PRs into develop.", "main")
    assert result["target_branch"] == "develop"


def test_default_branch_is_used_when_guidelines_are_silent():
    result = detect_branching_and_conventions("", "", "trunk")
    assert result["target_branch"] == "trunk"


def test_detects_explicit_branch_command():
    contributing = "Run `git checkout -b feature/login-page` first."
    result = detect_branching_and_conventions("", contributing)
    assert result["branch_pattern"] == "feature/login-page"
    assert result["branch_source"] == "Detected in Guidelines"


def test_placeholders_are_not_treated_as_patterns():
    contributing = "Run `git checkout -b <branch>` first."
    result = detect_branching_and_conventions("", contributing)
    assert result["branch_pattern"] != "<branch>"
    assert "Standard" in result["branch_source"]


def test_detects_conventional_commits():
    result = detect_branching_and_conventions("", "Follow Conventional Commits.", "main")
    assert result["commit_convention"] == "Conventional Commits"
    assert result["commit_source"] == "Required by Guidelines"


def test_detects_gitmoji():
    result = detect_branching_and_conventions("", "We use gitmoji for commit messages.", "main")
    assert result["commit_convention"] == "Gitmoji"


@pytest.mark.parametrize(
    "text,repo_info,expected",
    [
        ("run pytest", {}, "pytest"),
        ("npm test", {}, "npm test"),
        ("cargo test", {}, "cargo test"),
        ("go test ./...", {}, "go test ./..."),
        ("", {"language": "JavaScript"}, "npm test"),
        ("", {"language": "Rust"}, "cargo test"),
        ("", {"language": "Go"}, "go test ./..."),
        ("", {"language": "Java"}, "mvn test"),
        ("", {}, "Run project test suite"),
    ],
)
def test_detects_test_command(text, repo_info, expected):
    assert detect_branching_and_conventions("", text, "main", repo_info)["test_command"] == expected


def test_guide_contains_six_steps_and_uses_conventions():
    conventions = detect_branching_and_conventions(
        "", "Target develop. Run `git checkout -b fix/42-crash`.", "main"
    )
    guide = generate_custom_guide(conventions, "main", "octocat/Hello-World")

    assert len(guide) == 6
    assert guide[1]["title"] == "Branch off 'develop'"
    assert "fix/42-crash" in guide[1]["code"]
    # A concrete detected branch must be pushed in full, not truncated at "/".
    assert guide[5]["code"] == "git push origin fix/42-crash"


def test_guide_push_uses_placeholder_for_branch_patterns():
    conventions = detect_branching_and_conventions("", "Use fix/<issue-number>-<short>.", "main")
    guide = generate_custom_guide(conventions, "main", "octocat/Hello-World")

    assert guide[5]["code"] == "git push origin <your-branch>"


# --------------------------------------------------------------------- AI policy
def test_ai_policy_prohibited():
    policy = evaluate_ai_policy("We do not accept AI generated PRs.", "")
    assert policy["status"] == "No"


def test_ai_policy_disclosure_required():
    policy = evaluate_ai_policy("", "You must disclose AI assistance.")
    assert policy["status"] == "Limited"


def test_ai_policy_cla_signoff_is_limited():
    policy = evaluate_ai_policy("", "Contributors must sign the CLA.")
    assert policy["status"] == "Limited"


def test_ai_policy_unknown_by_default():
    policy = evaluate_ai_policy("", "")
    assert policy["status"] == "Unknown"
    assert policy["badge"] == "unknown"


# ----------------------------------------------------------------------- issues
def test_selects_labeled_beginner_issue():
    issues = [
        {"number": 1, "title": "Refactor engine", "labels": ["bug"]},
        {"number": 2, "title": "Add docs", "labels": ["good first issue"]},
    ]
    pick = select_easy_issue(issues)
    assert pick["number"] == 2
    assert "good first issue" in pick["why"]


def test_falls_back_to_low_risk_title():
    issues = [{"number": 3, "title": "Fix typo in readme", "labels": ["bug"]}]
    pick = select_easy_issue(issues)
    assert pick["number"] == 3
    assert "low risk" in pick["why"]


def test_falls_back_to_first_issue():
    issues = [{"number": 4, "title": "Redesign the compiler", "labels": []}]
    pick = select_easy_issue(issues)
    assert pick["number"] == 4


def test_empty_issue_list_is_handled():
    pick = select_easy_issue([])
    assert pick["number"] is None
    assert "No open issues" in pick["title"]


def test_missing_issue_list_is_handled():
    assert select_easy_issue(None)["number"] is None
