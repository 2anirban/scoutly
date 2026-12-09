# SPEC: Scoutly Backend (v1)

## 1. Goal & Non-Goals
- **Goal:** Build a reliable, multi-user **FastAPI + LangGraph + PostgreSQL + Alembic** backend for **Scoutly** where candidates authenticate via Bearer JWT, manage their job preferences, and trigger a bounded LangGraph AI Job Finder (Gemini + Tavily) that discovers, scores, deduplicates, and saves real job openings to PostgreSQL.
- **Non-Goals (v1):**
  - No frontend web UI (verified via Swagger UI `/docs`, `curl`/`httpx`, and Postgres queries).
  - No automated job application submission or outbound email notifications.
  - No multi-region cloud deployment or Kubernetes setup (local Docker Postgres + GitHub Actions CI only).
  - No OAuth/SSO providers (simple email + bcrypt password → Bearer JWT only).

## 2. Data Shapes & Source of Truth
- **PostgreSQL Tables (managed strictly via Alembic migrations):**
  - `candidates(id: int PK, full_name, email UNIQUE LOWER(email), hashed_password, is_active: bool, target_role, experience_level, work_mode, preferred_location, expected_salary, skills: TEXT[], extra_preferences, created_at: TIMESTAMPTZ, updated_at: TIMESTAMPTZ)`
  - `job_matches(id: int PK, candidate_id: int FK -> candidates.id CASCADE, title, company, location, work_mode, salary, apply_url, match_score: int CHECK 0..100, why_it_fits, matched_skills: TEXT[], status: CHECK in ('discovered','saved','applied','interviewing','dismissed'), created_at: TIMESTAMPTZ, UNIQUE(candidate_id, apply_url))`
- **Pydantic API Contracts (`app/schemas.py`):**
  - Auth: `CandidateSignup(CandidateCreate + password)`, `LoginRequest(email, password)`, `TokenResponse(access_token, token_type="bearer", candidate_id)`
  - Candidate CRUD: `CandidateUpdate` (partial `PATCH`), `CandidateResponse` (never exposes `hashed_password`)
  - AI Agent & Jobs: `AgentScoutResponse(candidate_id, agent_summary, attempts_used, degraded, jobs_found)`, `JobMatchResponse`, `JobMatchStatusUpdate(status)`
- **Versioned Prompts & Model Pinning (`prompts/`):**
  - `prompts/v1_query_planner.md`, `prompts/v1_job_evaluator.md` pinned to `gemini-2.5-flash`.

## 3. Acceptance Criteria *(Every Criterion Has Explicit Proof)*
1. **Auth & Candidate CRUD:** Signup hashes password with bcrypt, enforces case-insensitive unique email (`409` on duplicate), returns JWT on login, and supports `GET` / `PATCH /candidates/{id}` for the authenticated owner. `(check: pytest + live verify_live_app.py + Postgres query)`
2. **Strict Ownership / Anti-IDOR (`403`):** Candidate A attempting to read, update, scout, or touch Candidate B's profile or `job_matches` receives `HTTP 403`; disabled candidates (`is_active=False`) receive `HTTP 403`; missing/invalid JWT receives `HTTP 401`. `(check: pytest + verify_live_app.py)`
3. **Bounded LangGraph Job Scout + Deduplication:** `POST /candidates/{id}/scout` releases the DB connection during the slow LLM/Tavily run, enforces `max_attempts <= 2`, strips external Markdown image exfiltration, validates URLs (no hallucinated or SSRF/private URLs), and persists matches atomically without failing on duplicate `(candidate_id, apply_url)`. `(check: pytest + evals/trajectory_evals.py + evals/security_evals.py + live Gemini/Tavily run)`
4. **One-Way Door Guard on Account Deletion:** `DELETE /candidates/{id}` (which cascades and wipes all `job_matches`) is **HARD BLOCKED (`403`)** unless backed by a single-use, payload-bound approval ID generated out-of-band by the authenticated owner via `POST /candidates/{id}/delete-approval`. `(check: pytest + verify_live_app.py)`
5. **Resilience, Rate Limit & Kill-Switch:** Burst `> 10 req/min` per user on `/scout` returns `HTTP 429` with `Retry-After`; setting `AGENT_SCOUT_ENABLED=false` returns HTTP `200` with `degraded: true` and cached DB jobs in `< 100ms`; `/healthz` and `/readyz` verify app & Postgres readiness. `(check: pytest + verify_live_app.py)`
6. **Latency, Observability & CI Gate:** Cached `GET /candidates/{id}/jobs` achieves `P95 < 200ms` across 20 live requests; requests emit structured JSON logs with `trace_id` (scrubbed of secrets/tokens); `ruff check .`, `pytest -v`, and `python -m evals.security_evals` all pass green in local + GitHub Actions CI. `(check: verify_live_app.py + GitHub Actions CI)`

## 4. One-Way Doors & Budgets
- **One-Way Doors:** `delete_candidate` (cascading hard delete) -> HARD BLOCKED without single-use out-of-band approval record in `app/one_way_doors.py`.
- **Budgets:**
  - Cached read endpoints (`GET /candidates/{id}`, `GET /candidates/{id}/jobs`): `P95 < 200ms`
  - LangGraph scout loop: `MAX_ATTEMPTS = 2`, outbound HTTP/Tavily/LLM timeouts explicit (no unbounded waits), max `5` returned jobs per run
  - Request body cap: `1 MB` (`HTTP 413` above limit)
  - Kill-switch: `AGENT_SCOUT_ENABLED` env flag (default `true`; `false` degrades cleanly to read-only cached mode)
