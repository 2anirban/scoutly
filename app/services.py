"""Business logic layer for Scoutly Auth and Candidate CRUD."""
from typing import Optional

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth import create_access_token, hash_password, verify_password
from app.models import Candidate
from app.one_way_doors import (
    OneWayDoorBlockedError,
    approval_store,
    execute_agent_action,
)
from app.schemas import CandidateSignup, CandidateUpdate, LoginRequest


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
