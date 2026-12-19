"""Reserved NativeApiAdapter placeholder for future zero-browser HTTP API platforms."""

from __future__ import annotations

import asyncio

from sau_desktop.adapters.base import EngineAdapter, EventCallback, RunnerResult
from sau_desktop.protocol import RunnerRequest, make_error_event


class NativeApiAdapter(EngineAdapter):
    """Future v0.3+ adapter for official API platforms (e.g. YouTube Data API v3, Bilibili)."""

    name = "native_api"
    supported_platforms = frozenset({"bilibili", "youtube"})

    async def run(
        self,
        request: RunnerRequest,
        on_event: EventCallback,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> RunnerResult:
        await on_event(
            make_error_event(
                "engine_bug",
                f"NativeApiAdapter for '{request.platform}' is reserved for v0.3+ and not enabled yet.",
                retryable=False,
            )
        )
        return RunnerResult(exit_code=1, saw_error=True)
