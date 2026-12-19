"""Pure analysis helpers.

Every function here is deterministic and free of I/O so it can be unit tested
without network access. They turn repository text into structured signals that
are shown in the UI and injected into the LLM prompt.
"""

from __future__ import annotations

import re
from typing import Optional

# --------------------------------------------------------------------- parsing

_GITHUB_URL_RE = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/([^/\s]+)/([^/#?\s]+)(?:[/?#].*)?$",
    re.IGNORECASE,
)
_SHORTHAND_RE = re.compile(r"^([^/\s]+)/([^/#?\s]+)$")
_SEGMENT_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")


def parse_github_url(url: str) -> tuple:
    """Extract ``(owner, repo)`` from a GitHub URL or ``owner/repo`` shorthand.

    Raises ``ValueError`` for anything that is not a plausible GitHub repository
    reference; callers translate that into a 400 response.
    """

    raw = (url or "").strip().strip("\"'")
    if not raw:
        raise ValueError("Invalid GitHub URL. Expected format: https://github.com/owner/repo")

    raw = raw.split("#", 1)[0].split("?", 1)[0].rstrip("/")
    if raw.lower().endswith(".git"):
        raw = raw[:-4]

    match = _GITHUB_URL_RE.match(raw) or _SHORTHAND_RE.match(raw)
    if not match:
        raise ValueError("Invalid GitHub URL. Expected format: https://github.com/owner/repo")

    owner, repo = match.group(1), match.group(2)
    if not _SEGMENT_RE.match(owner) or not _SEGMENT_RE.match(repo):
        raise ValueError("Invalid GitHub URL. Expected format: https://github.com/owner/repo")
    return owner, repo


# ----------------------------------------------------------------- conventions

def detect_branching_and_conventions(
    readme_text: str,
    contributing_text: str,
    default_branch: str = "main",
    repo_info: Optional[dict] = None,
) -> dict:
    """Infer the base branch, branch naming, commit style and test command."""

    repo_info = repo_info or {}
    combined = f"{readme_text or ''}\n{contributing_text or ''}".lower()

    # 1. Target base branch
    target_branch = default_branch or "main"
    if any(s in combined for s in ("target develop", "pr against develop", "to the develop branch", "into develop")):
        target_branch = "develop"
    elif any(s in combined for s in ("target dev", "pr against dev", "into dev")):
        target_branch = "dev"
    elif any(s in combined for s in ("target main", "into main")):
        target_branch = "main"
    elif any(s in combined for s in ("target master", "into master")):
        target_branch = "master"

    # 2. Branch naming pattern
    branch_pattern = None
    branch_source = "Recommended Standard"

    match = re.search(r"git checkout -b\s+([a-zA-Z0-9_\-/<>]+)", combined)
    if match:
        sample = match.group(1).strip()
        if sample and sample not in {
            "<branch>", "branch_name", "branch-name", "your-branch", "my-branch", "new-branch",
        }:
            branch_pattern = sample
            branch_source = "Detected in Guidelines"

    if not branch_pattern:
        if "feature/" in combined or "fix/" in combined:
            branch_pattern = "fix/<issue-number>-<short-description>"
            branch_source = "Detected in Guidelines (prefix style)"
        elif "issue-" in combined or "issue/" in combined:
            branch_pattern = "issue-<number>-<description>"
            branch_source = "Detected in Guidelines (issue style)"
        elif "gh-" in combined:
            branch_pattern = "gh-<number>-<description>"
            branch_source = "Detected in Guidelines (GH style)"
        else:
            branch_pattern = "fix/<issue-number>-<short-description>"
            branch_source = "Standard Best Practice (no custom rule found)"

    # 3. Commit and PR title convention
    commit_convention = "Conventional Commits"
    commit_example = "feat: add user profile / fix(core): handle null pointer"
    commit_source = "Recommended Default"

    if "conventional commit" in combined or "conventionalcommits.org" in combined:
        commit_convention = "Conventional Commits"
        commit_example = "feat: <summary> / fix: <summary>"
        commit_source = "Required by Guidelines"
    elif "gitmoji" in combined:
        commit_convention = "Gitmoji"
        commit_example = ":sparkles: new feature / :bug: fix bug"
        commit_source = "Required by Guidelines"
    elif "semantic commit" in combined:
        commit_convention = "Semantic Commits"
        commit_example = "feat(scope): <description>"
        commit_source = "Required by Guidelines"
    elif "[#" in combined or "closes #" in combined or "fixes #" in combined:
        commit_convention = "Issue Linked Commits"
        commit_example = "Fix bug in parser (Fixes #123)"
        commit_source = "Guidelines specify issue linking"

    # 4. Testing command
    language = (repo_info.get("language") or "").lower()
    test_cmd = "Run project test suite"

    if "pytest" in combined:
        test_cmd = "pytest"
    elif any(s in combined for s in ("npm test", "yarn test", "pnpm test")):
        test_cmd = "npm test"
    elif "cargo test" in combined:
        test_cmd = "cargo test"
    elif "go test" in combined:
        test_cmd = "go test ./..."
    elif "mvn test" in combined:
        test_cmd = "mvn test"
    elif "./gradlew test" in combined or "gradle test" in combined:
        test_cmd = "./gradlew test"
    elif "tox" in combined:
        test_cmd = "tox"
    elif language == "python":
        test_cmd = "pytest"
    elif language in ("javascript", "typescript"):
        test_cmd = "npm test"
    elif language == "rust":
        test_cmd = "cargo test"
    elif language == "go":
        test_cmd = "go test ./..."
    elif language == "java":
        test_cmd = "mvn test"

    return {
        "target_branch": target_branch,
        "branch_pattern": branch_pattern,
        "branch_source": branch_source,
        "commit_convention": commit_convention,
        "commit_example": commit_example,
        "commit_source": commit_source,
        "test_command": test_cmd,
    }


def generate_custom_guide(conventions: dict, default_branch: str, repo_full_name: str) -> list:
    """Build the six-step contribution workflow shown in the UI."""

    target_b = conventions.get("target_branch") or default_branch or "main"
    branch_pat = conventions.get("branch_pattern") or "fix/<issue-number>-<short-description>"
    test_cmd = conventions.get("test_command") or "project test suite"
    commit_conv = conventions.get("commit_convention") or "Conventional Commits"
    commit_ex = conventions.get("commit_example") or "feat: ... / fix: ..."

    repo_short = repo_full_name.split("/")[-1] if "/" in repo_full_name else repo_full_name
    has_real_test_cmd = test_cmd not in ("Run project test suite", "project test suite")
    # A detected concrete branch (e.g. "feature/login-page") can be pushed as-is;
    # a pattern with placeholders must not be truncated to its first segment.
    push_branch = "<your-branch>" if "<" in branch_pat else branch_pat

    return [
        {
            "step": 1,
            "title": "Fork the Repository",
            "summary": (
                f"Navigate to `{repo_full_name}` on GitHub and click 'Fork' to create "
                "your own isolated copy under your personal account."
            ),
            "code": f"git clone https://github.com/<your-username>/{repo_short}.git",
            "code_label": "Clone command",
        },
        {
            "step": 2,
            "title": f"Branch off '{target_b}'",
            "summary": (
                f"Clone your fork locally, ensure you branch off '{target_b}', and apply "
                f"naming convention: `git checkout -b {branch_pat}`."
            ),
            "code": f"git checkout -b {branch_pat}",
            "code_label": "Branch command",
        },
        {
            "step": 3,
            "title": "Test Thoroughly",
            "summary": (
                f"Execute local verification tests using `{test_cmd}` to ensure linters and "
                "test suites pass without regressions."
            ),
            "code": test_cmd if has_real_test_cmd else "pytest",
            "code_label": "Test command",
        },
        {
            "step": 4,
            "title": "Capture Results & Evidence",
            "summary": (
                "Record test execution output, terminal logs, or before/after UI screenshots "
                "proving your fix works."
            ),
            "code": "git status && git diff",
            "code_label": "Verify changes",
        },
        {
            "step": 5,
            "title": f"Raise PR against '{target_b}'",
            "summary": (
                f"Submit a PR targeting '{target_b}'. Follow {commit_conv} format "
                f"(e.g. `{commit_ex}`), attach test evidence, and link the issue (`Fixes #<number>`)."
            ),
            "code": f'git commit -m "{commit_ex.split(" / ")[0]}"',
            "code_label": "Commit example",
        },
        {
            "step": 6,
            "title": "Address Review Comments",
            "summary": (
                "Engage constructively with maintainers, address review feedback promptly, push "
                "updates to your PR branch, and ensure CI passes."
            ),
            "code": f"git push origin {push_branch}",
            "code_label": "Push branch",
        },
    ]


# ------------------------------------------------------------------- AI policy

_NEGATIVE_AI_SIGNALS = (
    "no ai", "no llm", "ai-generated code is not accepted", "do not use ai",
    "do not accept ai", "not accept ai-generated", "no chatgpt", "no copilot",
    "ai generated prs will be closed", "automated prs will be closed",
    "prohibit ai", "ban ai", "ai code prohibited",
)

_LIMITED_AI_SIGNALS = (
    "disclosure", "disclose", "must state if ai", "ai-assisted", "ai policy",
    "mention if you used", "transparency", "co-authored-by",
)


def evaluate_ai_policy(readme_text: str, contributing_text: str) -> dict:
    """Classify the repository's stance on AI-assisted contributions."""

    combined = f"{readme_text or ''}\n{contributing_text or ''}".lower()

    if any(signal in combined for signal in _NEGATIVE_AI_SIGNALS):
        return {
            "status": "No",
            "badge": "no",
            "reason": "Repository guidelines explicitly restrict or discourage AI/LLM-generated code submissions.",
        }

    if any(signal in combined for signal in _LIMITED_AI_SIGNALS):
        return {
            "status": "Limited",
            "badge": "limited",
            "reason": "AI-assisted contributions are permitted only with explicit disclosure and documentation of AI tools used.",
        }

    if any(signal in combined for signal in ("cla", "contributor license agreement", "dco", "developer certificate of origin")):
        return {
            "status": "Limited",
            "badge": "limited",
            "reason": "Project enforces a CLA / DCO sign-off; contributors must legally certify originality and right to license all submitted code.",
        }

    return {
        "status": "Unknown",
        "badge": "unknown",
        "reason": "No explicit AI code policy stated in README or CONTRIBUTING guidelines. Follow standard quality, testing, and originality rules.",
    }


# --------------------------------------------------------------------- issues

_BEGINNER_TAGS = (
    "good first issue", "beginner", "help wanted", "easy", "starter",
    "up-for-grabs", "documentation", "docs",
)

_LOW_RISK_KEYWORDS = ("doc", "readme", "typo", "fix", "clean", "test", "example")


def select_easy_issue(issues: Optional[list]) -> dict:
    """Pick the most beginner-friendly open issue, degrading gracefully."""

    issues = issues or []
    if not issues:
        return {
            "number": None,
            "title": "No open issues found",
            "html_url": "",
            "labels": [],
            "why": (
                "This repository currently has no open issues. Consider opening an issue "
                "proposing a small enhancement or documentation clarification."
            ),
        }

    for issue in issues:
        labels = [str(label).lower() for label in issue.get("labels", [])]
        for tag in _BEGINNER_TAGS:
            if any(tag in label for label in labels):
                matching_label = next(
                    label for label in issue.get("labels", []) if tag in str(label).lower()
                )
                return {
                    "number": issue.get("number"),
                    "title": issue.get("title"),
                    "html_url": issue.get("html_url"),
                    "labels": issue.get("labels", []),
                    "why": (
                        f"Labeled with '{matching_label}', indicating an accessible scope and "
                        "clear expectations for first-time contributors."
                    ),
                }

    for issue in issues:
        title = str(issue.get("title") or "").lower()
        if any(keyword in title for keyword in _LOW_RISK_KEYWORDS):
            return {
                "number": issue.get("number"),
                "title": issue.get("title"),
                "html_url": issue.get("html_url"),
                "labels": issue.get("labels", []),
                "why": "Targeted scope (documentation, testing, or cleanup) with low risk of architectural regression.",
            }

    first = issues[0]
    return {
        "number": first.get("number"),
        "title": first.get("title"),
        "html_url": first.get("html_url"),
        "labels": first.get("labels", []),
        "why": "Identified as an approachable open issue to start exploring the project.",
    }
