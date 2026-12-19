"""OSS Contributor Assistant backend package.

The package is split into small, single-purpose modules:

``config``           runtime settings resolved from the environment
``credentials``      GitHub token discovery and caching
``github_client``    GitHub REST API adapter
``insights``         pure analysis helpers (conventions, AI policy, issues)
``prompting``        LLM prompt construction
``llm``              swappable LLM providers (Ollama, Gemini) behind one interface
``repository``       on-disk analysis cache with TTL and upstream revalidation
``analysis_service`` orchestration of a single analysis run
``app``              FastAPI wiring: dependencies, routes, static mount
"""

__all__ = [
    "analysis_service",
    "app",
    "config",
    "credentials",
    "github_client",
    "insights",
    "llm",
    "prompting",
    "repository",
]
