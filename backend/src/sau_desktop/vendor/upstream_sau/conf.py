"""Dynamic environment-driven configuration for vendored social-auto-upload."""

from __future__ import annotations

import json
import os
from pathlib import Path


def _resolve_base_dir() -> Path:
    raw = os.environ.get("SAU_UPSTREAM_DATA_DIR", "").strip()
    base = Path(raw).expanduser() if raw else Path.home() / ".sau-desktop" / "engine-runtime"
    base.mkdir(parents=True, exist_ok=True)
    (base / "cookies").mkdir(parents=True, exist_ok=True)
    (base / "logs").mkdir(parents=True, exist_ok=True)
    if os.name != "nt":
        try:
            os.chmod(base, 0o700)
        except OSError:
            pass
    return base.resolve()


def _parse_launch_args() -> list[str]:
    raw = os.environ.get("SAU_BROWSER_LAUNCH_ARGS", "").strip()
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            return [str(x) for x in parsed if str(x).strip()]
    except ValueError:
        pass
    return []


BASE_DIR: Path = _resolve_base_dir()
XHS_SERVER: str = os.environ.get("SAU_XHS_SERVER", "http://127.0.0.1:11901").strip()
LOCAL_CHROME_PATH: str = os.environ.get("SAU_CHROME_EXECUTABLE", "").strip()
LOCAL_CHROME_HEADLESS: bool = os.environ.get("SAU_HEADLESS", "1").strip().lower() not in {
    "0",
    "false",
    "no",
}
DEBUG_MODE: bool = os.environ.get("SAU_DEBUG", "0").strip().lower() in {"1", "true", "yes"}
YT_PROXY: str | None = os.environ.get("SAU_PROXY_URL", "").strip() or None
BROWSER_LAUNCH_ARGS: list[str] = _parse_launch_args()
