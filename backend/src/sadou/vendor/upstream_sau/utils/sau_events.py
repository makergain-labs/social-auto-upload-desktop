"""Structured event emitter for sau_runner integration (in-process sink or stdout JSONL)."""

from __future__ import annotations

import json
import os
import sys
import threading
from collections.abc import Callable
from typing import Any

EVENT_PREFIX = "@@SAU_EVENT@@ "

EventSink = Callable[[str, dict[str, Any]], None]

_sink_local = threading.local()


def set_event_sink(sink: EventSink | None) -> EventSink | None:
    """Install a thread-local direct event sink (returns the previous sink)."""
    prev: EventSink | None = getattr(_sink_local, "sink", None)
    _sink_local.sink = sink
    return prev


def get_event_sink() -> EventSink | None:
    """Return the active thread-local direct event sink, if any."""
    return getattr(_sink_local, "sink", None)


def emit_sau_event(event: str, **fields: Any) -> None:
    """Emit a structured event via the active in-process sink or stdout marker."""
    payload: dict[str, Any] = {"event": event}
    for key, value in fields.items():
        if value is not None:
            payload[key] = value
    sink = get_event_sink()
    if sink is not None:
        try:
            sink(event, payload)
        except Exception:
            pass
        return
    if os.environ.get("SAU_DESKTOP_EVENTS", "").strip() != "1":
        return
    try:
        sys.stdout.write(EVENT_PREFIX + json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except OSError:
        pass
