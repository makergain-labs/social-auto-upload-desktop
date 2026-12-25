"""Safe lazy loader for pure-HTTP official API uploaders in the vendored engine."""

from __future__ import annotations

import importlib
import sys
import threading
from typing import Any

from sadou.upstream_bridge import VENDORED_SAU_DIR

_LOAD_LOCK = threading.Lock()


def load_engine_module(module_name: str) -> Any:
    """Import a vendored engine module without launching Playwright or touching browser globals."""
    with _LOAD_LOCK:
        vendor_str = str(VENDORED_SAU_DIR)
        if vendor_str not in sys.path:
            sys.path.insert(0, vendor_str)
        return importlib.import_module(module_name)
