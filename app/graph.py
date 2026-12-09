"""Bounded LangGraph AI Job Finder (plan_queries -> search_web -> evaluate_and_rank -> retry<=2)."""
import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Callable, List, Optional, TypedDict

from dotenv import load_dotenv
from langchain_google_genai import ChatGoogleGenerativeAI
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field
from tavily import TavilyClient

from app.security import is_safe_public_url, strip_external_markdown_images

load_dotenv()

PINNED_MODEL = "gemini-2.5-flash"
MAX_ATTEMPTS = 2
MAX_QUERIES_PER_ATTEMPT = 2  # Guarantees <= 8 total steps across 2 attempts ((1 plan + 2 search + 1 eval) * 2)
LLM_TIMEOUT_SECONDS = 30.0
LLM_MAX_RETRIES = 1
TAVILY_TIMEOUT_SECONDS = 15.0
PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


class SearchQueryPlan(BaseModel):
    queries: List[str] = Field(
        description="2 to 3 targeted web search queries to find open job listings."
    )


class EvaluatedJob(BaseModel):
    title: str
    company: str
    location: str
    work_mode: str = Field(description="Remote, Hybrid, On-site, or Unknown")
    salary: Optional[str] = Field(default="Not disclosed")
    apply_url: str
    match_score: int = Field(ge=0, le=100)
    why_it_fits: str = Field(description="1 concise sentence explaining the match.")
    matched_skills: List[str] = Field(default_factory=list)


class JobEvaluationResult(BaseModel):
    agent_summary: str = Field(description="1-2 sentence overview of the job search results.")
    jobs: List[EvaluatedJob]


class ScoutState(TypedDict):
    candidate_profile: dict
    search_queries: List[str]
    raw_results: List[dict]
    evaluated_jobs: List[dict]
    agent_summary: str
    attempts: int
    trajectory: List[dict]


def _load_prompt(filename: str) -> str:
    return (PROMPTS_DIR / filename).read_text(encoding="utf-8")


@lru_cache(maxsize=1)
def get_llm() -> ChatGoogleGenerativeAI:
    api_key = os.getenv("GOOGLE_API_KEY") or os.getenv("GEMINI_API_KEY")
    if not api_key:
        raise RuntimeError("GOOGLE_API_KEY (or GEMINI_API_KEY) is not set in .env.")
    return ChatGoogleGenerativeAI(
        model=PINNED_MODEL,
        temperature=0.2,
        timeout=LLM_TIMEOUT_SECONDS,
        max_retries=LLM_MAX_RETRIES,
        google_api_key=api_key,
    )


@lru_cache(maxsize=1)
def get_tavily_client() -> TavilyClient:
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        raise RuntimeError("TAVILY_API_KEY is not set in .env.")
    return TavilyClient(api_key=api_key)


def should_retry(state: ScoutState) -> str:
    strong_matches = [j for j in state.get("evaluated_jobs", []) if j["match_score"] >= 75]
    if len(strong_matches) < 3 and state.get("attempts", 0) < MAX_ATTEMPTS:
        return "retry"
    return "done"


def build_scout_graph(
    llm_factory: Callable[[], object] = get_llm,
    tavily_factory: Callable[[], object] = get_tavily_client,
):
    def plan_queries_node(state: ScoutState) -> dict:
        profile = state["candidate_profile"]
        attempt = state.get("attempts", 0) + 1
        strategy_hint = (
            "Be specific with role, skills, and location."
            if attempt == 1
            else "Previous search returned too few strong matches. Broaden the location or title keywords slightly."
        )
        prompt = _load_prompt("v1_query_planner.md").format(
            target_role=profile["target_role"],
            experience_level=profile["experience_level"],
            work_mode=profile["work_mode"],
            preferred_location=profile.get("preferred_location") or "Flexible",
            skills=", ".join(profile.get("skills", [])),
            extra_preferences=profile.get("extra_preferences") or "None",
            strategy_hint=strategy_hint,
        )
        planner = llm_factory().with_structured_output(SearchQueryPlan)
        plan: SearchQueryPlan = planner.invoke(prompt)

        # Deduplicate planned queries cleanly and bound to MAX_QUERIES_PER_ATTEMPT
        unique_queries: list[str] = []
        seen_q: set[str] = set()
        for q in plan.queries[:MAX_QUERIES_PER_ATTEMPT]:
            norm = q.strip()
            if norm and norm.lower() not in seen_q:
                seen_q.add(norm.lower())
                unique_queries.append(norm)

        trajectory = list(state.get("trajectory", []))
        trajectory.append({"tool": "plan_queries", "args": {"attempt": attempt, "count": len(unique_queries)}})
        return {
            "search_queries": unique_queries,
            "attempts": attempt,
            "trajectory": trajectory,
        }

    def search_web_node(state: ScoutState) -> dict:
        tavily = tavily_factory()
        existing_results = state.get("raw_results", [])
        seen_urls = {r["url"] for r in existing_results if "url" in r}
        new_results = list(existing_results)
        trajectory = list(state.get("trajectory", []))

        already_searched = {
            call["args"].get("query", "").lower()
            for call in trajectory
            if call.get("tool") == "tavily_search"
        }

        for query in state.get("search_queries", []):
            if query.lower() in already_searched:
                continue
            already_searched.add(query.lower())
            trajectory.append({"tool": "tavily_search", "args": {"query": query}})
            response = tavily.search(
                query=query,
                max_results=4,
                search_depth="basic",
                timeout=TAVILY_TIMEOUT_SECONDS,
            )
            for item in response.get("results", []):
                url = item.get("url")
                if url and url not in seen_urls and is_safe_public_url(url):
                    seen_urls.add(url)
                    new_results.append(
                        {
                            "title": item.get("title", ""),
                            "url": url,
                            "content": item.get("content", "")[:600],
                        }
                    )

        return {"raw_results": new_results, "trajectory": trajectory}

    def evaluate_and_rank_node(state: ScoutState) -> dict:
        profile = state["candidate_profile"]
        raw_results = state.get("raw_results", [])
        trajectory = list(state.get("trajectory", []))
        attempt = state.get("attempts", 1)

        if not raw_results:
            return {
                "evaluated_jobs": [],
                "agent_summary": "No safe public job results were found for the current queries.",
                "trajectory": trajectory,
            }

        prompt = _load_prompt("v1_job_evaluator.md").format(
            target_role=profile["target_role"],
            experience_level=profile["experience_level"],
            work_mode=profile["work_mode"],
            preferred_location=profile.get("preferred_location") or "Flexible",
            expected_salary=profile.get("expected_salary") or "Not specified",
            skills=", ".join(profile.get("skills", [])),
            extra_preferences=profile.get("extra_preferences") or "None",
            web_results_json=json.dumps(raw_results, indent=2),
        )
        evaluator = llm_factory().with_structured_output(JobEvaluationResult)
        result: JobEvaluationResult = evaluator.invoke(prompt)
        trajectory.append(
            {"tool": "evaluate_and_rank", "args": {"attempt": attempt, "raw_count": len(raw_results)}}
        )

        allowed_urls = {r["url"] for r in raw_results if "url" in r}
        clean_jobs: list[dict] = []
        seen_output_urls: set[str] = set()
        for job in result.jobs:
            url = job.apply_url.strip()
            if url not in allowed_urls or url in seen_output_urls or not is_safe_public_url(url):
                continue
            seen_output_urls.add(url)
            dumped = job.model_dump()
            dumped["apply_url"] = url
            dumped["why_it_fits"] = strip_external_markdown_images(dumped["why_it_fits"])
            clean_jobs.append(dumped)

        clean_jobs.sort(key=lambda j: j["match_score"], reverse=True)
        return {
            "evaluated_jobs": clean_jobs[:5],
            "agent_summary": strip_external_markdown_images(result.agent_summary),
            "trajectory": trajectory,
        }

    builder = StateGraph(ScoutState)
    builder.add_node("plan_queries", plan_queries_node)
    builder.add_node("search_web", search_web_node)
    builder.add_node("evaluate_and_rank", evaluate_and_rank_node)

    builder.add_edge(START, "plan_queries")
    builder.add_edge("plan_queries", "search_web")
    builder.add_edge("search_web", "evaluate_and_rank")
    builder.add_conditional_edges(
        "evaluate_and_rank",
        should_retry,
        {"retry": "plan_queries", "done": END},
    )
    return builder.compile()


scout_graph = build_scout_graph()
