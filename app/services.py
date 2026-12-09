"""Business logic layer for Scoutly Auth, Candidate CRUD, Job Matches CRUD, and LangGraph Job Scouting."""
import logging
import os
from typing import List, Optional

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import create_access_token, hash_password, verify_password
from app.graph import scout_graph
from app.models import Candidate, JobMatch
from app.one_way_doors import (
    OneWayDoorBlockedError,
    approval_store,
    execute_agent_action,
)
from app.schemas import CandidateSignup, CandidateUpdate, LoginRequest
from app.security import is_safe_public_url, strip_external_markdown_images

logger = logging.getLogger("scoutly")


def signup_candidate(db: Session, payload: CandidateSignup) -> Candidate:
    existing = db.scalars(
        select(Candidate).where(func.lower(Candidate.email) == payload.email.lower())
    ).first()
    if existing:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A candidate with this email already exists.",
        )

    data = payload.model_dump(exclude={"password"})
    candidate = Candidate(
        **data,
        hashed_password=hash_password(payload.password),
        is_active=True,
    )
    db.add(candidate)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="A candidate with this email already exists.",
        ) from exc
    db.refresh(candidate)
    return candidate


def authenticate_candidate(db: Session, payload: LoginRequest) -> dict:
    candidate = db.scalars(
        select(Candidate).where(func.lower(Candidate.email) == payload.email.lower())
    ).first()
    if not candidate or not verify_password(payload.password, candidate.hashed_password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password.",
        )
    if not candidate.is_active:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Candidate account is disabled.",
        )
    token = create_access_token(candidate.id)
    return {
        "access_token": token,
        "token_type": "bearer",
        "candidate_id": candidate.id,
    }


def update_candidate(db: Session, candidate: Candidate, payload: CandidateUpdate) -> Candidate:
    update_data = payload.model_dump(exclude_unset=True)
    for field, value in update_data.items():
        setattr(candidate, field, value)
    db.commit()
    db.refresh(candidate)
    return candidate


def grant_candidate_delete_approval(candidate: Candidate) -> str:
    return approval_store.grant_human_approval(
        action_name="delete_candidate",
        payload={"candidate_id": candidate.id},
        human_user_id=f"candidate:{candidate.id}",
    )


def delete_candidate_guarded(
    db: Session, candidate: Candidate, approval_id: Optional[str]
) -> None:
    try:
        execute_agent_action(
            "delete_candidate",
            {"candidate_id": candidate.id},
            approval_store=approval_store,
            approval_id=approval_id,
        )
    except OneWayDoorBlockedError as exc:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=str(exc),
        ) from exc

    db.delete(candidate)
    db.commit()


def _agent_scout_enabled() -> bool:
    return os.getenv("AGENT_SCOUT_ENABLED", "true").strip().lower() not in ("false", "0", "no", "off")


def _degraded_scout_response(db: Session, candidate_id: int, summary: str) -> dict:
    cached_jobs = list(
        db.scalars(
            select(JobMatch)
            .where(JobMatch.candidate_id == candidate_id)
            .order_by(JobMatch.match_score.desc(), JobMatch.id.desc())
        ).all()
    )
    return {
        "candidate_id": candidate_id,
        "agent_summary": summary,
        "attempts_used": 0,
        "degraded": True,
        "jobs_found": cached_jobs,
    }


def run_job_scout_for_candidate(db: Session, candidate: Candidate) -> dict:
    candidate_id = candidate.id

    # 1-Click Kill-Switch: degrade cleanly to cached DB matches in <100ms
    if not _agent_scout_enabled():
        return _degraded_scout_response(
            db, candidate_id, "AI scouting is temporarily disabled; returning cached matches."
        )

    initial_state = {
        "candidate_profile": {
            "full_name": candidate.full_name,
            "target_role": candidate.target_role,
            "experience_level": candidate.experience_level,
            "work_mode": candidate.work_mode,
            "preferred_location": candidate.preferred_location,
            "expected_salary": candidate.expected_salary,
            "skills": list(candidate.skills),
            "extra_preferences": candidate.extra_preferences,
        },
        "search_queries": [],
        "raw_results": [],
        "evaluated_jobs": [],
        "agent_summary": "",
        "attempts": 0,
        "trajectory": [],
    }

    # Release the DB transaction/connection back to the pool during slow LLM + Tavily + DNS calls
    db.rollback()

    try:
        final_state = scout_graph.invoke(initial_state)
    except Exception as exc:
        logger.warning("AI job scout failed for candidate=%s: %s", candidate_id, exc)
        return _degraded_scout_response(
            db,
            candidate_id,
            "AI scouting is temporarily unavailable; returning cached matches.",
        )

    # Pre-validate all URLs & sanitize text BEFORE opening any DB transaction (no DNS while holding a DB connection!)
    validated_rows: list[dict] = []
    for job in final_state.get("evaluated_jobs", []):
        apply_url = str(job.get("apply_url", "")).strip()
        if not apply_url or not is_safe_public_url(apply_url):
            continue
        salary_val = job.get("salary")
        validated_rows.append(
            {
                "candidate_id": candidate_id,
                "title": str(job["title"])[:200],
                "company": str(job["company"])[:150],
                "location": str(job.get("location", "Flexible"))[:150],
                "work_mode": str(job.get("work_mode", "Unknown"))[:50],
                "salary": str(salary_val)[:100] if salary_val else None,
                "apply_url": apply_url,
                "match_score": max(0, min(100, int(job["match_score"]))),
                "why_it_fits": strip_external_markdown_images(str(job["why_it_fits"])),
                "matched_skills": list(job.get("matched_skills", [])),
                "status": "discovered",
            }
        )

    saved_matches: List[JobMatch] = []
    for row in validated_rows:
        match = JobMatch(**row)
        try:
            with db.begin_nested():
                db.add(match)
                db.flush()
            saved_matches.append(match)
        except IntegrityError:
            continue

    db.commit()
    for match in saved_matches:
        db.refresh(match)

    return {
        "candidate_id": candidate_id,
        "agent_summary": strip_external_markdown_images(str(final_state.get("agent_summary", ""))),
        "attempts_used": int(final_state.get("attempts", 1)),
        "degraded": False,
        "jobs_found": saved_matches,
    }


def list_candidate_jobs(
    db: Session, candidate_id: int, status_filter: Optional[str] = None
) -> List[JobMatch]:
    stmt = select(JobMatch).where(JobMatch.candidate_id == candidate_id)
    if status_filter:
        stmt = stmt.where(JobMatch.status == status_filter)
    return list(
        db.scalars(stmt.order_by(JobMatch.match_score.desc(), JobMatch.id.desc())).all()
    )


def update_job_status(
    db: Session, candidate_id: int, job_id: int, new_status: str
) -> JobMatch:
    job = db.scalars(
        select(JobMatch).where(JobMatch.id == job_id, JobMatch.candidate_id == candidate_id)
    ).first()
    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job match {job_id} not found.",
        )
    job.status = new_status
    db.commit()
    db.refresh(job)
    return job


def delete_job_match(db: Session, candidate_id: int, job_id: int) -> None:
    job = db.scalars(
        select(JobMatch).where(JobMatch.id == job_id, JobMatch.candidate_id == candidate_id)
    ).first()
    if not job:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Job match {job_id} not found.",
        )
    db.delete(job)
    db.commit()
