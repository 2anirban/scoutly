"""Slice 1 TDD tests: Database models, Alembic metadata, /healthz, /readyz, 1MB cap, JSON logging."""
import json
import logging

from fastapi.testclient import TestClient
from sqlalchemy import UniqueConstraint

from app.logging_config import JsonFormatter, trace_id_ctx
from app.main import app
from app.models import Candidate, JobMatch


def test_healthz_returns_ok_and_trace_id_header():
    client = TestClient(app)
    resp = client.get("/healthz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok", "service": "scoutly-api"}
    assert resp.headers.get("X-Trace-Id")


def test_readyz_returns_200_when_db_is_reachable(monkeypatch):
    monkeypatch.setattr("app.main.check_db_connection", lambda: True)
    client = TestClient(app)
    resp = client.get("/readyz")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ready", "database": "ok"}


def test_readyz_returns_503_when_db_is_unreachable(monkeypatch):
    monkeypatch.setattr("app.main.check_db_connection", lambda: False)
    client = TestClient(app)
    resp = client.get("/readyz")
    assert resp.status_code == 503
    assert resp.json()["detail"] == "Database unavailable"


def test_request_body_over_1mb_returns_413():
    client = TestClient(app)
    oversized = b"x" * (1024 * 1024 + 10)
    resp = client.post("/healthz", content=oversized, headers={"Content-Type": "application/octet-stream"})
    assert resp.status_code == 413


def test_models_define_required_constraints_and_indexes():
    cand_indexes = {idx.name for idx in Candidate.__table__.indexes}
    assert "uq_candidates_lower_email" in cand_indexes
    assert "hashed_password" in Candidate.__table__.columns
    assert "is_active" in Candidate.__table__.columns

    unique_constraints = {
        c.name for c in JobMatch.__table__.constraints if isinstance(c, UniqueConstraint)
    }
    assert "uq_candidate_job_url" in unique_constraints

    check_names = {
        c.name for c in JobMatch.__table__.constraints if c.__class__.__name__ == "CheckConstraint"
    }
    assert "ck_job_matches_score_range" in check_names
    assert "ck_job_matches_status" in check_names


def test_json_log_formatter_emits_trace_id_and_scrubs_secrets():
    token = trace_id_ctx.set("trace-abc-123")
    try:
        formatter = JsonFormatter()
        record = logging.LogRecord(
            name="scoutly",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg="auth header Bearer super_secret_jwt_123 and key tvly-dev-secret999",
            args=(),
            exc_info=None,
        )
        payload = json.loads(formatter.format(record))
        assert payload["trace_id"] == "trace-abc-123"
        assert "super_secret_jwt_123" not in payload["message"]
        assert "tvly-dev-secret999" not in payload["message"]
        assert "[REDACTED]" in payload["message"]
    finally:
        trace_id_ctx.reset(token)
