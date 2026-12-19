"""SauAdapter: spawns short-lived sau_runner.py subprocesses over JSON Lines."""

from __future__ import annotations

import asyncio
import sys

from sau_desktop.adapters.base import EngineAdapter, EventCallback, RunnerResult
from sau_desktop.protocol import RunnerRequest, parse_runner_event


class SauAdapter(EngineAdapter):
    """Default v0.1 adapter isolating each upload in a short-lived Python child process."""

    name = "sau_subprocess"
    supported_platforms = frozenset(
        {
            "douyin",
            "bilibili",
            "xiaohongshu",
            "tencent",
            "kuaishou",
            "baijiahao",
            "toutiao",
            "wechat",
            "weibo",
            "dayu",
            "zhihu",
            "alipay",
            "hupu",
            "xueqiu",
            "tiktok",
            "youtube",
            "instagram",
            "facebook",
            "facebook-page",
            "x",
            "threads",
        }
    )

    def __init__(self, runner_command: list[str] | None = None) -> None:
        self._runner_command = runner_command or [sys.executable, "-m", "sau_desktop.sau_runner"]

    async def run(
        self,
        request: RunnerRequest,
        on_event: EventCallback,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> RunnerResult:
        proc = await asyncio.create_subprocess_exec(
            *self._runner_command,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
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
                try:
                    proc.terminate()
                except ProcessLookupError:
                    return
                try:
                    await asyncio.wait_for(proc.wait(), timeout=3.0)
                except asyncio.TimeoutError:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        return

        cancel_task = asyncio.create_task(_watch_cancel()) if cancel_event is not None else None
        try:
            assert proc.stdin is not None
            payload_line = (request.model_dump_json() + "\n").encode("utf-8")
            proc.stdin.write(payload_line)
            await proc.stdin.drain()
            proc.stdin.close()

            assert proc.stdout is not None
            while True:
                raw_line = await proc.stdout.readline()
                if not raw_line:
                    break
                event = parse_runner_event(raw_line.decode("utf-8", errors="replace"))
                if event is None:
                    continue
                if event.event == "commit_point":
                    saw_commit_point = True
                elif event.event == "receipt":
                    saw_receipt = True
                elif event.event == "error":
                    saw_error = True
                await on_event(event)

            exit_code = await proc.wait()
            stderr_bytes = await proc.stderr.read() if proc.stderr is not None else b""
            stderr_tail = stderr_bytes.decode("utf-8", errors="replace")[-1000:].strip()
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
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
