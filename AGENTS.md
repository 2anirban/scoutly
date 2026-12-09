# AGENTS.md — Scoutly Backend Rules

## Golden Workflow
1. Read `SPEC.md` and `FEATURE_MAP.md` first. State a short plan before editing.
2. Build in small vertical slices (<300 lines per PR). Write failing tests first (TDD).
3. Never use `Base.metadata.create_all()` in production code — evolve schemas via Alembic migrations.
4. Done means PROVEN: run `python -m ruff check .`, `python -m pytest -v`, and live verification, and show raw output.
5. Run `unslop` (strip dead code, unused helpers, and filler comments) before finishing.

## Anti-Rationalization Table *(Shortcuts Are FORBIDDEN)*
| Excuse the Agent Might Invent | Reality (Hard Rule) |
| :--- | :--- |
| "Unit tests passed, so I don't need to boot the server." | **FORBIDDEN.** Unit tests mock real wiring. Prove it live against FastAPI + Postgres. |
| "I'll weaken/skip this failing test so CI goes green." | **FORBIDDEN.** Never loosen tests or evals — fix the root cause. |
| "I'll add timeouts or AuthZ checks later." | **FORBIDDEN.** Every outbound call gets `timeout=`; every candidate/job route enforces owner JWT now. |
| "I'll let the agent pass `approved_by='human'` directly." | **FORBIDDEN.** One-Way Doors require an out-of-band approval ID from `app/one_way_doors.py`. |
| "I'll hold the Postgres session open while LangGraph runs." | **FORBIDDEN.** Release the DB transaction/connection before slow LLM/Tavily calls. |
