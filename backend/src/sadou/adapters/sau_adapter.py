"""SauAdapter: spawns short-lived sau_runner.py subprocesses over JSON Lines."""

from __future__ import annotations

import asyncio
import os
import re
import signal
import subprocess
import sys

from sadou.adapters.base import EngineAdapter, EventCallback, RunnerResult
from sadou.browser import windows_no_window_flags
from sadou.logging_store import strip_ansi
from sadou.platforms import all_platform_keys
from sadou.protocol import RunnerRequest, make_log_event, parse_runner_event

_MAX_STDERR_TAIL_CHARS = 8000
_ERROR_LINE_HINTS = ("error", "traceback", "exception", "failed", "fatal")
_INLINE_DATA_IMAGE_RE = re.compile(r"data:image/[A-Za-z0-9.+-]+;base64,[A-Za-z0-9+/=\s]+")


def _kill_process_tree(proc: asyncio.subprocess.Process) -> None:
    if proc.returncode is not None:
        return
    if os.name != "nt":
        try:
            os.killpg(proc.pid, signal.SIGKILL)
            return
        except (ProcessLookupError, PermissionError, OSError):
            pass
    else:
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=5,
                check=False,
                creationflags=windows_no_window_flags(),
            )
        except Exception:
            pass
    try:
        proc.kill()
    except (ProcessLookupError, PermissionError, OSError):
        pass


class SauAdapter(EngineAdapter):
    """Default v0.1 adapter isolating each upload in a short-lived Python child process."""

    name = "sau_subprocess"
    supported_platforms = all_platform_keys()

    def __init__(self, runner_command: list[str] | None = None) -> None:
        self._uses_default_runner = runner_command is None
        self._runner_command = runner_command or [sys.executable, "-m", "sadou.sau_runner"]

    async def run(
        self,
        request: RunnerRequest,
        on_event: EventCallback,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> RunnerResult:
        runner_env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        if self._uses_default_runner:
            # Flatten the second Python subprocess hop by running vendored sau_cli in-process
            # inside the already-isolated short-lived sau_runner subprocess.
            runner_env.setdefault("SAU_RUNNER_INPROCESS", "1")
        spawn_kwargs: dict[str, object] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "limit": 2 * 1024 * 1024,
            "env": runner_env,
        }
        if os.name != "nt":
            spawn_kwargs["start_new_session"] = True
        else:
            spawn_kwargs["creationflags"] = windows_no_window_flags(
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            )
        proc = await asyncio.create_subprocess_exec(
            *self._runner_command,
            **spawn_kwargs,  # type: ignore[arg-type]
        )

        saw_receipt = False
        saw_error = False
        saw_commit_point = False
        cancelled = False

        async def _watch_cancel() -> None:
            nonlocal cancelled
            if cancel_event is None:
                return
            await cancel_event.wait()
            if proc.returncode is None:
                cancelled = True
                if os.name == "nt":
                    # On Windows, always kill the full process tree so child engines cannot outlive runner.
                    _kill_process_tree(proc)
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=5.0)
                    except (asyncio.TimeoutError, ProcessLookupError):
                        return
                    return
                try:
                    proc.terminate()
                except ProcessLookupError:
                    return
                try:
                    await asyncio.wait_for(proc.wait(), timeout=9.0)
                    return
                except asyncio.TimeoutError:
                    _kill_process_tree(proc)
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=3.0)
                    except (asyncio.TimeoutError, ProcessLookupError):
                        return

        cancel_task = asyncio.create_task(_watch_cancel()) if cancel_event is not None else None
        try:
            assert proc.stdin is not None
            payload_line = (request.model_dump_json() + "\n").encode("utf-8")
            try:
                proc.stdin.write(payload_line)
                await proc.stdin.drain()
                proc.stdin.close()
            except (BrokenPipeError, ConnectionResetError):
                # 引擎一启动就退出了：继续往下读它留下的报错，不让写入失败盖住真正的原因
                pass

            assert proc.stdout is not None
            stderr_chunks: list[bytes] = []

            async def _drain_stderr() -> None:
                if proc.stderr is None:
                    return
                total = 0
                while True:
                    chunk = await proc.stderr.read(4096)
                    if not chunk:
                        break
                    stderr_chunks.append(chunk)
                    total += len(chunk)
                    if total > _MAX_STDERR_TAIL_CHARS * 4:
                        # Keep only the most recent chunks to bound memory.
                        kept = b"".join(stderr_chunks)[-(_MAX_STDERR_TAIL_CHARS * 2) :]
                        stderr_chunks[:] = [kept]
                        total = len(kept)

            stderr_task = asyncio.create_task(_drain_stderr())
            try:
                while True:
                    raw_line = await proc.stdout.readline()
                    if not raw_line:
                        break
                    decoded = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                    event = parse_runner_event(decoded)
                    if event is None:
                        stripped = decoded.strip()
                        if stripped:
                            safe_line = _INLINE_DATA_IMAGE_RE.sub("[QR_IMAGE_REDACTED]", stripped)
                            low = safe_line.lower()
                            lvl = "warning" if any(h in low for h in _ERROR_LINE_HINTS) else "info"
                            await on_event(make_log_event(safe_line, level=lvl))
                        continue
                    if event.event == "commit_point":
                        saw_commit_point = True
                    elif event.event == "receipt":
                        saw_receipt = True
                    elif event.event == "error":
                        saw_error = True
                    await on_event(event)

                exit_code = await proc.wait()
                await stderr_task
            finally:
                if not stderr_task.done():
                    stderr_task.cancel()
                    try:
                        await stderr_task
                    except asyncio.CancelledError:
                        pass

            stderr_tail = strip_ansi(
                _INLINE_DATA_IMAGE_RE.sub(
                    "[QR_IMAGE_REDACTED]",
                    b"".join(stderr_chunks).decode("utf-8", errors="replace")[-_MAX_STDERR_TAIL_CHARS:].strip(),
                )
            )
            return RunnerResult(
                exit_code=exit_code,
                saw_receipt=saw_receipt,
                saw_error=saw_error,
                saw_commit_point=saw_commit_point,
                cancelled=cancelled,
                stderr_tail=stderr_tail,
            )
        finally:
            if cancel_task is not None:
                cancel_task.cancel()
                try:
                    await cancel_task
                except asyncio.CancelledError:
                    pass
            if proc.returncode is None:
                _kill_process_tree(proc)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except (asyncio.TimeoutError, ProcessLookupError):
                    pass
