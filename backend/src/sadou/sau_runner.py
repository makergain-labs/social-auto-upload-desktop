"""Short-lived subprocess executor implementing the JSON Lines protocol.

Reads a single JSON RunnerRequest from stdin and emits strictly one JSON event
per line on stdout. Diagnostics are written exclusively to stderr.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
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
    VENDORED_SAU_DIR,
    account_credential_path,
    build_upstream_command,
    check_engine_dependencies,
    extract_work_url,
    is_vendored_engine_available,
    parse_result_json,
    resolve_upstream_sau_executable,
)

PLATFORM_LOGIN_URLS: dict[str, str] = {
    "douyin": "https://creator.douyin.com/",
    "bilibili": "https://passport.bilibili.com/login",
    "xiaohongshu": "https://creator.xiaohongshu.com/login",
    "tencent": "https://channels.weixin.qq.com/",
    "kuaishou": "https://cp.kuaishou.com/",
    "baijiahao": "https://baijiahao.baidu.com/",
    "toutiao": "https://mp.toutiao.com/",
    "wechat": "https://mp.weixin.qq.com/",
    "weibo": "https://weibo.com/login.php",
    "dayu": "https://mp.dayu.com/",
    "zhihu": "https://www.zhihu.com/signin",
    "alipay": "https://c.alipay.com/",
    "hupu": "https://my.hupu.com/",
    "xueqiu": "https://xueqiu.com/",
    "tiktok": "https://www.tiktok.com/login",
    "youtube": "https://accounts.google.com/",
    "instagram": "https://www.instagram.com/accounts/login/",
    "facebook": "https://www.facebook.com/login",
    "facebook-page": "https://business.facebook.com/",
    "x": "https://x.com/i/flow/login",
    "threads": "https://www.threads.net/login",
    "iqiyi": "https://creator.iqiyi.com/",
    "xiaoyuzhou": "https://podcaster.xiaoyuzhoufm.com/podcast",
}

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


def _emit(event: RunnerEvent, stream: TextIO | None = None) -> None:
    target = sys.stdout if stream is None else stream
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


def _open_file_preview(path: Path) -> None:
    try:
        if sys.platform == "darwin":
            subprocess.Popen(["open", str(path)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        elif os.name == "nt":
            os.startfile(str(path))  # type: ignore[attr-defined]
    except OSError:
        pass


def _is_valid_png_bytes(raw_qr: bytes) -> bool:
    """Validate PNG signature, chunk lengths, CRC32s, and required IHDR/IDAT/IEND chunks."""
    if (
        len(raw_qr) <= 33
        or not raw_qr.startswith(b"\x89PNG\r\n\x1a\n")
        or not raw_qr.endswith(b"IEND\xaeB`\x82")
    ):
        return False
    import struct
    import zlib

    pos = 8
    saw_ihdr = False
    saw_idat = False
    saw_iend = False
    while pos + 8 <= len(raw_qr):
        length = struct.unpack(">I", raw_qr[pos : pos + 4])[0]
        ctype = raw_qr[pos + 4 : pos + 8]
        data_start = pos + 8
        data_end = data_start + length
        crc_end = data_end + 4
        if crc_end > len(raw_qr):
            return False
        expected_crc = struct.unpack(">I", raw_qr[data_end:crc_end])[0]
        actual_crc = zlib.crc32(ctype + raw_qr[data_start:data_end]) & 0xFFFFFFFF
        if expected_crc != actual_crc:
            return False
        if pos == 8:
            if ctype != b"IHDR" or length != 13:
                return False
            saw_ihdr = True
        elif ctype == b"IDAT" and length > 0:
            saw_idat = True
        elif ctype == b"IEND":
            saw_iend = (length == 0 and crc_end == len(raw_qr))
            break
        pos = crc_end
    return saw_ihdr and saw_idat and saw_iend


def _build_bilibili_env_and_proxy(proxy_url: str | None) -> tuple[dict[str, str], str | None]:
    """Return a clean env dict with proxy keys stripped and validated optional proxy."""
    bili_env = dict(os.environ)
    _proxy_keys = {
        "SAU_PROXY_URL",
        "YT_PROXY",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    }
    for env_key in list(bili_env.keys()):
        if env_key in _proxy_keys or (env_key.startswith("SAU_") and env_key.endswith("_PROXY")):
            bili_env.pop(env_key, None)
    clean_proxy: str | None = None
    if proxy_url:
        proxy_cfg = parse_proxy_url(proxy_url, allow_auth=True)
        if proxy_cfg is not None:
            clean_proxy = proxy_url.strip()
            bili_env["HTTP_PROXY"] = clean_proxy
            bili_env["HTTPS_PROXY"] = clean_proxy
            bili_env["http_proxy"] = clean_proxy
            bili_env["https_proxy"] = clean_proxy
    return bili_env, clean_proxy


def _commit_bilibili_credentials(
    temp_cred: Path,
    cred_file: Path,
    proxy_url: str | None,
    *,
    is_cancelled: Callable[[], bool],
    deadline: float,
) -> bool:
    """Atomically replace biliup_cookies.json and refresh best-effort identity snapshot."""
    tmp_commit = cred_file.with_name(f".biliup_cookies.{os.getpid()}.tmp")
    try:
        shutil.copy2(str(temp_cred), str(tmp_commit))
        _chmod_private(tmp_commit)
        if is_cancelled() or time.monotonic() >= deadline:
            return False
        tmp_commit.replace(cred_file)
    finally:
        if tmp_commit.exists():
            try:
                tmp_commit.unlink()
            except OSError:
                pass
    try:
        from sadou.vendor.upstream_sau.utils.account_identity import (
            fetch_and_write_bilibili_identity,
        )

        fetched = fetch_and_write_bilibili_identity(cred_file, proxy_url=proxy_url)
        if not fetched:
            _emit(make_log_event("获取 B 站昵称/头像未成功，将在下次检测时重试", level="warning"))
    except Exception as exc:
        _emit(make_log_event(f"获取 B 站昵称/头像异常，将在下次检测时重试：{exc}", level="warning"))
    return True


def _run_bilibili_in_app_qr_login(req: RunnerRequest) -> int:
    """Run Bilibili TV QR code login in-app and verify/commit via biliup renew."""
    from sadou.bilibili_qr_login import (
        build_biliup_cookie_payload,
        create_http_session,
        poll_tv_qrcode,
        request_tv_qrcode,
    )

    profile = Path(req.profile_dir).expanduser().resolve()
    profile.mkdir(parents=True, exist_ok=True)
    cred_file = account_credential_path("bilibili", profile)

    os.environ["SAU_UPSTREAM_DATA_DIR"] = str(profile.parent.parent / "engine-runtime")
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    try:
        from uploader.bilibili_uploader.runtime import ensure_biliup_binary, run_biliup_command
    except Exception as exc:
        _emit(make_error_event("engine_bug", f"无法加载 biliup 运行时：{exc}", retryable=False))
        return 1

    _emit(make_log_event("正在准备 B 站 biliup 组件..."))
    try:
        ensure_biliup_binary(force_check=False)
    except Exception as exc:
        _emit(make_error_event("network", f"下载或准备 biliup 失败：{exc}", retryable=False))
        return 1

    try:
        bili_env, clean_proxy = _build_bilibili_env_and_proxy(req.proxy_url)
    except ValueError as exc:
        _emit(make_error_event("user_input", f"B 站代理地址无效：{exc}", retryable=False))
        return 1

    try:
        lock_ctx = acquire_profile_lock(profile)
        lock_ctx.__enter__()
    except ProfileLockError as exc:
        _emit(make_error_event("platform_risk", f"该账号目录正被占用：{exc}"))
        return 1

    session_tmp = Path(tempfile.mkdtemp(prefix=".bili_login_", dir=str(profile)))
    if os.name != "nt":
        try:
            os.chmod(session_tmp, 0o700)
        except OSError:
            pass
    temp_cred = session_tmp / "biliup_cookies.json"
    cancelled = False
    prev_sigterm = None
    http_session = create_http_session(clean_proxy)

    def _handle_bili_sigterm(_signum: int, _frame: object) -> None:
        nonlocal cancelled
        cancelled = True

    if hasattr(signal, "SIGTERM"):
        try:
            prev_sigterm = signal.signal(signal.SIGTERM, _handle_bili_sigterm)
        except ValueError:
            prev_sigterm = None

    try:
        deadline = time.monotonic() + req.timeout_seconds
        req_timeout = max(3.0, min(15.0, deadline - time.monotonic()))
        try:
            qr = request_tv_qrcode(http_session, timeout=req_timeout)
        except Exception as exc:
            _emit(
                make_error_event(
                    "network",
                    f"获取 B 站登录二维码失败：{exc}。可重试或切换「备用终端登录」。",
                    retryable=True,
                )
            )
            return 1

        _emit(
            make_waiting_human_event(
                "qr_login",
                "B 站二维码已就绪，请使用 B 站 App 扫码确认",
                qr_data_url=qr.qr_data_url,
            )
        )

        scanned_announced = False
        consecutive_net_errors = 0
        last_poll_warn_at = 0.0

        while time.monotonic() < deadline and not cancelled:
            sleep_until = min(deadline, time.monotonic() + 2.0)
            while time.monotonic() < sleep_until and not cancelled:
                time.sleep(min(0.25, max(0.0, sleep_until - time.monotonic())))
            if cancelled or time.monotonic() >= deadline:
                break

            poll_timeout = max(3.0, min(15.0, deadline - time.monotonic()))
            result = poll_tv_qrcode(http_session, qr.auth_code, timeout=poll_timeout)
            if cancelled or time.monotonic() >= deadline:
                break

            if result.status == "waiting":
                consecutive_net_errors = 0
                continue

            if result.status == "scanned":
                consecutive_net_errors = 0
                if not scanned_announced:
                    scanned_announced = True
                    _emit(
                        make_waiting_human_event(
                            "qr_login",
                            "已扫码，请在 B 站 App 中点击「确认登录」",
                            qr_data_url=qr.qr_data_url,
                        )
                    )
                continue

            if result.status == "expired":
                consecutive_net_errors = 0
                _emit(make_log_event("B 站二维码已过期，正在自动刷新..."))
                refresh_timeout = max(3.0, min(15.0, deadline - time.monotonic()))
                try:
                    qr = request_tv_qrcode(http_session, timeout=refresh_timeout)
                except Exception as exc:
                    _emit(
                        make_error_event(
                            "network",
                            f"刷新 B 站二维码失败：{exc}。可重试或切换「备用终端登录」。",
                            retryable=True,
                        )
                    )
                    return 1
                scanned_announced = False
                _emit(
                    make_waiting_human_event(
                        "qr_login",
                        "B 站二维码已自动刷新，请使用 B 站 App 扫码确认",
                        qr_data_url=qr.qr_data_url,
                    )
                )
                continue

            if result.status == "error":
                if result.retryable:
                    consecutive_net_errors += 1
                    now_mono = time.monotonic()
                    if now_mono - last_poll_warn_at >= 10.0:
                        last_poll_warn_at = now_mono
                        _emit(
                            make_log_event(
                                f"B 站扫码状态轮询失败（{consecutive_net_errors}/5）：{result.message}",
                                level="warning",
                            )
                        )
                    if consecutive_net_errors >= 5:
                        _emit(
                            make_error_event(
                                "network",
                                f"B 站扫码状态轮询连续失败：{result.message}。请检查网络或切换「备用终端登录」。",
                                retryable=True,
                            )
                        )
                        return 1
                    continue
                _emit(
                    make_error_event(
                        "auth_required",
                        f"B 站扫码登录失败（code={result.code}）：{result.message or '接口返回异常'}。可尝试切换「备用终端登录」。",
                        retryable=False,
                    )
                )
                return 1

            if result.status == "success":
                try:
                    cookie_payload = build_biliup_cookie_payload(result.data or {})
                except ValueError as exc:
                    _emit(
                        make_error_event(
                            "auth_required",
                            f"B 站扫码返回凭证不完整：{exc}。请重试或改用「备用终端登录」。",
                            retryable=False,
                        )
                    )
                    return 1

                temp_cred.write_text(
                    json.dumps(cookie_payload, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                _chmod_private(temp_cred)

                renew_timeout = max(5.0, min(30.0, deadline - time.monotonic()))
                try:
                    renew = run_biliup_command(
                        ["-u", str(temp_cred), "renew"],
                        timeout=renew_timeout,
                        env=bili_env,
                    )
                except subprocess.TimeoutExpired:
                    _emit(
                        make_error_event(
                            "network",
                            "biliup renew 校验超时。请重试或改用「备用终端登录」。",
                            retryable=True,
                        )
                    )
                    return 1

                if cancelled or time.monotonic() >= deadline:
                    break

                if renew.returncode != 0:
                    renew_out = redact_secrets(
                        ((renew.stderr or "") + "\n" + (renew.stdout or "")).strip()
                    )[:500]
                    _emit(
                        make_error_event(
                            "auth_required",
                            f"B 站凭证校验未通过（rc={renew.returncode}）：{renew_out or '(无输出)'}。请重试或改用「备用终端登录」。",
                            retryable=False,
                        )
                    )
                    return 1

                if not _commit_bilibili_credentials(
                    temp_cred,
                    cred_file,
                    clean_proxy,
                    is_cancelled=lambda: cancelled,
                    deadline=deadline,
                ):
                    break
                _emit(make_receipt_event(status="success", message="B 站扫码登录成功，凭证已校验并保存"))
                return 0

        if cancelled:
            _emit(make_error_event("cancelled", "已取消 B 站登录", retryable=False))
            return 1
        _emit(make_error_event("auth_required", "等待 B 站扫码登录超时，请重试", retryable=False))
        return 1
    finally:
        if prev_sigterm is not None and hasattr(signal, "SIGTERM"):
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except ValueError:
                pass
        try:
            http_session.close()
        except Exception:
            pass
        shutil.rmtree(session_tmp, ignore_errors=True)
        lock_ctx.__exit__(None, None, None)


def _run_bilibili_terminal_login(req: RunnerRequest) -> int:
    """Launch biliup login in a visible terminal and verify via renew."""
    profile = Path(req.profile_dir).expanduser().resolve()
    profile.mkdir(parents=True, exist_ok=True)
    cred_file = account_credential_path("bilibili", profile)

    os.environ["SAU_UPSTREAM_DATA_DIR"] = str(profile.parent.parent / "engine-runtime")
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    try:
        from uploader.bilibili_uploader.runtime import ensure_biliup_binary, run_biliup_command
    except Exception as exc:
        _emit(make_error_event("engine_bug", f"无法加载 biliup 运行时：{exc}", retryable=False))
        return 1

    _emit(make_log_event("正在准备 B 站 biliup 登录组件..."))
    try:
        binary_path = ensure_biliup_binary(force_check=False)
    except Exception as exc:
        _emit(make_error_event("network", f"下载或准备 biliup 失败：{exc}", retryable=False))
        return 1

    try:
        bili_env, clean_proxy = _build_bilibili_env_and_proxy(req.proxy_url)
    except ValueError as exc:
        _emit(make_error_event("user_input", f"B 站代理地址无效：{exc}", retryable=False))
        return 1

    try:
        lock_ctx = acquire_profile_lock(profile)
        lock_ctx.__enter__()
    except ProfileLockError as exc:
        _emit(make_error_event("platform_risk", f"该账号目录正被占用：{exc}"))
        return 1

    session_tmp = Path(tempfile.mkdtemp(prefix=".bili_login_", dir=str(profile)))
    if os.name != "nt":
        try:
            os.chmod(session_tmp, 0o700)
        except OSError:
            pass
    temp_cred = session_tmp / "biliup_cookies.json"
    qr_file = session_tmp / "qrcode.png"
    pid_file = session_tmp / "biliup.pid"
    script_path: Path | None = None
    win_proc: subprocess.Popen[bytes] | None = None
    cancelled = False
    prev_sigterm = None

    def _kill_tracked_biliup() -> None:
        if os.name == "nt":
            if win_proc is not None and win_proc.poll() is None:
                try:
                    win_proc.terminate()
                    win_proc.wait(timeout=3)
                except Exception:
                    try:
                        win_proc.kill()
                    except Exception:
                        pass
            return
        if not pid_file.is_file():
            return
        try:
            raw_pid = pid_file.read_text(encoding="utf-8", errors="replace").strip()
            if not raw_pid.isdigit():
                return
            bpid = int(raw_pid)
            if bpid <= 0 or bpid == os.getpid():
                return
            os.kill(bpid, signal.SIGTERM)
            for _ in range(10):
                time.sleep(0.2)
                try:
                    os.kill(bpid, 0)
                except ProcessLookupError:
                    return
            os.kill(bpid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass

    def _handle_bili_sigterm(_signum: int, _frame: object) -> None:
        nonlocal cancelled
        cancelled = True

    if hasattr(signal, "SIGTERM"):
        try:
            prev_sigterm = signal.signal(signal.SIGTERM, _handle_bili_sigterm)
        except ValueError:
            prev_sigterm = None

    before_mtime = 0.0
    _emit(
        make_waiting_human_event(
            "qr_login",
            "已启动 B 站 biliup 登录终端，请使用 B 站 App 扫码确认（若未看到二维码请查看打开的图片）",
        )
    )

    try:
        if sys.platform == "darwin":
            script_path = session_tmp / ".biliup_login.command"
            proxy_exports = ""
            if clean_proxy:
                pq = shlex.quote(clean_proxy)
                proxy_exports = (
                    f"export HTTP_PROXY={pq} HTTPS_PROXY={pq} http_proxy={pq} https_proxy={pq}\n"
                )
            script_body = (
                "#!/bin/sh\n"
                f"cd {shlex.quote(str(session_tmp))} || exit 1\n"
                f"{proxy_exports}"
                f"echo $$ > {shlex.quote(str(pid_file))}\n"
                f"exec {shlex.quote(str(binary_path))} -u {shlex.quote(str(temp_cred))} login\n"
            )
            script_path.write_text(script_body, encoding="utf-8")
            os.chmod(script_path, 0o700)
            subprocess.Popen(["open", "-a", "Terminal", str(script_path)], env=bili_env)
        elif os.name == "nt":
            win_proc = subprocess.Popen(
                [str(binary_path), "-u", str(temp_cred), "login"],
                cwd=str(session_tmp),
                env=bili_env,
                creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0),
            )
        else:
            _emit(
                make_error_event(
                    "user_input",
                    f"请在本地终端执行：{binary_path} -u {cred_file} login",
                    retryable=False,
                )
            )
            return 1

        deadline = time.monotonic() + req.timeout_seconds
        opened_qr = False
        last_qr_sig: tuple[int, int] | None = None
        last_renew_error_at = 0.0
        while time.monotonic() < deadline and not cancelled:
            if qr_file.is_file():
                try:
                    qr_stat = qr_file.stat()
                    cur_sig = (qr_stat.st_mtime_ns, qr_stat.st_size)
                    if qr_stat.st_size == 0 and last_qr_sig is not None:
                        _emit(
                            make_waiting_human_event(
                                "qr_login",
                                "B 站二维码已失效或正在更新，请稍候",
                                qr_data_url="",
                            )
                        )
                        last_qr_sig = None
                    elif qr_stat.st_size > 0 and cur_sig != last_qr_sig:
                        if qr_stat.st_size <= 256 * 1024:
                            raw_qr = qr_file.read_bytes()
                            is_valid_png = _is_valid_png_bytes(raw_qr)
                            if is_valid_png and len(raw_qr) <= 256 * 1024:
                                qr_data_url = "data:image/png;base64," + base64.b64encode(raw_qr).decode("ascii")
                                _emit(make_log_event(f"已生成 B 站登录二维码：{qr_file.name}"))
                                _emit(
                                    make_waiting_human_event(
                                        "qr_login",
                                        "B 站二维码已就绪，请使用 B 站 App 扫码确认",
                                        qr_data_url=qr_data_url,
                                    )
                                )
                                last_qr_sig = cur_sig
                                if not opened_qr:
                                    opened_qr = True
                                    _open_file_preview(qr_file)
                            elif last_qr_sig is not None:
                                # Invalid/corrupt replacement: clear stale QR from UI.
                                _emit(
                                    make_waiting_human_event(
                                        "qr_login",
                                        "B 站二维码更新中，请稍候或在图片预览窗口扫码",
                                        qr_data_url="",
                                    )
                                )
                        else:
                            # Oversized QR image: clear stale inline QR, still allow preview once.
                            if last_qr_sig is not None:
                                _emit(
                                    make_waiting_human_event(
                                        "qr_login",
                                        "B 站二维码尺寸超出内联显示上限，请查看弹出的图片窗口扫码",
                                        qr_data_url="",
                                    )
                                )
                            last_qr_sig = cur_sig
                            if not opened_qr:
                                opened_qr = True
                                _open_file_preview(qr_file)
                except OSError:
                    pass
            elif last_qr_sig is not None:
                _emit(
                    make_waiting_human_event(
                        "qr_login",
                        "B 站二维码已移除，正在等待重新生成...",
                        qr_data_url="",
                    )
                )
                last_qr_sig = None
            if temp_cred.is_file() and temp_cred.stat().st_size > 0:
                cur_mtime = temp_cred.stat().st_mtime
                if cur_mtime > before_mtime:
                    _chmod_private(temp_cred)
                    renew_timeout = max(5.0, min(30.0, deadline - time.monotonic()))
                    try:
                        renew = run_biliup_command(
                            ["-u", str(temp_cred), "renew"],
                            timeout=renew_timeout,
                            env=bili_env,
                        )
                    except subprocess.TimeoutExpired:
                        now_mono = time.monotonic()
                        if now_mono - last_renew_error_at >= 10.0:
                            last_renew_error_at = now_mono
                            _emit(make_log_event("biliup renew 校验超时", level="warning"))
                        continue
                    if cancelled or time.monotonic() >= deadline:
                        break
                    if renew.returncode == 0:
                        if not _commit_bilibili_credentials(
                            temp_cred,
                            cred_file,
                            clean_proxy,
                            is_cancelled=lambda: cancelled,
                            deadline=deadline,
                        ):
                            break
                        _emit(make_receipt_event(status="success", message="B 站 biliup 登录态已校验并保存"))
                        return 0
                    now_mono = time.monotonic()
                    if now_mono - last_renew_error_at >= 10.0:
                        last_renew_error_at = now_mono
                        renew_out = redact_secrets(((renew.stderr or "") + "\n" + (renew.stdout or "")).strip())[:500]
                        _emit(
                            make_log_event(
                                f"biliup renew 校验未通过 (rc={renew.returncode}): {renew_out or '(无输出)'}",
                                level="warning",
                            )
                        )
            time.sleep(1.5)

        if cancelled:
            _emit(make_error_event("cancelled", "已取消 B 站登录", retryable=False))
            return 1
        _emit(make_error_event("auth_required", "等待 B 站扫码登录超时，请重试", retryable=False))
        return 1
    finally:
        if prev_sigterm is not None and hasattr(signal, "SIGTERM"):
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except ValueError:
                pass
        _kill_tracked_biliup()
        shutil.rmtree(session_tmp, ignore_errors=True)
        lock_ctx.__exit__(None, None, None)


def _run_bilibili_gui_login(req: RunnerRequest) -> int:
    """Dispatch Bilibili login to in-app TV QR (default) or Terminal fallback."""
    if req.login_mode != "in_app_qr" and sys.stdin.isatty() and sys.stdout.isatty():
        return _stream_upstream_command(req, allow_fallback_commit=False)
    if req.login_mode == "terminal_fallback":
        return _run_bilibili_terminal_login(req)
    return _run_bilibili_in_app_qr_login(req)


def _run_live_login(req: RunnerRequest) -> int:
    platform = req.platform.strip().lower()
    if platform not in PLATFORM_LOGIN_URLS:
        _emit(make_error_event("user_input", f"不支持的平台：{req.platform}"))
        return 1
    ok, _sau_bin = _ensure_engine_ready(req)
    if not ok:
        return 1

    if platform == "bilibili":
        return _run_bilibili_gui_login(req)

    if platform == "x":
        rc = _stream_upstream_command(req, allow_fallback_commit=False)
        if rc != 0:
            return rc
        cred_file = account_credential_path(platform, req.profile_dir)
        _chmod_private(cred_file)
        return 0

    if not req.chrome_executable:
        _emit(make_error_event("user_input", "未检测到本机 Chrome/Edge/Brave，请先安装浏览器"))
        return 1

    _emit(make_waiting_human_event("qr_login", f"正在打开 {platform} 登录窗口，请完成扫码或账号登录"))
    rc = _stream_upstream_command(req, allow_fallback_commit=False)
    if rc != 0:
        return rc
    cred_file = account_credential_path(platform, req.profile_dir)
    _chmod_private(cred_file)
    return 0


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


def _collect_posix_descendant_pids(root_pid: int) -> list[int]:
    """Collect descendant PIDs of root_pid via BFS using `pgrep -P` on POSIX."""
    if os.name == "nt" or root_pid <= 0:
        return []
    self_pid = os.getpid()
    seen: set[int] = {root_pid, self_pid}
    collected: list[int] = []
    queue: list[int] = [root_pid]
    while queue:
        parent_pid = queue.pop(0)
        try:
            res = subprocess.run(
                ["pgrep", "-P", str(parent_pid)],
                capture_output=True,
                text=True,
                timeout=1.5,
                check=False,
            )
        except (OSError, subprocess.SubprocessError):
            break
        if res.returncode != 0 or not res.stdout:
            continue
        for token in res.stdout.split():
            try:
                child_pid = int(token)
            except ValueError:
                continue
            if child_pid <= 0 or child_pid in seen:
                continue
            seen.add(child_pid)
            collected.append(child_pid)
            queue.append(child_pid)
    return collected


def _terminate_child_proc(proc: subprocess.Popen[str]) -> None:
    """Terminate an engine child process and its Chrome subprocess tree cleanly."""
    pid = proc.pid if isinstance(getattr(proc, "pid", None), int) and proc.pid > 0 else None
    if os.name != "nt" and pid is not None:
        is_pgid_leader = False
        try:
            is_pgid_leader = os.getpgid(pid) == pid
        except (ProcessLookupError, PermissionError, OSError):
            is_pgid_leader = False

        if is_pgid_leader:
            try:
                os.killpg(pid, signal.SIGTERM)
            except (ProcessLookupError, PermissionError, OSError):
                pass
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                pass
            poll_deadline = time.monotonic() + 2.0
            group_gone = False
            while time.monotonic() < poll_deadline:
                try:
                    os.killpg(pid, 0)
                except ProcessLookupError:
                    group_gone = True
                    break
                except (PermissionError, OSError):
                    break
                time.sleep(0.1)
            if group_gone:
                return
            try:
                os.killpg(pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                pass
            kill_deadline = time.monotonic() + 3.0
            while time.monotonic() < kill_deadline:
                try:
                    os.killpg(pid, 0)
                except ProcessLookupError:
                    break
                except (PermissionError, OSError):
                    break
                time.sleep(0.1)
        else:
            descendants = _collect_posix_descendant_pids(pid)
            if proc.poll() is None:
                try:
                    os.kill(pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
            for child_pid in reversed(descendants):
                try:
                    os.kill(child_pid, signal.SIGTERM)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
            try:
                proc.wait(timeout=4)
            except subprocess.TimeoutExpired:
                pass
            remaining = _collect_posix_descendant_pids(pid)
            merged_descendants = list(dict.fromkeys([*descendants, *remaining]))
            if proc.poll() is None:
                try:
                    os.kill(pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
            for child_pid in reversed(merged_descendants):
                try:
                    os.kill(child_pid, 0)
                except (ProcessLookupError, PermissionError, OSError):
                    continue
                try:
                    os.kill(child_pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError, OSError):
                    pass
    else:
        if proc.poll() is None:
            try:
                proc.terminate()
            except (ProcessLookupError, PermissionError, OSError):
                return
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            pass
        if proc.poll() is None:
            try:
                run_kwargs: dict[str, Any] = {
                    "stdin": subprocess.DEVNULL,
                    "stdout": subprocess.DEVNULL,
                    "stderr": subprocess.DEVNULL,
                    "timeout": 5,
                    "check": False,
                }
                if os.name == "nt":
                    run_kwargs["creationflags"] = windows_no_window_flags()
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    **run_kwargs,
                )
            except Exception:
                pass
            try:
                proc.kill()
            except (ProcessLookupError, PermissionError, OSError):
                pass
    try:
        proc.wait(timeout=3)
    except subprocess.TimeoutExpired:
        pass


_UPLOAD_PCT_RE = re.compile(r"(\d{1,3})\s*%")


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


def _stream_upstream_command(
    req: RunnerRequest,
    *,
    allow_fallback_commit: bool = True,
) -> int:
    ok, sau_bin = _ensure_engine_ready(req)
    if not ok or sau_bin is None:
        return 1

    profile = Path(req.profile_dir).expanduser().resolve()
    profile.mkdir(parents=True, exist_ok=True)
    try:
        lock_ctx = acquire_profile_lock(profile)
        lock_ctx.__enter__()
    except ProfileLockError as exc:
        _emit(make_error_event("platform_risk", f"该账号浏览器目录正被占用，请稍后重试：{exc}"))
        return 1

    collected_lines: list[str] = []
    emitted_commit = False
    cancelled_by_signal = False
    active_proc: subprocess.Popen[str] | None = None
    prev_sigterm = None
    job_cache_dir: str | None = None
    try:
        persist_article_workspace = (
            req.platform.strip().lower() == "xueqiu"
            and req.action == "publish_article"
            and bool(req.result_json_path)
        )
        if persist_article_workspace and req.result_json_path:
            persistent_ws = Path(req.result_json_path).parent / f"{req.job_id or 'article'}_workspace"
            persistent_ws.mkdir(parents=True, exist_ok=True)
            _chmod_private(persistent_ws)
            work_dir_ctx = contextlib.nullcontext(str(persistent_ws))
        else:
            work_dir_ctx = tempfile.TemporaryDirectory(prefix="sau_desk_work_", ignore_cleanup_errors=True)
        with work_dir_ctx as tmp_dir:
            work_dir = Path(tmp_dir)
            effective_result_path = (
                Path(req.result_json_path) if req.result_json_path else work_dir / "result.json"
            )
            cmd, env = build_upstream_command(req, work_dir=work_dir, sau_bin=sau_bin)
            job_cache_dir = env.get("SAU_BROWSER_CACHE_DIR")
            safe_cmd_preview = redact_secrets(" ".join(cmd[:5]))
            _emit(make_log_event(f"调用执行引擎：{safe_cmd_preview} ..."))
            _emit(make_progress_event(15, "launching_engine"))

            popen_kwargs: dict = {
                "stdout": subprocess.PIPE,
                "stderr": subprocess.STDOUT,
                "env": env,
                "text": True,
                "encoding": "utf-8",
                "errors": "replace",
            }
            # Keep engine in runner's supervised process group on POSIX so adapter SIGKILL
            # also terminates engine + browser descendants atomically.
            if os.name != "nt":
                popen_kwargs["start_new_session"] = False
            else:
                popen_kwargs["creationflags"] = windows_no_window_flags(
                    getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                )
            proc = subprocess.Popen(cmd, **popen_kwargs)
            active_proc = proc

            def _handle_sigterm(_signum: int, _frame: object) -> None:
                nonlocal cancelled_by_signal
                cancelled_by_signal = True
                if active_proc is not None:
                    _terminate_child_proc(active_proc)

            if hasattr(signal, "SIGTERM"):
                try:
                    prev_sigterm = signal.signal(signal.SIGTERM, _handle_sigterm)
                except ValueError:
                    prev_sigterm = None

            deadline = time.monotonic() + req.timeout_seconds
            timed_out_by_timer = False
            current_pct = 15
            last_prog_msg = ""
            is_custom_upstream_bin = bool(os.environ.get("SAU_UPSTREAM_BIN", "").strip())
            use_fallback_commit = allow_fallback_commit and (
                is_custom_upstream_bin
                or (req.platform.strip().lower(), req.action) not in _STRUCTURED_COMMIT_PUBLISH_TARGETS
            )

            def _on_timeout() -> None:
                nonlocal timed_out_by_timer
                timed_out_by_timer = True
                _terminate_child_proc(proc)

            watchdog = threading.Timer(max(1.0, float(req.timeout_seconds)), _on_timeout)
            watchdog.daemon = True
            watchdog.start()
            try:
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    if cancelled_by_signal or timed_out_by_timer or time.monotonic() > deadline:
                        break
                    stripped = raw_line.rstrip("\r\n")
                    if stripped.startswith(SAU_EVENT_PREFIX):
                        json_part = stripped[len(SAU_EVENT_PREFIX) :]
                        evt = parse_runner_event(json_part)
                        if evt is not None:
                            if evt.event == "commit_point":
                                emitted_commit = True
                            elif evt.event == "progress" and evt.percent is not None:
                                current_pct = max(current_pct, int(evt.percent))
                                if evt.message:
                                    last_prog_msg = evt.message
                            _emit(evt)
                            continue

                    line = strip_ansi(stripped).strip()
                    if line:
                        safe_line = re.sub(
                            r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+",
                            "[QR_IMAGE_REDACTED]",
                            line,
                        )
                        collected_lines.append(safe_line)
                        log_level, log_message = parse_upstream_log_line(safe_line)
                        _emit(make_log_event(log_message, level=log_level))
                        if req.action in {"publish_video", "publish_note", "publish_article", "publish_audio"}:
                            inferred = _infer_progress_from_log_line(safe_line, current_pct)
                            if inferred is not None:
                                inf_pct, inf_phase, inf_msg = inferred
                                if inf_pct > current_pct or inf_msg != last_prog_msg:
                                    current_pct = max(current_pct, inf_pct)
                                    last_prog_msg = inf_msg
                                    _emit(make_progress_event(current_pct, inf_phase, inf_msg))
                        if (
                            use_fallback_commit
                            and not emitted_commit
                            and _should_emit_fallback_commit(safe_line, log_level, log_message)
                        ):
                            emitted_commit = True
                            _emit(make_commit_point_event(log_message[:120]))
            finally:
                watchdog.cancel()

            if timed_out_by_timer or time.monotonic() > deadline:
                _terminate_child_proc(proc)
                _emit(make_error_event("network", f"执行引擎超时（>{req.timeout_seconds}s）"))
                return 1

            if cancelled_by_signal:
                _terminate_child_proc(proc)
                _emit(make_error_event("user_input", "已取消登录操作", retryable=False))
                return 130

            exit_code = proc.wait(timeout=10)
            if exit_code != 0:
                code, message = _classify_upstream_error(collected_lines, exit_code)
                _emit(
                    make_log_event(
                        f"执行引擎异常退出 (exit_code={exit_code}, code={code}): {message}",
                        level="error",
                    )
                )
                _emit(make_error_event(code, message, retryable=False))
                return 1

            if req.action == "login_account":
                cred_file = account_credential_path(req.platform, profile)
                valid, reason = _validate_local_credential_file(req.platform, cred_file)
                if not valid:
                    _emit(make_error_event("auth_required", reason, retryable=False))
                    return 1
                _chmod_private(cred_file)
                _emit(make_receipt_event(status="success", message="登录态已保存至本机 0700 目录"))
                return 0

            if req.action == "check_account":
                _emit(make_receipt_event(status="success", message="在线登录态校验通过"))
                return 0

            res_work_id, res_work_url = parse_result_json(effective_result_path)
            if not res_work_id and not res_work_url and req.result_json_path:
                # Some uploaders (e.g., zhihu/xueqiu) write uniquely named result JSON files
                # inside subdirs (zhihu_results/, xueqiu_results/) and print either
                # "结果文件=<path>" or a JSON object containing "result_file".
                exact_result_path: Path | None = None
                for line in reversed(collected_lines):
                    m = re.search(r"结果文件\s*=\s*([^\s,，:;]+?\.json)", line)
                    if m:
                        exact_result_path = Path(m.group(1)).expanduser()
                        break
                if exact_result_path is None:
                    stdout_blob = "\n".join(collected_lines)
                    decoder = json.JSONDecoder()
                    pos = 0
                    while True:
                        brace = stdout_blob.find("{", pos)
                        if brace == -1:
                            break
                        try:
                            parsed_obj, end_idx = decoder.raw_decode(stdout_blob, brace)
                        except ValueError:
                            pos = brace + 1
                            continue
                        if isinstance(parsed_obj, dict) and isinstance(parsed_obj.get("result_file"), str):
                            cand_str = parsed_obj["result_file"].strip()
                            if cand_str:
                                exact_result_path = Path(cand_str).expanduser()
                        pos = max(end_idx, brace + 1)
                if exact_result_path is not None:
                    try:
                        cand_resolved = exact_result_path.resolve()
                        allowed_roots = [profile.resolve(), work_dir.resolve()]
                        if cand_resolved.is_file() and any(
                            cand_resolved.is_relative_to(root) for root in allowed_roots
                        ):
                            effective_result_path.parent.mkdir(parents=True, exist_ok=True)
                            if cand_resolved != effective_result_path.resolve():
                                shutil.copy2(cand_resolved, effective_result_path)
                            res_work_id, res_work_url = parse_result_json(effective_result_path)
                    except (OSError, ValueError):
                        pass
            work_id = res_work_id or req.work_id
            work_url = res_work_url or extract_work_url(collected_lines) or req.work_url
            _emit(make_progress_event(100, "verifying"))
            _emit(
                make_receipt_event(
                    status="success",
                    work_id=work_id,
                    work_url=work_url,
                    message="执行引擎已完成操作",
                )
            )
            return 0
    except ValueError as exc:
        _emit(make_error_event("user_input", str(exc)))
        return 1
    except Exception as exc:
        tb = traceback.format_exc()
        print(f"[sau_runner] upstream stream error:\n{tb}", file=sys.stderr)
        _emit(make_log_event(tb, level="error"))
        _emit(make_error_event("engine_bug", f"执行引擎调用异常：{exc}", retryable=False))
        return 1
    finally:
        if prev_sigterm is not None and hasattr(signal, "SIGTERM"):
            try:
                signal.signal(signal.SIGTERM, prev_sigterm)
            except ValueError:
                pass
        if job_cache_dir:
            try:
                cleanup_ephemeral_chrome_cache_dir(job_cache_dir)
            except Exception:
                pass
        if req.platform.strip().lower() not in NON_BROWSER_PROFILE_PLATFORMS:
            try:
                prune_browser_profile_caches(profile / "browser_profile")
            except Exception:
                pass
        lock_ctx.__exit__(None, None, None)


def _run_live_publish(req: RunnerRequest) -> int:
    if req.content_type == "video":
        if not req.video_path or not Path(req.video_path).is_file():
            _emit(make_error_event("user_input", f"视频文件不存在：{req.video_path}"))
            return 1
    elif req.content_type == "audio":
        audio_raw = req.audio_path or req.video_path
        if not audio_raw or not Path(audio_raw).is_file():
            _emit(make_error_event("user_input", f"音频文件不存在：{audio_raw}"))
            return 1
    elif req.content_type == "image_note":
        if not req.media_paths or any(not Path(p).is_file() for p in req.media_paths):
            _emit(make_error_event("user_input", "图文投稿缺少有效图片文件"))
            return 1
    elif req.content_type == "article":
        if not req.content_body.strip():
            _emit(make_error_event("user_input", "文章正文不能为空"))
            return 1
    plat_lower = req.platform.strip().lower()
    api_only_ok, _ = _validate_official_api_credential(plat_lower, Path(req.profile_dir))
    if plat_lower not in {"bilibili", "x"} and not api_only_ok and not req.chrome_executable:
        _emit(make_error_event("user_input", "未检测到本机 Chrome/Edge/Brave，请先安装浏览器"))
        return 1
    return _stream_upstream_command(req, allow_fallback_commit=True)


def _is_dry_run_work(req: RunnerRequest) -> bool:
    if req.dry_run:
        return True
    if req.work_id and req.work_id.startswith("dryrun_"):
        return True
    if req.work_url and (
        "dry-run.sadou.local" in req.work_url or "dry-run.sau-desktop.local" in req.work_url
    ):
        return True
    return False


def _run_verify_work(req: RunnerRequest) -> int:
    if _is_dry_run_work(req):
        _emit(make_log_event(f"[dry_run] 正在核验 {req.platform} 作品状态..."))
        _emit(make_progress_event(100, "verified"))
        _emit(
            make_receipt_event(
                status="success",
                work_id=req.work_id,
                work_url=req.work_url,
                message="[dry_run] 线上作品状态核验通过（模拟回执）",
            )
        )
        return 0
    return _stream_upstream_command(req, allow_fallback_commit=False)


def _run_publish_draft(req: RunnerRequest) -> int:
    if _is_dry_run_work(req):
        _emit(make_log_event(f"[dry_run] 正在将 {req.platform} 草稿提交正式发布..."))
        _emit(make_progress_event(100, "published_draft"))
        _emit(
            make_receipt_event(
                status="success",
                work_id=req.work_id,
                work_url=req.work_url,
                message="[dry_run] 草稿已模拟发布完成",
            )
        )
        return 0
    return _stream_upstream_command(req, allow_fallback_commit=True)


def _run_delete_work(req: RunnerRequest) -> int:
    if _is_dry_run_work(req):
        mode_text = "彻底永久删除" if req.permanent else "移至回收站"
        _emit(make_log_event(f"[dry_run] 模拟将 {req.platform} 作品{mode_text}..."))
        _emit(make_progress_event(100, "deleted"))
        _emit(
            make_receipt_event(
                status="success",
                work_id=req.work_id,
                work_url=req.work_url,
                message=f"[dry_run] 已模拟{mode_text}该作品（未影响真实平台）",
            )
        )
        return 0
    return _stream_upstream_command(req, allow_fallback_commit=False)


_CLEAN_LOGIN_VERIFY_URLS: dict[str, str] = {
    "youtube": "https://studio.youtube.com/",
    "instagram": "https://www.instagram.com/",
    "facebook": "https://www.facebook.com/",
    "facebook-page": "https://business.facebook.com/",
    "threads": "https://www.threads.net/",
}


def _parse_proxy_for_playwright(proxy_url: str | None) -> dict[str, str] | None:
    return parse_proxy_url(proxy_url, allow_auth=True)


_YOUTUBE_CHANNEL_PATH_RE = re.compile(r"^/channel/([A-Za-z0-9_-]{8,})(?:/.*)?$")
_GOOGLE_AUTH_COOKIES = frozenset({"SID", "SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID"})
_CHALLENGE_OR_AUTH_URL_MARKERS: tuple[str, ...] = (
    "/login",
    "/signin",
    "accounts.google.com",
    "/checkpoint",
    "/challenge",
    "two_step_verification",
    "two_factor",
    "/recover",
    "/suspended",
    "/consent",
)


def _domain_matches(domain: str, suffixes: tuple[str, ...]) -> bool:
    clean = (domain or "").strip().lower().lstrip(".")
    if not clean:
        return False
    return any(clean == s or clean.endswith("." + s) for s in suffixes)


def _extract_yt_channel_id(url: str) -> str | None:
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return None
    if parts.scheme.lower() != "https" or (parts.hostname or "").lower() != "studio.youtube.com":
        return None
    m = _YOUTUBE_CHANNEL_PATH_RE.match(parts.path or "")
    return m.group(1) if m else None


def _extract_fb_page_asset_id(url: str, signals: dict[str, Any] | None = None) -> str | None:
    try:
        parts = urlsplit(url or "")
        qs = parse_qs(parts.query)
        asset_vals = [str(v).strip() for v in (qs.get("asset_id") or []) if str(v).strip()]
        if asset_vals:
            distinct = set(asset_vals)
            if len(distinct) != 1:
                return None
            only = next(iter(distinct))
            return only if only.isdigit() else None
    except ValueError:
        pass
    if signals:
        sig_id = str(signals.get("page_asset_id") or "").strip()
        if sig_id.isdigit():
            return sig_id
    return None


def _evaluate_clean_login_auth(
    platform: str,
    url: str,
    cookie_names: set[str],
    *,
    page_signals: dict[str, Any] | None = None,
) -> tuple[bool, str]:
    try:
        parts = urlsplit(url or "")
    except ValueError:
        return False, f"无效的 {platform} 页面 URL"
    scheme = parts.scheme.lower()
    host = (parts.hostname or "").lower()
    low = (url or "").lower()
    if scheme != "https" or not host:
        return False, f"尚未进入有效的 {platform} HTTPS 业务页面，请完成登录后再核验"
    if any(marker in low for marker in _CHALLENGE_OR_AUTH_URL_MARKERS):
        return False, f"检测到 {platform} 登录拦截或安全验证页面，请在原生浏览器中完成验证后再核验"
    signals = page_signals or {}
    if signals.get("has_login_form"):
        return False, f"检测到 {platform} 仍停留在登录表单页面，请先完成登录"

    if platform == "youtube":
        channel_id = _extract_yt_channel_id(url)
        if not channel_id:
            return False, "尚未进入 YouTube Studio 具体频道页面（需为 https://studio.youtube.com/channel/<ID>），请在原生浏览器中完成登录并选择频道"
        if not (_GOOGLE_AUTH_COOKIES & cookie_names):
            return False, "未检测到有效的 Google 登录会话 Cookie，请在原生浏览器中完成登录"
        if signals.get("has_business_nav") is not True:
            return False, "未检测到 YouTube Studio 已登录工作台界面（可能是 404 或未加载完成），请确认频道后重试核验"
        return True, "ok"
    if platform == "instagram":
        if _domain_matches(host, ("instagram.com",)) and {"ds_user_id", "sessionid"} <= cookie_names and signals.get("has_business_nav"):
            return True, "ok"
        return False, "尚未检测到 Instagram 已登录业务导航或完整会话 Cookie，请完成登录后再核验"
    if platform == "facebook-page":
        asset_id = _extract_fb_page_asset_id(url, signals)
        if _domain_matches(host, ("business.facebook.com",)) and {"c_user", "xs"} <= cookie_names and signals.get("has_business_nav") and asset_id:
            return True, "ok"
        if not asset_id:
            return False, "未能识别唯一且有效的 Facebook 专页 ID（asset_id），请在 Meta Business Suite 中切换至目标专页后再核验"
        return False, "尚未检测到 Facebook 专页已登录业务导航或完整会话 Cookie，请完成登录后再核验"
    if platform == "facebook":
        if _domain_matches(host, ("facebook.com",)) and {"c_user", "xs"} <= cookie_names and signals.get("has_business_nav"):
            return True, "ok"
        return False, "尚未检测到 Facebook 已登录业务导航或完整会话 Cookie，请完成登录后再核验"
    if platform == "threads":
        if signals.get("has_guest_login"):
            return False, "当前 Threads 仍处于访客登录态，请在原生浏览器中完成登录"
        if _domain_matches(host, ("threads.net", "threads.com")) and ({"ds_user_id", "sessionid"} & cookie_names) and signals.get("has_business_nav"):
            return True, "ok"
        return False, "尚未检测到 Threads 已登录业务导航或会话 Cookie，请完成登录后再核验"
    return False, f"不支持的纯净原生登录平台：{platform}"


def _is_clean_login_authenticated(
    platform: str,
    url: str,
    cookie_names: set[str],
    *,
    page_signals: dict[str, Any] | None = None,
) -> bool:
    ok, _reason = _evaluate_clean_login_auth(platform, url, cookie_names, page_signals=page_signals)
    return ok


async def _collect_clean_login_signals(platform: str, page: Any) -> dict[str, Any]:
    signals: dict[str, Any] = {
        "has_login_form": False,
        "has_business_nav": False,
        "has_guest_login": False,
        "page_asset_id": None,
        "channel_id": None,
        "threads_handle": None,
        "scraped_nickname": None,
        "scraped_avatar_url": None,
    }
    try:
        if await page.locator('input[name="email"], input[name="username"], input[type="password"]').first.is_visible(timeout=300):
            signals["has_login_form"] = True
    except Exception:
        pass
    try:
        if platform == "youtube":
            signals["channel_id"] = _extract_yt_channel_id(str(page.url))
            try:
                path_low = urlsplit(str(page.url)).path.rstrip("/").lower()
                if not path_low.endswith("/404"):
                    if await page.locator("ytcp-navigation-drawer, #create-icon, ytcp-entity-page").first.is_visible(timeout=500):
                        signals["has_business_nav"] = True
            except Exception:
                pass
        elif platform == "instagram":
            if await page.locator('a[href^="/direct/inbox/"]').count() > 0:
                signals["has_business_nav"] = True
        elif platform == "facebook-page":
            asset_id = _extract_fb_page_asset_id(str(page.url))
            home_link = page.locator('a[href*="/latest/home"]').filter(visible=True)
            if await home_link.count() > 0:
                signals["has_business_nav"] = True
                if not asset_id:
                    found_ids: set[str] = set()
                    link_count = min(await home_link.count(), 10)
                    for i in range(link_count):
                        href = await home_link.nth(i).get_attribute("href")
                        if href:
                            aid = _extract_fb_page_asset_id(href)
                            if aid:
                                found_ids.add(aid)
                    if len(found_ids) == 1:
                        asset_id = next(iter(found_ids))
            signals["page_asset_id"] = asset_id
        elif platform == "facebook":
            if await page.locator('a[href*="/me/"], [aria-label*="Account"], [aria-label*="账号"], [role="navigation"]').count() > 0:
                signals["has_business_nav"] = True
        elif platform == "threads":
            if await page.locator("a[href*='/login'], button:has-text('登录'), button:has-text('Log in')").first.is_visible(timeout=300):
                signals["has_guest_login"] = True
            profile_loc = page.locator("a[href^='/@'][aria-label*='个人主页'], a[href^='/@'][aria-label*='Profile']").first
            if await profile_loc.is_visible(timeout=300):
                signals["has_business_nav"] = True
                href = await profile_loc.get_attribute("href")
                if href and href.startswith("/@"):
                    signals["threads_handle"] = href.split("?", 1)[0].strip("/")
            elif await page.locator("svg[aria-label='创建'], svg[aria-label='Create']").first.is_visible(timeout=300):
                signals["has_business_nav"] = True
    except Exception:
        pass
    try:
        from sadou.vendor.upstream_sau.utils.account_identity import (
            PLATFORM_IDENTITY_SPECS,
            scrape_dom_identity,
        )
        spec = PLATFORM_IDENTITY_SPECS.get(platform)
        if spec is not None:
            s_nick, s_avatar = await scrape_dom_identity(
                page,
                name_selectors=spec.name_selectors,
                avatar_selectors=spec.avatar_selectors,
                bg_selectors=spec.bg_selectors,
                alt_cleanup=spec.alt_cleanup,
            )
            signals["scraped_nickname"] = s_nick
            signals["scraped_avatar_url"] = s_avatar
    except Exception:
        pass
    return signals


def _extract_verified_identity_payload(
    platform: str,
    url: str,
    cookies: list[dict[str, Any]],
    page_signals: dict[str, Any],
) -> dict[str, Any] | None:
    uid: str | None = None
    nick: str | None = None
    if platform == "youtube":
        cid = _extract_yt_channel_id(url) or str(page_signals.get("channel_id") or "").strip()
        if cid:
            uid = f"yt_channel:{cid}"
    elif platform == "facebook-page":
        aid = _extract_fb_page_asset_id(url, page_signals)
        if aid:
            uid = f"fbpage:{aid}"
    elif platform == "facebook":
        for c in cookies:
            if str(c.get("name") or "") == "c_user" and _domain_matches(str(c.get("domain") or ""), ("facebook.com",)):
                val = str(c.get("value") or "").strip()
                if val:
                    uid = val
                    break
    elif platform == "instagram":
        for c in cookies:
            if str(c.get("name") or "") == "ds_user_id" and _domain_matches(str(c.get("domain") or ""), ("instagram.com",)):
                val = str(c.get("value") or "").strip()
                if val:
                    uid = val
                    break
    elif platform == "threads":
        threads_ids: set[str] = set()
        ig_ids: set[str] = set()
        for c in cookies:
            if str(c.get("name") or "") != "ds_user_id":
                continue
            val = str(c.get("value") or "").strip()
            dom = str(c.get("domain") or "")
            if not val:
                continue
            if _domain_matches(dom, ("threads.net", "threads.com")):
                threads_ids.add(val)
            elif _domain_matches(dom, ("instagram.com",)):
                ig_ids.add(val)
        if len(threads_ids) > 1 or (threads_ids and ig_ids and threads_ids != ig_ids):
            return None
        if len(threads_ids) == 1:
            uid = next(iter(threads_ids))
        handle = str(page_signals.get("threads_handle") or "").strip()
        if handle:
            nick = handle
            if not uid:
                uid = f"threads:{handle.lstrip('@')}"
    if not uid:
        return None
    avatar_url: str | None = None
    try:
        from sadou.vendor.upstream_sau.utils.account_identity import (
            clean_nickname,
            normalize_avatar_url,
        )
        if not nick:
            nick = clean_nickname(page_signals.get("scraped_nickname"))
        avatar_url = normalize_avatar_url(page_signals.get("scraped_avatar_url"))
    except Exception:
        pass
    return {
        "platform": platform,
        "platform_uid": uid,
        "platform_nickname": nick,
        "platform_avatar_url": avatar_url,
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }


async def _verify_clean_login_async(req: RunnerRequest, browser_profile: Path, cred_file: Path) -> tuple[bool, str]:
    from patchright.async_api import async_playwright

    platform = req.platform.strip().lower()
    target_url = _CLEAN_LOGIN_VERIFY_URLS.get(platform)
    if not target_url:
        return False, f"不支持的纯净原生登录平台：{platform}"
    effective_exe = req.headless_chrome_executable or resolve_headless_browser_executable(
        req.chrome_executable
    )
    launch_kwargs: dict = {
        "headless": True,
        "executable_path": effective_exe,
        "locale": "zh-CN",
        "user_agent": build_desktop_chrome_user_agent(effective_exe),
        "chromium_sandbox": should_enable_chromium_sandbox(),
    }
    proxy_cfg = _parse_proxy_for_playwright(req.proxy_url)
    if proxy_cfg:
        launch_kwargs["proxy"] = proxy_cfg
    platform_domains: dict[str, tuple[str, ...]] = {
        "youtube": ("google.com", "youtube.com"),
        "instagram": ("instagram.com",),
        "facebook": ("facebook.com",),
        "facebook-page": ("facebook.com",),
        "threads": ("threads.net", "threads.com", "instagram.com"),
    }
    cache_dir = create_ephemeral_chrome_cache_dir()
    launch_kwargs["args"] = merge_chrome_args(
        launch_kwargs.get("args"),
        build_lean_chrome_args(cache_dir) + ["--use-mock-keychain", "--password-store=basic"],
    )
    allowed_suffixes = platform_domains.get(platform, ())
    try:
        async with async_playwright() as playwright:
            context = await playwright.chromium.launch_persistent_context(
                str(browser_profile), **launch_kwargs
            )
            try:
                page = context.pages[0] if context.pages else await context.new_page()
                await page.goto(target_url, wait_until="domcontentloaded", timeout=60_000)
                if platform == "youtube":
                    for _ in range(16):
                        cur_url = str(page.url or "")
                        if any(marker in cur_url.lower() for marker in _CHALLENGE_OR_AUTH_URL_MARKERS):
                            break
                        if _extract_yt_channel_id(cur_url):
                            try:
                                path_low = urlsplit(cur_url).path.rstrip("/").lower()
                                if not path_low.endswith("/404") and await page.locator(
                                    "ytcp-navigation-drawer, #create-icon, ytcp-entity-page"
                                ).first.is_visible(timeout=400):
                                    break
                            except Exception:
                                pass
                        await page.wait_for_timeout(500)
                else:
                    await page.wait_for_timeout(3000)
                cookies = await context.cookies()
                scoped_cookies = [
                    c for c in cookies
                    if c.get("value") and _domain_matches(str(c.get("domain") or ""), allowed_suffixes)
                ]
                cookie_names = {str(c.get("name") or "") for c in scoped_cookies}
                page_signals = await _collect_clean_login_signals(platform, page)
                ok, reason = _evaluate_clean_login_auth(
                    platform, page.url, cookie_names, page_signals=page_signals
                )
                if ok:
                    verified_payload = _extract_verified_identity_payload(
                        platform, page.url, scoped_cookies, page_signals
                    )
                    if verified_payload is None:
                        return False, f"未能提取 {platform} 的可信发布身份标识，请确认账号/频道选择后重试"
                    await context.storage_state(path=str(cred_file))
                    _chmod_private(cred_file)
                    try:
                        verified_payload["storage_state_sha256"] = hashlib.sha256(cred_file.read_bytes()).hexdigest()
                    except OSError as exc:
                        return False, f"无法校验登录态文件完整性，核验已中止：{exc}"
                    verified_path = cred_file.parent / ".sau_verified_identity.json"
                    tmp_verified = verified_path.with_name(f".sau_verified_identity.{os.getpid()}.tmp")
                    tmp_verified.write_text(json.dumps(verified_payload, ensure_ascii=False, indent=2), encoding="utf-8")
                    _chmod_private(tmp_verified)
                    tmp_verified.replace(verified_path)
                    return True, f"{platform} 纯净原生登录核验通过，登录态已保存"
                try:
                    parsed = urlsplit(str(page.url or ""))
                    safe_url = f"{parsed.scheme}://{parsed.netloc}{parsed.path}" if parsed.netloc else parsed.path
                except ValueError:
                    safe_url = ""
                _emit(
                    make_log_event(
                        f"纯净原生登录核验未通过: url={safe_url or '<empty>'} reason={reason}",
                        level="warning",
                    )
                )
                return False, reason
            finally:
                await context.close()
    finally:
        cleanup_ephemeral_chrome_cache_dir(cache_dir)
        try:
            prune_browser_profile_caches(browser_profile)
        except Exception:
            pass


def _run_verify_clean_login(req: RunnerRequest) -> int:
    platform = req.platform.strip().lower()
    if not req.chrome_executable:
        _emit(make_error_event("user_input", "未检测到本机 Chrome/Edge/Brave，请先安装浏览器", retryable=False))
        return 1
    profile = Path(req.profile_dir).expanduser().resolve()
    browser_profile = profile / "browser_profile"
    browser_profile.mkdir(parents=True, exist_ok=True)
    cred_file = account_credential_path(platform, profile)
    try:
        lock_ctx = acquire_profile_lock(profile)
        lock_ctx.__enter__()
    except ProfileLockError as exc:
        _emit(make_error_event("platform_risk", f"该账号浏览器目录正被占用，请先关闭窗口后重试：{exc}"))
        return 1
    try:
        _emit(make_log_event(f"正在核验 {platform} 纯净原生登录态..."))
        ok, msg = asyncio.run(_verify_clean_login_async(req, browser_profile, cred_file))
        if ok:
            _emit(make_receipt_event(status="success", message=msg))
            return 0
        _emit(make_error_event("auth_required", msg, retryable=False))
        return 1
    except Exception as exc:
        _emit(make_error_event("engine_bug", f"核验 {platform} 登录态异常：{exc}", retryable=False))
        return 1
    finally:
        lock_ctx.__exit__(None, None, None)


def _load_cookies_for_profile_seed(platform: str, profile_dir: Path) -> list[dict[str, Any]]:
    """Load cookies from storage_state.json or Bilibili biliup_cookies.json/cookies.json for persistent profile seeding."""
    plat = (platform or "").strip().lower()
    raw_cookies: list[dict[str, Any]] = []
    if plat == "bilibili":
        bili_file = profile_dir / "biliup_cookies.json"
        if not bili_file.is_file():
            bili_file = profile_dir / "cookies.json"
        if bili_file.is_file():
            try:
                data = json.loads(bili_file.read_text(encoding="utf-8", errors="replace"))
                entries = (
                    data.get("cookie_info", {}).get("cookies", [])
                    if isinstance(data, dict)
                    else []
                )
                for ck in entries:
                    if not isinstance(ck, dict):
                        continue
                    name = str(ck.get("name") or "").strip()
                    if not name:
                        continue
                    domain = str(ck.get("domain") or ".bilibili.com").strip() or ".bilibili.com"
                    item: dict[str, Any] = {
                        "name": name,
                        "value": str(ck.get("value") or ""),
                        "domain": domain,
                        "path": str(ck.get("path") or "/") or "/",
                        "httpOnly": bool(ck.get("http_only") or ck.get("httpOnly") or False),
                        "secure": bool(ck.get("secure") or False),
                    }
                    exp = ck.get("expires")
                    if isinstance(exp, (int, float)) and exp > 0:
                        item["expires"] = float(exp)
                    raw_cookies.append(item)
            except Exception:
                return []
            return raw_cookies

    state_file = profile_dir / "storage_state.json"
    if state_file.is_file():
        try:
            data = json.loads(state_file.read_text(encoding="utf-8", errors="replace"))
            entries = data.get("cookies") if isinstance(data, dict) else []
            if isinstance(entries, list):
                for ck in entries:
                    if not isinstance(ck, dict):
                        continue
                    name = str(ck.get("name") or "").strip()
                    domain = str(ck.get("domain") or "").strip()
                    if not name or not domain:
                        continue
                    raw_cookies.append(ck)
        except Exception:
            return []
    return raw_cookies


def _normalize_cookies_for_persistent_seed(
    cookies: list[dict[str, Any]],
    *,
    now: float | None = None,
    session_ttl_seconds: int = 24 * 3600,
) -> list[dict[str, Any]]:
    """Drop already-expired cookies and promote session cookies so Chromium persists them to disk."""
    now_ts = time.time() if now is None else float(now)
    normalized: list[dict[str, Any]] = []
    for ck in cookies:
        item = dict(ck)
        exp = item.get("expires")
        if isinstance(exp, (int, float)) and 0 < exp < now_ts:
            continue
        if not isinstance(exp, (int, float)) or exp <= 0:
            item["expires"] = now_ts + session_ttl_seconds
        normalized.append(item)
    return normalized


def _has_incompatible_v10_cookies(browser_profile: Path) -> bool:
    """Return True on macOS if browser_profile Cookies DB contains v10 rows unreadable by Chrome 160."""
    if sys.platform != "darwin":
        return False
    import sqlite3

    for db_path in (
        browser_profile / "Default" / "Cookies",
        browser_profile / "Default" / "Network" / "Cookies",
    ):
        if not db_path.is_file():
            continue
        conn = None
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=2.0)
            row = conn.execute(
                "SELECT 1 FROM cookies WHERE substr(encrypted_value, 1, 3) = X'763130' LIMIT 1"
            ).fetchone()
            if row is not None:
                return True
        except Exception:
            continue
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass
    return False


_ACCOUNT_MISMATCH_MARKERS: tuple[str, ...] = (
    "与账号绑定",
    "账号不一致",
    "绑定平台 uid",
    "绑定专页",
    "uid mismatch",
    "account mismatch",
)


def is_account_mismatch_error(message: str | None) -> bool:
    """Return True when an error message indicates a bound UID/account mismatch rather than stale cookies."""
    low = (message or "").lower()
    return any(marker in low for marker in _ACCOUNT_MISMATCH_MARKERS)


def has_syncable_local_cookies(platform: str, profile_dir: str | Path) -> bool:
    """Return True if the account has non-expired local browser cookies that can be synced to a profile."""
    plat = (platform or "").strip().lower()
    if plat in NON_BROWSER_PROFILE_PLATFORMS:
        return False
    profile = Path(profile_dir).expanduser()
    api_ok, _api_path = _validate_official_api_credential(plat, profile)
    if api_ok:
        return False
    cookies = _normalize_cookies_for_persistent_seed(
        _load_cookies_for_profile_seed(plat, profile)
    )
    return bool(cookies)


def _purge_cookie_db_files(browser_profile: Path) -> None:
    """Remove stale Cookies SQLite files so Chrome recreates a clean v11 database before seeding."""
    for base in (browser_profile / "Default", browser_profile / "Default" / "Network"):
        for name in ("Cookies", "Cookies-journal", "Cookies-wal", "Cookies-shm"):
            p = base / name
            try:
                if p.is_file():
                    p.unlink()
            except OSError:
                pass


def _unlink_migration_marker(profile_path: Path) -> None:
    marker = profile_path / ".sau_cookie_migrated.json"
    try:
        if marker.is_file():
            marker.unlink()
    except OSError:
        pass


async def _seed_browser_profile_async(req: RunnerRequest, browser_profile: Path, profile_dir: Path) -> int:
    from patchright.async_api import async_playwright

    cookies = _normalize_cookies_for_persistent_seed(
        _load_cookies_for_profile_seed(req.platform, profile_dir)
    )
    if not cookies:
        return 0
    browser_profile.mkdir(parents=True, exist_ok=True)
    _chmod_private(browser_profile)
    # Clear stale headless sibling profile state so chrome-headless-shell cleanly re-imports fresh cookies.
    headless_profile = profile_dir / "browser_profile_headless"
    _purge_cookie_db_files(headless_profile)
    _unlink_migration_marker(headless_profile)
    _unlink_migration_marker(browser_profile)
    # Purge any stale or legacy v10 rows written by chrome-headless-shell on macOS before Chrome 160 seeds v11.
    state_file = profile_dir / "storage_state.json"
    rev_file = browser_profile / ".sau_state_sync_rev"
    expected_state_sha: str | None = None
    rev_mismatch = False
    if state_file.is_file():
        try:
            expected_state_sha = hashlib.sha256(state_file.read_bytes()).hexdigest()
        except OSError:
            expected_state_sha = None
    if expected_state_sha and rev_file.is_file():
        try:
            current_rev = rev_file.read_text(encoding="utf-8", errors="replace").strip()
            rev_mismatch = bool(current_rev != expected_state_sha)
        except OSError:
            rev_mismatch = True
    elif expected_state_sha and req.force_resync:
        rev_mismatch = True
    if req.force_resync or rev_mismatch or _has_incompatible_v10_cookies(browser_profile):
        _purge_cookie_db_files(browser_profile)
    proxy_cfg = _parse_proxy_for_playwright(req.proxy_url)
    kwargs: dict[str, Any] = {
        "headless": True,
        "chromium_sandbox": should_enable_chromium_sandbox(),
    }
    # Always seed browser_profile with full Chrome (NEVER chrome-headless-shell) so Cookie
    # encryption format matches ManualBrowserSessionManager.open() on macOS (v11 vs v10).
    effective_exe = (req.chrome_executable or "").strip()
    if effective_exe and Path(effective_exe).is_file():
        kwargs["executable_path"] = effective_exe
    else:
        kwargs["channel"] = "chrome"
    if proxy_cfg:
        kwargs["proxy"] = proxy_cfg
    cache_dir = create_ephemeral_chrome_cache_dir()
    kwargs["args"] = merge_chrome_args(
        ["--use-mock-keychain", "--password-store=basic"],
        build_lean_chrome_args(cache_dir),
    )
    added = 0
    try:
        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(str(browser_profile), **kwargs)
            try:
                try:
                    await context.add_cookies(cookies)
                    added = len(cookies)
                except Exception:
                    for ck in cookies:
                        try:
                            await context.add_cookies([ck])
                            added += 1
                        except Exception:
                            continue
            finally:
                await context.close()
        if added > 0:
            for marker_name in (".sau_mock_keychain_v1", ".sau_chrome_cookie_sync_v2"):
                marker_path = browser_profile / marker_name
                try:
                    marker_path.write_text("ok\n", encoding="utf-8")
                    _chmod_private(marker_path)
                except OSError:
                    pass
        # Always stamp rev after a clean seed attempt so expired-only cookie sets do not loop-purge.
        if expected_state_sha:
            try:
                rev_file.write_text(expected_state_sha + "\n", encoding="utf-8")
                _chmod_private(rev_file)
            except OSError:
                pass
    finally:
        cleanup_ephemeral_chrome_cache_dir(cache_dir)
        try:
            prune_browser_profile_caches(browser_profile)
        except Exception:
            pass
    return added


def _run_seed_browser_profile(req: RunnerRequest) -> int:
    profile = Path(req.profile_dir).expanduser()
    browser_profile = profile / "browser_profile"
    try:
        lock_ctx = acquire_profile_lock(profile)
        lock_ctx.__enter__()
    except ProfileLockError as exc:
        _emit(make_error_event("platform_risk", f"该账号浏览器目录正被占用：{exc}"))
        return 1
    try:
        count = asyncio.run(_seed_browser_profile_async(req, browser_profile, profile))
        _emit(make_receipt_event(status="success", message=f"已同步 {count} 条 Cookie 到独立浏览器空间"))
        return 0
    except Exception as exc:
        _emit(make_error_event("engine_bug", f"同步 Cookie 到浏览器空间失败：{exc}", retryable=False))
        return 1
    finally:
        lock_ctx.__exit__(None, None, None)


async def _open_browser_async(req: RunnerRequest, browser_profile: Path, profile_dir: Path) -> None:
    from patchright.async_api import async_playwright

    target_url = str(req.target_url or "about:blank").strip()
    if not target_url.startswith(("http://", "https://", "about:")):
        raise ValueError("仅支持 http/https 页面地址")
    browser_profile.mkdir(parents=True, exist_ok=True)
    _chmod_private(browser_profile)
    proxy_cfg = _parse_proxy_for_playwright(req.proxy_url)
    kwargs: dict[str, Any] = {
        "headless": False,
        "no_viewport": True,
        "chromium_sandbox": should_enable_chromium_sandbox(),
        "ignore_default_args": ["--enable-automation"],
        "args": [
            "--disable-blink-features=AutomationControlled",
            "--no-first-run",
            "--no-default-browser-check",
        ],
    }
    if req.chrome_executable and Path(req.chrome_executable).is_file():
        kwargs["executable_path"] = req.chrome_executable
    else:
        kwargs["channel"] = "chrome"
    if proxy_cfg:
        kwargs["proxy"] = proxy_cfg
    cache_dir = create_ephemeral_chrome_cache_dir()
    kwargs["args"] = merge_chrome_args(
        kwargs.get("args"),
        build_lean_chrome_args(cache_dir),
    )
    try:
        async with async_playwright() as p:
            context = await p.chromium.launch_persistent_context(str(browser_profile), **kwargs)
            try:
                cookies = _load_cookies_for_profile_seed(req.platform, profile_dir)
                if cookies:
                    try:
                        await context.add_cookies(cookies)
                    except Exception:
                        for ck in cookies:
                            try:
                                await context.add_cookies([ck])
                            except Exception:
                                continue
                page = context.pages[0] if context.pages else await context.new_page()
                if target_url != "about:blank":
                    await page.goto(target_url, wait_until="domcontentloaded", timeout=30000)
                _emit(make_receipt_event(status="success", message="已打开独立浏览器窗口"))
                closed_event = asyncio.Event()
                context.on("close", lambda *_: closed_event.set())
                while not closed_event.is_set():
                    if not context.pages:
                        break
                    await asyncio.sleep(0.5)
            finally:
                try:
                    await context.close()
                except Exception:
                    pass
    finally:
        cleanup_ephemeral_chrome_cache_dir(cache_dir)
        try:
            prune_browser_profile_caches(browser_profile)
        except Exception:
            pass


def _run_open_browser(req: RunnerRequest) -> int:
    profile = Path(req.profile_dir).expanduser()
    browser_profile = profile / "browser_profile"
    try:
        lock_ctx = acquire_profile_lock(profile)
        lock_ctx.__enter__()
    except ProfileLockError as exc:
        _emit(make_error_event("platform_risk", f"该账号浏览器目录正被占用，请先关闭窗口后重试：{exc}"))
        return 1
    try:
        asyncio.run(_open_browser_async(req, browser_profile, profile))
        return 0
    except Exception as exc:
        _emit(make_error_event("engine_bug", f"打开浏览器失败：{exc}", retryable=False))
        return 1
    finally:
        lock_ctx.__exit__(None, None, None)


def execute_request(req: RunnerRequest) -> int:
    """Dispatch a validated RunnerRequest to the corresponding execution handler."""
    if req.action == "check_account":
        return _run_check_account(req)
    if req.action == "login_account":
        return _run_live_login(req)
    if req.action == "verify_clean_login":
        return _run_verify_clean_login(req)
    if req.action == "seed_browser_profile":
        return _run_seed_browser_profile(req)
    if req.action == "open_browser":
        return _run_open_browser(req)
    if req.action == "verify_work":
        return _run_verify_work(req)
    if req.action == "publish_draft":
        return _run_publish_draft(req)
    if req.action == "delete_work":
        return _run_delete_work(req)
    if req.dry_run:
        return _run_dry_publish(req)
    return _run_live_publish(req)


def main() -> None:
    configure_utf8_stdio()
    try:
        raw = sys.stdin.readline()
        if not raw.strip():
            _emit(make_error_event("user_input", "Empty stdin request"))
            raise SystemExit(1)
        request = RunnerRequest.model_validate_json(raw)
        exit_code = execute_request(request)
        raise SystemExit(exit_code)
    except SystemExit:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        print(f"[sau_runner] fatal error:\n{tb}", file=sys.stderr)
        _emit(make_log_event(tb, level="error"))
        _emit(make_error_event("engine_bug", f"Runner fatal error: {exc}", retryable=False))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
