#!/usr/bin/env python3
"""Deterministic JSON Lines subprocess simulator for 撒豆自动投稿 (Sadou).

Implements the exact stdin/stdout JSONL protocol of ``sadou.sau_runner``
so full-flow E2E simulations can deterministically exercise success, partial
failure + retry, crash-after-commit (``unknown``), ``waiting_human`` captcha
handoff, and slow active jobs without hitting external social platforms.
"""

from __future__ import annotations

import argparse
import json
import os
import signal
import sys
import time
from pathlib import Path
from typing import Any

from sadou.config import configure_utf8_stdio
from sadou.protocol import (
    RunnerRequest,
    make_commit_point_event,
    make_error_event,
    make_log_event,
    make_progress_event,
    make_receipt_event,
    make_waiting_human_event,
)
from sadou.sau_runner import _emit, _run_dry_publish

_STOP = False


def _handle_stop(_signum: int, _frame: Any) -> None:
    global _STOP
    _STOP = True


def _load_rules(path: Path | None) -> list[dict[str, Any]]:
    if path is None or not path.is_file():
        return []
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if isinstance(raw, dict) and isinstance(raw.get("rules"), list):
        return [r for r in raw["rules"] if isinstance(r, dict)]
    if isinstance(raw, list):
        return [r for r in raw if isinstance(r, dict)]
    return []


def _rule_matches(rule: dict[str, Any], req: RunnerRequest) -> bool:
    if "job_id" in rule and rule["job_id"] != req.job_id:
        return False
    if "account_id" in rule and rule["account_id"] != req.account_id:
        return False
    if "platform" in rule and rule["platform"] != req.platform:
        return False
    if "content_type" in rule and rule["content_type"] != req.content_type:
        return False
    if "title_contains" in rule and str(rule["title_contains"]) not in (req.title or ""):
        return False
    return True


def _bump_attempt(state_path: Path | None, key: str) -> int:
    """Increment and return 1-based attempt count with cross-process locking."""
    if state_path is None:
        return 1
    state_path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = state_path.with_suffix(state_path.suffix + ".lock")
    lock_file = open(lock_path, "a+b")
    nt_locked = False
    try:
        if os.name != "nt":
            import fcntl

            fcntl.flock(lock_file.fileno(), fcntl.LOCK_EX)
        else:
            import msvcrt

            lock_file.seek(0, os.SEEK_END)
            if lock_file.tell() == 0:
                lock_file.write(b"0")
                lock_file.flush()
            for _ in range(50):
                try:
                    lock_file.seek(0)
                    msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
                    nt_locked = True
                    break
                except OSError:
                    time.sleep(0.02)
            if not nt_locked:
                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_LOCK, 1)
                nt_locked = True
        data: dict[str, int] = {}
        if state_path.is_file():
            try:
                loaded = json.loads(state_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = {str(k): int(v) for k, v in loaded.items()}
            except (OSError, ValueError, TypeError):
                data = {}
        attempt = data.get(key, 0) + 1
        data[key] = attempt
        tmp = state_path.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        for retry in range(10):
            try:
                os.replace(tmp, state_path)
                break
            except PermissionError:
                if retry == 9:
                    raise
                time.sleep(0.02)
        return attempt
    finally:
        if os.name != "nt":
            try:
                import fcntl

                fcntl.flock(lock_file.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
        elif nt_locked:
            try:
                import msvcrt

                lock_file.seek(0)
                msvcrt.locking(lock_file.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        lock_file.close()


def _emit_success(req: RunnerRequest, *, delay: float = 0.03) -> int:
    _emit(make_log_event(f"[sim] 启动 {req.platform} ({req.content_type}) 任务：{req.title or '(无标题)'}"))
    _emit(make_progress_event(10, "preparing"))
    time.sleep(delay)
    _emit(make_log_event(f"[sim] 上传素材至 {req.platform} 模拟节点"))
    _emit(make_progress_event(45, "uploading"))
    time.sleep(delay)
    _emit(make_log_event("[sim] 填写标题、标签与元数据"))
    _emit(make_progress_event(80, "filling_metadata"))
    time.sleep(delay)
    _emit(make_commit_point_event("[sim] 即将点击发布按钮"))
    _emit(make_progress_event(100, "verifying"))
    work_id = f"sim_{req.platform}_{req.job_id[-8:]}"
    _emit(
        make_receipt_event(
            status="success",
            work_id=work_id,
            work_url=f"https://sim.sadou.local/{req.platform}/{work_id}",
            message=f"[sim] {req.platform} 模拟发布成功",
        )
    )
    return 0


def _sleep_until_stopped(max_seconds: float = 120.0) -> None:
    deadline = time.monotonic() + max_seconds
    while not _STOP and time.monotonic() < deadline:
        time.sleep(0.1)


def main(argv: list[str] | None = None) -> int:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(description="Deterministic JSONL simulator for sau_runner")
    parser.add_argument("--rules", type=Path, default=None, help="Path to JSON rules file")
    parser.add_argument("--state", type=Path, default=None, help="Path to persistent attempt counter JSON")
    args = parser.parse_args(argv)

    signal.signal(signal.SIGTERM, _handle_stop)
    signal.signal(signal.SIGINT, _handle_stop)

    raw_line = sys.stdin.readline()
    if not raw_line.strip():
        _emit(make_error_event("user_input", "Empty stdin request for sim_runner"))
        return 1

    try:
        req = RunnerRequest.model_validate_json(raw_line)
    except Exception as exc:
        _emit(make_error_event("user_input", f"Invalid RunnerRequest: {exc}"))
        return 1

    rules = _load_rules(args.rules)
    matched: dict[str, Any] | None = None
    for rule in rules:
        if _rule_matches(rule, req):
            matched = rule
            break

    # Real dry-run path when no explicit override rule matches.
    if req.dry_run and matched is None:
        return _run_dry_publish(req)

    action = str((matched or {}).get("mode") or "success")
    delay = float((matched or {}).get("delay", 0.03))
    rule_key = str((matched or {}).get("key") or f"{req.job_id}:{req.platform}:{req.title}")
    attempt = _bump_attempt(args.state, rule_key)

    if action == "crash_after_commit" and (matched or {}).get("once") and attempt > 1:
        action = "success"

    if action == "success":
        return _emit_success(req, delay=delay)

    if action == "fail_once":
        if attempt == 1:
            _emit(make_log_event(f"[sim] {req.platform} 模拟首次尝试失败 (attempt=1)"))
            _emit(make_progress_event(25, "uploading"))
            time.sleep(delay)
            _emit(
                # Not "network": the scheduler retries those on its own, and this rule
                # exists to test the retry the user asks for.
                make_error_event(
                    "engine_bug",
                    f"[sim] {req.platform} 首次发布页面没有加载完整",
                    retryable=False,
                )
            )
            return 1
        _emit(make_log_event(f"[sim] {req.platform} 补投第 {attempt} 次尝试"))
        return _emit_success(req, delay=delay)

    if action == "fail_always":
        _emit(make_log_event(f"[sim] {req.platform} 模拟持续失败 (attempt={attempt})"))
        _emit(make_progress_event(20, "uploading"))
        _emit(
            make_error_event(
                "network",
                f"[sim] {req.platform} 上传失败（模拟）",
                retryable=True,
            )
        )
        return 1

    if action == "crash_after_commit":
        _emit(make_log_event(f"[sim] {req.platform} 即将提交发布并模拟断连崩溃"))
        _emit(make_progress_event(80, "filling_metadata"))
        time.sleep(delay)
        _emit(make_commit_point_event("[sim] 已点击发布按钮，模拟进程崩溃丢失回执"))
        sys.stderr.write("sim_runner: simulated crash after commit_point\n")
        sys.stderr.flush()
        return 2

    if action == "waiting_human":
        _emit(make_log_event(f"[sim] {req.platform} 遇到验证码，等待人工处理"))
        _emit(make_progress_event(30, "uploading"))
        _emit(
            make_waiting_human_event(
                reason="captcha",
                message="模拟验证码人工接力",
            )
        )
        _sleep_until_stopped(max_seconds=float((matched or {}).get("hold_seconds", 120.0)))
        return 0 if _STOP else 1

    if action == "wait_publish":
        # 内容填好，等用户点发布。reason=confirm_publish 时把“窗口放到前面”当作用户随后点了发布。
        reason = str((matched or {}).get("reason") or "confirm_publish")
        _emit(make_progress_event(90, "filling_metadata"))
        _emit(make_waiting_human_event(reason=reason, message="[sim] 内容已填好，等你点发布"))
        key = "confirm" if reason == "confirm_publish_app" else "focus"
        deadline = time.monotonic() + float((matched or {}).get("hold_seconds", 120.0))
        while not _STOP and time.monotonic() < deadline:
            try:
                control = json.loads(Path(req.control_path or "").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                control = {}
            if control.get(key):
                time.sleep(float((matched or {}).get("click_delay", 0.1)))
                return _emit_success(req, delay=delay)
            time.sleep(0.05)
        if not _STOP:
            _emit(make_error_event("user_input", "[sim] 一直没有点发布，没有发出去"))
        return 0 if _STOP else 1

    if action == "slow_running":
        _emit(make_log_event(f"[sim] {req.platform} 模拟长耗时上传中"))
        _emit(make_progress_event(20, "uploading"))
        _sleep_until_stopped(max_seconds=float((matched or {}).get("hold_seconds", 120.0)))
        return 0 if _STOP else 1

    _emit(make_error_event("engine_bug", f"Unknown sim_runner mode: {action}"))
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
