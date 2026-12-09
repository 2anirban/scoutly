"""Slice 4 TDD tests: Job Matches CRUD (list, filter, status update, delete) and anti-BOLA/IDOR guards."""
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.db import SessionLocal
from app.main import app
from app.models import Candidate, JobMatch


def _signup_and_login(client: TestClient, created_ids: list[int], prefix: str) -> tuple[dict, str]:
    unique = uuid.uuid4().hex[:8]
    payload = {
        "full_name": f"{prefix.title()} Dev",
        "email": f"{prefix}_{unique}@example.com",
        "password": "StrongPass123!",
        "target_role": "Python Backend Developer",
        "experience_level": "Mid-Level",
        "work_mode": "Remote",
        "preferred_location": "India",
        "expected_salary": "18 LPA",
        "skills": ["Python", "FastAPI"],
        "extra_preferences": None,
    }
    r1 = client.post("/auth/signup", json=payload)
    assert r1.status_code == 201, r1.text
    cand = r1.json()
    created_ids.append(cand["id"])
    r2 = client.post("/auth/login", json={"email": payload["email"], "password": payload["password"]})
    assert r2.status_code == 200, r2.text
    return cand, r2.json()["access_token"]


def _seed_job(candidate_id: int, title: str, score: int, status: str = "discovered") -> int:
    db = SessionLocal()
    try:
        job = JobMatch(
            candidate_id=candidate_id,
            title=title,
            company="TestCo",
            location="Remote",
            work_mode="Remote",
            salary="20 LPA",
            apply_url=f"https://jobs.example.com/{uuid.uuid4().hex[:8]}",
            match_score=score,
            why_it_fits="Matches Python and FastAPI.",
            matched_skills=["Python", "FastAPI"],
            status=status,
        )
        db.add(job)
        db.commit()
        db.refresh(job)
        return job.id
    finally:
        db.close()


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


def test_list_jobs_sorted_by_score_and_filtered_by_status(created_candidate_ids):
    client = TestClient(app)
    cand, token = _signup_and_login(client, created_candidate_ids, "jobs_list")
    headers = {"Authorization": f"Bearer {token}"}

    _seed_job(cand["id"], "Low Score", 70, status="discovered")
    _seed_job(cand["id"], "Top Score", 95, status="saved")
    _seed_job(cand["id"], "Mid Score", 82, status="applied")

    r_all = client.get(f"/candidates/{cand['id']}/jobs", headers=headers)
    assert r_all.status_code == 200, r_all.text
    scores = [j["match_score"] for j in r_all.json()]
    assert scores == [95, 82, 70]

    r_saved = client.get(f"/candidates/{cand['id']}/jobs?status=saved", headers=headers)
    assert r_saved.status_code == 200
    assert len(r_saved.json()) == 1
    assert r_saved.json()[0]["title"] == "Top Score"


def test_update_job_status_and_reject_invalid_status(created_candidate_ids):
    client = TestClient(app)
    cand, token = _signup_and_login(client, created_candidate_ids, "jobs_patch")
    headers = {"Authorization": f"Bearer {token}"}
    job_id = _seed_job(cand["id"], "FastAPI Dev", 90)

    r_ok = client.patch(
        f"/candidates/{cand['id']}/jobs/{job_id}/status",
        headers=headers,
        json={"status": "applied"},
    )
    assert r_ok.status_code == 200, r_ok.text
    assert r_ok.json()["status"] == "applied"

    r_bad = client.patch(
        f"/candidates/{cand['id']}/jobs/{job_id}/status",
        headers=headers,
        json={"status": "hired_instantly"},
    )
    assert r_bad.status_code == 422


def test_delete_job_match_succeeds_then_404(created_candidate_ids):
    client = TestClient(app)
    cand, token = _signup_and_login(client, created_candidate_ids, "jobs_del")
    headers = {"Authorization": f"Bearer {token}"}
    job_id = _seed_job(cand["id"], "Temp Role", 75)

    assert client.delete(f"/candidates/{cand['id']}/jobs/{job_id}", headers=headers).status_code == 204
    assert client.delete(f"/candidates/{cand['id']}/jobs/{job_id}", headers=headers).status_code == 404


def test_jobs_crud_blocks_cross_candidate_idor_and_bola(created_candidate_ids):
    client = TestClient(app)
    alice, alice_token = _signup_and_login(client, created_candidate_ids, "jobs_alice")
    bob, _ = _signup_and_login(client, created_candidate_ids, "jobs_bob")
    bob_job_id = _seed_job(bob["id"], "Bob Secret Role", 91)

    alice_headers = {"Authorization": f"Bearer {alice_token}"}

    # 1. Path candidate_id belongs to Bob -> 403 Forbidden
    assert client.get(f"/candidates/{bob['id']}/jobs", headers=alice_headers).status_code == 403
    assert (
        client.patch(
            f"/candidates/{bob['id']}/jobs/{bob_job_id}/status",
            headers=alice_headers,
            json={"status": "dismissed"},
        ).status_code
        == 403
    )
    assert client.delete(f"/candidates/{bob['id']}/jobs/{bob_job_id}", headers=alice_headers).status_code == 403

    # 2. Path candidate_id is Alice's, but job_id belongs to Bob (BOLA) -> 404 Not Found!
    assert (
        client.patch(
            f"/candidates/{alice['id']}/jobs/{bob_job_id}/status",
            headers=alice_headers,
            json={"status": "dismissed"},
        ).status_code
        == 404
    )
    assert client.delete(f"/candidates/{alice['id']}/jobs/{bob_job_id}", headers=alice_headers).status_code == 404
