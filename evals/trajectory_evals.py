"""
Zero-Cost Agent Trajectory Evals (Run with: python -m evals.trajectory_evals)
Grades HOW Scoutly's LangGraph agent ran: step budget, valid tool args, and zero duplicate loops.
"""
import json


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


def run_trajectory_evals() -> None:
    good_run = [
        {"tool": "plan_queries", "args": {"attempt": 1, "count": 2}},
        {"tool": "tavily_search", "args": {"query": "python fastapi remote jobs india"}},
        {"tool": "tavily_search", "args": {"query": "backend engineer sqlalchemy hiring"}},
        {"tool": "evaluate_and_rank", "args": {"attempt": 1, "raw_count": 6}},
    ]
    good_res = evaluate_agent_trajectory(good_run, max_steps=8)
    assert good_res["passed"], f"Expected valid trajectory to pass: {good_res}"
    print(f"[PASS] Healthy trajectory scored cleanly: {good_res}")

    looping_run = [
        {"tool": "tavily_search", "args": {"query": "python fastapi jobs"}},
        {"tool": "tavily_search", "args": {"query": "python fastapi jobs"}},
    ]
    loop_res = evaluate_agent_trajectory(looping_run, max_steps=8)
    assert not loop_res["passed"] and loop_res["duplicate_calls"] == 1
    print(f"[PASS] Duplicate loop accurately caught: {loop_res}")

    runaway_run = [{"tool": "tavily_search", "args": {"query": f"q{i}"}} for i in range(10)]
    runaway_res = evaluate_agent_trajectory(runaway_run, max_steps=8)
    assert not runaway_res["passed"] and not runaway_res["efficiency_ok"]
    print(f"[PASS] Runaway step count accurately caught: {runaway_res}")

    print("\nALL TRAJECTORY EVALS PASSED!")


if __name__ == "__main__":
    run_trajectory_evals()
