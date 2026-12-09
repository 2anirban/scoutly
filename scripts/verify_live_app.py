"""
End-to-End Live Verification Script (Step 4.1 of AI_project_guide.md).
Runs against a LIVE `uvicorn app.main:app` server + real PostgreSQL 16.

Usage:
  python scripts/verify_live_app.py
  LIVE_AI_SCOUT=1 python scripts/verify_live_app.py   # Also tests live Gemini + Tavily `/scout`
"""
import math
import os
import time
import uuid

import httpx

BASE = os.getenv("APP_BASE_URL", "http://127.0.0.1:8000")
RUN_LIVE_AI = os.getenv("LIVE_AI_SCOUT", "0").strip().lower() in ("1", "true", "yes")
P95_SAMPLES = 20


def _signup_and_login(client: httpx.Client, prefix: str) -> tuple[dict, str]:
    email = f"live_{prefix}_{uuid.uuid4().hex[:8]}@example.com"
    password = "LiveVerifyPass123!"
    r1 = client.post(
        "/auth/signup",
        json={
            "full_name": f"Live {prefix.title()}",
            "email": email,
            "password": password,
            "target_role": "Python FastAPI Backend Developer",
            "experience_level": "Mid-Level",
            "work_mode": "Remote",
            "preferred_location": "India",
            "expected_salary": "18 LPA",
            "skills": ["Python", "FastAPI", "PostgreSQL"],
            "extra_preferences": "AI or SaaS startups",
        },
    )
    assert r1.status_code == 201, f"Signup failed: {r1.status_code} {r1.text}"
    r2 = client.post("/auth/login", json={"email": email, "password": password})
    assert r2.status_code == 200, f"Login failed: {r2.status_code} {r2.text}"
    return r1.json(), r2.json()["access_token"]


def _cleanup_candidate(client: httpx.Client, cand_id: int, headers: dict[str, str]) -> None:
    r_apr = client.post(f"/candidates/{cand_id}/delete-approval", headers=headers)
    assert r_apr.status_code == 201, f"Delete approval failed: {r_apr.text}"
    apr_id = r_apr.json()["approval_id"]
    r_del = client.delete(
        f"/candidates/{cand_id}",
        headers={**headers, "X-Approval-Id": apr_id},
    )
    assert r_del.status_code == 204, f"Cleanup delete failed: {r_del.status_code} {r_del.text}"


def main() -> None:
    with httpx.Client(base_url=BASE, timeout=90.0) as client:
        # 1. Liveness & Readiness against real Postgres
        r_h = client.get("/healthz")
        assert r_h.status_code == 200 and r_h.headers.get("X-Trace-Id")
        r_r = client.get("/readyz")
        assert r_r.status_code == 200 and r_r.json()["database"] == "ok"
        print("[PASS] 1. /healthz + /readyz (live Postgres OK + X-Trace-Id present)")

        # 2. Signup & Login two real users
        alice, alice_token = _signup_and_login(client, "alice")
        bob, bob_token = _signup_and_login(client, "bob")
        alice_h = {"Authorization": f"Bearer {alice_token}"}
        bob_h = {"Authorization": f"Bearer {bob_token}"}
        print(f"[PASS] 2. Signed up & logged in Alice (#{alice['id']}) and Bob (#{bob['id']})")

        try:
            # 3. Adversarial IDOR check: Alice tries Bob's profile & jobs -> MUST be 403
            assert client.get(f"/candidates/{bob['id']}", headers=alice_h).status_code == 403
            assert client.get(f"/candidates/{bob['id']}/jobs", headers=alice_h).status_code == 403
            print("[PASS] 3. Cross-candidate IDOR attempts blocked -> HTTP 403")

            # 4. One-Way Door check: Delete without approval -> MUST be 403
            assert client.delete(f"/candidates/{alice['id']}", headers=alice_h).status_code == 403
            assert (
                client.delete(
                    f"/candidates/{alice['id']}",
                    headers={**alice_h, "X-Approval-Id": "apr_fake_spoof"},
                ).status_code
                == 403
            )
            print("[PASS] 4. One-Way Door delete guard blocked unapproved & spoofed attempts -> HTTP 403")

            # 5. Optional Live Gemini + Tavily LangGraph Scout check
            if RUN_LIVE_AI:
                r_scout = client.post(f"/candidates/{alice['id']}/scout", headers=alice_h)
                assert r_scout.status_code == 200, f"Live /scout failed: {r_scout.status_code} {r_scout.text}"
                scout_data = r_scout.json()
                jobs = scout_data["jobs_found"]
                print(
                    f"[PASS] 5. Live Gemini + Tavily /scout -> {len(jobs)} jobs saved "
                    f"(attempts={scout_data['attempts_used']}, degraded={scout_data['degraded']})"
                )
                if jobs:
                    first_id = jobs[0]["id"]
                    r_patch = client.patch(
                        f"/candidates/{alice['id']}/jobs/{first_id}/status",
                        headers=alice_h,
                        json={"status": "saved"},
                    )
                    assert r_patch.status_code == 200 and r_patch.json()["status"] == "saved"
                    print(f"[PASS] 5b. Updated live job #{first_id} status -> 'saved'")
            else:
                print("[SKIP] 5. Live Gemini + Tavily /scout skipped (set LIVE_AI_SCOUT=1 to run)")

            # 6. 20-sample P95 Latency Budget (< 200ms) on GET /candidates/{id}/jobs
            latencies_ms = []
            for _ in range(P95_SAMPLES):
                t0 = time.monotonic()
                r = client.get(f"/candidates/{alice['id']}/jobs", headers=alice_h)
                assert r.status_code == 200
                latencies_ms.append((time.monotonic() - t0) * 1000)
            latencies_ms.sort()
            p95 = latencies_ms[math.ceil(0.95 * len(latencies_ms)) - 1]
            assert p95 < 200, f"PERF REGRESSION! P95 was {p95:.1f}ms (budget: <200ms)"
            print(f"[PASS] 6. Live GET /jobs P95 ({P95_SAMPLES} samples) = {p95:.1f}ms (< 200ms budget)")
        finally:
            # 7. Clean up both test users via real One-Way Door approval flow
            _cleanup_candidate(client, alice["id"], alice_h)
            _cleanup_candidate(client, bob["id"], bob_h)
            print("[PASS] 7. Out-of-band delete approval -> clean HTTP 204 teardown for Alice & Bob")

    print("\nALL LIVE VERIFICATION CHECKS PASSED!")


if __name__ == "__main__":
    main()
