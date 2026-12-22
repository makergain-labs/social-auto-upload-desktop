"""Anti-double-post job state machine and idempotency helpers."""

from __future__ import annotations

import hashlib
import json
from enum import StrEnum
from typing import Any


class JobStatus(StrEnum):
    DRAFT = "draft"
    VALIDATING = "validating"
    QUEUED = "queued"
    RUNNING = "running"
    WAITING_HUMAN = "waiting_human"
    SUCCESS = "success"
    FAILED = "failed"
    UNKNOWN = "unknown"
    CANCELLED = "cancelled"


class ErrorCode(StrEnum):
    USER_INPUT = "user_input"
    AUTH_REQUIRED = "auth_required"
    PLATFORM_RISK = "platform_risk"
    ENGINE_BUG = "engine_bug"
    NETWORK = "network"


NON_RETRYABLE_ACTIVE_STATUSES: frozenset[JobStatus] = frozenset(
    {
        JobStatus.DRAFT,
        JobStatus.VALIDATING,
        JobStatus.QUEUED,
        JobStatus.RUNNING,
        JobStatus.WAITING_HUMAN,
        JobStatus.SUCCESS,
        JobStatus.UNKNOWN,
    }
)

CANCELLABLE_STATUSES: frozenset[JobStatus] = frozenset(
    {
        JobStatus.DRAFT,
        JobStatus.VALIDATING,
        JobStatus.QUEUED,
        JobStatus.RUNNING,
        JobStatus.WAITING_HUMAN,
    }
)

ALLOWED_TRANSITIONS: dict[JobStatus, frozenset[JobStatus]] = {
    JobStatus.DRAFT: frozenset({JobStatus.VALIDATING, JobStatus.CANCELLED}),
    JobStatus.VALIDATING: frozenset({JobStatus.QUEUED, JobStatus.FAILED, JobStatus.CANCELLED}),
    JobStatus.QUEUED: frozenset({JobStatus.RUNNING, JobStatus.CANCELLED}),
    JobStatus.RUNNING: frozenset(
        {
            JobStatus.WAITING_HUMAN,
            JobStatus.SUCCESS,
            JobStatus.FAILED,
            JobStatus.UNKNOWN,
            JobStatus.CANCELLED,
        }
    ),
    JobStatus.WAITING_HUMAN: frozenset(
        {
            JobStatus.RUNNING,
            JobStatus.FAILED,
            JobStatus.UNKNOWN,
            JobStatus.CANCELLED,
        }
    ),
    # unknown can ONLY be resolved manually to success or failed — never auto-retried.
    JobStatus.UNKNOWN: frozenset({JobStatus.SUCCESS, JobStatus.FAILED}),
    # failed can only move back to queued through an explicit retry operation.
    JobStatus.FAILED: frozenset({JobStatus.QUEUED}),
    JobStatus.SUCCESS: frozenset(),
    JobStatus.CANCELLED: frozenset(),
}


class StateMachineError(Exception):
    """Base error for state machine violations."""


class InvalidTransitionError(StateMachineError):
    """Raised when a job state transition violates anti-double-post rules."""


class DuplicateJobError(StateMachineError):
    """Raised when an equivalent publish job already exists and is not failed/cancelled."""

    def __init__(
        self,
        *,
        existing_job_id: str,
        existing_status: str,
        idempotency_key: str,
    ) -> None:
        self.existing_job_id = existing_job_id
        self.existing_status = existing_status
        self.idempotency_key = idempotency_key
        super().__init__(
            f"Duplicate publish job blocked by idempotency key {idempotency_key}: "
            f"existing job {existing_job_id} is '{existing_status}'"
        )


class NotFoundError(Exception):
    """Raised when a requested resource does not exist."""


def validate_transition(
    current: JobStatus,
    target: JobStatus,
    *,
    manual_resolution: bool = False,
    allow_retry: bool = False,
    clicked_publish: bool = False,
) -> None:
    """Validate whether moving a job from current to target is permitted."""
    allowed = ALLOWED_TRANSITIONS[current]
    if target not in allowed:
        raise InvalidTransitionError(
            f"Transition '{current.value}' -> '{target.value}' is not allowed"
        )

    if current is JobStatus.UNKNOWN and not manual_resolution:
        raise InvalidTransitionError(
            "unknown jobs can only be resolved manually to success or failed"
        )

    if current is JobStatus.FAILED and target is JobStatus.QUEUED and not allow_retry:
        raise InvalidTransitionError("failed jobs require explicit retry")

    if (
        current in (JobStatus.RUNNING, JobStatus.WAITING_HUMAN)
        and target in (JobStatus.FAILED, JobStatus.CANCELLED)
        and clicked_publish
    ):
        raise InvalidTransitionError(
            "job already passed commit point; cannot mark failed or cancelled — must resolve as unknown"
        )


def canonical_payload_hash(payload: dict[str, Any]) -> str:
    """Compute a deterministic SHA-256 hex digest of a JSON payload dict."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def compute_idempotency_key(
    video_sha256: str,
    account_id: str,
    platform: str,
    payload: dict[str, Any],
) -> str:
    """Compute sha256(video_sha256 + account_id + platform + canonical_payload_hash)."""
    payload_hash = canonical_payload_hash(payload)
    material = f"{video_sha256}:{account_id}:{platform}:{payload_hash}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()
