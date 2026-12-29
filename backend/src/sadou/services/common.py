"""Shared constants, row mappers, and pure helpers for Sadou control-plane services."""

from __future__ import annotations

import calendar
import hashlib
import json
import logging
import re
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sadou.config import Settings
from sadou.db import _extract_safe_profile_key
from sadou.logging_store import parse_upstream_log_line, strip_ansi
from sadou.services.identity import _inspect_account_auth_modes
from sadou.policies import (
    BEIJING,
    CONTENT_TYPE_LABELS,
    get_platform_policy,
    mask_proxy_url,
    normalize_proxy_url,
    resolve_cover_bundle_for_platform,
    resolve_cover_for_platform,
    resolve_schedule_strategy,
    resolve_tags_for_platform,
    validate_publish_payload,
)
from sadou.state_machine import (
    CANCELLABLE_STATUSES,
    DuplicateJobError,
    ErrorCode,
    InvalidTransitionError,
    JobStatus,
    NotFoundError,
    compute_idempotency_key,
    validate_transition,
)

JSON_SCHEMA_VERSION = 1
logger = logging.getLogger("sadou.service")
_APP_KV_KEY_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_APP_KV_MAX_BYTES = 2 * 1024 * 1024


def _stamp_json_v(data: dict[str, Any] | None) -> dict[str, Any]:
    """Attach a forward-compatible schema version marker `_v` without mutating caller dicts."""
    base = dict(data or {})
    raw_v = base.get("_v")
    if isinstance(raw_v, int) and not isinstance(raw_v, bool) and raw_v >= 1:
        return base
    base["_v"] = JSON_SCHEMA_VERSION
    return base


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _dedupe_ids(raw_ids: list[str] | None) -> list[str]:
    if not raw_ids:
        return []
    seen: set[str] = set()
    result: list[str] = []
    for item in raw_ids:
        clean = str(item).strip()
        if clean and clean not in seen:
            seen.add(clean)
            result.append(clean)
    return result


def _row_to_account_group(
    row: sqlite3.Row,
    *,
    accounts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    excluded_raw = row["excluded_platforms_json"] if "excluded_platforms_json" in row.keys() else "[]"
    members = accounts or []
    return {
        "id": row["id"],
        "name": row["name"],
        "default_tags": json.loads(row["default_tags_json"]),
        "default_ai_declaration": bool(row["default_ai_declaration"]),
        "excluded_platforms": json.loads(excluded_raw or "[]"),
        "account_ids": [m["id"] for m in members],
        "accounts": members,
        "created_at": row["created_at"],
    }


def _row_to_account(
    row: sqlite3.Row,
    *,
    groups: list[dict[str, Any]] | None = None,
    duplicate_uid_account_names: list[str] | None = None,
    resolved_profile_dir: str | None = None,
) -> dict[str, Any]:
    keys = set(row.keys())
    raw_proxy = row["proxy_url"] if "proxy_url" in keys else None
    notes = row["notes"] if "notes" in keys else ""
    raw_key = row["profile_key"] if "profile_key" in keys else None
    joined = groups or []
    eff_profile_dir = resolved_profile_dir or row["profile_dir"]
    api_configured, browser_configured, auth_mode = _inspect_account_auth_modes(
        row["platform"], eff_profile_dir
    )
    return {
        "id": row["id"],
        "platform": row["platform"],
        "display_name": row["display_name"],
        "group_id": row["group_id"],
        "group_ids": [g["id"] for g in joined],
        "groups": joined,
        "profile_dir": eff_profile_dir,
        "profile_key": raw_key or _extract_safe_profile_key(row["profile_dir"]),
        "health_status": row["health_status"],
        "has_proxy": bool(raw_proxy),
        "proxy_url_masked": mask_proxy_url(raw_proxy),
        "notes": notes or "",
        "last_ok_at": row["last_ok_at"],
        "last_checked_at": row["last_checked_at"],
        "created_at": row["created_at"],
        "platform_uid": row["platform_uid"] if "platform_uid" in keys else None,
        "platform_nickname": row["platform_nickname"] if "platform_nickname" in keys else None,
        "platform_avatar_url": row["platform_avatar_url"] if "platform_avatar_url" in keys else None,
        "identity_verified_at": row["identity_verified_at"] if "identity_verified_at" in keys else None,
        "identity_source": row["identity_source"] if "identity_source" in keys else None,
        "duplicate_uid_account_names": list(duplicate_uid_account_names or []),
        "api_configured": api_configured,
        "browser_configured": browser_configured,
        "auth_mode": auth_mode,
    }


def _row_to_job(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    payload = json.loads(row["payload_json"])
    return {
        "id": row["id"],
        "batch_id": row["batch_id"],
        "account_id": row["account_id"],
        "platform": row["platform"],
        "payload": payload,
        "status": row["status"],
        "paused": bool(row["paused"]) if "paused" in keys else False,
        "attention_dismissed": bool(payload.get("attention_dismissed", False)),
        "attention_dismissed_at": payload.get("attention_dismissed_at"),
        "idempotency_key": row["idempotency_key"],
        "work_id": row["work_id"],
        "work_url": row["work_url"],
        "error_code": row["error_code"],
        "error_detail": row["error_detail"],
        "clicked_publish": bool(row["clicked_publish"]),
        "lease_until": row["lease_until"],
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_batch(row: sqlite3.Row) -> dict[str, Any]:
    keys = set(row.keys())
    media_raw = row["media_paths_json"] if "media_paths_json" in keys else "[]"
    groups_raw = row["group_ids_json"] if "group_ids_json" in keys else "[]"
    snapshot_raw = row["composer_snapshot_json"] if "composer_snapshot_json" in keys else "{}"
    try:
        snapshot = json.loads(snapshot_raw or "{}")
        if not isinstance(snapshot, dict):
            snapshot = {}
    except ValueError:
        snapshot = {}
    return {
        "id": row["id"],
        "title_hint": row["title_hint"],
        "content_type": row["content_type"] if "content_type" in keys else "video",
        "video_path": row["video_path"],
        "video_sha256": row["video_sha256"],
        "media_paths": json.loads(media_raw or "[]"),
        "content_body": row["content_body"] if "content_body" in keys else "",
        "article_theme": row["article_theme"] if "article_theme" in keys else "modern",
        "group_ids": json.loads(groups_raw or "[]"),
        "cover_map": json.loads(row["cover_map_json"]),
        "scheduled_at": row["scheduled_at"],
        "ai_declaration": bool(row["ai_declaration"]),
        "composer_snapshot": snapshot,
        "created_at": row["created_at"],
    }


VALID_PUBLISH_MODES: frozenset[str] = frozenset({"automatic", "scheduled", "manual"})


def _parse_and_validate_schedule(
    raw: str | None,
    *,
    require_future: bool = True,
    now: datetime | None = None,
) -> datetime:
    text = str(raw or "").strip()
    if not text:
        raise ValueError("定时发布必须填写有效的 ISO-8601 计划时间")
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("定时发布时间格式无效，请使用 ISO-8601 格式（含时区）") from exc
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    dt_utc = dt.astimezone(timezone.utc)
    if require_future:
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        if dt_utc <= current.astimezone(timezone.utc):
            raise ValueError("定时发布时间必须晚于当前时间")
    return dt_utc


def _row_to_log(row: sqlite3.Row) -> dict[str, Any]:
    level, message = parse_upstream_log_line(
        str(row["message"] or ""),
        default_level=str(row["level"] or "info"),
    )
    return {
        "id": row["id"],
        "job_id": row["job_id"],
        "ts": row["ts"],
        "level": level,
        "message": message,
    }


def _row_to_system_log(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "ts": row["ts"],
        "level": row["level"],
        "category": row["category"],
        "action": row["action"],
        "platform": row["platform"],
        "account_id": row["account_id"],
        "job_id": row["job_id"],
        "error_code": row["error_code"],
        "message": strip_ansi(row["message"]),
        "detail": strip_ansi(row["detail"]),
    }


def _is_job_dry_run(job: dict[str, Any]) -> bool:
    payload = job.get("payload") or {}
    if bool(payload.get("dry_run", False)):
        return True
    work_id = str(job.get("work_id") or "")
    if work_id.startswith("dryrun_"):
        return True
    work_url = str(job.get("work_url") or "")
    if "dry-run.sadou.local" in work_url or "dry-run.sau-desktop.local" in work_url:
        return True
    return False


_ACTIVE_BATCH_STATUSES = frozenset({"draft", "validating", "queued", "running", "waiting_human"})


def _is_job_unconfirmed(job: dict[str, Any]) -> bool:
    return (
        job.get("status") == JobStatus.SUCCESS.value
        and str((job.get("payload") or {}).get("verification_status") or "").strip().lower() == "unconfirmed"
    )


def _is_job_attention_dismissed(job: dict[str, Any]) -> bool:
    return bool(job.get("attention_dismissed") or (job.get("payload") or {}).get("attention_dismissed", False))


def _is_job_dismissible_attention(job: dict[str, Any]) -> bool:
    return (
        (not _is_job_dry_run(job))
        and (not _is_job_attention_dismissed(job))
        and (
            job.get("status") in (JobStatus.FAILED.value, JobStatus.UNKNOWN.value)
            or _is_job_unconfirmed(job)
        )
    )


def _is_job_attention(job: dict[str, Any]) -> bool:
    return (
        (not _is_job_dry_run(job))
        and (not _is_job_attention_dismissed(job))
        and (
            job.get("status") in (JobStatus.FAILED.value, JobStatus.WAITING_HUMAN.value, JobStatus.UNKNOWN.value)
            or _is_job_unconfirmed(job)
        )
    )


def _clear_attention_dismissed(payload: dict[str, Any]) -> bool:
    changed = False
    for key in ("attention_dismissed", "attention_dismissed_at", "attention_dismissed_reason"):
        if payload.pop(key, None) is not None:
            changed = True
    return changed


def _parse_iso_utc_safe(raw: str | None) -> datetime | None:
    if not raw:
        return None
    normalized = str(raw).strip().replace("Z", "+00:00")
    if not normalized:
        return None
    try:
        dt = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def find_missing_batch_media(
    batch: dict[str, Any],
    job_payload: dict[str, Any] | None = None,
) -> list[str]:
    """Return deduplicated local media file paths referenced by a batch/job that no longer exist."""
    candidates: list[str] = []
    ct = str(batch.get("content_type") or "video").strip().lower()
    if ct in {"video", "audio"}:
        vp = str(batch.get("video_path") or "").strip()
        if vp:
            candidates.append(vp)
    elif ct == "image_note":
        raw_mp = batch.get("media_paths")
        if isinstance(raw_mp, list):
            for mp in raw_mp:
                if isinstance(mp, str) and mp.strip():
                    candidates.append(mp.strip())

    cover_map = batch.get("cover_map")
    if isinstance(cover_map, dict):
        for v in cover_map.values():
            if isinstance(v, str) and v.strip():
                candidates.append(v.strip())
            elif isinstance(v, dict):
                for sub in v.values():
                    if isinstance(sub, str) and sub.strip():
                        candidates.append(sub.strip())

    payload = job_payload or {}
    cov = payload.get("cover_path")
    if isinstance(cov, str) and cov.strip():
        candidates.append(cov.strip())
    raw_assets = payload.get("article_assets")
    if isinstance(raw_assets, list):
        for asset in raw_assets:
            if isinstance(asset, str) and asset.strip():
                candidates.append(asset.strip())
            elif isinstance(asset, dict):
                ap = asset.get("path")
                if isinstance(ap, str) and ap.strip():
                    candidates.append(ap.strip())

    missing: list[str] = []
    seen: set[str] = set()
    for raw in candidates:
        if raw in seen:
            continue
        seen.add(raw)
        try:
            if not Path(raw).expanduser().is_file():
                missing.append(raw)
        except OSError:
            missing.append(raw)
    return missing


def _is_draft_payload(payload: dict[str, Any]) -> bool:
    """Return True if a job payload represents a platform draft upload (save_draft or manual mode)."""
    if bool(payload.get("save_draft", False)):
        return True
    return str(payload.get("publish_mode") or "").strip().lower() == "manual"


VALID_COMMIT_MODES = ("manual", "auto")
# 平台明确禁止用工具代替人工点击，只能手动发布
MANUAL_ONLY_PLATFORMS = frozenset({"wechat"})


def resolve_commit_mode(platform: str, payload: dict[str, Any]) -> str:
    """最后那一下发布由谁点。没有指定时一律手动，只有明确选了自动才由软件点。"""
    if bool(payload.get("dry_run", False)) or _is_draft_payload(payload):
        # 模拟演练和“存到平台草稿箱”都不会公开发布
        return "auto"
    if str(platform or "").strip().lower() in MANUAL_ONLY_PLATFORMS:
        return "manual"
    return "auto" if str(payload.get("commit_mode") or "").strip().lower() == "auto" else "manual"


def resolve_job_scheduled_at(
    payload: dict[str, Any],
    batch_scheduled_at: str | None = None,
) -> str | None:
    """Resolve effective scheduled_at, honoring explicit per-job schedule clearing."""
    if payload.get("schedule_cleared"):
        return None
    per_job = payload.get("scheduled_at")
    if per_job is not None and str(per_job).strip():
        return str(per_job).strip()
    if batch_scheduled_at is not None and str(batch_scheduled_at).strip():
        return str(batch_scheduled_at).strip()
    return None


def effective_publish_mode(payload: dict[str, Any], batch_scheduled_at: str | None = None) -> str:
    """Infer effective publish_mode consistently across create, scheduler, analytics, and calendar."""
    raw_mode = payload.get("publish_mode")
    if raw_mode is not None and str(raw_mode).strip():
        return str(raw_mode).strip().lower()
    due_raw = resolve_job_scheduled_at(payload, batch_scheduled_at)
    return "scheduled" if due_raw is not None else "automatic"


_effective_publish_mode = effective_publish_mode


def _canonical_utc_iso(raw: str, *, truncate_minute: bool = False) -> str:
    """Normalize ISO-8601 timestamps to a canonical UTC string so +08:00 and Z match."""
    text = raw.strip()
    try:
        dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        dt = dt.astimezone(timezone.utc)
        if truncate_minute:
            dt = dt.replace(second=0, microsecond=0)
        return dt.isoformat()
    except ValueError:
        return text


_INTERNAL_IDEMPOTENCY_KEYS = frozenset(
    {
        "_v",
        "attention_dismissed",
        "attention_dismissed_at",
        "attention_dismissed_reason",
        "draft_publishing_in_progress",
        "draft_publish_attempt_id",
        "draft_publish_committed",
        "draft_publish_uncertain",
        "draft_published",
        "draft_published_at",
        "origin_save_draft",
        "published_at",
        "commit_mode",
        "waiting",
        "risk_signal",
        "risk_feedback",
        "schedule_cleared",
    }
)


_OPTIONAL_EMPTY_STR_KEYS = frozenset(
    {
        "cover_path",
        "category",
        "originality",
        "creation_statement",
        "repost_source",
        "channel_name",
        "short_title",
        "description",
        "article_author",
        "cover_index",
    }
)


_DEFAULT_FALSE_KEYS = frozenset(
    {
        "dry_run",
        "save_draft",
        "paid_promotion",
        "ai_declaration",
        "allow_high_risk_auto_publish",
    }
)


def _canonical_idempotency_payload(
    payload: dict[str, Any],
    *,
    platform: str,
    batch_scheduled_at: str | None = None,
) -> dict[str, Any]:
    """Normalize equivalent optional/default fields so old/new composer & batch keys match."""
    canonical: dict[str, Any] = {}
    for key, val in payload.items():
        if key in _INTERNAL_IDEMPOTENCY_KEYS or val is None:
            continue
        if key in _OPTIONAL_EMPTY_STR_KEYS and isinstance(val, str) and not val.strip():
            continue
        if key in ("tags", "article_assets") and isinstance(val, list) and len(val) == 0:
            continue
        if key == "content_type" and isinstance(val, str) and val.strip().lower() == "video":
            continue
        if key in _DEFAULT_FALSE_KEYS and val is False:
            continue
        canonical[key] = val

    eff_mode = _effective_publish_mode(payload, batch_scheduled_at)
    eff_sched = resolve_job_scheduled_at(payload, batch_scheduled_at)
    if _is_draft_payload(payload):
        # Unify manual-mode drafts and automatic+save_draft=true drafts under one identity.
        canonical["publish_mode"] = "manual"
        canonical["save_draft"] = True
        canonical.pop("scheduled_at", None)
        canonical.pop("schedule_strategy", None)
    elif eff_mode == "scheduled":
        canonical["publish_mode"] = "scheduled"
        if eff_sched is not None:
            # Truncate to minute precision because upstream native scheduling accepts HH:MM only.
            canonical["scheduled_at"] = _canonical_utc_iso(eff_sched, truncate_minute=True)
        # Keep execution strategy out of publication identity so local vs platform cannot duplicate.
        canonical.pop("schedule_strategy", None)
    else:
        canonical["publish_mode"] = "automatic"
        canonical.pop("scheduled_at", None)
        canonical.pop("schedule_strategy", None)
    return canonical


def _public_idempotency_payload_from_draft(
    payload: dict[str, Any],
    *,
    platform: str,
) -> dict[str, Any]:
    """Build the equivalent public immediate-publish canonical payload for a draft job."""
    pub_payload = {k: v for k, v in payload.items() if k not in _INTERNAL_IDEMPOTENCY_KEYS}
    pub_payload.pop("save_draft", None)
    pub_payload["publish_mode"] = "automatic"
    return _canonical_idempotency_payload(pub_payload, platform=platform, batch_scheduled_at=None)


def _find_duplicate_active_job(
    conn: sqlite3.Connection,
    *,
    video_sha256: str,
    account_id: str,
    platform: str,
    canonical_key: str,
    extra_keys: tuple[str, ...] = (),
    exclude_job_id: str | None = None,
) -> sqlite3.Row | None:
    """Detect active duplicate jobs across both indexed keys and canonicalized legacy payloads."""
    lookup_keys = tuple(dict.fromkeys((canonical_key, *extra_keys)))
    placeholders = ", ".join("?" for _ in lookup_keys)
    params: list[Any] = [*lookup_keys]
    sql = f"""
        SELECT id, status FROM publish_jobs
        WHERE idempotency_key IN ({placeholders})
          AND status NOT IN ('failed', 'cancelled')
    """
    if exclude_job_id is not None:
        sql += " AND id != ?"
        params.append(exclude_job_id)
    sql += " LIMIT 1"
    direct = conn.execute(sql, tuple(params)).fetchone()
    if direct is not None:
        return direct

    peer_sql = """
        SELECT j.id, j.status, j.payload_json, b.scheduled_at AS batch_scheduled_at
        FROM publish_jobs j
        JOIN publish_batches b ON b.id = j.batch_id
        WHERE j.account_id = ?
          AND j.platform = ?
          AND b.video_sha256 = ?
          AND j.status NOT IN ('failed', 'cancelled')
    """
    peer_params: list[Any] = [account_id, platform, video_sha256]
    if exclude_job_id is not None:
        peer_sql += " AND j.id != ?"
        peer_params.append(exclude_job_id)
    for peer in conn.execute(peer_sql, tuple(peer_params)).fetchall():
        try:
            peer_payload = json.loads(peer["payload_json"] or "{}")
            if not isinstance(peer_payload, dict):
                continue
        except ValueError:
            continue
        peer_canon = _canonical_idempotency_payload(
            peer_payload,
            platform=platform,
            batch_scheduled_at=peer["batch_scheduled_at"],
        )
        peer_key = compute_idempotency_key(video_sha256, account_id, platform, peer_canon)
        if peer_key == canonical_key:
            return peer
        if (
            peer_payload.get("draft_publishing_in_progress")
            or peer_payload.get("draft_publish_uncertain")
            or peer_payload.get("draft_publish_committed")
            or peer_payload.get("draft_published")
        ):
            peer_pub_canon = _public_idempotency_payload_from_draft(peer_payload, platform=platform)
            peer_pub_key = compute_idempotency_key(video_sha256, account_id, platform, peer_pub_canon)
            if peer_pub_key == canonical_key:
                return peer
    return None


def _row_to_template(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "content_type": row["content_type"],
        "group_ids": json.loads(row["group_ids_json"] or "[]"),
        "account_ids": json.loads(row["account_ids_json"] or "[]"),
        "category": row["category"] or "",
        "tags": json.loads(row["tags_json"] or "[]"),
        "description_suffix": row["description_suffix"] or "",
        "originality": row["originality"] or "",
        "creation_statement": row["creation_statement"] or "",
        "default_publish_mode": row["default_publish_mode"] or "immediate",
        "default_schedule_time": row["default_schedule_time"] or "18:00",
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_local_draft(row: sqlite3.Row) -> dict[str, Any]:
    try:
        data = json.loads(row["data_json"] or "{}")
        if not isinstance(data, dict):
            data = {}
    except ValueError:
        data = {}
    return {
        "id": row["id"],
        "title": row["title"] or "",
        "content_type": row["content_type"] or "video",
        "data": data,
        "is_autosave": bool(row["is_autosave"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }


def _row_to_ai_provider(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "kind": row["kind"],
        "base_url": row["base_url"],
        "model": row["model"],
        "keychain_ref": row["keychain_ref"],
        "enabled": bool(row["enabled"]),
    }
