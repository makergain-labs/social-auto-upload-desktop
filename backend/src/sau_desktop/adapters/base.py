"""Abstract EngineAdapter contract isolating control plane from automation engines."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from sau_desktop.protocol import RunnerEvent, RunnerRequest

EventCallback = Callable[[RunnerEvent], Awaitable[None]]


@dataclass(frozen=True)
class RunnerResult:
    """Outcome of a single short-lived adapter invocation."""

    exit_code: int
    saw_receipt: bool = False
    saw_error: bool = False
    saw_commit_point: bool = False
    cancelled: bool = False
    stderr_tail: str = ""


class EngineAdapter(ABC):
    """Base interface implemented by SauAdapter and future NativeApiAdapter."""

    name: str
    supported_platforms: frozenset[str]

    @abstractmethod
    async def run(
        self,
        request: RunnerRequest,
        on_event: EventCallback,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> RunnerResult:
        """Execute a RunnerRequest, streaming structured RunnerEvents via on_event."""
