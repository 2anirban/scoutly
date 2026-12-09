# Kaizen Log — Scoutly Backend

Every real bug, live catch, or Fresh Reviewer finding gets logged here and promoted into a permanent automated check in `tests/` or `evals/` (not just prose in `AGENTS.md`).

## Entries

- **2026-12-09 | Bug:** `BaseHTTPMiddleware` (`@app.middleware("http")`) reading `await request.body()` risked stream deadlocks.
  **Why missed:** Common FastAPI tutorial pattern.
  **Permanent Fix:** Replaced with pure ASGI `BodyLimitAndTraceMiddleware` and added chunked >1 MB streaming test `test_chunked_streaming_body_over_1mb_without_content_length_returns_413` in `tests/test_slice1_db_health.py`.

- **2026-12-09 | Bug:** `pip-audit` in GitHub Actions flagged 24 CVEs in `PyJWT==2.10.1` and `starlette 0.46.2` (`fastapi==0.115.12`).
  **Why missed:** Local global environment had older packages installed without running `pip-audit`.
  **Permanent Fix:** Upgraded `requirements.txt` to `fastapi==0.166.0` + `PyJWT==2.15.1`, enforced `>= 32`-byte `JWT_SECRET_KEY` in `app/auth.py` with AST guard `test_no_hardcoded_jwt_secret_fallback_in_auth` in `tests/test_ai_guards.py`, and kept `pip-audit` mandatory in `.github/workflows/ci.yml`.

- **2026-12-10 | Bug:** Live verification (`scripts/verify_live_app.py`) caught `GOOGLE_API_KEY` vs `GEMINI_API_KEY` env-var mismatch causing HTTP 500 on `/scout`.
  **Why missed:** Unit tests mocked `llm_factory` and never initialized the real client.
  **Permanent Fix:** Supported both `GOOGLE_API_KEY` and `GEMINI_API_KEY` in `app/graph.py`, degraded upstream failures cleanly to `degraded: true` + cached jobs in `app/services.py`, and tested upstream outage degradation in `tests/test_slice3_scout_evals.py`.

- **2026-12-10 | Bug:** Fresh Read-Only Reviewer caught 6 real defects: (1) `PATCH /candidates/{id}` explicit `null` -> HTTP 500, (2) Markdown/HTML exfil bypasses (`//evil.com`, `<https://...>`, `<img src=...>`) and CGNAT `100.64.0.1` SSRF gap, (3) circular mock in grounding test & unwired `golden_cases.json`, (4) DNS lookups inside DB save loop, (5) missing `threading.Lock` + TTL in `ApprovalStore` & `SlidingWindowRateLimiter`, (6) missing DB `connect_timeout` & LLM `max_retries=1`.
  **Why missed:** Builder blind spots + overly broad test monkeypatch on `is_safe_public_url`.
  **Permanent Fix:** Fixed all 6 in `app/`, wired `evals/golden_cases.json` into both `evals/security_evals.py` & `evals/trajectory_evals.py`, replaced toy URL mocks with DNS stubs (`socket.getaddrinfo`), and added permanent AST guard `test_db_engine_and_llm_configure_explicit_timeouts` in `tests/test_ai_guards.py`.
