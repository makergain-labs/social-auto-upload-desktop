"""In-process async EventBus for real-time Server-Sent Events (SSE) broadcast."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any


class EventBus:
    """Fan-out broadcast hub delivering daemon updates to connected SSE clients."""

    def __init__(self, max_queue_size: int = 128) -> None:
        self._max_queue_size = max_queue_size
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def publish(self, event_type: str, data: dict[str, Any]) -> None:
        envelope = {
            "event": event_type,
            "ts": datetime.now(timezone.utc).isoformat(),
            "data": data,
        }
        stale: list[asyncio.Queue[dict[str, Any]]] = []
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(envelope)
            except asyncio.QueueFull:
                # Drop oldest event to keep slow subscribers from blocking the daemon.
                try:
                    queue.get_nowait()
                    queue.put_nowait(envelope)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
                    stale.append(queue)
        for queue in stale:
            self._subscribers.discard(queue)

    async def subscribe(self) -> AsyncIterator[str]:
        """Yield SSE-formatted frames with periodic keepalive heartbeats."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._max_queue_size)
        self._subscribers.add(queue)
        try:
            yield ": connected\n\n"
            while True:
                try:
                    envelope = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    continue
                payload = json.dumps(envelope, ensure_ascii=False)
                yield f"event: {envelope['event']}\ndata: {payload}\n\n"
        finally:
            self._subscribers.discard(queue)
