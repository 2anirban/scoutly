"""
Thread-safe Runtime One-Way Door Guardrail:
- Two-Way Doors (reversible): auto-allowed
- One-Way Doors (irreversible): HARD BLOCKED unless backed by a server-side,
  single-use, TTL-bounded human approval record bound to the exact action + payload hash.
"""
import hashlib
import json
import secrets
import threading
import time
from dataclasses import dataclass
from typing import Optional

ACTION_POLICY = {
    "read_candidate": "two_way",
    "update_job_status": "two_way",
    "delete_candidate": "one_way",
}


class OneWayDoorBlockedError(PermissionError):
    """Raised when an irreversible action lacks valid out-of-band human approval."""


@dataclass
class HumanApproval:
    approval_id: str
    action_name: str
    payload_sha256: str
    approved_by_user_id: str
    expires_at: float
    consumed: bool = False


class ApprovalStore:
    """Thread-safe, TTL-pruned store for single-use approvals minted by human endpoints."""

    def __init__(self, ttl_seconds: float = 300.0) -> None:
        self.ttl_seconds = ttl_seconds
        self._records: dict[str, HumanApproval] = {}
        self._lock = threading.Lock()

    @staticmethod
    def _hash_payload(payload: dict) -> str:
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def _prune_expired(self, now: float) -> None:
        expired_ids = [k for k, rec in self._records.items() if rec.expires_at <= now or rec.consumed]
        for k in expired_ids:
            self._records.pop(k, None)

    def grant_human_approval(self, *, action_name: str, payload: dict, human_user_id: str) -> str:
        now = time.monotonic()
        approval_id = f"apr_{secrets.token_urlsafe(16)}"
        with self._lock:
            self._prune_expired(now)
            self._records[approval_id] = HumanApproval(
                approval_id=approval_id,
                action_name=action_name,
                payload_sha256=self._hash_payload(payload),
                approved_by_user_id=human_user_id,
                expires_at=now + self.ttl_seconds,
            )
        return approval_id

    def consume_approval(
        self, *, approval_id: Optional[str], action_name: str, payload: dict
    ) -> HumanApproval:
        now = time.monotonic()
        with self._lock:
            if not approval_id or approval_id not in self._records:
                raise OneWayDoorBlockedError(
                    f"BLOCKED One-Way Door '{action_name}': missing or unknown approval_id."
                )
            record = self._records[approval_id]
            if record.consumed:
                raise OneWayDoorBlockedError(
                    f"BLOCKED One-Way Door '{action_name}': approval_id already consumed."
                )
            if record.expires_at <= now:
                self._records.pop(approval_id, None)
                raise OneWayDoorBlockedError(
                    f"BLOCKED One-Way Door '{action_name}': approval_id expired."
                )
            if record.action_name != action_name or record.payload_sha256 != self._hash_payload(payload):
                raise OneWayDoorBlockedError(
                    f"BLOCKED One-Way Door '{action_name}': approval does not match action/payload."
                )
            record.consumed = True
            return record


def execute_agent_action(
    action_name: str,
    payload: dict,
    *,
    approval_store: ApprovalStore,
    approval_id: Optional[str] = None,
) -> dict:
    door_type = ACTION_POLICY.get(action_name)
    if door_type is None:
        raise OneWayDoorBlockedError(f"Unknown action '{action_name}' blocked by default (fail-closed).")

    approved_by = "auto_two_way_policy"
    if door_type == "one_way":
        record = approval_store.consume_approval(
            approval_id=approval_id,
            action_name=action_name,
            payload=payload,
        )
        approved_by = record.approved_by_user_id

    return {
        "status": "executed",
        "action": action_name,
        "door_type": door_type,
        "approved_by": approved_by,
        "payload": payload,
    }


approval_store = ApprovalStore()
