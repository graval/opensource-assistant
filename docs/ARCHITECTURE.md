# System Architecture

The **OSS Contributor Assistant** is an intelligent developer onboarding tool that accelerates contribution to open-source repositories. It ingests repository signals (metadata, issues, pull request templates, contribution guides, and licenses) from GitHub and synthesizes actionable onboarding steps, dynamic branching conventions, beginner-friendly issue recommendations, and AI usage policies using language models (Ollama by default, Gemini opt-in).

---

## 1. High-Level Architecture

The system is designed with a lightweight, decoupled 3-tier architecture:

```mermaid
flowchart TD
    subgraph Client["Client Browser"]
        UI["Tailwind CSS + Marked.js SPA<br/><code>frontend/index.html</code>"]
    end

    subgraph Server["FastAPI Application (Port 8001)"]
        Router["Routes & DI Wiring<br/><code>backend/app.py</code>"]
        Service["Analysis Service<br/><code>backend/analysis_service.py</code>"]
        Auth["Credential Manager<br/><code>backend/credentials.py</code>"]
        GHClient["GitHub REST Adapter<br/><code>backend/github_client.py</code>"]
        Analyzer["Insights & Prompt Builder<br/><code>backend/insights.py</code>"]
        LLM["LLM Provider + Factory<br/><code>backend/llm/</code>"]
        Repo["Cache Repository<br/><code>backend/repository.py</code>"]
    end

    subgraph External["External Services"]
        GitHub["GitHub REST API<br/><code>api.github.com</code>"]
        Ollama["Local Ollama Daemon<br/><code>localhost:11434</code>"]
        Gemini["Gemini API (opt-in)<br/><code>LLM_BACKEND=gemini</code>"]
    end

    subgraph Storage["Persistence Layer"]
        Cache["JSON Cache<br/><code>data/{owner}_{repo}__{model}__{level}__{prompt}.json</code>"]
    end

    UI -->|"HTTP POST /analyze<br/>HTTP GET /github/rate-limit"| Router
    Router --> Service
    Service --> Auth
    Service --> GHClient
    GHClient -->|"Authenticated Requests (5,000 req/hr)"| GitHub
    Service --> Analyzer
    Service --> LLM
    LLM -->|"HTTP POST /api/generate"| Ollama
    LLM -.->|"HTTPS generateContent"| Gemini
    Service --> Repo
    Repo --> Cache
    Router -->|"JSON Response"| UI
```

---

## 2. Component Breakdown

### 2.1 Frontend Presentation Layer (`frontend/index.html`)
- **Technology**: Vanilla HTML5, Tailwind CSS (CDN), Marked.js for markdown rendering.
- **Responsibilities**:
  - Accepts repository URLs (e.g., `https://github.com/pallets/flask` or `owner/repo`).
  - Displays a live **GitHub Rate Limit Quota Pill** in the top navigation bar.
  - Provides an optional drawer for custom personal access tokens.
  - Offers **Expert Mode** (experience level) and **Force Refresh** (explicit cache bypass) controls.
  - Renders dynamic results cleanly:
    - **Branch & Naming Conventions Quick View** (Base branch, branch naming pattern, commit style, testing command).
    - **AI Contribution Policy Card** (Allowed / Limited / Unknown with contextual reasons).
    - **Curated Beginner Issues** (Direct issue links and entry rationale).
    - **Step-by-Step Contribution Workflow** (Forking, branching, coding, testing, PR submission).
    - **Expandable Document Viewers** for `CONTRIBUTING.md` and `README.md` with upstream GitHub links.

### 2.2 FastAPI Server Layer (`backend/`)
- **Single Process Hosting**: Serves both RESTful JSON endpoints (`/analyze`, `/github/rate-limit`, `/health`, `/config`) and mounts `frontend/` statically at `/` for frictionless zero-configuration setup.
- **Module Layout**: `app.py` holds only dependency wiring and routes; behaviour lives in single-purpose modules (`github_client.py`, `insights.py`, `prompting.py`, `repository.py`, `analysis_service.py`) and is injected through `Depends(...)`.
- **Auto-Discovery & Diagnostics**:
  - Automatically pings Ollama (`/api/tags`) and selects the best available lightweight model when no model is requested.

### 2.3 Authentication & Rate Limit Manager
GitHub restricts unauthenticated requests to 60 requests/hour per IP, quickly causing `403 rate limit exceeded` errors. The authentication service implements a robust 3-tier discovery hierarchy:
1. **Explicit Request Token**: Passed by the user in the web UI.
2. **Environment Variable**: `GITHUB_TOKEN` from system environment or `.env`.
3. **Git Credential Manager CLI**: Automatically queries `git credential fill` to retrieve credentials already configured on the developer's workstation. Results are cached in memory for five minutes so the subprocess is not spawned per request.

*Result: Seamless 5,000 requests/hour quota without requiring manual API token setup.*

### 2.4 Context Extraction & Convention Analyzer
Rather than feeding raw, unparsed documents to the LLM, the backend analyzes repository signals first:
- **Default Base Branch**: Reads the default branch from the repository metadata (e.g., `main`, `master`, `develop`).
- **Branch Naming Pattern**: Searches `CONTRIBUTING.md` and repository guidelines for branch conventions (e.g., `feature/*`, `fix/*`, `username/issue-123`).
- **Commit Style**: Identifies whether the project enforces Conventional Commits (`feat:`, `fix:`, `docs:`) or free-form messages.
- **Test Command**: Automatically discovers test execution patterns (`pytest`, `npm test`, `cargo test`, `go test`).
- **AI Policy Scraper**: Looks for explicit policies regarding generative AI usage and disclosures in contribution guides.

These helpers are pure functions in `backend/insights.py`, so they are unit tested without network access.

### 2.5 LLM Provider Layer
- `backend/llm/base.py` defines the `LLMProvider` contract: `async generate(prompt) -> str`, raising `LLMError` on outage, timeout, empty completion, misconfiguration, or a malformed success payload. Returning an error string is not allowed, so failures cannot be mistaken for a summary or cached.
- `backend/llm/ollama.py` talks to Ollama at `http://localhost:11434` (100% local inference). When no model is requested it probes `/api/tags` and selects an installed model using `MODEL_PREFERENCES`.
- `backend/llm/gemini.py` offers an opt-in hosted alternative (`LLM_BACKEND=gemini`). Both providers validate the decoded JSON shape and map protocol errors to `LLMError`.
- `backend/llm/factory.py` is the only place that knows which backend is active, so adding a provider does not touch routes. It also exposes the active backend and its default model to `/config`, which the UI uses to offer only compatible model names.

### 2.6 Persistence Layer (`data/`)

> Note: revalidation failures are treated as information, not unavailability. A GitHub `404` (repository gone or private) or `429` (quota spent) propagates to the caller with the same status the POST path would return, so cached data is not silently served for a repository that is no longer verified. Only transport failures (offline, timeout) fall back to the local TTL and key checks.
- Caches analyses as `data/{owner}_{repo}__{model}__{level}__{prompt_version}.json`. Each key component is percent-encoded, so distinct model names cannot collide on one filename (and the result stays legal on Windows). A request without a model is keyed as `auto-<backend>`.
- Every entry stores provenance: generation timestamp, prompt version, the cache-key model, the model that actually ran (`resolved_model`), and the upstream `pushed_at` it was built from.
- An entry is served only if it is unexpired (`CACHE_TTL_SECONDS`, default 24h), matches the prompt version and cache key, and the upstream repository has not moved on. Each request makes one cheap metadata call to revalidate.
- The same rules govern `GET /analyze/{owner}/{repo}`, which reads through `find_valid()` rather than the newest file: an entry that is expired, was written by an older prompt version, or cannot be tied to the current `pushed_at` is answered with `404`. Pre-provenance files are still readable, but only while their file age is inside the TTL and only under the `legacy` status.
- Ownership is verified against the payload's own `repo` block, not just the filename: a legacy filename such as `a_b_c` can belong to `a_b/c` or `a/b_c`, and a file that records no repository is never served.
- Each cache-key component is percent-encoded with `_` escaped, so the filename is injective: owner `a_b` + repo `c` can never collide with owner `a` + repo `b_c`.
- A rate-limited supporting request (README, CONTRIBUTING, license, issues, commits) surfaces as 429 and aborts the run, so an analysis built from partial signals is never generated or cached. Only a genuine 404 or transport failure degrades to an empty document.
- Legacy `{owner}_{repo}.json` files still load through `GET /analyze/{owner}/{repo}` (schema backfill) but are never reused for new analyses because they carry no provenance.

---

## 3. End-to-End Execution Flow

```mermaid
sequenceDiagram
    autonumber
    actor User as Contributor
    participant UI as Frontend (index.html)
    participant API as FastAPI Backend (app.py)
    participant Auth as Credential Service
    participant GH as GitHub REST API
    participant LLM as LLM Provider
    participant Disk as Local Cache (data/)

    User->>UI: Enter repo URL & submit
    UI->>API: POST /analyze { repo_url, model?, expert?, refresh? }

    API->>Auth: Resolve GitHub auth token
    Auth-->>API: Bearer token (request / env / Git Credential Manager)
    API->>GH: GET /repos/{owner}/{repo} (metadata + pushed_at)
    GH-->>API: Repository metadata

    API->>Disk: Look up (owner, repo, model|auto-<backend>, level, prompt version)
    alt Valid, unexpired and upstream unchanged
        Disk-->>API: Cached analysis with provenance
        API-->>UI: 200 OK { cached: true, cache_status: "hit" }
    else Miss / expired / upstream changed / refresh requested
        par Fetch Repository Signals
            API->>GH: GET /readme, /contents/CONTRIBUTING.md, /license
            API->>GH: GET /issues?state=open, /commits?per_page=1
        end
        GH-->>API: Raw metadata, markdown files, issue objects

        API->>API: Extract conventions, build versioned prompt (fenced, escaped)
        API->>LLM: generate(prompt)
        LLM-->>API: Summary, or LLMError on outage/timeout

        API->>Disk: Save entry with provenance (success only)
        API-->>UI: 200 OK { cached: false, cache_status: "miss" }
    end

    UI->>User: Render Quick View, Step-by-Step Guide, AI Policy, and Docs
```

---

## 4. SOLID Engineering Principles

The architecture follows SOLID standards to ensure maintainability and long-term extensibility:

| Principle | Implementation Details |
| :--- | :--- |
| **S — Single Responsibility** | Each module owns one concern: `github_client.py` for REST access, `insights.py` for regex signal parsing, `prompting.py` for prompt text, `llm/` for inference, `repository.py` for cache storage, `analysis_service.py` for orchestration. |
| **O — Open / Closed** | Adding an LLM backend means adding a module and one branch in `llm/factory.py`; adding a git host means a new adapter. Route contracts do not change. |
| **L — Liskov Substitution** | Any `LLMProvider` implementation is interchangeable: all raise `LLMError` on failure and return a string on success. |
| **I — Interface Segregation** | Frontend clients interact via fine-grained REST endpoints (`/github/rate-limit` for quota monitoring, `/analyze` for full ingestion). |
| **D — Dependency Inversion** | Routes depend on `AnalysisService`, which receives a GitHub client factory, an LLM factory and a repository through FastAPI `Depends(...)`, so tests inject fakes without monkeypatching. |

---

## 5. Security & Privacy

1. **Zero Credential Storage**: GitHub tokens provided in the UI or retrieved from the Git Credential Manager are used in-memory for the duration of the request and are never written to disk or logged. They are accepted only in request bodies or the `X-GitHub-Token` header, never as a query parameter, so they cannot leak through browser history, proxy logs or `Referer` headers.
2. **Local Inference**: Code analysis and LLM summarization happen entirely on the developer's machine through Ollama; no proprietary repository source is transmitted to third-party AI APIs unless `LLM_BACKEND=gemini` is explicitly configured.
3. **Data Hygiene**: The `data/` directory caching analysis artifacts is excluded in `.gitignore` to prevent committing repository cache dumps or telemetry.
4. **Restricted CORS**: Only localhost origins may call the API by default, so an arbitrary website (or a sandboxed page claiming the `null` origin) cannot POST a user's GitHub token to the local server. The UI is same-origin because FastAPI serves it; deployments override `ALLOWED_ORIGIN_REGEX` deliberately.
5. **Prompt Injection Defense**: README, CONTRIBUTING, license, issue text and repository metadata are fenced in tagged blocks and explicitly labelled as untrusted data. Closing tags that appear inside those documents are neutralised, so repository text cannot end its fence and inject instructions.
6. **No Cache Poisoning**: LLM failures are returned with `summary_status: "unavailable"` and are never persisted, so an outage cannot poison later analyses.
