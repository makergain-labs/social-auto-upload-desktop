"""Runner module: engine_exec."""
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

from sadou.runner.error_classifier import (
    _classify_upstream_error,
    _infer_progress_from_log_line,
)
from sadou.runner.events import (
    _STRUCTURED_COMMIT_PUBLISH_TARGETS,
    _chmod_private,
    _emit,
    _ensure_engine_ready,
    _should_emit_fallback_commit,
    _validate_local_credential_file,
    _validate_official_api_credential,
    set_protocol_stdout,
)

_REAL_SUBPROCESS_POPEN = subprocess.Popen


_WAITING_GRACE_SECONDS = 900.0


class _Deadline:
    """执行时限。等用户点发布或过验证码的时间不算进去。"""

    def __init__(self, req: RunnerRequest, on_timeout: Callable[[], None] | None = None) -> None:
        self._base = max(1.0, float(req.timeout_seconds))
        self._manual_wait = float(req.manual_wait_seconds)
        self._at = time.monotonic() + self._base
        self.on_timeout = on_timeout
        self._timer: threading.Timer | None = None
        self._stopped = False

    @property
    def expired(self) -> bool:
        return time.monotonic() > self._at

    def note_event(self, evt: RunnerEvent) -> None:
        if evt.event == "waiting_human":
            wait = self._manual_wait if evt.reason == "confirm_publish" else 0.0
            self._at = max(self._at, time.monotonic() + wait + _WAITING_GRACE_SECONDS)
        elif evt.event == "commit_point":
            # 点完之后用户可能还要确认弹窗或过验证
            self._at = time.monotonic() + max(self._base, _WAITING_GRACE_SECONDS)

    def start(self) -> None:
        if self._stopped:
            return
        self._timer = threading.Timer(max(0.05, self._at - time.monotonic()), self._fire)
        self._timer.daemon = True
        self._timer.start()

    def _fire(self) -> None:
        if self._stopped:
            return
        if not self.expired and self._at - time.monotonic() > 0.02:
            self.start()
            return
        if self.on_timeout is not None:
            self.on_timeout()

    def cancel(self) -> None:
        self._stopped = True
        if self._timer is not None:
            self._timer.cancel()


def _is_inprocess_engine_eligible(cmd: list[str]) -> bool:
    """Return True when single-process vendored execution is opted-in and safe."""
    if os.environ.get("SAU_RUNNER_INPROCESS", "").strip() != "1":
        return False
    if os.environ.get("SAU_UPSTREAM_BIN", "").strip():
        return False
    if subprocess.Popen is not _REAL_SUBPROCESS_POPEN:
        return False
    if len(cmd) < 3:
        return False
    try:
        return Path(cmd[1]).resolve() == VENDORED_SAU_CLI.resolve() and Path(cmd[0]).resolve() == Path(sys.executable).resolve()
    except OSError:
        return False


def _run_vendored_engine_in_process(
    cmd: list[str],
    env: dict[str, str],
    *,
    handle_line: Callable[[str], None],
    handle_event_dict: Callable[[str, dict[str, Any]], None],
    timeout_seconds: int,
    deadline: _Deadline | None = None,
) -> tuple[int, bool]:
    """Execute vendored sau_cli directly inside the current isolated runner process."""
    import importlib

    prev_env = dict(os.environ)
    prev_stdout = sys.stdout
    prev_stderr = sys.stderr
    prev_sink = None
    sau_events_mod = None
    timed_out = False
    added_sys_path = False
    exit_code = 0

    class _LineForwarder(io.TextIOBase):
        def __init__(self) -> None:
            self._buf = ""
            self._in_emit = False

        def write(self, s: str) -> int:
            if not s or self._in_emit:
                return len(s) if s else 0
            self._buf += s
            while "\n" in self._buf:
                line, self._buf = self._buf.split("\n", 1)
                self._in_emit = True
                try:
                    handle_line(line)
                finally:
                    self._in_emit = False
            return len(s)

        def flush(self) -> None:
            if self._buf and not self._in_emit:
                line, self._buf = self._buf, ""
                self._in_emit = True
                try:
                    handle_line(line)
                finally:
                    self._in_emit = False

        def isatty(self) -> bool:
            return False

    forwarder = _LineForwarder()
    current_thread = threading.current_thread()
    prev_protocol_stdout = set_protocol_stdout(prev_stdout)

    def _on_timeout() -> None:
        nonlocal timed_out
        timed_out = True
        if os.name != "nt":
            try:
                os.kill(os.getpid(), signal.SIGTERM)
            except OSError:
                pass

    if deadline is not None:
        deadline.on_timeout = _on_timeout
        watchdog: Any = deadline
    else:
        watchdog = threading.Timer(max(1.0, float(timeout_seconds)), _on_timeout)
        watchdog.daemon = True
    watchdog.start()
    try:
        os.environ.clear()
        os.environ.update(env)
        vendor_str = str(VENDORED_SAU_DIR)
        if vendor_str not in sys.path:
            sys.path.insert(0, vendor_str)
            added_sys_path = True
        if "conf" in sys.modules:
            importlib.reload(sys.modules["conf"])
        else:
            importlib.import_module("conf")

        try:
            sau_events_mod = importlib.import_module("utils.sau_events")
            prev_sink = sau_events_mod.set_event_sink(handle_event_dict)
        except Exception:
            sau_events_mod = None

        sys.stdout = forwarder  # type: ignore[assignment]
        sys.stderr = forwarder  # type: ignore[assignment]

        sau_cli = importlib.import_module("sau_cli")
        try:
            from utils.browser_hook import install_browser_executable_override

            install_browser_executable_override()
        except Exception:
            pass
        try:
            from utils.failure_capture import install_failure_capture

            install_failure_capture()
        except Exception:
            pass

        parser = sau_cli.build_parser()
        args = parser.parse_args(cmd[2:])
        exit_code = int(asyncio.run(sau_cli.dispatch(args)) or 0)
    except SystemExit as exc:
        code = exc.code
        exit_code = int(code) if isinstance(code, int) else (0 if code is None else 1)
    except Exception:
        tb = traceback.format_exc()
        for line in tb.splitlines():
            handle_line(line)
        exit_code = 1
    finally:
        watchdog.cancel()
        forwarder.flush()
        sys.stdout = prev_stdout
        sys.stderr = prev_stderr
        set_protocol_stdout(prev_protocol_stdout)
        if sau_events_mod is not None:
            try:
                sau_events_mod.set_event_sink(prev_sink)
            except Exception:
                pass
        os.environ.clear()
        os.environ.update(prev_env)
        if added_sys_path:
            try:
                sys.path.remove(str(VENDORED_SAU_DIR))
            except ValueError:
                pass
        _ = current_thread
    return exit_code, timed_out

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


def _classify_login_check(lines: list[str], code: str, message: str) -> tuple[str, str]:
    """检测命令失败时，分清“确认失效”和“网页没打开、没查清”。"""
    for line in reversed(lines):
        if "[login-check] inconclusive" in line:
            return "network", f"网页没有正常打开，这次没查清登录状态（{line.split(':', 1)[-1].strip()[:200]}）"
    for line in reversed(lines):
        if "[login-check] expired" in line:
            reason = line.split(":", 1)[-1].strip()[:200]
            return "auth_required", f"登录已失效，请点「扫码登录」重新登录（{reason}）"
    if code == "engine_bug" and lines and lines[-1].strip() == "invalid":
        return "auth_required", "登录已失效，请点「扫码登录」重新登录"
    return code, message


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

            is_custom_upstream_bin = bool(os.environ.get("SAU_UPSTREAM_BIN", "").strip())
            # 手动发布时只认“用户点了”这个信号，不能从日志里猜
            use_fallback_commit = allow_fallback_commit and req.commit_mode != "manual" and (
                is_custom_upstream_bin
                or (req.platform.strip().lower(), req.action) not in _STRUCTURED_COMMIT_PUBLISH_TARGETS
            )
            current_pct = 15
            last_prog_msg = ""
            timed_out_by_timer = False
            deadline = _Deadline(req)
            engine_reported_error = False

            def _handle_event_obj(evt: RunnerEvent) -> None:
                nonlocal emitted_commit, current_pct, last_prog_msg, engine_reported_error
                deadline.note_event(evt)
                if evt.event == "commit_point":
                    emitted_commit = True
                elif evt.event == "error":
                    engine_reported_error = True
                elif evt.event == "progress" and evt.percent is not None:
                    current_pct = max(current_pct, int(evt.percent))
                    if evt.message:
                        last_prog_msg = evt.message
                _emit(evt)

            def _handle_event_dict(_event_name: str, payload: dict[str, Any]) -> None:
                try:
                    evt = RunnerEvent.model_validate(payload)
                except Exception:
                    return
                _handle_event_obj(evt)

            def _handle_stdout_line(raw_line: str) -> None:
                nonlocal emitted_commit, current_pct, last_prog_msg
                stripped = raw_line.rstrip("\r\n")
                if stripped.startswith(SAU_EVENT_PREFIX):
                    json_part = stripped[len(SAU_EVENT_PREFIX) :]
                    evt = parse_runner_event(json_part)
                    if evt is not None:
                        _handle_event_obj(evt)
                        return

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

            if _is_inprocess_engine_eligible(cmd):
                exit_code, timed_out_by_timer = _run_vendored_engine_in_process(
                    cmd,
                    env,
                    handle_line=_handle_stdout_line,
                    handle_event_dict=_handle_event_dict,
                    timeout_seconds=req.timeout_seconds,
                    deadline=deadline,
                )
                if timed_out_by_timer or deadline.expired:
                    _emit(make_error_event("network", f"执行引擎超时（>{req.timeout_seconds}s）"))
                    return 1
            else:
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

                def _on_timeout() -> None:
                    nonlocal timed_out_by_timer
                    timed_out_by_timer = True
                    _terminate_child_proc(proc)

                deadline.on_timeout = _on_timeout
                watchdog = deadline
                watchdog.start()
                try:
                    assert proc.stdout is not None
                    for raw_line in proc.stdout:
                        if cancelled_by_signal or timed_out_by_timer or deadline.expired:
                            break
                        _handle_stdout_line(raw_line)
                finally:
                    watchdog.cancel()

                if timed_out_by_timer or deadline.expired:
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
                if req.action == "check_account":
                    code, message = _classify_login_check(collected_lines, code, message)
                _emit(
                    make_log_event(
                        f"执行引擎异常退出 (exit_code={exit_code}, code={code}): {message}",
                        level="error",
                    )
                )
                # 引擎已经说清楚原因（例如用户关掉了窗口）时，不再用猜出来的原因盖掉它
                if not engine_reported_error:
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

