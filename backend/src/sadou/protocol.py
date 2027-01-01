"""JSON Lines protocol models for short-lived sau_runner.py subprocesses."""

from __future__ import annotations

import json
from typing import Any, Literal

from pydantic import BaseModel, Field

RunnerAction = Literal[
    "publish_video",
    "publish_note",
    "publish_article",
    "publish_audio",
    "verify_work",
    "publish_draft",
    "delete_work",
    "login_account",
    "check_account",
    "verify_clean_login",
    "seed_browser_profile",
    "open_browser",
]


class RunnerRequest(BaseModel):
    """Single-line JSON request piped to sau_runner.py via stdin."""

    action: RunnerAction = "publish_video"
    job_id: str = "job_local"
    account_id: str = ""
    platform: str
    profile_dir: str
    chrome_executable: str | None = None
    headless_chrome_executable: str | None = None
    proxy_url: str | None = None
    enable_stealth_js: bool = False  # Opt-in only per upstream PR #323/#326
    content_type: Literal["video", "image_note", "article", "audio"] = "video"
    video_path: str | None = None
    audio_path: str | None = None
    media_paths: list[str] = Field(default_factory=list)
    content_body: str = ""
    article_theme: str = "modern"
    article_assets: list[str] = Field(default_factory=list)
    cover_path: str | None = None
    cover_landscape_path: str | None = None
    cover_portrait_path: str | None = None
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
    schedule_strategy: Literal["platform", "local"] | None = None
    # 最后那一下发布由谁点："manual" 只填好等用户点，"auto" 由软件点。
    commit_mode: Literal["manual", "auto"] = "auto"
    control_path: str | None = None  # 桌面端写入“窗口放到最前面 / 确认发布”的控制文件
    manual_wait_seconds: int = Field(default=7200, ge=1, le=24 * 3600)
    quiet_window: bool = False  # 窗口照常打开，但收到后面；要用户处理验证时再放到最前面
    human_input: bool = False  # 填写放慢：打字停顿、鼠标移动过程
    scheduled_at: str | None = None
    work_id: str | None = None
    work_url: str | None = None
    verify_online: bool = False
    result_json_path: str | None = None
    headless: bool = True
    permanent: bool = False
    dry_run: bool = False
    expected_platform_uid: str | None = None
    target_url: str | None = None
    login_mode: Literal["standard", "clean_native", "in_app_qr", "terminal_fallback"] | None = None
    force_resync: bool = False
    timeout_seconds: int = Field(default=600, ge=5, le=3600)


class RunnerEvent(BaseModel):
    """Structured single-line JSON event emitted by sau_runner.py on stdout."""

    event: Literal["log", "progress", "waiting_human", "commit_point", "receipt", "error"]
    level: str | None = None
    message: str | None = None
    percent: int | None = None
    phase: str | None = None
    reason: str | None = None
    qr_data_url: str | None = None
    status: str | None = None
    work_id: str | None = None
    work_url: str | None = None
    code: str | None = None
    retryable: bool | None = None

    def to_jsonl(self) -> str:
        return json.dumps(self.model_dump(exclude_none=True), ensure_ascii=False)


_MAX_QR_RAW_BYTES = 256 * 1024
_MAX_QR_B64_CHARS = ((_MAX_QR_RAW_BYTES + 2) // 3) * 4


def _validate_qr_data_url(data_url: str | None) -> str | None:
    if data_url is None:
        return None
    if data_url == "":
        return ""
    if not data_url.startswith("data:image/") or "," not in data_url:
        return None
    header, b64_part = data_url.split(",", 1)
    if ";base64" not in header:
        return None
    compact = "".join(b64_part.split())
    if not compact or len(compact) > _MAX_QR_B64_CHARS:
        return None
    padding = 2 if compact.endswith("==") else (1 if compact.endswith("=") else 0)
    exact_raw = (len(compact) * 3) // 4 - padding
    if exact_raw <= 0 or exact_raw > _MAX_QR_RAW_BYTES:
        return None
    import base64

    try:
        decoded = base64.b64decode(compact, validate=True)
    except Exception:
        return None
    if not decoded or len(decoded) > _MAX_QR_RAW_BYTES:
        return None
    return data_url


def parse_runner_event(line: str) -> RunnerEvent | None:
    """Parse one stdout line from sau_runner.py; return None for blank/non-JSON lines."""
    stripped = line.strip()
    if not stripped or not stripped.startswith("{"):
        return None
    try:
        payload: Any = json.loads(stripped)
        if not isinstance(payload, dict) or "event" not in payload:
            return None
        evt = RunnerEvent.model_validate(payload)
        if evt.qr_data_url is not None:
            evt.qr_data_url = _validate_qr_data_url(evt.qr_data_url)
        return evt
    except Exception:
        return None


def make_log_event(message: str, level: str = "info") -> RunnerEvent:
    return RunnerEvent(event="log", level=level, message=message)


def make_progress_event(percent: int, phase: str, message: str | None = None) -> RunnerEvent:
    return RunnerEvent(event="progress", percent=max(0, min(100, percent)), phase=phase, message=message)


def make_waiting_human_event(
    reason: str,
    message: str,
    *,
    qr_data_url: str | None = None,
) -> RunnerEvent:
    return RunnerEvent(
        event="waiting_human",
        reason=reason,
        message=message,
        qr_data_url=qr_data_url,
    )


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
