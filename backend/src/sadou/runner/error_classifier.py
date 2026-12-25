"""Runner module: error_classifier."""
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
from sadou.runner.events import _is_exception_or_negation_line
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

_UPLOAD_PCT_RE = re.compile(r"(\d{1,3})\s*%")

def _is_playwright_call_log_noise(line: str) -> bool:
    stripped = line.strip().lower()
    if not stripped:
        return True
    if stripped == "call log:":
        return True
    if stripped.startswith(
        (
            "- waiting ",
            "- retrying ",
            "- scrolling ",
            "- done scrolling",
            "- attempting ",
            "- element is ",
            "- locator resolved to ",
            "- navigating to ",
            "- waiting for ",
        )
    ):
        return True
    return False


def _pick_error_summary_line(lines: list[str], exit_code: int) -> str:
    if not lines:
        return f"执行引擎返回非零退出码 {exit_code}"
    window = lines[-50:]
    intercept_line: str | None = None
    for line in window:
        if "intercepts pointer events" in line.lower():
            intercept_line = line.strip()
            break

    exc_markers = (
        "timeouterror:",
        "error:",
        "exception:",
    )
    markers = (
        "error:",
        "exception:",
        "timeout",
        "intercepts pointer events",
        "失败",
        "超时",
        "失效",
        "过期",
        "未登录",
        "风控",
        "验证码",
        "refused",
        "denied",
        "not found",
        "missing",
    )
    exc_line: str | None = None
    for line in reversed(window):
        low = line.lower()
        if any(m in low for m in exc_markers):
            exc_line = line.strip()
            break
    if intercept_line:
        if exc_line and exc_line != intercept_line:
            return f"{exc_line} | {intercept_line}"[:300]
        return intercept_line[:300]
    for line in reversed(window):
        low = line.lower()
        if any(m in low for m in markers):
            return line.strip()[:300]
    for line in reversed(window):
        if not _is_playwright_call_log_noise(line):
            return line.strip()[:300]
    return lines[-1][:300]


def _classify_upstream_error(lines: list[str], exit_code: int) -> tuple[str, str]:
    """Map upstream CLI failure output to accurate responsibility ErrorCode."""
    clean_lines = [strip_ansi(ln) for ln in lines]
    tail_lines = clean_lines[-40:]
    # Exclude normal INFO/SUCCESS/DEBUG log lines (e.g. "SUCCESS: 🥳 cookie 有效") so
    # harmless mentions of "cookie" never trigger false auth_required quarantine.
    error_lines = [
        ln
        for ln in tail_lines
        if "| success:" not in ln.lower()
        and "| info:" not in ln.lower()
        and "| debug:" not in ln.lower()
    ]
    if not error_lines:
        error_lines = clean_lines[-15:]
    joined = "\n".join(error_lines)
    lower = joined.lower()
    tail_msg = _pick_error_summary_line(clean_lines, exit_code)
    tail_lower = tail_msg.lower()

    if "modulenotfounderror" in lower or "importerror" in lower:
        return "engine_bug", f"发布引擎依赖缺失：{tail_msg}"
    if "executable doesn't exist" in lower or "browsertype.launch" in lower:
        return (
            "engine_bug",
            f"启动本机浏览器失败（未找到可执行文件，请确认已安装 Chrome/Edge/Brave）：{tail_msg}",
        )
    user_input_markers = (
        "valueerror:",
        "typeerror:",
        "unrecognized arguments",
        "the following arguments are required",
        "invalid choice",
        "file not found",
        "no such file",
        "不能为空",
        "必填",
        "定时发布时间必须",
        "必须大于当前时间",
        "必须晚于当前时间",
        "至少需提前",
        "仅支持未来",
        "不支持的",
        "超出上限",
    )
    if any(k in tail_lower for k in user_input_markers) or any(k in lower for k in user_input_markers):
        return "user_input", tail_msg
    if any(
        k in lower
        for k in ("captcha", "滑块", "验证码", "风控", "频率", "restricted", "challenge")
    ):
        return "platform_risk", tail_msg
    if any(
        k in lower
        for k in (
            "与账号绑定",
            "账号不一致",
            "绑定平台 uid",
            "绑定专页",
            "uid mismatch",
            "account mismatch",
            "cookie is missing",
            "cookie expired",
            "cookie invalid",
            "cookie 失效",
            "cookie 已失效",
            "cookie已过期",
            "cookie文件不存在",
            "未登录",
            "登录态失效",
            "登录已过期",
            "登录态已过期",
            "重新登录",
            "login first",
            "auth_required",
            "401 unauthorized",
            "session expired",
        )
    ):
        return "auth_required", tail_msg
    if any(
        k in lower
        for k in (
            "timeout",
            "timed out",
            "err_connection",
            "err_proxy",
            "proxyerror",
            "econnrefused",
            "network",
            "connection reset",
        )
    ):
        return "network", tail_msg
    return "engine_bug", tail_msg


def _infer_progress_from_log_line(line: str, current_pct: int) -> tuple[int, str, str] | None:
    """Infer monotonic progress milestones and upload percentage from upstream stdout lines."""
    clean = strip_ansi(line).strip()
    if not clean:
        return None
    if _is_exception_or_negation_line(clean):
        return None
    low = clean.lower()
    if any(k in low for k in ("上传进度", "上传中", "upload", "uploading")):
        m = _UPLOAD_PCT_RE.search(clean)
        if m:
            raw_pct = int(m.group(1))
            if 0 <= raw_pct <= 100:
                mapped = 30 + int(raw_pct * 42 / 100)
                return max(current_pct, mapped), "uploading_video", f"正在上传素材（{raw_pct}%）"

    milestones: tuple[tuple[tuple[str, ...], int, str, str], ...] = (
        (("发布成功", "submitted", "published"), 96, "verifying", "发布已提交，核验结果"),
        (("即将点击", "点击发布", "冲刺发布"), 92, "submitting", "正在提交发布"),
        (("定时发布", "设置定时"), 86, "setting_schedule", "正在设置定时发布时间"),
        (("填描述", "填标题", "话题", "封面", "合集", "作者声明", "ai生成"), 80, "filling_metadata", "正在填写标题/标签/封面/声明"),
        (("已经传完", "上传完成", "upload complete", "视频上传成功"), 72, "upload_complete", "素材上传完成"),
        (("正在努力上传", "上传中"), min(68, max(38, current_pct + 4)), "uploading_video", "正在上传素材..."),
        (("上传主页", "打开发布页", "开始搬运", "上传视频", "上传图片"), 30, "opening_editor", "已打开发布页，准备上传素材"),
        (("cookie 有效", "登录态有效", "验证通过"), 22, "auth_verified", "登录态校验通过"),
    )
    for keys, pct, phase, msg in milestones:
        if any(k in low for k in keys):
            if pct > current_pct:
                return pct, phase, msg
            return None
    return None

