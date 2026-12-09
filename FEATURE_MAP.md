# FEATURE_MAP: Scoutly Backend

Plain-English map of every user-facing route and how a real user exercises it.

## System & Observability
- `GET /healthz` — Liveness probe (process is up, returns `200 {"status": "ok"}`).
- `GET /readyz` — Readiness probe (runs `SELECT 1` against PostgreSQL; `503` if DB unreachable).

## Authentication (Bearer JWT)
- `POST /auth/signup` — Creates a `Candidate` (bcrypt password hash, case-insensitive unique email) and returns `201` with candidate profile.
- `POST /auth/login` — Verifies email + password and returns a signed Bearer JWT (`access_token`).

## Candidate Profile CRUD *(Requires Owner JWT)*
- `GET /candidates/{candidate_id}` — Fetches own profile (`403` if accessing another candidate or disabled).
- `PATCH /candidates/{candidate_id}` — Partially updates preferences (`target_role`, `skills`, `work_mode`, etc.).
- `POST /candidates/{candidate_id}/delete-approval` — Out-of-band human confirmation step that mints a single-use `approval_id` bound to deleting `candidate_id`.
- `DELETE /candidates/{candidate_id}` — **One-Way Door.** Requires valid `X-Approval-Id` header from `/delete-approval`; cascades and deletes candidate + all `job_matches` (`403` without valid approval).

## AI Job Finder Agent *(Requires Owner JWT + Rate Limited)*
- `POST /candidates/{candidate_id}/scout` — Runs the bounded LangGraph workflow (`plan_queries -> search_web -> evaluate_and_rank`, max 2 attempts), sanitizes outputs & validates URLs, deduplicates `(candidate_id, apply_url)` via Postgres, and saves matches. Respects `AGENT_SCOUT_ENABLED=false` kill-switch (`degraded: true`).

## Job Matches CRUD *(Requires Owner JWT)*
- `GET /candidates/{candidate_id}/jobs` — Lists candidate's saved jobs ordered by `match_score DESC`, optionally filtered by `?status=saved|applied|...`.
- `PATCH /candidates/{candidate_id}/jobs/{job_id}/status` — Updates tracking status (`discovered | saved | applied | interviewing | dismissed`) with strict owner check.
- `DELETE /candidates/{candidate_id}/jobs/{job_id}` — Deletes one saved job match with strict owner check.
