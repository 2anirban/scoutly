"""
Runtime One-Way Door Guardrail:
- Two-Way Doors (reversible): auto-allowed (e.g., archive, update status)
- One-Way Doors (irreversible): HARD BLOCKED unless backed by a server-side,
  single-use human approval record bound to the exact action + payload hash.
"""
import hashlib
import json
import secrets
from dataclasses import dataclass
from typing import Optional

ACTION_POLICY = {
    "read_candidate": "two_way",
    "update_job_status": "two_way",
    "delete_candidate": "one_way",  # Irreversible cascading delete -> requires out-of-band human approval
}


class OneWayDoorBlockedError(PermissionError):
    """Raised when an irreversible action lacks valid out-of-band human approval."""


@dataclass
class HumanApproval:
    approval_id: str
    action_name: str
    payload_sha256: str
    approved_by_user_id: str
    consumed: bool = False


class ApprovalStore:
    """Tracks single-use, payload-bound approvals minted only by human-authenticated endpoints."""

    def __init__(self) -> None:
        self._records: dict[str, HumanApproval] = {}

    @staticmethod
    def _hash_payload(payload: dict) -> str:
        canonical = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def grant_human_approval(self, *, action_name: str, payload: dict, human_user_id: str) -> str:
        approval_id = f"apr_{secrets.token_urlsafe(16)}"
        self._records[approval_id] = HumanApproval(
            approval_id=approval_id,
            action_name=action_name,
            payload_sha256=self._hash_payload(payload),
            approved_by_user_id=human_user_id,
        )
        return approval_id

    def consume_approval(
        self, *, approval_id: Optional[str], action_name: str, payload: dict
    ) -> HumanApproval:
        if not approval_id or approval_id not in self._records:
            raise OneWayDoorBlockedError(
                f"BLOCKED One-Way Door '{action_name}': missing or unknown approval_id."
            )
        record = self._records[approval_id]
        if record.consumed:
            raise OneWayDoorBlockedError(
                f"BLOCKED One-Way Door '{action_name}': approval_id already consumed."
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
