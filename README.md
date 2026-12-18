# CareerLens

**Intelligent Job Recommendation, Skill-Gap Analysis, and Application Workflow Platform**

> Final-Year B.Tech Computer Science Engineering Project — Production Release Readiness (Phases 1–35)

---

## 1. Problem Statement & Proposed Solution

### Problem Statement
Job seekers—especially students and early-career engineers—face fragmented career discovery across separate job boards, internship portals, hackathons, and coding contests. Generic keyword-based job boards rarely explain **why** a role fits, fail to surface exact missing skills against an applicant's actual resume, force candidates to manually re-synchronize profiles after resume updates, and provide little structured support between discovering a role, checking missing application details, and tracking final submission outcomes.

### Proposed Solution
**CareerLens** is a privacy-first, full-stack career intelligence platform implemented as a **Modular Monolith**:

1. **Deterministic Multi-Format Resume Parsing:** Extracts structured contact info, summary, skills, education, work experience, projects, and certifications from `.pdf`, `.docx`, and `.txt` resumes without fabricating unverified skills.
2. **Source-Aware Candidate Profile Synchronization:** Automatically reconciles each newly synchronized resume with the candidate's profile—replacing obsolete resume-derived items while preserving manually added/edited skills and fields—and triggers automatic recommendation recalculation.
3. **Multi-Platform Opportunity Collection:** Ingests, normalizes, deduplicates, and schedules opportunities across jobs, internships, hackathons, and coding contests from supported public feeds and configured boards.
4. **Hybrid Matching & Explainable Skill-Gap Engine:** Combines 384-dimensional vector cosine similarity (`pgvector`) with deterministic eligibility & rule scoring across seven transparent factors, producing concrete matched, partial, and missing skill breakdowns.
5. **Guided Application Preparation & Audited Tracking:** Prepares verified application packets, identifies missing mandatory candidate fields or answers, supports session save/resume and manual employer-portal continuation (plus optional Playwright ATS inspection/filling when enabled), requires explicit confirmation, and updates tracked `Application` statuses with immutable audit history (`saved` → `applied` → `oa` → `interview` → `offer` / `rejected` / `withdrawn`).

---

## 2. System Architecture & Production Topology

CareerLens uses a decoupled frontend SPA + FastAPI modular monolith + PostgreSQL (`pgvector`) architecture deployed on cloud infrastructure and also runnable locally or via Docker Compose:

```
Browser Client (React 19 + TypeScript + Vite)
   │
   ├── Production: Vercel CDN + Rewrites (/api/*, /health*) ──▶ Render Web Service (FastAPI / Uvicorn)
   └── Local / Docker: Vite Dev Proxy / Nginx Reverse Proxy ─▶ FastAPI Backend (:8000)
                                                                      │
                                                                      ▼
                                                       PostgreSQL + pgvector 0.8.7
                                                       (Neon Cloud in prod / PG16+ local)
```

### Core Technologies & Actual Usage
- **Backend (`backend/`):** Python 3.12, **FastAPI**, **SQLAlchemy 2.0** (`asyncio` + `asyncpg`), **Alembic** (`b3c4d5e6f7a8`), **Pydantic v2**, **PyJWT** (`HS256`), **bcrypt**, **pdfplumber**, **python-docx**, **httpx**, and optional **Playwright** (gated off by default on 512 MB deployments via `AUTOFILL_ENABLED=false`).
- **Database:** PostgreSQL with **pgvector** (`VECTOR(384)` column + HNSW cosine index on `opportunities.embedding` and `candidate_profiles.embedding`). Verified on **Neon PostgreSQL (`pgvector 0.8.7`)** in production and `pgvector/pgvector:pg16` in CI.
- **Embeddings:**
  - `LocalSentenceTransformersProvider`: CPU `sentence-transformers/all-MiniLM-L6-v2` (384 dimensions) when running in full-memory environments.
  - `LightweightHashingEmbeddingProvider`: Deterministic 384-dimensional feature-hashing provider auto-selected in bounded `<= 640 MiB` containers (e.g., Render Free's 512 MB limit) to keep memory footprint safe without removing semantic vector search.
- **Frontend (`frontend/`):** **React 19**, **TypeScript**, **Vite**, **Tailwind CSS v4**, **React Router**, **Lucide React**, **Vitest**, and **Oxlint**.
- **Quality & Security Tooling:** `pytest`, `ruff` (lint + format), `bandit`, `vitest`, `tsc -b`, `oxlint`, Docker Buildx, and GitHub Actions CI/CD (`.github/workflows/ci.yml`).

---

## 3. Application Modules

| Module | Location | Responsibility |
|---|---|---|
| **Auth & Security** | `backend/app/core/security.py`, `backend/app/api/v1/endpoints/auth.py` | Bcrypt hashing (72-byte UTF-8 policy), HS256 JWT tokens, active-user & admin guards |
| **Resume Ingestion & Parser** | `backend/app/services/resume_parser/`, `backend/app/services/resume_service.py` | Magic-byte & MIME validation, PDF/DOCX/TXT text extraction, inline & standalone section detection, entity extraction |
| **Profile & Source-Aware Sync** | `backend/app/services/profile_sync_service.py`, `backend/app/api/v1/endpoints/profiles.py` | CRUD for profile/skills/education/experience/projects/certifications, provenance-aware resume sync |
| **Connectors & Scheduler** | `backend/app/services/connectors/`, `backend/app/api/v1/endpoints/connectors.py` | Remotive, Arbeitnow, Remote OK, Codeforces, Techsnap Hackathons, plus opt-in Greenhouse, Lever, Adzuna, USAJOBS; `connector_sync_status` claim locking |
| **Embeddings & Semantic Retrieval** | `backend/app/services/embeddings/`, `backend/app/services/recommendation_service.py` | Stale detection, thread-offloaded 384-d embeddings, pgvector cosine similarity ranking |
| **Hybrid Matching Engine** | `backend/app/services/matching_service.py`, `backend/app/api/v1/endpoints/matching.py` | 7-factor weighted scoring, hard/soft eligibility classification, skill-gap diagnostics & explainability |
| **Application Tracking** | `backend/app/services/application_service.py`, `backend/app/api/v1/endpoints/applications.py` | Per-candidate duplicate prevention, permitted state machine transitions, immutable `application_status_history` |
| **Autofill & Guided Prep** | `backend/app/services/autofill/`, `backend/app/api/v1/endpoints/autofill.py` | SSRF URL validation, browser-free `prepare-packet` + missing-answer persistence (`512 MB`-safe), plus Playwright inspection/filling/confirmation/verification when `AUTOFILL_ENABLED=true` |
| **React Frontend SPA** | `frontend/src/pages/`, `frontend/src/components/`, `frontend/src/services/` | Landing, Auth (with password visibility toggles), Dashboard, Resume Upload/Selection, Profile Editor, Opportunities, Recommendations & Skill-Gaps, Opportunity Detail, Guided Application Prep, Application Tracking History |

---

## 4. Algorithms, Matching & Resume Methodology

### Resume Parsing Pipeline
1. **Defensive Upload Validation:** Enforces size limit (`MAX_RESUME_SIZE_MB=10`), extension/MIME match, PDF/DOCX magic-byte verification, and script/executable rejection.
2. **Structural Normalization & Section Segmentation:** Normalizes whitespace/bullets and segments standalone (`SKILLS`) and inline (`Skills: TypeScript, React`) headings without fabricating missing entries.
3. **Deterministic Extraction & Source-Aware Sync:** Extracts normalized skills from `SKILL_CATALOG`, contact details, education, experiences, projects, and certifications. Subsequent resume syncs replace obsolete resume-derived records while preserving manually entered profile fields/skills.

### Recommendation & Hybrid Matching Methodology
`matching_service.py` computes a bounded composite score in `[0.0, 1.0]` using exact frozen weights summing to `1.00`:

| Factor | Weight | Description |
|---|---:|---|
| Semantic Similarity | `0.35` | `max(0.0, cosine_similarity)` over 384-d candidate & opportunity embeddings |
| Skill Overlap | `0.25` | Weighted required vs. preferred skill matches & normalized partial aliases |
| Experience Alignment | `0.15` | Candidate total years vs. opportunity `[min, max]` experience window |
| Education Attainment | `0.10` | Ordered academic level check (`none < diploma < bachelor < master < phd`) |
| Location Compatibility | `0.05` | City/state/country & remote flexibility match |
| Work Mode Alignment | `0.05` | Candidate preference vs. `remote` / `hybrid` / `onsite` / `any` |
| Employment Type | `0.05` | `fulltime` / `parttime` / `contract` / `internship` compatibility |

**Eligibility Classification:** `eligible` (constraints satisfied & score `>= 0.50`), `partial` (soft mismatches only & score `>= 0.30`), or `review_required` (hard constraint violation, missing mandatory evidence, or score `< 0.30`). Recommendations serve strictly as decision-support aids and never guarantee hiring outcomes.

### Guided Application Workflow
1. **Capabilities Check (`GET /api/v1/autofill/capabilities`):** Reports whether live Playwright browser automation is available (`false` on Render Free 512 MB).
2. **Packet Preparation (`POST /api/v1/autofill/prepare-packet`):** Validates external URLs safely (blocking `localhost`, private IPs, and loopback targets), builds verified candidate payloads, flags missing mandatory details without fabricating values, creates or resumes an `AutofillSession`, and bookmarks a single `saved` `Application` draft.
3. **Missing Answers & Resume (`PUT /api/v1/autofill/{id}/preparation-answers`):** Saves draft answers and notes cleanly and supports resuming via `GET /api/v1/autofill/sessions`.
4. **Optional Playwright ATS Workflow (when `AUTOFILL_ENABLED=true`):** Supports Greenhouse/Lever form inspection, safe field population, screening review, explicit confirmation (`POST /confirm-submission`), and verified outcome tracking (`submitted_verified` upgrades `saved` → `applied`; ambiguous `submission_unknown` outcomes block duplicate retries).

---

## 5. Database Design

Managed via Alembic revisions up to head **`b3c4d5e6f7a8`** (`16` tables across 6 SQLAlchemy model modules):
- **Identity & Profile:** `users`, `candidate_profiles`, `resumes`, `skills`, `educations`, `experiences`, `projects`, `certifications`
- **Opportunities & Ingestion:** `opportunities`, `opportunity_skills`, `connector_sync_status`
- **Matching, Tracking & Preparation:** `matches` (unique `(candidate_profile_id, opportunity_id)`), `applications` (unique `(candidate_profile_id, opportunity_id)`), `application_status_history`, `autofill_sessions`, `interview_prep` (retained schema table; no active v1 API endpoints)

---

## 6. APIs & External Integrations

Full endpoint specifications across `84` registered FastAPI route decorators are documented in [`docs/api_catalog.md`](docs/api_catalog.md) and served interactively at `/docs` and `/redoc`:
- `/health`, `/health/db` (also under `/api/v1/health*`)
- `/api/v1/auth/*` (`register`, `login`, `me`)
- `/api/v1/resumes` (`POST`, `GET`, `GET /{id}`)
- `/api/v1/profiles/me/*` (profile, `sync-from-resume/{id}`, skills, educations, experiences, projects, certifications)
- `/api/v1/opportunities/*` (`GET /`, `GET /{id}`, `POST /ingest`, `POST /sync`)
- `/api/v1/connectors/*` (`GET /status`, `POST /{source}/sync` — admin guarded)
- `/api/v1/recommendations/` & `/api/v1/matches/*`
- `/api/v1/applications/*` (`GET`, `POST`, `GET /{id}`, `PATCH /{id}/status`, `DELETE /{id}`, permitted transitions)
- `/api/v1/autofill/*` (capabilities, sessions, `prepare-packet`, `preparation-answers`, plus Playwright ATS `prepare` / `inspect` / `execute` / `review` / `confirm-submission` / `submit` / `verification`)

**Connector Coverage:**
- **Zero-credential public connectors:** Remotive, Arbeitnow, Remote OK, Codeforces, Techsnap Hackathons
- **Optional configured connectors:** Greenhouse (`GREENHOUSE_BOARD_TOKENS`), Lever (`LEVER_SITE_TOKENS`), Adzuna (`ADZUNA_APP_ID`, `ADZUNA_APP_KEY`), USAJOBS (`USAJOBS_API_KEY`, `USAJOBS_EMAIL`) — report `NOT_CONFIGURED` when credentials/tokens are omitted.

---

## 7. Local Installation, Configuration & Execution

### Prerequisites
- Python **3.12**
- Node.js **20+**
- PostgreSQL **16+** with the **`pgvector`** extension installed (or Docker Desktop)

### Environment Configuration
Copy the template and set required secrets locally (never commit `.env`):

```powershell
copy .env.example .env
```

Key environment variables (see `.env.example` and [`docs/deployment.md`](docs/deployment.md)):
- `DATABASE_URL`, `TEST_DATABASE_URL` (`postgresql+asyncpg://...`)
- `JWT_SECRET_KEY` (`>= 32` characters required when `ENVIRONMENT=production`)
- `ENVIRONMENT` (`development` | `test` | `production`), `DEBUG` (`false` in production)
- `CORS_ORIGINS` (explicit allowed origins; `*` blocked in production)
- `AUTOFILL_ENABLED` (`false` on 512 MB production hosts; `true` only where Playwright Chromium is installed)
- `SCHEDULER_ENABLED` (`false` for web-only / low-memory deployments)

### Local Backend Setup & Run
```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
alembic upgrade head
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

### Local Frontend Setup & Run
```powershell
cd frontend
npm install
npm run dev
```
Frontend runs at `http://localhost:5173` and proxies `/api/*` and `/health*` to `http://127.0.0.1:8000`.

### Docker Compose
```powershell
docker compose up --build -d
```

---

## 8. Deployment Architecture (Production)

- **Frontend:** Hosted on **Vercel** (`Root Directory: frontend`, framework `Vite`), routing `/api/*` and `/health*` same-origin rewrites via [`frontend/vercel.json`](frontend/vercel.json) to the Render backend.
- **Backend:** Hosted on **Render** (Python 3 web service running single-worker Uvicorn with `AUTOFILL_ENABLED=false` and `SCHEDULER_ENABLED=false` to remain reliably under Free tier's 512 MB RAM ceiling).
- **Database:** Hosted on **Neon PostgreSQL** (`pgvector 0.8.7`), migrated to Alembic head `b3c4d5e6f7a8`.

---

## 9. Testing & Quality Verification

```powershell
# Backend (from backend/)
ruff check app tests
ruff format --check app tests
bandit -r app alembic -ll -q
pytest -q

# Frontend (from frontend/)
npm run lint
npm run type-check
npm test
npm run build
```

---

## 10. Known Limitations

1. **No Live Headless Browser Automation on Render Free (512 MB):** `AUTOFILL_ENABLED` is set to `false` in production so Playwright/Chromium is not installed or launched in the 512 MB Render Free container. Users inspect verified application packets, save missing fields/answers, and continue manually on external employer portals. Automated ATS DOM filling and submission verification are validated locally via mocked Playwright tests.
2. **Lightweight Embeddings Under Tight Memory:** When container memory is `<= 640 MiB` (such as Render Free), CareerLens uses deterministic 384-d feature hashing (`LightweightHashingEmbeddingProvider`) rather than loading PyTorch / `sentence-transformers/all-MiniLM-L6-v2` into RAM.
3. **Rule-Based Resume Parsing Boundaries:** Complex multi-column PDF layouts or scanned image-only PDFs without embedded text cannot be OCR-extracted (`422` returned on textless PDFs).
4. **External Connector Availability:** Greenhouse, Lever, Adzuna, and USAJOBS remain inactive (`NOT_CONFIGURED`) unless board tokens or API credentials are configured; public feeds depend on upstream platform uptime and rate limits.
5. **Interview Prep Deferred:** The `interview_prep` database table exists from early schema design, with API/UI endpoints deferred outside v1 release scope.

---

## 11. Documentation Index

| Document | Contents |
|---|---|
| [`docs/architecture.md`](docs/architecture.md) | Modular monolith topology and data flows |
| [`docs/api_catalog.md`](docs/api_catalog.md) | Detailed REST endpoint reference |
| [`docs/deployment.md`](docs/deployment.md) | Container, environment, and production operations |
| [`docs/development.md`](docs/development.md) | Local tooling, test database safety, and factories |
| [`docs/resume_pipeline.md`](docs/resume_pipeline.md) | Resume validation and deterministic extraction |
| [`docs/candidate_profile.md`](docs/candidate_profile.md) | Profile schema and resume synchronization rules |
| [`docs/semantic_retrieval.md`](docs/semantic_retrieval.md) | `pgvector` cosine retrieval design |
| [`docs/evaluation_metrics.md`](docs/evaluation_metrics.md) | Hybrid matching evaluation metrics |
| [`docs/security_checklist.md`](docs/security_checklist.md) | Security hardening and pre-push checks |
| [`docs/operations_handover.md`](docs/operations_handover.md) | Runbooks and handover notes |
| [`docs/academic_defense.md`](docs/academic_defense.md) | Academic defense summary |
| [`docs/roadmap.md`](docs/roadmap.md) | Implementation phase progression |
