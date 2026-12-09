"""Slice 2 TDD tests: Bearer JWT auth, Candidate CRUD, 403 IDOR/disabled checks, One-Way Door delete."""
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.auth import create_access_token
from app.db import SessionLocal
from app.main import app
from app.models import Candidate, JobMatch
from app.one_way_doors import OneWayDoorBlockedError, approval_store, execute_agent_action
from app.rate_limit import delete_approval_rate_limiter


def _signup_payload(prefix: str, password: str = "StrongPass123!") -> dict:
    unique = uuid.uuid4().hex[:8]
    return {
        "full_name": f"{prefix.title()} User",
        "email": f"{prefix}_{unique}@example.com",
        "password": password,
        "target_role": "Python Backend Developer",
        "experience_level": "Mid-Level",
        "work_mode": "Remote",
        "preferred_location": "India",
        "expected_salary": "18 LPA",
        "skills": ["Python", "FastAPI", "PostgreSQL"],
        "extra_preferences": "AI startups",
    }


@pytest.fixture
def created_candidate_ids():
    delete_approval_rate_limiter.reset()
    ids: list[int] = []
    yield ids
    delete_approval_rate_limiter.reset()
    if ids:
        db = SessionLocal()
        try:
            db.execute(delete(Candidate).where(Candidate.id.in_(ids)))
            db.commit()
        finally:
            db.close()


def _signup_and_login(client: TestClient, created_ids: list[int], prefix: str) -> tuple[dict, str]:
    payload = _signup_payload(prefix)
    r_signup = client.post("/auth/signup", json=payload)
    assert r_signup.status_code == 201, r_signup.text
    cand = r_signup.json()
    created_ids.append(cand["id"])
    assert "hashed_password" not in cand
    assert "password" not in cand

    r_login = client.post(
        "/auth/login",
        json={"email": payload["email"].upper(), "password": payload["password"]},
    )
    assert r_login.status_code == 200, r_login.text
    token = r_login.json()["access_token"]
    return cand, token


def test_signup_duplicate_email_case_insensitive_returns_409(created_candidate_ids):
    client = TestClient(app)
    payload = _signup_payload("dup")
    r1 = client.post("/auth/signup", json=payload)
    assert r1.status_code == 201
    created_candidate_ids.append(r1.json()["id"])

    payload_upper = {**payload, "email": payload["email"].upper()}
    r2 = client.post("/auth/signup", json=payload_upper)
    assert r2.status_code == 409


def test_login_wrong_password_and_unauthenticated_return_401(created_candidate_ids):
    client = TestClient(app)
    cand, _ = _signup_and_login(client, created_candidate_ids, "authfail")

    r_bad_pw = client.post("/auth/login", json={"email": cand["email"], "password": "WrongPassword!"})
    assert r_bad_pw.status_code == 401

    r_no_token = client.get(f"/candidates/{cand['id']}")
    assert r_no_token.status_code == 401

    r_bad_token = client.get(
        f"/candidates/{cand['id']}", headers={"Authorization": "Bearer not.a.real.jwt"}
    )
    assert r_bad_token.status_code == 401


def test_owner_get_and_patch_and_idor_blocked_403(created_candidate_ids):
    client = TestClient(app)
    alice, alice_token = _signup_and_login(client, created_candidate_ids, "alice")
    bob, _ = _signup_and_login(client, created_candidate_ids, "bob")

    alice_headers = {"Authorization": f"Bearer {alice_token}"}

    # Owner read + partial PATCH succeed
    r_get = client.get(f"/candidates/{alice['id']}", headers=alice_headers)
    assert r_get.status_code == 200
    assert r_get.json()["email"] == alice["email"]

    r_patch = client.patch(
        f"/candidates/{alice['id']}",
        headers=alice_headers,
        json={"target_role": "Senior FastAPI Engineer", "skills": ["Python", "LangGraph"]},
    )
    assert r_patch.status_code == 200
    assert r_patch.json()["target_role"] == "Senior FastAPI Engineer"
    assert r_patch.json()["skills"] == ["Python", "LangGraph"]

    # Cross-candidate IDOR attempts MUST be 403!
    assert client.get(f"/candidates/{bob['id']}", headers=alice_headers).status_code == 403
    assert (
        client.patch(f"/candidates/{bob['id']}", headers=alice_headers, json={"target_role": "Hacked"}).status_code
        == 403
    )
    assert client.post(f"/candidates/{bob['id']}/delete-approval", headers=alice_headers).status_code == 403
    assert client.delete(f"/candidates/{bob['id']}", headers=alice_headers).status_code == 403


def test_disabled_candidate_returns_403(created_candidate_ids):
    client = TestClient(app)
    charlie, charlie_token = _signup_and_login(client, created_candidate_ids, "charlie")

    db = SessionLocal()
    try:
        db_cand = db.get(Candidate, charlie["id"])
        assert db_cand is not None
        db_cand.is_active = False
        db.commit()
    finally:
        db.close()

    r = client.get(
        f"/candidates/{charlie['id']}", headers={"Authorization": f"Bearer {charlie_token}"}
    )
    assert r.status_code == 403


def test_one_way_door_blocks_unapproved_and_spoofed_delete(created_candidate_ids):
    client = TestClient(app)
    cand, token = _signup_and_login(client, created_candidate_ids, "owd")
    headers = {"Authorization": f"Bearer {token}"}

    # 1. Missing approval header -> BLOCKED 403
    assert client.delete(f"/candidates/{cand['id']}", headers=headers).status_code == 403

    # 2. Spoofed approval header -> BLOCKED 403
    r_spoof = client.delete(
        f"/candidates/{cand['id']}", headers={**headers, "X-Approval-Id": "apr_fake_spoof"}
    )
    assert r_spoof.status_code == 403

    # 3. Seed a JobMatch to verify cascading delete wipes child rows too
    db = SessionLocal()
    try:
        job = JobMatch(
            candidate_id=cand["id"],
            title="Cascade Role",
            company="CascadeCo",
            location="Remote",
            work_mode="Remote",
            apply_url=f"https://jobs.example.com/cascade-{uuid.uuid4().hex[:6]}",
            match_score=80,
            why_it_fits="Test cascade.",
            matched_skills=["Python"],
            status="discovered",
        )
        db.add(job)
        db.commit()
        job_id = job.id
    finally:
        db.close()

    # 4. Mint real out-of-band approval -> DELETE succeeds 204
    r_apr = client.post(f"/candidates/{cand['id']}/delete-approval", headers=headers)
    assert r_apr.status_code == 201
    approval_id = r_apr.json()["approval_id"]

    r_del = client.delete(
        f"/candidates/{cand['id']}", headers={**headers, "X-Approval-Id": approval_id}
    )
    assert r_del.status_code == 204
    created_candidate_ids.remove(cand["id"])

    # 5. Replaying the consumed approval_id MUST fail!
    with pytest.raises(OneWayDoorBlockedError):
        execute_agent_action(
            "delete_candidate",
            {"candidate_id": cand["id"]},
            approval_store=approval_store,
            approval_id=approval_id,
        )

    # 6. Candidate AND cascaded JobMatch are gone
    assert client.get(f"/candidates/{cand['id']}", headers=headers).status_code == 401
    db = SessionLocal()
    try:
        assert db.scalars(select(JobMatch).where(JobMatch.id == job_id)).first() is None
    finally:
        db.close()


def test_patch_explicit_null_on_not_null_column_returns_422(created_candidate_ids):
    client = TestClient(app)
    cand, token = _signup_and_login(client, created_candidate_ids, "patchnull")
    r = client.patch(
        f"/candidates/{cand['id']}",
        headers={"Authorization": f"Bearer {token}"},
        json={"target_role": None, "skills": None},
    )
    assert r.status_code == 422


def test_short_or_missing_jwt_secret_raises_runtime_error(monkeypatch):
    monkeypatch.setenv("JWT_SECRET_KEY", "too-short")
    with pytest.raises(RuntimeError):
        create_access_token(1)
    monkeypatch.delenv("JWT_SECRET_KEY", raising=False)
    with pytest.raises(RuntimeError):
        create_access_token(1)
