# OSS Contributor Assistant

A modern open-source tool built to help newcomers find their first open-source contribution and navigate codebases with confidence.

Paste any public GitHub repository URL, and the assistant fetches the repository's README, license, metadata, and open issues, then uses a local LLM (via [Ollama](https://ollama.com/)) to generate a beginner-friendly summary, contribution steps, dynamic branch & naming conventions, AI usage policies, and accessible first issues to tackle.

---

## Screenshots

### 1. Interactive Web Interface & Live Rate Limit Tracker (Light & Dark Mode)
![OSS Contributor Assistant Homepage - Light Theme](docs/images/ui-homepage.png)
![OSS Contributor Assistant Homepage - Dark Theme](docs/images/dark-homepage.png)

### 2. Comprehensive Repository Analysis & Conventions Quick View
![Repository Analysis Results](docs/images/dark-analysis-result.png)

### 3. Dynamic Model Auto-Detection & Selection
![Dynamic Ollama Model Selection](docs/images/model-dropdown-verified.png)

---

## Features

- **Automated Repo Analysis**: Fetches repository metadata, README, LICENSE, and open issues via the GitHub API.
- **AI-Powered Contributor Guidance**: Uses a local LLM via Ollama to generate actionable advice tailored to your experience level (entry-level or expert).
- **First Issue Recommendations**: Identifies issues with labels like `good first issue`, `beginner`, or `help wanted`.
- **Provenance-Aware Caching**: Analyses are stored as structured JSON in `data/` and revalidated on every request: entries expire after a TTL, are invalidated when the upstream repository changes, and only ever report the model that actually generated them.
- **Swappable LLM Backends**: Ollama runs locally by default; set `LLM_BACKEND=gemini` to use Gemini instead. Routes are provider-agnostic.
- **Single-Server Deployment**: FastAPI automatically mounts and serves the Tailwind CSS web interface at the root URL.
- **Dynamic Model Selection**: Auto-detects installed Ollama models (`llama3.2:1b`, `llama3.2:3b`, etc.) with intelligent fallback.
- **Test Suite**: 140+ offline tests covering the API contract, cache semantics, provider error mapping and failure modes.

---

## Architecture Overview

```
┌────────────────────────────────────────────────────────┐
│               Frontend (Tailwind + Marked.js)          │
│               Served at http://localhost:8001/         │
└──────────────────────────┬─────────────────────────────┘
                           │ HTTP POST /analyze
                           ▼
┌────────────────────────────────────────────────────────┐
│               FastAPI App (backend/app.py)             │
│  ├── Routes + Depends() wiring / static mount          │
│  ├── AnalysisService (orchestration)                   │
│  ├── GitHubClient adapter + credential manager         │
│  ├── Insights + versioned prompt builder               │
│  └── LLMProviderFactory (Ollama default, Gemini opt-in)│
└──────────────┬───────────────────────────┬─────────────┘
               │                           │
               ▼                           ▼
┌──────────────────────────┐  ┌────────────────────────────────┐
│   LLM Runtime            │  │   Cache (TTL + revalidation)   │
│   Ollama by default      │  │   data/<owner>_<repo>__<model> │
│   Gemini via LLM_BACKEND │  │   __<level>__<prompt>.json     │
└──────────────────────────┘  └────────────────────────────────┘
```

The codebase is structured following **SOLID principles** and standard design patterns to facilitate autonomous agentic and human development. For complete system sequence diagrams, authentication hierarchy flows, and component breakdown, read the **[Architecture Documentation (docs/ARCHITECTURE.md)](./docs/ARCHITECTURE.md)** and see [`AGENTS.md`](./AGENTS.md).

---

## Prerequisites

- [Python 3.9+](https://www.python.org/downloads/)
- [Ollama](https://ollama.com/download) installed and running locally
- Internet connection (for GitHub API queries and initial model download)

---

## Installation & Setup

### 1. Clone the repository
```bash
git clone https://github.com/<your-username>/opensource-assistant.git
cd opensource-assistant
```

### 2. Set up virtual environment & install dependencies
```bash
# Create virtual environment
python -m venv .venv

# Activate it:
# Windows (PowerShell):
.venv\Scripts\Activate.ps1
# Linux / macOS:
source .venv/bin/activate

# Install required packages
pip install -r requirements.txt
```

### 3. Pull a recommended local model
For lightweight and fast local inference on CPU or GPU, pull `llama3.2:1b` (or `llama3.2:3b`):
```bash
ollama pull llama3.2:1b
```
*Note: The assistant will automatically detect installed models, or you can override it with the `OLLAMA_MODEL` environment variable.*

### 4. Start the application
```bash
python backend/app.py
# or: python -m uvicorn backend.app:app --host 127.0.0.1 --port 8001
```

The application is now accessible at **[http://localhost:8001](http://localhost:8001)** (serving both the interactive web UI and API).

---

## Configuration

You can customize the application using environment variables:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `PORT` | `8001` | Port on which the FastAPI application and UI will listen |
| `OLLAMA_HOST` | `http://localhost:11434` | URL of your local Ollama instance |
| `OLLAMA_MODEL` | *unset* (auto-detect) | Target Ollama model; when unset, an installed model is chosen from `MODEL_PREFERENCES` |
| `LLM_BACKEND` | `ollama` | Active provider: `ollama` (local) or `gemini` |
| `GEMINI_API_KEY` | *unset* | Required only when `LLM_BACKEND=gemini` |
| `LLM_TIMEOUT_SECONDS` | `60` | Per-request inference timeout (raise it for large models) |
| `GITHUB_TIMEOUT_SECONDS` | `25` | GitHub REST API request timeout |
| `CACHE_TTL_SECONDS` | `86400` | Maximum age of a cached analysis; `0` disables expiry |
| `DATA_DIR` | `./data` | Directory holding cached analysis JSON files |
| `ALLOWED_ORIGIN_REGEX` | `localhost`/`127.0.0.1` | Regex of browser origins allowed to call the API |
| `GITHUB_TOKEN` | *Auto-detected* | Optional GitHub token to unlock 5,000 requests/hr (auto-detected via Git Credential Manager or entered in UI) |

The UI's model dropdown defaults to **Auto-detect**, so no model is sent. Ollama then probes the installed models and picks one using `MODEL_PREFERENCES` (or uses `OLLAMA_MODEL` when set); Gemini uses `GEMINI_MODEL`. The dropdown is populated from `GET /config`, so Ollama model names are never offered to a Gemini deployment.

---

## API Endpoints

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/` | Web UI (served via FastAPI static files) |
| `GET` | `/health` | Health check endpoint returning `{"status": "ok"}` |
| `GET` | `/config` | Read-only backend info (`llm_backend`, `default_model`, `model_options`) used to populate the model dropdown |
| `GET` | `/github/rate-limit` | Checks active rate limit and authentication status. Send an optional token in the `X-GitHub-Token` header |
| `POST` | `/github/rate-limit` | Same quota check, with the optional token in the JSON body (`{"github_token": "..."}`) |
| `POST` | `/analyze` | Analyze a repository (`{"repo_url": "https://github.com/owner/repo", "expert": false, "model": "llama3.2:1b", "github_token": "optional", "refresh": false}`) |
| `GET` | `/analyze/{owner}/{repo}` | Retrieve the newest cached analysis, backfilled to the current schema |

**Cache semantics.** An analysis is only reused when all of the following hold: the same `(owner, repo, model, experience level)` key, the same prompt version, an age below `CACHE_TTL_SECONDS`, and an unchanged upstream `pushed_at`. A request without a model uses a backend-scoped `auto-<backend>` key. Cache filenames percent-encode each key component, so distinct model names cannot collide. Otherwise the analysis is regenerated and the response reports why via `cache_status` (`hit`, `miss`, `expired`, `upstream-changed`, `bypass`). `expert` no longer doubles as a cache bypass; send `"refresh": true` (or tick **Force Refresh** in the UI) for that.

`GET /analyze/{owner}/{repo}` applies the same contract before serving: it revalidates the entry against the live repository metadata and returns `404` when it is expired, was produced by an older prompt version, or can no longer be tied to the current upstream commit. Pre-provenance files are still served for compatibility, but are reported with `cache_status: "legacy"` and only while their file age is inside the TTL.

Responses also include `cached`, `summary_status` (`ok` or `unavailable`) and a `cache` block with the cache-key model (`model`), the model that actually generated the summary (`resolved_model`, mirrored by `model_used`), the prompt version and the source upstream state. Entries that lack a recorded upstream state are treated as invalid when the current state is known. Failed LLM runs are never cached, so a provider outage does not poison later requests. A rate-limited supporting GitHub request also aborts with `429` instead of caching an analysis built from partial repository signals.

---

## Project Structure

```
opensource-assistant/
├── backend/
│   ├── app.py               # FastAPI wiring: dependencies, routes, static mount
│   ├── analysis_service.py  # Orchestrates one analysis run
│   ├── config.py            # Environment-backed settings
│   ├── credentials.py       # Token discovery (env / Git Credential Manager)
│   ├── github_client.py     # GitHub REST adapter (framework agnostic)
│   ├── insights.py          # Conventions, AI policy, issue selection (pure)
│   ├── models.py            # Request schema
│   ├── prompting.py         # Versioned prompt builder
│   ├── repository.py        # TTL + revalidating JSON cache
│   └── llm/
│       ├── base.py          # LLMProvider interface + LLMError
│       ├── factory.py       # Backend selection (Ollama / Gemini)
│       ├── ollama.py
│       └── gemini.py
├── frontend/
│   └── index.html           # Responsive web interface with Tailwind CSS and Marked.js
├── tests/
│   ├── conftest.py          # Fake GitHub API + fake LLM provider
│   ├── test_api.py          # Contract, cache behaviour, failure modes
│   ├── test_repository.py   # Cache keying, TTL, revalidation
│   ├── test_insights.py     # URL parsing, conventions, policies, issues
│   └── test_llm_providers.py# Provider error mapping and factory
├── docs/
│   ├── ARCHITECTURE.md      # Architectural specification, sequence diagrams, & SOLID design
│   └── images/              # UI screenshots for documentation
├── data/
│   ├── .gitkeep             # Directory placeholder (cached JSON ignored by git)
│   └── ...                  # Persisted analysis results
├── ARCHITECTURE.md          # Root architecture entry point
├── AGENTS.md                # Autonomous development guide & SOLID principles documentation
├── CONTRIBUTING.md          # Contribution guidelines, workflow, and PR checklist
├── LICENSE                  # MIT License
├── README.md                # Project documentation and setup guide
├── pytest.ini               # Test configuration
├── requirements.txt         # Runtime dependencies
├── requirements-dev.txt     # Runtime + test dependencies
└── .gitignore               # Git exclusion rules ensuring only code is tracked
```

---

## Testing

```bash
pip install -r requirements-dev.txt
pytest
```

The suite runs fully offline: GitHub is replaced with an `httpx.MockTransport` and the LLM with an in-memory provider, so no token, network or Ollama instance is needed. It covers the response contract, cache hits/expiry/upstream invalidation, provider outages and rate-limit/404 mapping.

---

## Contributing

We welcome contributions! Please review [`CONTRIBUTING.md`](./CONTRIBUTING.md) for development workflows, coding standards, and pull request guidelines.

If you are developing autonomously using AI agents, please consult [`AGENTS.md`](./AGENTS.md) for architectural and safety specifications.

---

## License

This project is licensed under the [MIT License](./LICENSE).
