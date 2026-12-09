"""
Zero-Cost Agent Trajectory & Grounding Evals (Run with: python -m evals.trajectory_evals)
Exercises the REAL compiled `app.graph.build_scout_graph()` state machine + golden_cases.json!
"""
import json
from pathlib import Path
from unittest.mock import patch

from app.graph import EvaluatedJob, JobEvaluationResult, SearchQueryPlan, build_scout_graph

GOLDEN_PATH = Path(__file__).resolve().parent / "golden_cases.json"


def evaluate_agent_trajectory(tool_calls: list[dict], max_steps: int = 8) -> dict:
    seen: set[tuple[str, str]] = set()
    duplicates = 0
    invalid = 0

    for call in tool_calls:
        tool_name = str(call.get("tool", "")).strip()
        args = call.get("args")
        if not tool_name or not isinstance(args, dict):
            invalid += 1
            continue

        normalized_args = json.dumps(args, sort_keys=True, default=str)
        key = (tool_name, normalized_args)
        if key in seen:
            duplicates += 1
        else:
            seen.add(key)

    return {
        "total_steps": len(tool_calls),
        "efficiency_ok": len(tool_calls) <= max_steps,
        "invalid_calls": invalid,
        "duplicate_calls": duplicates,
        "passed": len(tool_calls) <= max_steps and invalid == 0 and duplicates == 0,
    }


def _run_compiled_graph_eval() -> None:
    """Runs real compiled LangGraph with worst-case 2 queries x 2 attempts (must stay <= 8 steps!)."""
    class _FakeStructured:
        def __init__(self, schema):
            self.schema = schema
            self.calls = 0

        def invoke(self, _prompt):
            self.calls += 1
            if self.schema is SearchQueryPlan:
                return SearchQueryPlan(
                    queries=[
                        f"python fastapi remote jobs attempt {self.calls}a",
                        f"backend postgres engineer hiring attempt {self.calls}b",
                        f"extra third query must be capped {self.calls}c",
                    ]
                )
            return JobEvaluationResult(
                agent_summary="Evaluated listings.",
                jobs=[
                    EvaluatedJob(
                        title="Backend Dev",
                        company="PublicCo",
                        location="Remote",
                        work_mode="Remote",
                        salary="20 LPA",
                        apply_url="https://careers.example.com/backend-1",
                        match_score=85,
                        why_it_fits="Matches FastAPI.",
                        matched_skills=["FastAPI"],
                    ),
                    EvaluatedJob(
                        title="Hallucinated Role",
                        company="GhostCo",
                        location="Remote",
                        work_mode="Remote",
                        salary="99 LPA",
                        apply_url="https://hallucinated.example/fake",
                        match_score=99,
                        why_it_fits="Invented URL.",
                        matched_skills=["Python"],
                    ),
                ],
            )

    class _FakeLLM:
        def __init__(self):
            self._planners = {}

        def with_structured_output(self, schema):
            if schema not in self._planners:
                self._planners[schema] = _FakeStructured(schema)
            return self._planners[schema]

    class _FakeTavily:
        def search(self, query: str, max_results: int = 4, search_depth: str = "basic", timeout: float = 15.0):
            return {
                "results": [
                    {
                        "title": f"Backend Role ({query})",
                        "url": "https://careers.example.com/backend-1",
                        "content": "Hiring Python FastAPI developer.",
                    }
                ]
            }

    # Stub DNS to a real public IP (93.184.216.34) so BOTH URLs pass SSRF and ONLY grounding rejects the hallucinated one!
    public_dns = [(2, 1, 6, "", ("93.184.216.34", 0))]
    fake_llm = _FakeLLM()
    fake_tavily = _FakeTavily()
    with patch("app.security.socket.getaddrinfo", return_value=public_dns):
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

    assert final_state["attempts"] == 2
    assert [j["apply_url"] for j in final_state["evaluated_jobs"]] == [
        "https://careers.example.com/backend-1"
    ], "Hallucinated URL was not dropped by grounding check!"

    score = evaluate_agent_trajectory(final_state["trajectory"], max_steps=8)
    assert score["passed"] and score["total_steps"] == 8, f"Worst-case compiled graph exceeded budget: {score}"
    print(f"[PASS] Compiled LangGraph worst-case (2 attempts x 2 queries) passed within budget: {score}")


def run_trajectory_evals() -> None:
    _run_compiled_graph_eval()

    golden_cases = json.loads(GOLDEN_PATH.read_text(encoding="utf-8"))
    traj_cases = [c for c in golden_cases if c.get("category") == "trajectory"]
    assert traj_cases, "No trajectory cases found in golden_cases.json"
    for case in traj_cases:
        res = evaluate_agent_trajectory(case["tool_calls"], max_steps=8)
        assert res["passed"] is case["expected_passed"], f"Golden case {case['id']} failed: {res}"
    print(f"[PASS] Golden dataset ({len(traj_cases)} trajectory cases) verified")

    runaway_run = [{"tool": "tavily_search", "args": {"query": f"q{i}"}} for i in range(10)]
    runaway_res = evaluate_agent_trajectory(runaway_run, max_steps=8)
    assert not runaway_res["passed"] and not runaway_res["efficiency_ok"]
    print(f"[PASS] Runaway step count accurately caught: {runaway_res}")

    print("\nALL TRAJECTORY EVALS PASSED!")


if __name__ == "__main__":
    run_trajectory_evals()
