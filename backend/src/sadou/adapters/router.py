"""CompositeAdapter routing requests between NativeApiAdapter and SauAdapter."""

from __future__ import annotations

import asyncio

from sadou.adapters.base import EngineAdapter, EventCallback, RunnerResult
from sadou.adapters.native_api import NativeApiAdapter
from sadou.adapters.sau_adapter import SauAdapter
from sadou.platforms import all_platform_keys
from sadou.protocol import RunnerRequest


class CompositeAdapter(EngineAdapter):
    """Dispatches official-API requests natively and falls back to SauAdapter for browser platforms."""

    name = "composite"
    supported_platforms = all_platform_keys()

    def __init__(
        self,
        *,
        native_adapter: NativeApiAdapter | None = None,
        browser_adapter: SauAdapter | None = None,
    ) -> None:
        self.native_adapter = native_adapter or NativeApiAdapter()
        self.browser_adapter = browser_adapter or SauAdapter()

    def select_adapter(self, request: RunnerRequest) -> EngineAdapter:
        if self.native_adapter.can_handle(request):
            return self.native_adapter
        return self.browser_adapter

    async def run(
        self,
        request: RunnerRequest,
        on_event: EventCallback,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> RunnerResult:
        chosen = self.select_adapter(request)
        return await chosen.run(request, on_event, cancel_event=cancel_event)
