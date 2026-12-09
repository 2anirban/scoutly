"""SQLAlchemy 2.0 ORM models for Scoutly (Candidate & JobMatch)."""
from datetime import datetime, timezone
from typing import List, Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    func,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Candidate(Base):
    __tablename__ = "candidates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    full_name: Mapped[str] = mapped_column(String(120), nullable=False)
    email: Mapped[str] = mapped_column(String(255), nullable=False)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)

    target_role: Mapped[str] = mapped_column(String(150), nullable=False)
    experience_level: Mapped[str] = mapped_column(String(60), nullable=False, default="Mid-Level")
    work_mode: Mapped[str] = mapped_column(String(40), nullable=False, default="Remote")
    preferred_location: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    expected_salary: Mapped[Optional[str]] = mapped_column(String(80), nullable=True)
    skills: Mapped[List[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    extra_preferences: Mapped[Optional[str]] = mapped_column(Text, nullable=True)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    job_matches: Mapped[List["JobMatch"]] = relationship(
        "JobMatch", back_populates="candidate", cascade="all, delete-orphan"
    )

    __table_args__ = (
        Index("uq_candidates_lower_email", func.lower(email), unique=True),
    )


class JobMatch(Base):
    __tablename__ = "job_matches"
    __table_args__ = (
        CheckConstraint("match_score >= 0 AND match_score <= 100", name="ck_job_matches_score_range"),
        CheckConstraint(
            "status IN ('discovered', 'saved', 'applied', 'interviewing', 'dismissed')",
            name="ck_job_matches_status",
        ),
        UniqueConstraint("candidate_id", "apply_url", name="uq_candidate_job_url"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    candidate_id: Mapped[int] = mapped_column(
        ForeignKey("candidates.id", ondelete="CASCADE"), nullable=False, index=True
    )

    title: Mapped[str] = mapped_column(String(200), nullable=False)
    company: Mapped[str] = mapped_column(String(150), nullable=False)
    location: Mapped[str] = mapped_column(String(150), nullable=False, default="Flexible")
    work_mode: Mapped[str] = mapped_column(String(50), nullable=False, default="Unknown")
    salary: Mapped[Optional[str]] = mapped_column(String(100), nullable=True)
    apply_url: Mapped[str] = mapped_column(Text, nullable=False)

    match_score: Mapped[int] = mapped_column(Integer, nullable=False)
    why_it_fits: Mapped[str] = mapped_column(Text, nullable=False)
    matched_skills: Mapped[List[str]] = mapped_column(ARRAY(String), nullable=False, default=list)
    status: Mapped[str] = mapped_column(String(40), nullable=False, default="discovered")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utcnow)

    candidate: Mapped["Candidate"] = relationship("Candidate", back_populates="job_matches")
