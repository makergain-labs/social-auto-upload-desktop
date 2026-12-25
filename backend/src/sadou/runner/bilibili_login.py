"""Runner module: bilibili_login."""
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

from sadou.runner.events import (
    PLATFORM_LOGIN_URLS,
    _chmod_private,
    _emit,
    _ensure_engine_ready,
    _run_check_account,
    _validate_local_credential_file,
)


def _stream_upstream_command(req: RunnerRequest, *, allow_fallback_commit: bool = True) -> int:
    from sadou.runner.engine_exec import _stream_upstream_command as _impl

    return _impl(req, allow_fallback_commit=allow_fallback_commit)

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
    """Run Bilibili TV QR code login in-app and verify/commit via pure-Python native client."""
    from sadou.bilibili_qr_login import (
        build_biliup_cookie_payload,
        create_http_session,
        poll_tv_qrcode,
        request_tv_qrcode,
    )

    profile = Path(req.profile_dir).expanduser().resolve()
    profile.mkdir(parents=True, exist_ok=True)
    cred_file = account_credential_path("bilibili", profile)

    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    try:
        from uploader.bilibili_uploader.native_client import bilibili_check_auth
    except Exception as exc:
        _emit(make_error_event("engine_bug", f"无法加载 B 站原生登录模块：{exc}", retryable=False))
        return 1

    try:
        _, clean_proxy = _build_bilibili_env_and_proxy(req.proxy_url)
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

                verify_timeout = max(5.0, min(15.0, deadline - time.monotonic()))
                check_res = bilibili_check_auth(
                    temp_cred,
                    proxy=clean_proxy,
                    allow_refresh=False,
                    timeout=verify_timeout,
                )

                if cancelled or time.monotonic() >= deadline:
                    break

                if not check_res.get("valid"):
                    is_net = bool(check_res.get("network_error"))
                    reason = redact_secrets(str(check_res.get("reason") or "登录态校验未通过"))[:500]
                    _emit(
                        make_error_event(
                            "network" if is_net else "auth_required",
                            f"B 站凭证校验未通过：{reason}。请重试或改用「备用终端登录」。",
                            retryable=is_net,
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

