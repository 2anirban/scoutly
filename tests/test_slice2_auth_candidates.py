"""Slice 2 TDD tests: Bearer JWT auth, Candidate CRUD, 403 IDOR/disabled checks, One-Way Door delete."""
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.db import SessionLocal
from app.main import app
from app.models import Candidate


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
    ids: list[int] = []
    yield ids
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

    # 3. Mint real out-of-band approval -> DELETE succeeds 204
    r_apr = client.post(f"/candidates/{cand['id']}/delete-approval", headers=headers)
    assert r_apr.status_code == 201
    approval_id = r_apr.json()["approval_id"]

    r_del = client.delete(
        f"/candidates/{cand['id']}", headers={**headers, "X-Approval-Id": approval_id}
    )
    assert r_del.status_code == 204
    created_candidate_ids.remove(cand["id"])

    # 4. Candidate is gone (token now fails auth with 401)
    assert client.get(f"/candidates/{cand['id']}", headers=headers).status_code == 401
