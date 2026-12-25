"""Runner module: events."""
from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, TextIO
from urllib.parse import parse_qs, urlsplit

from sadou.browser import (
    NON_BROWSER_PROFILE_PLATFORMS,
    ProfileLockError,
    acquire_profile_lock,
    build_desktop_chrome_user_agent,
    build_lean_chrome_args,
    cleanup_ephemeral_chrome_cache_dir,
    create_ephemeral_chrome_cache_dir,
    merge_chrome_args,
    parse_proxy_url,
    prune_browser_profile_caches,
    resolve_headless_browser_executable,
    should_enable_chromium_sandbox,
    windows_no_window_flags,
)
from sadou.config import configure_utf8_stdio
from sadou.logging_store import parse_upstream_log_line, redact_secrets, strip_ansi
from sadou.platforms import list_platform_specs
from sadou.protocol import (
    RunnerEvent,
    RunnerRequest,
    make_commit_point_event,
    make_error_event,
    make_log_event,
    make_progress_event,
    make_receipt_event,
    make_waiting_human_event,
    parse_runner_event,
)
from sadou.upstream_bridge import (
    ENGINE_SUPPORTED_PLATFORMS,
    SAU_EVENT_PREFIX,
    VENDORED_SAU_CLI,
    VENDORED_SAU_DIR,
    account_credential_path,
    build_upstream_command,
    check_engine_dependencies,
    extract_work_url,
    is_vendored_engine_available,
    parse_result_json,
    resolve_upstream_sau_executable,
)


def _stream_upstream_command(req: RunnerRequest, *, allow_fallback_commit: bool = True) -> int:
    from sadou.runner.engine_exec import _stream_upstream_command as _impl

    return _impl(req, allow_fallback_commit=allow_fallback_commit)

PLATFORM_LOGIN_URLS: dict[str, str] = {s.key: s.login_url for s in list_platform_specs()}

_FALLBACK_COMMIT_MARKERS: tuple[str, ...] = (
    "点击发布",
    "提交发布",
    "已点击发布",
    "正在提交",
    "published:",
    "submitted:",
)

_STRUCTURED_COMMIT_PUBLISH_TARGETS: frozenset[tuple[str, str]] = frozenset(
    {
        ("iqiyi", "publish_video"),
        ("baijiahao", "publish_video"),
        ("tiktok", "publish_video"),
        ("tiktok", "publish_note"),
        ("douyin", "publish_video"),
        ("douyin", "publish_note"),
        ("kuaishou", "publish_video"),
        ("xiaohongshu", "publish_video"),
        ("xiaohongshu", "publish_note"),
        ("toutiao", "publish_video"),
        ("toutiao", "publish_note"),
        ("toutiao", "publish_article"),
        ("weibo", "publish_video"),
        ("weibo", "publish_note"),
        ("zhihu", "publish_video"),
        ("zhihu", "publish_article"),
        ("xueqiu", "publish_article"),
        ("hupu", "publish_video"),
        ("x", "publish_video"),
        ("x", "publish_note"),
        ("xiaoyuzhou", "publish_audio"),
        ("bilibili", "publish_video"),
        ("tencent", "publish_video"),
        ("youtube", "publish_video"),
        ("instagram", "publish_video"),
        ("instagram", "publish_note"),
    }
)

_EXCEPTION_LINE_PREFIXES: tuple[str, ...] = (
    "traceback",
    'file "',
    "raise ",
)

_EXCEPTION_OR_NEGATION_TERMS: tuple[str, ...] = (
    "valueerror:",
    "runtimeerror:",
    "timeouterror:",
    "assertionerror:",
    "exception:",
    "error:",
    "点击发布前",
    "发布前中止",
    "发布前停止",
    "发布前校验",
    "发布前拦截",
    "未点击",
    "未能点击",
    "拒绝",
    "中止",
    "已取消",
    "跳过",
    "失败",
    "超时",
    "before commit",
    "aborted",
    "refusing",
    "not clicked",
    "failed",
)


def _is_exception_or_negation_line(raw_line: str, log_level: str = "info") -> bool:
    if (log_level or "").strip().lower() in {"error", "warning"}:
        return True
    low = strip_ansi(raw_line or "").strip().lower()
    if not low:
        return False
    if low.startswith(_EXCEPTION_LINE_PREFIXES):
        return True
    return any(term in low for term in _EXCEPTION_OR_NEGATION_TERMS)


def _should_emit_fallback_commit(raw_line: str, log_level: str, log_message: str) -> bool:
    if _is_exception_or_negation_line(raw_line, log_level) or _is_exception_or_negation_line(
        log_message, log_level
    ):
        return False
    raw_low = strip_ansi(raw_line or "").strip().lower()
    msg_low = strip_ansi(log_message or "").strip().lower()
    return any(marker in raw_low or marker in msg_low for marker in _FALLBACK_COMMIT_MARKERS)


_protocol_stdout_override: TextIO | None = None


def set_protocol_stdout(stream: TextIO | None) -> TextIO | None:
    """Pin the real JSONL protocol stdout while sys.stdout is temporarily redirected."""
    global _protocol_stdout_override
    prev = _protocol_stdout_override
    _protocol_stdout_override = stream
    return prev


def _emit(event: RunnerEvent, stream: TextIO | None = None) -> None:
    target = stream if stream is not None else (_protocol_stdout_override or sys.stdout)
    target.write(event.to_jsonl() + "\n")
    target.flush()


def _chmod_private(path: Path) -> None:
    if os.name != "nt" and path.exists():
        try:
            os.chmod(path, 0o700 if path.is_dir() else 0o600)
        except OSError:
            pass


def _dry_run_work_id(req: RunnerRequest) -> str:
    seed = f"{req.job_id}:{req.platform}:{req.content_type}:{req.title}:{req.video_path or ''}:{len(req.media_paths)}:{len(req.content_body)}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:10]
    return f"dryrun_{req.platform}_{digest}"


def _run_dry_publish(req: RunnerRequest) -> int:
    profile = Path(req.profile_dir)
    if not profile.exists():
        _emit(make_error_event("user_input", f"Profile directory does not exist: {profile}"))
        return 1

    ct_label = {"video": "视频", "image_note": "图文", "article": "文章", "audio": "音频"}.get(
        req.content_type, req.content_type
    )
    if req.content_type == "video" and req.video_path:
        video = Path(req.video_path)
        if not video.exists():
            _emit(make_error_event("user_input", f"Video file not found: {video}"))
            return 1
    elif req.content_type == "audio":
        audio_raw = req.audio_path or req.video_path
        if audio_raw and not Path(audio_raw).exists():
            _emit(make_error_event("user_input", f"Audio file not found: {audio_raw}"))
            return 1
    elif req.content_type == "image_note":
        for img_path in req.media_paths:
            if not Path(img_path).exists():
                _emit(make_error_event("user_input", f"Image file not found: {img_path}"))
                return 1
    elif req.content_type == "article" and not req.content_body.strip():
        _emit(make_error_event("user_input", "Article content body is empty"))
        return 1

    _emit(make_log_event(f"[dry_run] 初始化 {req.platform} {ct_label}任务：{req.title or '(无标题)'}"))
    if req.content_type == "image_note":
        _emit(make_log_event(f"[dry_run] 图文素材共 {len(req.media_paths)} 张图片"))
    elif req.content_type == "article":
        _emit(
            make_log_event(
                f"[dry_run] 文章主题 {req.article_theme} · 正文 {len(req.content_body)} 字符"
            )
        )
    _emit(make_progress_event(10, "preparing"))
    time.sleep(0.02)

    _emit(make_log_event(f"[dry_run] 使用隔离 Profile：{profile}"))
    _emit(make_progress_event(45, "uploading"))
    time.sleep(0.02)

    if req.ai_declaration:
        _emit(make_log_event("[dry_run] 已启用 AI 生成内容声明"))
    _emit(make_progress_event(80, "filling_metadata"))
    time.sleep(0.02)

    _emit(make_commit_point_event("[dry_run] 模拟即将点击发布按钮"))
    _emit(make_progress_event(100, "verifying"))
    work_id = _dry_run_work_id(req)
    _emit(
        make_receipt_event(
            status="success",
            work_id=work_id,
            work_url=f"https://dry-run.sadou.local/{req.platform}/{work_id}",
            message=f"[dry_run] {ct_label}模拟投稿成功，未向平台发送真实请求",
        )
    )
    return 0


def _validate_local_credential_file(platform: str, state_file: Path) -> tuple[bool, str]:
    if not state_file.is_file() or state_file.stat().st_size == 0:
        return False, f"未发现有效的登录态文件 ({state_file.name})，请先扫码登录"
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False, "登录态文件损坏，请重新扫码登录"
    if not isinstance(data, dict):
        return False, "登录态文件格式异常，请重新扫码登录"
    if platform.strip().lower() == "bilibili":
        has_bili = bool(data.get("token_info") or data.get("cookie_info") or data.get("cookies"))
        if not has_bili:
            return False, "B 站 biliup 凭证无效或为空，请重新扫码登录"
        return True, "local_ok"
    if platform.strip().lower() == "x":
        has_oauth2 = bool(str(data.get("oauth2_access_token") or "").strip()) or (
            bool(str(data.get("oauth2_refresh_token") or "").strip())
            and bool(str(data.get("oauth2_client_id") or "").strip())
        )
        if not has_oauth2:
            return False, "尚未完成 X OAuth 2.0 授权，请在「账号管理」配置 Client ID 并完成一键授权"
        return True, "local_ok"
    if not data.get("cookies"):
        return False, "登录态中不含有效 Cookie，请重新扫码登录"
    return True, "local_ok"


def _validate_official_api_credential(platform: str, profile: Path) -> tuple[bool, Path | None]:
    plat = platform.strip().lower()
    if plat == "youtube":
        api_path = profile / "youtube_api_credentials.json"
        if api_path.is_file() and api_path.stat().st_size > 0:
            try:
                data = json.loads(api_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return False, None
            if isinstance(data, dict) and (
                str(data.get("access_token") or "").strip()
                or (
                    str(data.get("refresh_token") or "").strip()
                    and str(data.get("client_id") or "").strip()
                    and str(data.get("client_secret") or "").strip()
                )
            ):
                return True, api_path
        return False, None
    if plat == "threads":
        api_path = profile / "threads_api_credentials.json"
        if api_path.is_file() and api_path.stat().st_size > 0:
            try:
                data = json.loads(api_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return False, None
            if isinstance(data, dict) and str(data.get("access_token") or "").strip():
                return True, api_path
        return False, None
    return False, None


def _run_check_account(req: RunnerRequest) -> int:
    platform = req.platform.strip().lower()
    profile = Path(req.profile_dir)
    api_ok, api_path = _validate_official_api_credential(platform, profile)
    if api_ok and api_path is not None:
        state_file = api_path
        _emit(make_log_event(f"检测到官方 API 凭据：{state_file}"))
    else:
        state_file = account_credential_path(platform, profile)
        _emit(make_log_event(f"检测账号登录态：{state_file}"))
        ok, reason = _validate_local_credential_file(platform, state_file)
        if not ok:
            _emit(make_error_event("auth_required", reason, retryable=False))
            return 1

    if req.verify_online and platform in ENGINE_SUPPORTED_PLATFORMS:
        _emit(make_log_event(f"正在向 {platform} 发起在线登录态校验..."))
        rc = _stream_upstream_command(req, allow_fallback_commit=False)
        if rc != 0:
            return rc
        return 0

    mtime = datetime.fromtimestamp(state_file.stat().st_mtime, tz=timezone.utc).isoformat()
    _emit(
        make_receipt_event(
            status="success",
            message=f"本地登录态存在（最后更新：{mtime}）",
        )
    )
    return 0


def _ensure_engine_ready(req: RunnerRequest) -> tuple[bool, list[str] | None]:
    platform = req.platform.strip().lower()
    if platform not in ENGINE_SUPPORTED_PLATFORMS:
        _emit(
            make_error_event(
                "user_input",
                f"平台「{platform}」暂未接入真实发布引擎，当前仅支持模拟投稿（dry_run）",
                retryable=False,
            )
        )
        return False, None
    sau_bin = resolve_upstream_sau_executable()
    if sau_bin is None:
        _emit(
            make_error_event(
                "engine_bug",
                "当前环境尚未检测到内置或外部发布引擎（sau）。"
                "请使用完整安装包，或设置环境变量 SAU_UPSTREAM_BIN 后重试。",
                retryable=False,
            )
        )
        return False, None
    if is_vendored_engine_available() and str(VENDORED_SAU_DIR / "sau_cli.py") in " ".join(sau_bin):
        deps = check_engine_dependencies()
        if not deps["ok"]:
            missing_str = ", ".join(deps["missing"])
            _emit(
                make_error_event(
                    "engine_bug",
                    f"内置发布引擎组件不完整（缺少：{missing_str}）。请重新下载或更新「撒豆自动投稿」完整安装包。",
                    retryable=False,
                )
            )
            return False, None
    return True, sau_bin

