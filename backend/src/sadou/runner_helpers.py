"""Hardening helpers adopted from dreammis/social-auto-upload upstream PRs.

Consolidated PRs:
  - PR #292 / #297: Tencent optional short-title sanitization & publish verification
  - PR #293: Positive backend auth evidence check (no false-positive cookie checks)
  - PR #315: Cross-platform select-all shortcut (macOS Meta+KeyA vs Control+KeyA)
  - PR #315 / #334: Scheduled publish time read-back verification
  - PR #318: Opt-in repost declaration (never mark original content as repost)
  - PR #328: Exact topic suggestion matching (never blindly click index 0)
"""

from __future__ import annotations

import platform
import re
from collections.abc import Iterable
from datetime import datetime, timedelta, timezone

BEIJING = timezone(timedelta(hours=8))
_DATETIME_TEXT_RE = re.compile(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})[ T](\d{1,2}):(\d{2})")


def select_all_shortcut(system_name: str | None = None) -> str:
    """Return the correct select-all key chord for the host OS (PR #315)."""
    norm = (system_name or platform.system()).lower()
    if norm == "darwin":
        return "Meta+KeyA"
    return "Control+KeyA"


def verify_schedule_readback(
    expected_iso: str,
    displayed_text: str,
    *,
    tolerance_minutes: int = 0,
) -> bool:
    """Verify the UI schedule input actually holds expected_iso after editing (PR #315 / #334)."""
    if not expected_iso or not displayed_text:
        return False
    try:
        expected = datetime.fromisoformat(expected_iso.replace("Z", "+00:00"))
    except ValueError:
        return False
    if expected.tzinfo is None:
        expected = expected.replace(tzinfo=BEIJING)
    expected_bj = expected.astimezone(BEIJING).replace(second=0, microsecond=0)

    match = _DATETIME_TEXT_RE.search(displayed_text)
    if not match:
        return False
    year, month, day, hour, minute = (int(part) for part in match.groups())
    try:
        actual_bj = datetime(year, month, day, hour, minute, tzinfo=BEIJING)
    except ValueError:
        return False

    diff_minutes = abs((actual_bj - expected_bj).total_seconds()) / 60.0
    return diff_minutes <= tolerance_minutes


def pick_exact_topic_suggestion(tag: str, candidates: list[str]) -> int | None:
    """Return index of the exact topic suggestion match, never falling back blindly (PR #328)."""
    target = tag.strip().lstrip("#").strip().casefold()
    if not target:
        return None
    for idx, candidate in enumerate(candidates):
        normalized = candidate.strip().lstrip("#").strip().casefold()
        if normalized == target:
            return idx
    return None


def require_positive_auth_evidence(
    current_url: str,
    *,
    login_url_markers: Iterable[str],
    authenticated_signals: Iterable[bool],
) -> bool:
    """Require absence of login redirect AND at least one positive auth signal (PR #293)."""
    url_lower = (current_url or "").lower()
    if not url_lower:
        return False
    if any(marker.lower() in url_lower for marker in login_url_markers if marker):
        return False
    return any(bool(sig) for sig in authenticated_signals)


def should_declare_repost(repost_source: str | None) -> bool:
    """Only declare repost when an explicit non-empty source is provided (PR #318)."""
    return bool(repost_source and str(repost_source).strip())
