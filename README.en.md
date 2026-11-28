<p align="center">
  <img src="assets/brand/saturn-app-icon-128.png" width="92" alt="FinRAG-Saturn ringed-planet icon">
</p>

<h1 align="center">FinRAG-Saturn</h1>

<p align="center">
  <strong>Financial RAG Answer Engine</strong><br>
  Every financial answer, traceable to the source line.
</p>

<p align="center"><sub>FINANCE · RETRIEVAL · ANSWERS</sub></p>

<p align="center">
  <img alt="Python 3.10+" src="https://img.shields.io/badge/Python-3.10%2B-3776AB?logo=python&logoColor=white">
  <img alt="FastAPI" src="https://img.shields.io/badge/API-FastAPI-009688?logo=fastapi&logoColor=white">
  <img alt="Streamlit" src="https://img.shields.io/badge/UI-Streamlit-FF4B4B?logo=streamlit&logoColor=white">
  <a href="https://github.com/BobbyBian97/finrag-saturn/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/BobbyBian97/finrag-saturn/actions/workflows/ci.yml/badge.svg"></a>
  <img alt="License" src="https://img.shields.io/badge/License-Apache_2.0-blue.svg">
</p>

<p align="center">
  <a href="README.md">简体中文</a> · <strong>English</strong>
</p>

---

**FinRAG-Saturn** is a retrieval-augmented generation (RAG) system for financial reports, research notes, announcements, and regulatory documents. Citation traceability, refusal on insufficient evidence, private deployment, and end-to-end observability are enforced by the system rather than suggested by prompts: every conclusion points back to a page and snippet in the source, unsupported questions are refused explicitly, and accounts, audit trails, models, and storage can all stay inside your network.

> **Why Saturn?** Its rings are layers of documents orbiting a core; multi-stage retrieval follows those orbits and brings each answer back to the exact line it came from.

## Contents

- [Screenshots](#screenshots)
- [Core capabilities](#core-capabilities)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [Default users & permissions](#default-users--permissions)
- [Usage guide](#usage-guide)
- [Configuration](#configuration)
- [Deployment & operations](#deployment--operations)
- [Roadmap](#roadmap)
- [Project structure](#project-structure)
- [Development & testing](#development--testing)
- [Documentation](#documentation)
- [Security notes](#security-notes)
- [License](#license)

## Screenshots

### Q&A console · citations and refusal

Each `[1]`, `[2]` in the answer maps to a citation card with an expandable source snippet and an on-demand full-chunk preview. When the corpus has no supporting evidence, the answer is replaced with a refusal, its reason, and next-step suggestions.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/qa-citations-dark.png">
    <img src="assets/screenshots/qa-citations-light.png" alt="Q&A console: answers carry [n] citations and are refused when evidence is missing" width="100%">
  </picture>
</p>

| Q&A console · start | Admin console · document ingestion |
| :---: | :---: |
| <picture><source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/qa-home-dark.png"><img src="assets/screenshots/qa-home-light.png" alt="Q&A landing page with session sidebar and suggested questions" width="100%"></picture> | <picture><source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/admin-ingest-dark.png"><img src="assets/screenshots/admin-ingest-light.png" alt="Admin console: document ingestion, corpus, and data level" width="100%"></picture> |

### Admin console · full-chain tracing

Every question can be replayed stage by stage: HTTP entry, authentication, BM25/vector recall, RRF, rerank, generation, citations, refusal, session, and audit. Only structure and latency are recorded — never question or answer bodies.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/screenshots/admin-monitor-dark.png">
    <img src="assets/screenshots/admin-monitor-light.png" alt="Admin console: full-chain tracing and stage waterfall" width="100%">
  </picture>
</p>

## Core capabilities

| Area | Capability |
| --- | --- |
| **Document ingestion** | PDF / DOCX / HTML / XLSX / CSV / TXT / MD; OFD is rejected explicitly. Large files are ingested asynchronously with a `pending → parsing → indexing → indexed / failed` state machine and in-flight deduplication per source. |
| **Chunking & indexing** | Structure-aware chunking (headings / clauses / TOC) with a token budget; tables are kept whole or split into row groups with repeated headers; deterministic context prefixes. Incremental updates, deletion, and full rebuild. |
| **Hybrid retrieval** | BM25 (Chinese bigram) plus vector recall, fused with RRF; optional external rerank (e.g., bge-reranker). Pre-filtering by role × department × corpus × data level (public / internal / sensitive). |
| **Grounded generation** | Delimited evidence prompts, `[n]` citation alignment, three refusal conditions (no recall / low score / generator-determined lack of evidence), streaming output, and an AI disclaimer. Refused answers never carry citations. |
| **Sessions** | Multiple sessions, follow-up questions, configurable history injection, session deletion; history and citations persist with the session. |
| **Corpus governance** | Document list / status / deletion, parsing quality reports, chunk audit (first 20), index statistics and rebuild; deleting a non-terminal document returns 409. |
| **Security & compliance** | Login sessions, password policy, three-role separation, optional TOTP, login lockout, rate limiting; audit events are written into a SHA-256 hash chain that detects both tampering and tail truncation. |
| **Observability** | Stage-level tracing from HTTP → auth → recall → rerank → generation → citation / refusal → session → audit; `/metrics` exposes Prometheus metrics and integrates with Grafana / Loki. |
| **Swappable infrastructure** | SQLite / PostgreSQL; local vector index / Qdrant + Meilisearch; local queue / Valkey + arq; local file storage / MinIO. |

## Architecture

- **One-way layered dependencies**: `ui/`, `api/` → `services/` → `core/` → `types/config/exceptions`; `adapters/` implement Protocols defined by `core/`. `core/` must not import FastAPI / Streamlit / Pydantic, and this is enforced by tests.
- **Q&A pipeline**: authentication and rate limiting → permission filtering → BM25 + vector recall → RRF fusion → optional rerank → delimited prompt → streaming LLM generation → `[n]` citation alignment / refusal → session persistence → audit hash chain.
- **Two consoles**: the Q&A console owns conversation and traceability; the admin console owns corpus, index, users, audit, and observability. The admin side exists to keep the Q&A side trustworthy.

<details>
<summary><b>Expand the overall architecture diagram (FRS-RA-003)</b></summary>
<p align="center">
  <img src="docs/架构图-企业级金融RAG-总体架构.png" alt="FinRAG-Saturn overall architecture" width="100%">
</p>
</details>

## Quick start

### Requirements

- Python **3.10+**
- An OpenAI-compatible LLM endpoint (local Ollama, Xinference, an internal gateway, or a cloud API)
- Production: WSL2 Ubuntu-22.04 + rootful Podman 4.6.2 (Quadlet); Windows keeps a native Ollama

The minimal local setup needs only SQLite and local file storage — no containers.
The production stack runs **17 Podman containers** (middleware, application,
edge, tunnel, monitoring); see
[`deploy/podman/INVENTORY.md`](deploy/podman/INVENTORY.md) for the full
inventory and [`deploy/podman/README.md`](deploy/podman/README.md) for setup.

### 1. Clone and install

```bash
git clone https://github.com/BobbyBian97/finrag-saturn.git
cd finrag-saturn

python -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
                                   # Windows Git Bash:  source .venv/Scripts/activate
pip install -e ".[api,ui,dev]"
```

Add the matching extra when you need PostgreSQL, distributed indexing, the arq queue, or MinIO: `.[pg]`, `.[search]`, `.[queue]`, `.[minio]`.

### 2. Configure `.env`

```bash
cp .env.example .env
```

Local evaluation may use the repository-root `.env`; the **production
container stack** reads `finrag-saturn-local/config/.env` (override with
`FINRAG_LOCAL_DIR`). Secrets, data, logs, and corpus all live in that sibling
`finrag-saturn-local` directory (never committed); `install-app.sh` renders it
into the container's `/etc/finrag/app.env` with container DNS endpoints.

A minimal working configuration (local Ollama + local file storage) is shown below; keep the other defaults:

```dotenv
FINRAG_ENV=dev
FINRAG_DATA_DIR=data

# --- LLM / Embedding (OpenAI-compatible endpoints) ---
FINRAG_BASE_URL=http://127.0.0.1:11434/v1
FINRAG_API_KEY=ollama
FINRAG_CHAT_MODEL=qwen2.5:7b

FINRAG_EMBEDDING_ENABLE=true
FINRAG_EMBEDDING_MODEL=bge-m3
FINRAG_EMBEDDING_DIM=1024

# --- Use local file storage for quick start (no MinIO) ---
FINRAG_STORAGE_BACKEND=local

# --- Seed password for admin on first start (forced change at first login) ---
FINRAG_ADMIN_PASSWORD=ChangeMe_Strong-2026!
```

> [!NOTE]
> - For OpenAI embeddings, set `FINRAG_EMBEDDING_MODEL=text-embedding-3-small` and `FINRAG_EMBEDDING_DIM=1536`.
> - You can also set `FINRAG_EMBEDDING_ENABLE=false` to run BM25-only; vector recall and score-based refusal are then disabled.
> - Changing the embedding model or dimension requires re-ingesting documents or rebuilding the index; mixed dimensions break retrieval.
> - The demo stack uses the 8K-context `qwen2.5-8k`:
>   `ollama create qwen2.5-8k -f deploy/ollama/Modelfile-qwen8k`, then set
>   `FINRAG_CHAT_MODEL=qwen2.5-8k` in `local/config/.env`.
> - See [`.env.example`](.env.example) for the full reference.

### 3. Start the API (single process)

```bash
python -m uvicorn finrag_saturn.api.app:create_app --factory --host 127.0.0.1 --port 8000
```

Health check: <http://127.0.0.1:8000/healthz>

> [!IMPORTANT]
> The API must run as a **single process** (no multiple uvicorn workers, no multiple instances). With the default `local` queue, parsing and indexing run in one in-process worker; multiple processes can recover the same `pending` documents and parse them twice.

### 4. Start the frontends

```bash
# Terminal 2: Q&A console → http://127.0.0.1:8501
python -m streamlit run src/finrag_saturn/ui/qa_app.py --server.port 8501

# Terminal 3: Admin console → http://127.0.0.1:8502
python -m streamlit run src/finrag_saturn/ui/admin_app.py --server.port 8502
```

The frontends call `http://127.0.0.1:8000` by default; set `FINRAG_API_BASE_URL` if your API runs elsewhere.

### 5. First login

1. Open the admin console and sign in as `admin` with `FINRAG_ADMIN_PASSWORD`, then set a new password when prompted.
2. Use **Document ingestion** to upload your first annual report or research note.
3. Create a Q&A account (the Q&A console only accepts `analyst` / `guest` roles):

```bash
python -m finrag_saturn.cli create-user alice --role analyst --dept Research
```

The one-time temporary password is printed only once; the account must change it at first login. You can then sign in to the Q&A console as `alice`.

## Default users & permissions

### Bootstrap account for a fresh deployment

| Username | Role | Initial password | Notes |
| --- | --- | --- | --- |
| `admin` | `sysadmin` | value of `FINRAG_ADMIN_PASSWORD` | Auto-created when `FINRAG_ENV=dev` and the user store is empty; written only on first start, with a forced password change at first login. `prod` does not create accounts — use the CLI. |

### Three-role demo accounts (local demo environment)

These accounts are pre-provisioned in the project's local demo environment (`data/finrag.db` / demo PostgreSQL) so reviewers can reproduce the screenshots and the separation of duties:

| Username | Role | Demo password | Accessible pages |
| --- | --- | --- | --- |
| `admin` | `sysadmin` | `FinRAG@Demo-2026-Sys` | Document ingestion / Corpus management / Index status / Evaluation board / Tracing / TOTP |
| `secadmin` | `secadmin` | `FinRAG@Demo-2026-Sec` | Users & security |
| `auditor` | `auditor` | `FinRAG@Demo-2026-Aud` | Audit search |

These accounts exist only in the project's demo environment (`data/` is not committed) and are not shipped with the repository. For a fresh deployment, create accounts as described above.

> [!WARNING]
> These passwords are for **local demos only**. Once this README is public, treat them as leaked: rotate or disable them before exposing any deployment to other people. For production, create named three-role accounts with the CLI and disable or rename the default `admin`.

### Role and login boundaries

| Console | Accepted roles | Notes |
| --- | --- | --- |
| Q&A `8501` | `analyst`, `guest` | Q&A only, limited to authorized corpora; cannot enter the admin console. |
| Admin `8502` | `sysadmin`, `secadmin`, `auditor` | Separation of duties: system administration, security administration, and audit do not overlap. |

- `sysadmin` / `secadmin` / `auditor` accounts can only be created or assigned a password by operations through the local CLI. The admin API's security administrator can manage only `analyst` / `guest` business accounts; it cannot create, reset, or disable privileged roles, preventing it from granting itself audit or corpus access.
- A `secadmin` cannot change their own role, disable themselves, or reset their own password; the CLI also protects the last enabled security administrator and system administrator.
- Five consecutive failed logins lock the account for 30 minutes. Sessions expire after 8 hours absolute or 30 minutes idle. Passwords require at least 12 characters from three of four character classes, rotate every 90 days, and cannot reuse the last five.

Common account operations:

```bash
python -m finrag_saturn.cli create-user <username> --role <sysadmin|secadmin|auditor|analyst|guest> [--dept DEPARTMENT]
python -m finrag_saturn.cli set-password <username>
python -m finrag_saturn.cli disable-user <username>
python -m finrag_saturn.cli list-users
python -m finrag_saturn.cli audit-verify      # verify the audit hash chain (including tail truncation)
```

## Usage guide

### Admin: ingest your first corpus

1. Sign in to the admin console as `sysadmin` and open **Document ingestion**.
2. Upload a file or provide a server-side path readable by the API; set the corpus ID, title, and data level.
3. Submit — the request returns immediately and parsing/indexing continues in the background. The page polls every 2 seconds and shows the error type and reason on failure.
4. Use **Corpus management** to inspect document status, failure reasons, parsing quality reports, and chunk audit, and to delete documents; use **Index status** for chunk statistics and index rebuild.

Ingestion rules:

- Supported formats: PDF / DOCX / HTML / XLSX / CSV / TXT / MD; OFD is rejected explicitly. The upload limit is 50 MiB per file (`FINRAG_MAX_UPLOAD_BYTES`); non-upload request bodies are capped at 1 MiB (`FINRAG_MAX_REQUEST_BYTES`, enforced before authentication).
- Re-ingesting the same `(corpus_id, source_uri)` keeps the document ID, increments the version by one, and replaces its old chunks.
- If parsing or chunking fails, the last successful version is kept and remains searchable; failures during the commit phase roll back to the base version.
- Documents in a non-terminal state (`pending / parsing / indexing`) cannot be deleted until ingestion finishes.

### Q&A: ask and trace

1. Sign in to the Q&A console as `analyst` / `guest` and start a new session.
2. Ask a question, for example: "Compare revenue and gross margin over the last three years."
3. Each `[n]` in the answer maps to a citation card; expand **source snippet** to check the page and section, then click **Load full text** to fetch the complete chunk.
4. When the corpus has no supporting evidence, the answer becomes a refusal with the reason (no evidence / score below threshold / generator found no basis) and next-step suggestions.
5. Sessions support follow-ups, switching, and deletion; history is injected into generation context up to the configured limit.

### Separation of duties

- **System administrator**: document ingestion, corpus management, index rebuild, quality reports, tracing, TOTP enrollment.
- **Security administrator**: create / disable / enable business accounts (`analyst` / `guest`), change roles, reset passwords, unlock accounts; `sysadmin` / `secadmin` / `auditor` accounts are managed by the operations CLI.
- **Security auditor**: read-only audit search; cannot manage the system or users.

### Tracing

The **Tracing** page in the admin console shows recent traces and stage waterfalls. Every response carries an `X-Trace-Id` header; inbound `X-Trace-Id` / `X-Request-Id` are propagated across gateways. Aggregated metrics are exposed at `GET /metrics` (Prometheus text format, unauthenticated, aggregates only — never question or answer bodies).

## Configuration

See [`.env.example`](.env.example) for the complete reference. Frequently used groups:

| Variable | Default | Description |
| --- | --- | --- |
| `FINRAG_ENV` | `dev` | `dev` allows development fallbacks; `prod` requires Bearer / login-cookie auth and disables `/docs` and `/openapi.json`. |
| `FINRAG_DATA_DIR` / `FINRAG_DB_PATH` | `data` / `data/finrag.db` | Local-development data directory and SQLite path (`data/` is gitignored); the container installer rewrites it to `/app/data`, with host runtime files under `finrag-saturn-local/data`. |
| `FINRAG_BASE_URL` / `FINRAG_API_KEY` / `FINRAG_CHAT_MODEL` | OpenAI / empty / `gpt-4o-mini` | OpenAI-compatible LLM endpoint. |
| `FINRAG_EMBEDDING_ENABLE` / `_MODEL` / `_DIM` | `true` / `bge-m3` / `1024` | Vector recall; disabling leaves BM25 only. |
| `FINRAG_RERANK_ENABLE` / `_MODEL` / `_BASE_URL` | `false` / empty / empty | Optional rerank; an empty endpoint reuses `FINRAG_BASE_URL`. |
| `FINRAG_TOP_K` / `FINRAG_CANDIDATE_K` / `FINRAG_RRF_K` | `5` / `30` / `60` | Final result count, candidate count, and RRF parameter. |
| `FINRAG_REFUSAL_MIN_SCORE` | `0.0` | Raw-score refusal threshold; calibrate in production, `<=0` disables score-based refusal. |
| `FINRAG_MAX_CONTEXT_CHARS` | `8000` | Total evidence character budget in the prompt. |
| `FINRAG_STORAGE_BACKEND` | `minio` | `minio` (requires `.[minio]`) or `local`; `local` requires neither boto3 nor an endpoint. |
| `FINRAG_STORE_BACKEND` | `sqlite` | `sqlite` or `postgres` (requires `.[pg]` and Alembic). |
| `FINRAG_INDEX_BACKEND` | `local` | `local` or `distributed` (Qdrant + Meilisearch, requires `.[search]`). |
| `FINRAG_QUEUE_BACKEND` | `local` | `local` uses the in-process single worker; `arq` uses a persistent Valkey queue (requires `.[queue]`). |
| `FINRAG_ADMIN_PASSWORD` | empty | Seeds the `admin` password once; prefer the CLI in production. |
| `FINRAG_AUDIT_RETENTION_DAYS` | `180` | Audit retention in days; Level 3 classified protection (MLPS 2.0) requires ≥180 and forbids lowering it. |
| `FINRAG_TOTP_ENABLE` | `false` | TOTP two-factor authentication; only `sysadmin` / `secadmin` can enroll. |
| `FINRAG_MONITORING_ENABLE` | `true` | Full-chain tracing switch. |
| `FINRAG_API_BASE_URL` | `http://127.0.0.1:8000` | API base URL used by the frontends. |

> [!TIP]
> Configuration precedence: real environment variables > the file named by `FINRAG_ENV_FILE` > `.env` in the current working directory > defaults. When starting services manually, run from the repository root so `.env` is found.

## Deployment & operations

### Production deployment (container stack)

The production runtime is managed entirely by rootful Podman + systemd
Quadlet inside WSL2 Ubuntu-22.04 (**17 containers**: 5 middleware, 2
storage/bridge, 4 application, 2 edge, 4 monitoring). Windows keeps only the
**native Ollama** (`127.0.0.1:11434`), portproxy/firewall rules, and one
elevated logon task. Full image/volume/network/secret/port tables:
[`deploy/podman/INVENTORY.md`](deploy/podman/INVENTORY.md).

| Entry | Address | Path |
| --- | --- | --- |
| Public Q&A | `https://finrag.ai-bong.cn` | Tencent nginx (TLS) → reverse SSH tunnel → `finrag-tunnel` → `finrag-caddy:8088` → `finrag-qa:8501` |
| LAN admin | `http://<LAN-IP>:8089` | Windows portproxy → WSL `finrag-caddy:8089` → `finrag-admin:8502` |
| API (local) | `http://127.0.0.1:8010` | `finrag-api` loopback publish (ops/health/backup) |
| Monitoring | `http://127.0.0.1:3000` | Grafana; Prometheus 9090 and Loki 3100 are loopback-only |

```bash
# WSL root, repository root (idempotent):
bash deploy/podman/install-all.sh

# Windows, elevated, once (logon autostart; WSL distros are per-user, so no SYSTEM task):
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\install-autostart.ps1

# Daily health checks:
bash deploy/healthcheck.sh
powershell -NoProfile -ExecutionPolicy Bypass -File deploy\healthcheck.ps1
```

- Keep the API single-process (one uvicorn instance per container). Ingest
  large documents via `POST /api/v1/documents/async` and poll document status.
- Runtime config, secrets, data, logs, and corpus live in the sibling
  `finrag-saturn-local` (never committed); the installer rewrites endpoints to
  container DNS and carries secret values through unchanged (never rotates).
- Monitoring: [`deploy/monitoring/README.md`](deploy/monitoring/README.md);
  backup objects before the database:
  [`deploy/backup/README.md`](deploy/backup/README.md); edge/tunnel:
  [`deploy/caddy/README.md`](deploy/caddy/README.md).
- TLS, data-directory ACLs, audit retention, and default-account handling for
  Level 3 classified protection (MLPS 2.0): [`docs/等保三级部署与安全配置.md`](docs/等保三级部署与安全配置.md).

### Operations quick reference

```bash
python -m pytest                    # unit + end-to-end + layering tests
python -m ruff check .              # static checks
python -m finrag_saturn.cli audit-verify   # audit-chain integrity

# Container stack (WSL root):
podman ps --filter name=finrag- --format '{{.Names}} {{.Status}}'
systemctl status finrag-* --no-pager
podman logs -f finrag-api
```

Monitoring endpoints:

| Endpoint | Description |
| --- | --- |
| `GET /api/v1/monitor/status` | Switch, environment, sampling rate, retained trace count |
| `GET /api/v1/monitor/traces?limit=50` | Recent traces |
| `GET /api/v1/monitor/traces/{trace_id}` | Trace detail (stage waterfall) |
| `GET /api/v1/monitor/metrics` | Metrics JSON (counters / gauges / P50 / P95 / P99) |
| `GET /metrics` | Prometheus text format (read-only, rate-limit exempt) |

## Roadmap

- Phase 1 delivers F-01 through F-11: ingestion, indexing, hybrid retrieval, grounded generation, sessions, corpus governance, security, and audit.
- F-12 evaluation now has a minimal closed loop: `POST /api/v1/eval/runs` supports retrieval-only and full-QA offline runs, and the admin **Evaluation board** can run and display real metrics; annotation-set management and trend comparison are follow-ups.
- SSO is still not integrated (`FINRAG_AUTH_MODE=sso` now fails at startup instead of silently falling back to local); TOTP is implemented but off by default.

## Project structure

```text
finrag-saturn/
├─ src/finrag_saturn/
│  ├─ ui/              # Streamlit Q&A / admin consoles, brand theme, login gate
│  ├─ api/             # FastAPI routers, auth, rate limiting, security & monitoring middleware
│  ├─ services/        # Q&A, ingestion, corpus, session, user, and evaluation services
│  ├─ core/            # Framework-free domain core: chunking, retrieval, generation, refusal, security, audit
│  ├─ adapters/        # OpenAI-compatible models, parsers, SQLite/PG, Qdrant/Meilisearch, MinIO
│  └─ observability/   # Tracing, metrics, structured logging
├─ tests/              # Unit / end-to-end / layering tests
├─ deploy/             # container/ (images) podman/ (Quadlet) caddy/ monitoring/ backup/ network/
├─ docs/               # Requirements, architecture, compliance, design specs, deployment topology
└─ assets/             # Brand assets and application screenshots

finrag-saturn-local/   # sibling, never committed: config/ secrets/ data/ logs/ corpus/ backups/ tools/
```

## Development & testing

```bash
python -m pytest
python -m ruff check .
```

Layering is asserted by `tests/test_layering.py`: `ui/`, `api/` → `services/` → `core/` → `types/config/exceptions`; `core/` must not import FastAPI / Streamlit / Pydantic, nor depend on `api/`, `ui/`, or `adapters/`.

## Documentation

| ID | Document |
| --- | --- |
| FRS-RA-001 | [Requirements research](docs/需求调研书-企业级金融RAG.md) |
| FRS-RA-002 | [Business requirements map](docs/业务需求图-企业级金融RAG.md) (`.drawio` is the source of truth) |
| FRS-RA-003 | [Architecture and functional design](docs/开发架构设计及功能设计书-企业级金融RAG.md) |
| — | [Level 3 classified protection deployment and security](docs/等保三级部署与安全配置.md) |
| — | [Deep-space gold-ring design spec](docs/设计规格书-深空金环.md) |
| — | [CI notes](docs/ci.md) |
| — | [Container deployment (Podman)](deploy/podman/README.md) · [Inventory](deploy/podman/INVENTORY.md) · [Monitoring stack](deploy/monitoring/README.md) · [Backup & restore](deploy/backup/README.md) · [Caddy edge](deploy/caddy/README.md) |

Most design and acceptance documents under `docs/` are written in Simplified Chinese.

## Security notes

- The repository contains no `.env`, database, or production credentials; `data/` and `.env` are gitignored.
- The three-role demo passwords in this README are for local evaluation only. Once public, treat them as leaked and rotate before exposing any deployment.
- Before production: disable the default `admin`, create named three-role accounts, enable TLS, tighten data-directory ACLs, confirm audit retention ≥180 days, and calibrate `FINRAG_REFUSAL_MIN_SCORE` against your evaluation set.
- Question and answer bodies are never logged by default; tracing keeps structure and latency only. Traces live in an in-process ring buffer and are cleared on restart; use `/metrics` and log files for long-term retention.

## License

**Apache License 2.0** — free to use, modify, and distribute, provided copyright and license notices are retained. See [LICENSE](LICENSE).
