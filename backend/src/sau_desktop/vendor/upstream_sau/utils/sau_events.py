"""Structured stdout event emitter for sau_runner subprocess integration."""

from __future__ import annotations

import json
import os
import sys
from typing import Any

EVENT_PREFIX = "@@SAU_EVENT@@ "


def emit_sau_event(event: str, **fields: Any) -> None:
    """Emit a single-line JSON event marker only when driven by SAU Desktop."""
    if os.environ.get("SAU_DESKTOP_EVENTS", "").strip() != "1":
        return
    payload: dict[str, Any] = {"event": event}
    for key, value in fields.items():
        if value is not None:
            payload[key] = value
    try:
        sys.stdout.write(EVENT_PREFIX + json.dumps(payload, ensure_ascii=False) + "\n")
        sys.stdout.flush()
    except OSError:
        pass
