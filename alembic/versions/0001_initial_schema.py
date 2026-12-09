"""create candidates and job_matches tables

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "0001_initial_schema"
down_revision: Union[str, Sequence[str], None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "candidates",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("full_name", sa.String(length=120), nullable=False),
        sa.Column("email", sa.String(length=255), nullable=False),
        sa.Column("hashed_password", sa.String(length=255), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("target_role", sa.String(length=150), nullable=False),
        sa.Column("experience_level", sa.String(length=60), nullable=False, server_default="Mid-Level"),
        sa.Column("work_mode", sa.String(length=40), nullable=False, server_default="Remote"),
        sa.Column("preferred_location", sa.String(length=120), nullable=True),
        sa.Column("expected_salary", sa.String(length=80), nullable=True),
        sa.Column("skills", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"),
        sa.Column("extra_preferences", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
    )
    op.create_index("uq_candidates_lower_email", "candidates", [sa.text("lower(email)")], unique=True)

    op.create_table(
        "job_matches",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column(
            "candidate_id",
            sa.Integer(),
            sa.ForeignKey("candidates.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("company", sa.String(length=150), nullable=False),
        sa.Column("location", sa.String(length=150), nullable=False, server_default="Flexible"),
        sa.Column("work_mode", sa.String(length=50), nullable=False, server_default="Unknown"),
        sa.Column("salary", sa.String(length=100), nullable=True),
        sa.Column("apply_url", sa.Text(), nullable=False),
        sa.Column("match_score", sa.Integer(), nullable=False),
        sa.Column("why_it_fits", sa.Text(), nullable=False),
        sa.Column("matched_skills", postgresql.ARRAY(sa.String()), nullable=False, server_default="{}"),
        sa.Column("status", sa.String(length=40), nullable=False, server_default="discovered"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("NOW()")),
        sa.CheckConstraint("match_score >= 0 AND match_score <= 100", name="ck_job_matches_score_range"),
        sa.CheckConstraint(
            "status IN ('discovered', 'saved', 'applied', 'interviewing', 'dismissed')",
            name="ck_job_matches_status",
        ),
        sa.UniqueConstraint("candidate_id", "apply_url", name="uq_candidate_job_url"),
    )
    op.create_index("ix_job_matches_candidate_id", "job_matches", ["candidate_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_job_matches_candidate_id", table_name="job_matches")
    op.drop_table("job_matches")
    op.drop_index("uq_candidates_lower_email", table_name="candidates")
    op.drop_table("candidates")
