"""Safe read-only accessors for redacted browser failure snapshots stored under logs/failures."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

_PNG_FILENAME_RE = re.compile(r"^[A-Za-z0-9._-]+\.png$")
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_MIN_SAFE_CAPTURE_VERSION = 2
_MAX_META_BYTES = 1024 * 1024


def _strip_url_query_fragment(raw_url: str) -> str:
    text = str(raw_url or "").strip()
    if not text:
        return ""
    try:
        parts = urlsplit(text)
        return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))[:500]
    except ValueError:
        return text.split("?", 1)[0].split("#", 1)[0][:500]


def safe_slug(value: str, fallback: str = "unknown") -> str:
    """Mirror utils.failure_capture._safe_slug so glob pre-filtering always matches."""
    clean = re.sub(r"[^A-Za-z0-9_-]+", "_", (value or "").strip()).strip("_")
    return clean[:48] or fallback


def _is_within_root(candidate: Path, root: Path) -> bool:
    try:
        return candidate.resolve().is_relative_to(root.resolve())
    except (OSError, ValueError):
        return False


def _sanitize_dom_clues(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    errors = raw.get("errors")
    if isinstance(errors, list):
        out["errors"] = [str(item)[:240] for item in errors[:10] if str(item).strip()]
    dialogs = raw.get("dialogs")
    if isinstance(dialogs, list):
        clean_dialogs: list[dict[str, str]] = []
        for item in dialogs[:8]:
            if not isinstance(item, dict):
                continue
            clean_dialogs.append(
                {
                    "tag": str(item.get("tag") or "")[:40],
                    "cls": str(item.get("cls") or "")[:120],
                    "text": str(item.get("text") or "")[:200],
                }
            )
        if clean_dialogs:
            out["dialogs"] = clean_dialogs
    file_inputs = raw.get("file_inputs") if "file_inputs" in raw else raw.get("fileInputs")
    if isinstance(file_inputs, list):
        clean_inputs: list[dict[str, Any]] = []
        for item in file_inputs[:8]:
            if not isinstance(item, dict):
                continue
            clean_inputs.append(
                {
                    "accept": str(item.get("accept") or "")[:120],
                    "visible": bool(item.get("visible", False)),
                }
            )
        if clean_inputs:
            out["file_inputs"] = clean_inputs
    buttons = raw.get("buttons")
    if isinstance(buttons, list):
        out["buttons"] = [str(item)[:100] for item in buttons[:12] if str(item).strip()]
    return out


def _safe_screenshot_exists(failures_root: Path, filename: str) -> bool:
    if not _PNG_FILENAME_RE.fullmatch(filename):
        return False
    candidate = failures_root / filename
    try:
        if candidate.is_symlink() or not candidate.is_file():
            return False
        if not _is_within_root(candidate, failures_root):
            return False
    except OSError:
        return False
    return True


def list_job_failure_snapshots(failures_dir: Path, job_id: str) -> list[dict[str, Any]]:
    """Return whitelisted failure snapshot metadata belonging strictly to ``job_id``."""
    clean_job_id = str(job_id or "").strip()
    if not clean_job_id:
        return []
    root = Path(failures_dir)
    if not root.is_dir():
        return []
    try:
        resolved_root = root.resolve()
    except OSError:
        return []

    slug = safe_slug(clean_job_id)
    snapshots: list[dict[str, Any]] = []

    for meta_path in root.glob(f"*_{slug}.json"):
        try:
            if meta_path.is_symlink() or not meta_path.is_file():
                continue
            if not _is_within_root(meta_path, resolved_root):
                continue
            if meta_path.stat().st_size > _MAX_META_BYTES:
                continue
            meta = json.loads(meta_path.read_text(encoding="utf-8", errors="replace"))
        except (OSError, json.JSONDecodeError, ValueError):
            continue
        if not isinstance(meta, dict):
            continue
        if str(meta.get("job_id") or "") != clean_job_id:
            continue

        raw_version = meta.get("capture_safety_version")
        try:
            safety_version = int(raw_version) if raw_version is not None else 0
        except (TypeError, ValueError):
            safety_version = 0

        ts = str(meta.get("ts") or "")
        snapshot_base: dict[str, Any] = {
            "snapshot_id": meta_path.stem,
            "ts": ts,
            "platform": str(meta.get("platform") or ""),
            "action": str(meta.get("action") or ""),
            "error_type": str(meta.get("error_type") or ""),
        }

        if safety_version < _MIN_SAFE_CAPTURE_VERSION:
            snapshots.append(
                {
                    **snapshot_base,
                    "error_message": "",
                    "legacy_redacted": True,
                    "safe_screenshots": [],
                    "pages": [],
                }
            )
            continue

        raw_safe_list = meta.get("safe_screenshots")
        valid_safe: list[str] = []
        seen_names: set[str] = set()
        if isinstance(raw_safe_list, list):
            for entry in raw_safe_list:
                name = str(entry or "").strip()
                if name and name not in seen_names and _safe_screenshot_exists(resolved_root, name):
                    seen_names.add(name)
                    valid_safe.append(name)

        safe_set = set(valid_safe)
        pages_out: list[dict[str, Any]] = []
        raw_pages = meta.get("pages")
        if isinstance(raw_pages, list):
            for idx, page in enumerate(raw_pages[:4]):
                if not isinstance(page, dict):
                    continue
                redacted_reason = (
                    str(page.get("redacted_reason") or "").strip() or None
                )
                raw_shot = str(page.get("screenshot") or "").strip()
                shot_name = (
                    raw_shot
                    if (not redacted_reason and raw_shot and raw_shot in safe_set)
                    else None
                )
                pages_out.append(
                    {
                        "index": int(page.get("index")) if isinstance(page.get("index"), int) else idx,
                        "url": _strip_url_query_fragment(str(page.get("url") or "")),
                        "title": str(page.get("title") or "")[:200],
                        "text_snippet": "" if redacted_reason else str(page.get("text_snippet") or "")[:800],
                        "dom_clues": {} if redacted_reason else _sanitize_dom_clues(page.get("dom_clues")),
                        "screenshot": shot_name,
                        "redacted_reason": redacted_reason,
                    }
                )

        snapshots.append(
            {
                **snapshot_base,
                "error_message": str(meta.get("error_message") or "")[:1000],
                "legacy_redacted": False,
                "safe_screenshots": valid_safe,
                "pages": pages_out,
            }
        )

    # Assign 1-based attempt index chronologically, then return newest first.
    snapshots.sort(key=lambda item: (item["ts"], item["snapshot_id"]))
    for i, item in enumerate(snapshots, start=1):
        item["attempt_index"] = i
    snapshots.reverse()
    return snapshots


def resolve_job_failure_screenshot(
    failures_dir: Path,
    job_id: str,
    filename: str,
) -> Path | None:
    """Resolve and validate a safe PNG screenshot strictly owned by ``job_id``."""
    clean_name = str(filename or "").strip()
    if not _PNG_FILENAME_RE.fullmatch(clean_name):
        return None
    root = Path(failures_dir)
    if not root.is_dir():
        return None
    try:
        resolved_root = root.resolve()
    except OSError:
        return None

    snapshots = list_job_failure_snapshots(resolved_root, job_id)
    allowed = {
        shot
        for snap in snapshots
        if not snap.get("legacy_redacted")
        for shot in (snap.get("safe_screenshots") or [])
    }
    if clean_name not in allowed:
        return None

    candidate = resolved_root / clean_name
    try:
        if candidate.is_symlink() or not candidate.is_file():
            return None
        resolved_file = candidate.resolve()
        if not resolved_file.is_relative_to(resolved_root):
            return None
        with resolved_file.open("rb") as fh:
            header = fh.read(len(_PNG_MAGIC))
        if header != _PNG_MAGIC:
            return None
    except OSError:
        return None
    return resolved_file
