"""JSON Lines protocol models for short-lived sau_runner.py subprocesses."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field

RunnerAction = Literal[
    "publish_video",
    "publish_note",
    "publish_article",
    "verify_work",
    "publish_draft",
    "delete_work",
    "login_account",
    "check_account",
]


class RunnerRequest(BaseModel):
    """Single-line JSON request piped to sau_runner.py via stdin."""

    action: RunnerAction = "publish_video"
    job_id: str = "job_local"
    account_id: str = ""
    platform: str
    profile_dir: str
    chrome_executable: str | None = None
    proxy_url: str | None = None
    enable_stealth_js: bool = False  # Opt-in only per upstream PR #323/#326
    content_type: Literal["video", "image_note", "article"] = "video"
    video_path: str | None = None
    media_paths: list[str] = Field(default_factory=list)
    content_body: str = ""
    article_theme: str = "modern"
    article_assets: list[str] = Field(default_factory=list)
    cover_path: str | None = None
    cover_index: int | None = None
    title: str = ""
    short_title: str | None = None  # Optional Channels short title (PR #292)
    description: str = ""
    digest: str | None = None
    author: str | None = None
    category: str | None = None
    originality: str | None = None  # "original" | "repost" | None
    tags: list[str] = Field(default_factory=list)
    ai_declaration: bool = False
    repost_source: str | None = None  # Opt-in repost source only (PR #318)
    paid_promotion: bool = False  # YouTube paid promotion flag (PR #309)
    channel_name: str | None = None  # YouTube Brand Channel selector (PR #309)
    creation_statement: str | None = None  # Explicit self-declaration
    save_draft: bool = False
    publish_mode: Literal["automatic", "scheduled", "manual"] = "automatic"
    scheduled_at: str | None = None
    work_id: str | None = None
    work_url: str | None = None
    permanent: bool = False
    dry_run: bool = False
    timeout_seconds: int = Field(default=600, ge=5, le=3600)


class RunnerEvent(BaseModel):
    """Structured single-line JSON event emitted by sau_runner.py on stdout."""

    event: Literal["log", "progress", "waiting_human", "commit_point", "receipt", "error"]
    level: str | None = None
    message: str | None = None
    percent: int | None = None
    phase: str | None = None
    reason: str | None = None
    status: str | None = None
    work_id: str | None = None
    work_url: str | None = None
    code: str | None = None
    retryable: bool | None = None

    def to_jsonl(self) -> str:
        return json.dumps(self.model_dump(exclude_none=True), ensure_ascii=False)


def parse_runner_event(line: str) -> RunnerEvent | None:
    """Parse one stdout line from sau_runner.py; return None for blank/non-JSON lines."""
    stripped = line.strip()
    if not stripped or not stripped.startswith("{"):
        return None
    try:
        payload: Any = json.loads(stripped)
        if not isinstance(payload, dict) or "event" not in payload:
            return None
        return RunnerEvent.model_validate(payload)
    except Exception:
        return None


def make_log_event(message: str, level: str = "info") -> RunnerEvent:
    return RunnerEvent(event="log", level=level, message=message)


def make_progress_event(percent: int, phase: str) -> RunnerEvent:
    return RunnerEvent(event="progress", percent=max(0, min(100, percent)), phase=phase)


def make_waiting_human_event(reason: str, message: str) -> RunnerEvent:
    return RunnerEvent(event="waiting_human", reason=reason, message=message)


def make_commit_point_event(message: str = "即将点击发布按钮") -> RunnerEvent:
    return RunnerEvent(event="commit_point", message=message)


def make_receipt_event(
    status: str = "success",
    *,
    work_id: str | None = None,
    work_url: str | None = None,
    message: str | None = None,
) -> RunnerEvent:
    return RunnerEvent(
        event="receipt",
        status=status,
        work_id=work_id,
        work_url=work_url,
        message=message,
    )


def make_error_event(
    code: str,
    message: str,
    *,
    retryable: bool = False,
) -> RunnerEvent:
    return RunnerEvent(event="error", code=code, message=message, retryable=retryable)
