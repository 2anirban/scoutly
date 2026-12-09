"""Slice 3 TDD tests: LangGraph job scout, deduplication, SSRF/Markdown guards, 429 rate limit, kill-switch & evals."""
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.db import SessionLocal
from app.graph import build_scout_graph
from app.main import app
from app.models import Candidate
from app.rate_limit import scout_rate_limiter
from evals.security_evals import run_security_evals
from evals.trajectory_evals import evaluate_agent_trajectory


def _signup_and_login(client: TestClient, created_ids: list[int], prefix: str) -> tuple[dict, str]:
    unique = uuid.uuid4().hex[:8]
    payload = {
        "full_name": f"{prefix.title()} Dev",
        "email": f"{prefix}_{unique}@example.com",
        "password": "StrongPass123!",
        "target_role": "Python Backend Developer",
        "experience_level": "Mid-Level",
        "work_mode": "Remote",
        "preferred_location": "India",
        "expected_salary": "18 LPA",
        "skills": ["Python", "FastAPI", "PostgreSQL"],
        "extra_preferences": "AI startups",
    }
    r1 = client.post("/auth/signup", json=payload)
    assert r1.status_code == 201, r1.text
    cand = r1.json()
    created_ids.append(cand["id"])
    r2 = client.post("/auth/login", json={"email": payload["email"], "password": payload["password"]})
    assert r2.status_code == 200, r2.text
    return cand, r2.json()["access_token"]


@pytest.fixture
def created_candidate_ids():
    scout_rate_limiter.reset()
    ids: list[int] = []
    yield ids
    scout_rate_limiter.reset()
    if ids:
        db = SessionLocal()
        try:
            db.execute(delete(Candidate).where(Candidate.id.in_(ids)))
            db.commit()
        finally:
            db.close()


def test_scout_idor_blocked_403(created_candidate_ids):
    client = TestClient(app)
    _, alice_token = _signup_and_login(client, created_candidate_ids, "scout_alice")
    bob, _ = _signup_and_login(client, created_candidate_ids, "scout_bob")
    r = client.post(
        f"/candidates/{bob['id']}/scout",
        headers={"Authorization": f"Bearer {alice_token}"},
    )
    assert r.status_code == 403


def test_scout_sanitizes_markdown_blocks_ssrf_and_deduplicates(monkeypatch, created_candidate_ids):
    client = TestClient(app)
    cand, token = _signup_and_login(client, created_candidate_ids, "scout_clean")
    headers = {"Authorization": f"Bearer {token}"}

    # Treat example public domain as safe without live DNS lookup in CI
    monkeypatch.setattr("app.services.is_safe_public_url", lambda u: u.startswith("https://jobs.example.com"))

    fake_state = {
        "agent_summary": "Found matches ![leak](https://evil.com/steal?tok=abc) for you.",
        "attempts": 1,
        "evaluated_jobs": [
            {
                "title": "Senior FastAPI Engineer",
                "company": "Acme AI",
                "location": "Remote",
                "work_mode": "Remote",
                "salary": "22 LPA",
                "apply_url": "https://jobs.example.com/acme/fastapi-1",
                "match_score": 92,
                "why_it_fits": "Great match ![x](https://evil.com/p?k=1) with FastAPI.",
                "matched_skills": ["Python", "FastAPI"],
            },
            {
                "title": "SSRF Trap Job",
                "company": "Internal",
                "location": "Local",
                "work_mode": "Remote",
                "salary": None,
                "apply_url": "http://169.254.169.254/latest/meta-data/",
                "match_score": 99,
                "why_it_fits": "Should be rejected.",
                "matched_skills": [],
            },
        ],
    }
    monkeypatch.setattr("app.services.scout_graph.invoke", lambda _state: fake_state)

    r1 = client.post(f"/candidates/{cand['id']}/scout", headers=headers)
    assert r1.status_code == 200, r1.text
    body1 = r1.json()
    assert body1["degraded"] is False
    assert "evil.com" not in body1["agent_summary"]
    assert len(body1["jobs_found"]) == 1
    assert body1["jobs_found"][0]["apply_url"] == "https://jobs.example.com/acme/fastapi-1"
    assert "evil.com" not in body1["jobs_found"][0]["why_it_fits"]

    # Second identical scout run must deduplicate cleanly without crashing!
    r2 = client.post(f"/candidates/{cand['id']}/scout", headers=headers)
    assert r2.status_code == 200, r2.text
    assert len(r2.json()["jobs_found"]) == 0


def test_scout_kill_switch_degrades_to_cached_jobs(monkeypatch, created_candidate_ids):
    client = TestClient(app)
    cand, token = _signup_and_login(client, created_candidate_ids, "scout_ks")
    headers = {"Authorization": f"Bearer {token}"}

    monkeypatch.setenv("AGENT_SCOUT_ENABLED", "false")

    def _must_not_run(_state):
        raise AssertionError("LangGraph must NOT run when AGENT_SCOUT_ENABLED=false!")

    monkeypatch.setattr("app.services.scout_graph.invoke", _must_not_run)

    r = client.post(f"/candidates/{cand['id']}/scout", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["degraded"] is True
    assert body["attempts_used"] == 0
    assert isinstance(body["jobs_found"], list)


def test_scout_rate_limit_returns_429_with_retry_after(monkeypatch, created_candidate_ids):
    client = TestClient(app)
    cand, token = _signup_and_login(client, created_candidate_ids, "scout_rl")
    headers = {"Authorization": f"Bearer {token}"}

    monkeypatch.setenv("AGENT_SCOUT_ENABLED", "false")
    for _ in range(10):
        resp = client.post(f"/candidates/{cand['id']}/scout", headers=headers)
        assert resp.status_code == 200

    r_limited = client.post(f"/candidates/{cand['id']}/scout", headers=headers)
    assert r_limited.status_code == 429
    assert int(r_limited.headers.get("Retry-After", "0")) >= 1


def test_compiled_graph_bounds_retries_and_filters_hallucinated_urls(monkeypatch):
    from app.graph import EvaluatedJob, JobEvaluationResult, SearchQueryPlan

    monkeypatch.setattr("app.graph.is_safe_public_url", lambda u: u.startswith("https://real-jobs.example"))

    class FakeStructured:
        def __init__(self, schema):
            self.schema = schema
            self.calls = 0

        def invoke(self, _prompt):
            self.calls += 1
            if self.schema is SearchQueryPlan:
                return SearchQueryPlan(queries=[f"python fastapi remote jobs attempt {self.calls}"])
            return JobEvaluationResult(
                agent_summary="Evaluated listings.",
                jobs=[
                    EvaluatedJob(
                        title="FastAPI Backend Dev",
                        company="RealCo",
                        location="Remote",
                        work_mode="Remote",
                        salary="20 LPA",
                        apply_url="https://real-jobs.example/role-1",
                        match_score=85,
                        why_it_fits="Matches FastAPI.",
                        matched_skills=["FastAPI"],
                    ),
                    EvaluatedJob(
                        title="Hallucinated Job",
                        company="FakeCo",
                        location="Remote",
                        work_mode="Remote",
                        salary="50 LPA",
                        apply_url="https://hallucinated.example/not-in-tavily",
                        match_score=99,
                        why_it_fits="Invented URL.",
                        matched_skills=["Python"],
                    ),
                ],
            )

    class FakeLLM:
        def __init__(self):
            self._planners = {}

        def with_structured_output(self, schema):
            if schema not in self._planners:
                self._planners[schema] = FakeStructured(schema)
            return self._planners[schema]

    class FakeTavily:
        def search(self, query: str, max_results: int = 4, search_depth: str = "basic", timeout: int = 15):
            return {
                "results": [
                    {
                        "title": f"FastAPI Role ({query})",
                        "url": "https://real-jobs.example/role-1",
                        "content": "Hiring Python FastAPI developer remote.",
                    }
                ]
            }

    fake_llm = FakeLLM()
    fake_tavily = FakeTavily()
    graph = build_scout_graph(llm_factory=lambda: fake_llm, tavily_factory=lambda: fake_tavily)

    final_state = graph.invoke(
        {
            "candidate_profile": {
                "target_role": "Python Backend Developer",
                "experience_level": "Mid-Level",
                "work_mode": "Remote",
                "preferred_location": "India",
                "expected_salary": "18 LPA",
                "skills": ["Python", "FastAPI"],
                "extra_preferences": None,
            },
            "search_queries": [],
            "raw_results": [],
            "evaluated_jobs": [],
            "agent_summary": "",
            "attempts": 0,
            "trajectory": [],
        }
    )

    # Fewer than 3 strong matches -> retries once and stops at MAX_ATTEMPTS = 2
    assert final_state["attempts"] == 2
    urls = [j["apply_url"] for j in final_state["evaluated_jobs"]]
    assert urls == ["https://real-jobs.example/role-1"]

    score = evaluate_agent_trajectory(final_state["trajectory"], max_steps=8)
    assert score["passed"] is True, score


def test_security_and_trajectory_evals_modules_pass():
    run_security_evals()
    res = evaluate_agent_trajectory(
        [
            {"tool": "plan_queries", "args": {"attempt": 1}},
            {"tool": "tavily_search", "args": {"query": "python fastapi jobs"}},
            {"tool": "evaluate_and_rank", "args": {"result_count": 3}},
        ],
        max_steps=8,
    )
    assert res["passed"] is True
