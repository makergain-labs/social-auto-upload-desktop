"""Control-plane service mixin: maintenance."""

from __future__ import annotations

import calendar
import hashlib
import importlib.util
import json
import logging
import os
import platform as py_platform
import re
import shutil
import sqlite3
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from sadou import __version__
from sadou.ai_optimizer import (
    DEFAULT_DEEPSEEK_BASE_URL,
    DEFAULT_DEEPSEEK_MODEL,
    mask_api_key,
    normalize_chat_completions_url,
    optimize_platform_rules,
    optimize_publish_with_ai,
    test_openai_compatible_provider,
)
from sadou.browser import (
    ProfileLockError,
    acquire_profile_lock,
    create_unique_account_profile_dir,
    ensure_account_profile_dir,
    estimate_browser_profile_cache_bytes,
    profile_dir_identity_key,
    prune_browser_profile_caches,
    prune_stale_ephemeral_chrome_caches,
    validate_account_id,
)
from sadou.config import Settings, write_secure_file
from sadou.db import Database, _SAFE_PROFILE_KEY_RE, _extract_safe_profile_key
from sadou.logging_store import (
    default_retention_days,
    parse_upstream_log_line,
    redact_secrets,
    redact_text,
    strip_ansi,
)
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
from sadou.services.common import (
    JSON_SCHEMA_VERSION,
    VALID_PUBLISH_MODES,
    _ACTIVE_BATCH_STATUSES,
    _APP_KV_KEY_RE,
    _APP_KV_MAX_BYTES,
    _DEFAULT_FALSE_KEYS,
    _INTERNAL_IDEMPOTENCY_KEYS,
    _OPTIONAL_EMPTY_STR_KEYS,
    _canonical_idempotency_payload,
    _canonical_utc_iso,
    _clear_attention_dismissed,
    _dedupe_ids,
    _effective_publish_mode,
    _find_duplicate_active_job,
    _is_draft_payload,
    _is_job_attention,
    _is_job_attention_dismissed,
    _is_job_dismissible_attention,
    _is_job_dry_run,
    _is_job_unconfirmed,
    _new_id,
    _parse_and_validate_schedule,
    _parse_iso_utc_safe,
    _public_idempotency_payload_from_draft,
    _row_to_account,
    _row_to_account_group,
    _row_to_ai_provider,
    _row_to_batch,
    _row_to_job,
    _row_to_local_draft,
    _row_to_log,
    _row_to_system_log,
    _row_to_template,
    _stamp_json_v,
    _utc_now,
    effective_publish_mode,
    find_missing_batch_media,
    logger,
    resolve_job_scheduled_at,
)
from sadou.services.identity import (
    _PLATFORM_COOKIE_DOMAINS,
    _cookie_domain_matches,
    _extract_identity_from_profile,
    _inspect_account_auth_modes,
    _is_placeholder_display_name,
    _resolve_synced_display_name,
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


class MaintenanceServiceMixin:
    """Mixin providing maintenance domain operations for ControlPlaneService."""

    def append_system_log(
        self,
        *,
        level: str = "info",
        category: str = "system",
        message: str = "",
        action: str = "",
        platform: str | None = None,
        account_id: str | None = None,
        job_id: str | None = None,
        error_code: str | None = None,
        detail: str = "",
        ts: str | None = None,
    ) -> dict[str, Any]:
        now = ts or _utc_now()
        norm_level = str(level or "info").strip().lower()
        if norm_level not in {"debug", "info", "warning", "error"}:
            norm_level = "info"
        clean_cat = str(category or "system").strip()[:64] or "system"
        clean_action = str(action or "").strip()[:120]
        clean_msg = redact_secrets(str(message or ""))[:2000]
        clean_detail = redact_secrets(str(detail or ""))[:32000]

        with self.db.transaction() as conn:
            cur = conn.execute(
                """
                INSERT INTO system_logs (
                    ts, level, category, action, platform, account_id,
                    job_id, error_code, message, detail
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    now,
                    norm_level,
                    clean_cat,
                    clean_action,
                    platform,
                    account_id,
                    job_id,
                    error_code,
                    clean_msg,
                    clean_detail,
                ),
            )
            row = conn.execute("SELECT * FROM system_logs WHERE id = ?", (cur.lastrowid,)).fetchone()

        # Mirror concise structured line into rotating daemon-YYYY-MM-DD.log.
        cat_logger = logging.getLogger(f"sadou.{clean_cat}")
        ctx_parts = [f"action={clean_action}" if clean_action else ""]
        if platform:
            ctx_parts.append(f"platform={platform}")
        if account_id:
            ctx_parts.append(f"account={account_id}")
        if job_id:
            ctx_parts.append(f"job={job_id}")
        if error_code:
            ctx_parts.append(f"code={error_code}")
        ctx_str = " ".join(p for p in ctx_parts if p)
        log_line = f"[{ctx_str}] {clean_msg}" if ctx_str else clean_msg
        if norm_level == "error":
            cat_logger.error("%s", log_line)
        elif norm_level == "warning":
            cat_logger.warning("%s", log_line)
        else:
            cat_logger.info("%s", log_line)

        assert row is not None
        return _row_to_system_log(row)


    def list_system_logs(
        self,
        *,
        category: str | None = None,
        account_id: str | None = None,
        platform: str | None = None,
        job_id: str | None = None,
        level: str | None = None,
        q: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clamped = max(1, min(1000, int(limit)))
        clauses: list[str] = []
        params: list[Any] = []
        if category and category.strip() and category.strip().lower() != "all":
            clauses.append("category = ?")
            params.append(category.strip())
        if account_id and account_id.strip():
            clauses.append("account_id = ?")
            params.append(account_id.strip())
        if platform and platform.strip():
            clauses.append("platform = ?")
            params.append(platform.strip().lower())
        if job_id and job_id.strip():
            clauses.append("job_id = ?")
            params.append(job_id.strip())
        if level and level.strip() and level.strip().lower() != "all":
            clauses.append("level = ?")
            params.append(level.strip().lower())
        if q and q.strip():
            like = f"%{q.strip()}%"
            clauses.append(
                "(message LIKE ? OR detail LIKE ? OR action LIKE ? OR COALESCE(error_code, '') LIKE ? OR COALESCE(platform, '') LIKE ? OR COALESCE(account_id, '') LIKE ?)"
            )
            params.extend([like, like, like, like, like, like])
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        sql = f"SELECT * FROM system_logs {where} ORDER BY id DESC LIMIT ?"
        params.append(clamped)
        rows = self.db.fetchall(sql, tuple(params))
        return [_row_to_system_log(r) for r in rows]


    def build_diagnostic_bundle(self, job_id: str) -> dict[str, Any]:
        """Export a sanitized diagnostic bundle stripping tokens, cookies, and home paths."""
        job = self.get_job(job_id)
        logs = self.get_job_logs(job_id)
        sys_rows = self.db.fetchall(
            """
            SELECT * FROM system_logs
            WHERE job_id = ? OR (account_id = ? AND account_id IS NOT NULL)
            ORDER BY id DESC
            LIMIT 50
            """,
            (job_id, job["account_id"]),
        )
        return {
            "adapter_version": __version__,
            "exported_at": _utc_now(),
            "environment": {
                "os": py_platform.system(),
                "release": py_platform.release(),
                "machine": py_platform.machine(),
                "python_version": py_platform.python_version(),
            },
            "job": {
                "id": job["id"],
                "batch_id": job["batch_id"],
                "platform": job["platform"],
                "status": job["status"],
                "error_code": job["error_code"],
                "error_detail": redact_text(job["error_detail"]) if job["error_detail"] is not None else None,
                "clicked_publish": job["clicked_publish"],
                "created_at": job["created_at"],
                "updated_at": job["updated_at"],
            },
            "logs": [
                {
                    "ts": entry["ts"],
                    "level": entry["level"],
                    "message": redact_text(entry["message"]),
                }
                for entry in logs
            ],
            "system_logs": [
                {
                    "ts": r["ts"],
                    "level": r["level"],
                    "category": r["category"],
                    "action": r["action"],
                    "error_code": r["error_code"],
                    "message": redact_text(r["message"]),
                    "detail": redact_text(r["detail"]),
                }
                for r in sys_rows
            ],
        }


    def _collect_referenced_media_paths(self, settings: Settings) -> set[Path]:
        """Collect resolved paths under media_dir referenced by drafts, active/retryable, or recent batches."""
        media_root = settings.media_dir.resolve()
        referenced: set[Path] = set()
        recent_cutoff = (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()

        def _maybe_add(raw: Any) -> None:
            if not isinstance(raw, str):
                return
            text = raw.strip()
            if not text:
                return
            try:
                p = Path(text).expanduser().resolve()
                if p.is_relative_to(media_root):
                    referenced.add(p)
            except (OSError, ValueError):
                return

        def _walk_json(obj: Any) -> None:
            if isinstance(obj, str):
                if str(media_root) in obj or obj.startswith(("/", "\\")) or ":" in obj[:3]:
                    _maybe_add(obj)
            elif isinstance(obj, list):
                for item in obj:
                    _walk_json(item)
            elif isinstance(obj, dict):
                for val in obj.values():
                    _walk_json(val)

        with self.db.read() as conn:
            for drow in conn.execute("SELECT data_json FROM local_drafts").fetchall():
                try:
                    _walk_json(json.loads(drow["data_json"] or "{}"))
                except ValueError:
                    pass
            for vrow in conn.execute("SELECT data_json FROM local_draft_versions").fetchall():
                try:
                    _walk_json(json.loads(vrow["data_json"] or "{}"))
                except ValueError:
                    pass
            for kvrow in conn.execute(
                "SELECT value_json FROM app_kv WHERE key = 'batch_publish_autosave'"
            ).fetchall():
                try:
                    _walk_json(json.loads(kvrow["value_json"] or "{}"))
                except ValueError:
                    pass
            batch_rows = conn.execute(
                """
                SELECT b.id, b.video_path, b.media_paths_json, b.cover_map_json,
                       b.composer_snapshot_json, b.created_at
                FROM publish_batches b
                WHERE b.created_at >= ?
                   OR EXISTS (
                       SELECT 1 FROM publish_jobs j
                       WHERE j.batch_id = b.id
                         AND j.status IN ('draft', 'validating', 'queued', 'running', 'waiting_human', 'failed', 'unknown')
                   )
                """,
                (recent_cutoff,),
            ).fetchall()
            for brow in batch_rows:
                _maybe_add(brow["video_path"])
                for col in ("media_paths_json", "cover_map_json", "composer_snapshot_json"):
                    try:
                        _walk_json(json.loads(brow[col] or "{}"))
                    except ValueError:
                        pass
            for jrow in conn.execute(
                """
                SELECT payload_json FROM publish_jobs
                WHERE status IN ('draft', 'validating', 'queued', 'running', 'waiting_human', 'failed', 'unknown')
                   OR created_at >= ?
                """,
                (recent_cutoff,),
            ).fetchall():
                try:
                    _walk_json(json.loads(jrow["payload_json"] or "{}"))
                except ValueError:
                    pass
        return referenced


    def _dir_size_bytes(self, root: Path) -> int:
        if not root.is_dir():
            return 0
        total = 0
        for p in root.rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
        return total


    def _prune_all_unlocked_profile_caches(self, settings: Settings) -> dict[str, int]:
        """Prune regenerable caches inside unlocked browser_profile dirs and stale temp caches."""
        cleaned_profiles = 0
        freed_profile_bytes = 0
        skipped_locked = 0
        profiles_dir = settings.profiles_dir
        try:
            profiles_root = profiles_dir.resolve()
        except OSError:
            profiles_root = profiles_dir
        if profiles_dir.is_dir():
            for child in sorted(profiles_dir.iterdir()):
                try:
                    if child.is_symlink() or not child.is_dir():
                        continue
                    resolved = child.resolve()
                    if not resolved.is_relative_to(profiles_root):
                        continue
                except OSError:
                    continue
                bp = resolved / "browser_profile"
                if not bp.is_dir() or bp.is_symlink():
                    continue
                try:
                    with acquire_profile_lock(resolved):
                        res = prune_browser_profile_caches(bp)
                except ProfileLockError:
                    skipped_locked += 1
                    continue
                except OSError:
                    skipped_locked += 1
                    continue
                if res["skipped_locked"]:
                    skipped_locked += res["skipped_locked"]
                    continue
                if res["deleted_entries"] > 0:
                    cleaned_profiles += 1
                    freed_profile_bytes += res["freed_bytes"]
        temp_res = prune_stale_ephemeral_chrome_caches()
        return {
            "cleaned_profile_caches": cleaned_profiles,
            "freed_profile_cache_bytes": freed_profile_bytes,
            "skipped_locked_profiles": skipped_locked,
            "cleaned_temp_caches": temp_res["cleaned_temp_caches"],
            "freed_temp_cache_bytes": temp_res["freed_bytes"],
        }


    def _estimate_all_profile_cache_bytes(self, settings: Settings) -> int:
        profiles_dir = settings.profiles_dir
        if not profiles_dir.is_dir():
            return 0
        try:
            profiles_root = profiles_dir.resolve()
        except OSError:
            return 0
        total = 0
        for child in profiles_dir.iterdir():
            try:
                if child.is_symlink() or not child.is_dir():
                    continue
                resolved = child.resolve()
                if not resolved.is_relative_to(profiles_root):
                    continue
                bp = resolved / "browser_profile"
                if bp.is_dir() and not bp.is_symlink():
                    total += estimate_browser_profile_cache_bytes(bp)
            except OSError:
                continue
        return total


    def clean_orphan_media(self, settings: Settings) -> dict[str, Any]:
        """Safely delete unreferenced copies inside media_dir, cached thumbnails, and browser caches."""
        media_dir = settings.media_dir.resolve()
        referenced = self._collect_referenced_media_paths(settings)
        deleted_files = 0
        deleted_thumbs = 0
        freed_bytes = 0

        if media_dir.is_dir():
            for p in sorted(media_dir.iterdir()):
                if p.name == ".thumbs" or not p.is_file() or p.name.startswith(".intake."):
                    continue
                resolved = p.resolve()
                if not resolved.is_relative_to(media_dir):
                    continue
                if resolved in referenced:
                    continue
                try:
                    sz = resolved.stat().st_size
                    resolved.unlink()
                    deleted_files += 1
                    freed_bytes += sz
                except OSError:
                    pass

            thumbs_dir = media_dir / ".thumbs"
            if thumbs_dir.is_dir():
                for tp in sorted(thumbs_dir.iterdir()):
                    if not tp.is_file():
                        continue
                    resolved = tp.resolve()
                    if not resolved.is_relative_to(thumbs_dir.resolve()):
                        continue
                    try:
                        sz = resolved.stat().st_size
                        resolved.unlink()
                        deleted_thumbs += 1
                        freed_bytes += sz
                    except OSError:
                        pass

        prof_res = self._prune_all_unlocked_profile_caches(settings)
        freed_bytes += prof_res["freed_profile_cache_bytes"] + prof_res["freed_temp_cache_bytes"]

        return {
            "deleted_files": deleted_files,
            "deleted_thumbs": deleted_thumbs,
            "cleaned_profile_caches": prof_res["cleaned_profile_caches"],
            "freed_profile_cache_bytes": prof_res["freed_profile_cache_bytes"],
            "skipped_locked_profiles": prof_res["skipped_locked_profiles"],
            "freed_bytes": freed_bytes,
        }


    def _collect_active_thumb_keys(self) -> set[str]:
        """Compute thumbnail cache keys for unfinished jobs and drafts so active previews stay intact."""
        active_paths: set[Path] = set()

        def _add_path(raw: Any) -> None:
            if not isinstance(raw, str):
                return
            s = raw.strip()
            if not s:
                return
            try:
                resolved = Path(s).expanduser().resolve()
                if resolved.is_file():
                    active_paths.add(resolved)
            except OSError:
                pass

        with self.db.transaction() as conn:
            for drow in conn.execute("SELECT data_json FROM local_drafts").fetchall():
                try:
                    data = json.loads(drow["data_json"] or "{}")
                except ValueError:
                    continue
                if isinstance(data, dict):
                    _add_path(data.get("videoPath"))
                    _add_path(data.get("video_path"))
            for brow in conn.execute(
                """
                SELECT DISTINCT b.video_path
                FROM publish_batches b
                JOIN publish_jobs j ON j.batch_id = b.id
                WHERE j.status IN ('draft', 'validating', 'queued', 'running', 'waiting_human')
                """
            ).fetchall():
                _add_path(brow["video_path"])

        keys: set[str] = set()
        for target in active_paths:
            try:
                stat = target.stat()
            except OSError:
                continue
            for at in ("0.50", "0.00", "1.00"):
                for width in (320, 480, 640):
                    raw_key = f"{target}:{stat.st_size}:{stat.st_mtime_ns}:{at}:{width}".encode("utf-8")
                    keys.add(hashlib.sha256(raw_key).hexdigest()[:16])
        return keys


    def prune_expired_cache(
        self,
        settings: Settings,
        *,
        retention_days: int = 7,
        now: datetime | None = None,
    ) -> dict[str, int]:
        """Auto-prune completed-post thumbnails older than retention_days and legacy orphan media."""
        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        else:
            current = current.astimezone(timezone.utc)
        cutoff_ts = (current - timedelta(days=max(1, int(retention_days)))).timestamp()

        media_dir = settings.media_dir.resolve()
        deleted_thumbs = 0
        deleted_media_files = 0
        freed_bytes = 0

        if media_dir.is_dir():
            thumbs_dir = media_dir / ".thumbs"
            if thumbs_dir.is_dir():
                active_keys = self._collect_active_thumb_keys()
                thumbs_root = thumbs_dir.resolve()
                for tp in sorted(thumbs_dir.iterdir()):
                    if not tp.is_file():
                        continue
                    resolved = tp.resolve()
                    if not resolved.is_relative_to(thumbs_root):
                        continue
                    if tp.stem in active_keys:
                        continue
                    try:
                        st = resolved.stat()
                    except OSError:
                        continue
                    if st.st_mtime >= cutoff_ts:
                        continue
                    try:
                        resolved.unlink()
                        deleted_thumbs += 1
                        freed_bytes += st.st_size
                    except OSError:
                        pass

            referenced = self._collect_referenced_media_paths(settings)
            for p in sorted(media_dir.iterdir()):
                if p.name == ".thumbs" or not p.is_file() or p.name.startswith(".intake."):
                    continue
                resolved = p.resolve()
                if not resolved.is_relative_to(media_dir):
                    continue
                if resolved in referenced:
                    continue
                try:
                    sz = resolved.stat().st_size
                    resolved.unlink()
                    deleted_media_files += 1
                    freed_bytes += sz
                except OSError:
                    pass

        prof_res = self._prune_all_unlocked_profile_caches(settings)
        freed_bytes += prof_res["freed_profile_cache_bytes"] + prof_res["freed_temp_cache_bytes"]

        return {
            "deleted_thumbs": deleted_thumbs,
            "deleted_media_files": deleted_media_files,
            "cleaned_profile_caches": prof_res["cleaned_profile_caches"],
            "freed_profile_cache_bytes": prof_res["freed_profile_cache_bytes"],
            "cleaned_temp_caches": prof_res["cleaned_temp_caches"],
            "freed_bytes": freed_bytes,
        }


    def _remove_failure_artifacts(self, failures_dir: Path | None, job_ids: list[str]) -> int:
        if failures_dir is None or not job_ids or not failures_dir.is_dir():
            return 0
        removed = 0
        root = failures_dir.resolve()
        for fp in list(failures_dir.iterdir()):
            if not fp.is_file():
                continue
            name = fp.name
            if not any(jid in name for jid in job_ids):
                continue
            try:
                resolved = fp.resolve()
                if resolved.is_relative_to(root):
                    resolved.unlink()
                    removed += 1
            except OSError:
                pass
        return removed


    def delete_batch(self, batch_id: str, *, failures_dir: Path | None = None) -> dict[str, Any]:
        """Delete a single finished publish batch and cascade its jobs & job logs."""
        now = _utc_now()
        with self.db.transaction() as conn:
            brow = conn.execute(
                "SELECT id, title_hint FROM publish_batches WHERE id = ?",
                (batch_id,),
            ).fetchone()
            if brow is None:
                raise NotFoundError(f"Batch not found: {batch_id}")
            jrows = conn.execute(
                "SELECT id, status FROM publish_jobs WHERE batch_id = ?",
                (batch_id,),
            ).fetchall()
            if any(str(r["status"]) in _ACTIVE_BATCH_STATUSES for r in jrows):
                raise InvalidTransitionError("该批次仍有等待中或执行中的任务，请先取消或等待完成后再删除")
            job_ids = [str(r["id"]) for r in jrows]
            conn.execute("DELETE FROM publish_batches WHERE id = ?", (batch_id,))
            conn.execute(
                """
                INSERT INTO system_logs (ts, level, category, action, platform, account_id, job_id, error_code, message, detail)
                VALUES (?, 'info', 'job_action', 'delete_batch', NULL, NULL, NULL, NULL, ?, ?)
                """,
                (
                    now,
                    f"已删除投稿记录批次 {brow['title_hint'] or batch_id}",
                    json.dumps({"batch_id": batch_id, "deleted_jobs": len(job_ids)}, ensure_ascii=False),
                ),
            )
        removed_artifacts = self._remove_failure_artifacts(failures_dir, job_ids)
        return {
            "deleted_batch_id": batch_id,
            "deleted_jobs": len(job_ids),
            "removed_artifacts": removed_artifacts,
        }


    def cleanup_batches(
        self,
        *,
        scope: str = "finished",
        older_than_days: int | None = None,
        include_unknown: bool = False,
        failures_dir: Path | None = None,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        """Bulk-delete finished publish batches according to scope while protecting active jobs."""
        clean_scope = (scope or "finished").strip().lower()
        if clean_scope not in {"dry_run", "older_than_days", "finished"}:
            raise ValueError(f"Unsupported cleanup scope: {clean_scope}")

        days = 7 if older_than_days is None else int(older_than_days)
        if days < 0:
            raise ValueError("older_than_days must be >= 0")

        current = now or datetime.now(timezone.utc)
        if current.tzinfo is None:
            current = current.replace(tzinfo=timezone.utc)
        else:
            current = current.astimezone(timezone.utc)
        cutoff = current - timedelta(days=days)

        now_iso = _utc_now()
        deleted_batch_ids: list[str] = []
        deleted_job_ids: list[str] = []
        with self.db.transaction() as conn:
            batch_rows = conn.execute("SELECT id, created_at FROM publish_batches").fetchall()
            skipped_active = 0
            skipped_unknown = 0
            for brow in batch_rows:
                bid = str(brow["id"])
                job_rows = conn.execute(
                    "SELECT id, status, payload_json, updated_at, work_id FROM publish_jobs WHERE batch_id = ?",
                    (bid,),
                ).fetchall()
                if any(str(jr["status"] or "") in _ACTIVE_BATCH_STATUSES for jr in job_rows):
                    skipped_active += 1
                    continue
                if any(str(jr["status"] or "") == "unknown" for jr in job_rows) and not include_unknown:
                    skipped_unknown += 1
                    continue

                if clean_scope == "dry_run":
                    if not job_rows:
                        continue
                    all_dry = True
                    for jr in job_rows:
                        try:
                            jpayload = json.loads(jr["payload_json"] or "{}")
                        except ValueError:
                            jpayload = {}
                        if not (bool(jpayload.get("dry_run")) or str(jr["work_id"] or "").startswith("dryrun_")):
                            all_dry = False
                            break
                    if not all_dry:
                        continue
                elif clean_scope == "older_than_days":
                    batch_ts = _parse_iso_utc_safe(brow["created_at"])
                    job_ts_list = [_parse_iso_utc_safe(jr["updated_at"]) for jr in job_rows]
                    latest_ts = max([t for t in [batch_ts, *job_ts_list] if t is not None], default=None)
                    if latest_ts is None or latest_ts > cutoff:
                        continue

                deleted_batch_ids.append(bid)
                deleted_job_ids.extend(str(jr["id"]) for jr in job_rows)

            if deleted_batch_ids:
                placeholders = ",".join("?" for _ in deleted_batch_ids)
                conn.execute(
                    f"DELETE FROM publish_batches WHERE id IN ({placeholders})",
                    deleted_batch_ids,
                )
                conn.execute(
                    """
                    INSERT INTO system_logs (ts, level, category, action, platform, account_id, job_id, error_code, message, detail)
                    VALUES (?, 'info', 'job_action', 'cleanup_batches', NULL, NULL, NULL, NULL, ?, ?)
                    """,
                    (
                        now_iso,
                        f"已批量清理 {len(deleted_batch_ids)} 条投稿记录（范围：{clean_scope}）",
                        json.dumps(
                            {
                                "scope": clean_scope,
                                "older_than_days": days if clean_scope == "older_than_days" else None,
                                "include_unknown": include_unknown,
                                "deleted_batches": len(deleted_batch_ids),
                                "deleted_jobs": len(deleted_job_ids),
                                "skipped_active": skipped_active,
                                "skipped_unknown": skipped_unknown,
                            },
                            ensure_ascii=False,
                        ),
                    ),
                )
        removed_artifacts = self._remove_failure_artifacts(failures_dir, deleted_job_ids)
        return {
            "deleted_batches": len(deleted_batch_ids),
            "deleted_jobs": len(deleted_job_ids),
            "skipped_active": skipped_active,
            "skipped_unknown": skipped_unknown,
            "removed_artifacts": removed_artifacts,
        }


    def storage_summary(self, settings: Settings, *, retention_days: int | None = None) -> dict[str, Any]:
        import os
        import sys

        from sadou.upstream_bridge import (
            check_engine_dependencies,
            is_vendored_engine_available,
            resolve_upstream_sau_executable,
        )

        upstream_cmd = resolve_upstream_sau_executable()
        engine_deps = check_engine_dependencies()
        py_exe = Path(sys.executable).resolve()
        bin_dir = Path(sys.executable).parent
        cli_names = ("sadou.exe", "sau-desk.exe") if os.name == "nt" else ("sadou", "sau-desk")
        mcp_names = ("sadou-mcp.exe", "sau-mcp.exe") if os.name == "nt" else ("sadou-mcp", "sau-mcp")
        bundled_cli = next(
            (str((bin_dir / name).resolve()) for name in cli_names if (bin_dir / name).is_file()),
            None,
        )
        bundled_mcp = next(
            (str((bin_dir / name).resolve()) for name in mcp_names if (bin_dir / name).is_file()),
            None,
        )
        # Prefer `python -m sadou.mcp_server` on POSIX because pip-generated console scripts
        # hardcode the build-machine interpreter path in their shebang and break after relocation.
        use_bundled_mcp_wrapper = bool(bundled_mcp and os.name == "nt")
        mcp_config = (
            {"command": bundled_mcp, "args": []}
            if use_bundled_mcp_wrapper and bundled_mcp
            else {"command": str(py_exe), "args": ["-m", "sadou.mcp_server"]}
        )
        db_bytes = 0
        for suffix in ("", "-wal", "-shm"):
            p = Path(str(settings.db_path) + suffix)
            if p.is_file():
                db_bytes += p.stat().st_size

        log_files = []
        log_bytes = 0
        if settings.logs_dir.is_dir():
            for p in sorted(settings.logs_dir.iterdir()):
                if p.is_file() and p.suffix == ".log":
                    sz = p.stat().st_size
                    log_bytes += sz
                    log_files.append({"name": p.name, "size_bytes": sz})

        engine_log_file_count = 0
        if settings.engine_logs_dir.is_dir():
            for p in sorted(settings.engine_logs_dir.iterdir()):
                if p.is_file() and ".log" in p.name:
                    sz = p.stat().st_size
                    log_bytes += sz
                    engine_log_file_count += 1
                    log_files.append({"name": f"engine/{p.name}", "size_bytes": sz})

        failure_artifact_count = 0
        if settings.failures_dir.is_dir():
            for p in sorted(settings.failures_dir.iterdir()):
                if p.is_file():
                    try:
                        log_bytes += p.stat().st_size
                        failure_artifact_count += 1
                    except OSError:
                        continue

        job_log_row = self.db.fetchone("SELECT COUNT(*) AS cnt FROM job_logs")
        job_log_count = int(job_log_row["cnt"]) if job_log_row else 0
        sys_log_row = self.db.fetchone("SELECT COUNT(*) AS cnt FROM system_logs")
        system_log_count = int(sys_log_row["cnt"]) if sys_log_row else 0

        media_dir = settings.media_dir.resolve()
        thumbs_dir = media_dir / ".thumbs"
        thumbs_bytes = self._dir_size_bytes(thumbs_dir)
        profiles_bytes = self._dir_size_bytes(settings.profiles_dir)
        profiles_cache_bytes = self._estimate_all_profile_cache_bytes(settings)
        profiles_core_bytes = max(0, profiles_bytes - profiles_cache_bytes)
        updates_bytes = self._dir_size_bytes(settings.updates_dir)
        evidence_bytes = self._dir_size_bytes(settings.evidence_dir)
        engine_runtime_bytes = self._dir_size_bytes(settings.home_dir / "engine-runtime")
        backups_bytes = self._dir_size_bytes(settings.backups_dir)
        referenced = self._collect_referenced_media_paths(settings)
        media_bytes = 0
        orphan_count = 0
        orphan_bytes = 0
        if media_dir.is_dir():
            for p in media_dir.iterdir():
                if p.name == ".thumbs" or not p.is_file() or p.name.startswith(".intake."):
                    continue
                try:
                    sz = p.stat().st_size
                except OSError:
                    continue
                media_bytes += sz
                if p.resolve() not in referenced:
                    orphan_count += 1
                    orphan_bytes += sz

        return {
            "home_dir": str(settings.home_dir),
            "db_path": str(settings.db_path),
            "db_schema_version": self.db.schema_version(),
            "db_size_bytes": db_bytes,
            "media_size_bytes": media_bytes,
            "thumbs_size_bytes": thumbs_bytes,
            "profiles_size_bytes": profiles_bytes,
            "profiles_cache_bytes": profiles_cache_bytes,
            "profiles_core_bytes": profiles_core_bytes,
            "updates_size_bytes": updates_bytes,
            "evidence_size_bytes": evidence_bytes,
            "engine_runtime_size_bytes": engine_runtime_bytes,
            "backups_size_bytes": backups_bytes,
            "orphan_media_count": orphan_count,
            "orphan_media_bytes": orphan_bytes,
            "profiles_dir": str(settings.profiles_dir),
            "logs_dir": str(settings.logs_dir),
            "media_dir": str(settings.media_dir),
            "log_file_count": len(log_files),
            "engine_log_file_count": engine_log_file_count,
            "failure_artifact_count": failure_artifact_count,
            "log_files": log_files,
            "logs_size_bytes": log_bytes,
            "job_log_count": job_log_count,
            "system_log_count": system_log_count,
            "log_retention_days": retention_days if retention_days is not None else default_retention_days(),
            "token_path": str(settings.token_path),
            "daemon_info_path": str(settings.daemon_info_path),
            "patchright_installed": importlib.util.find_spec("patchright") is not None,
            "upstream_sau_installed": upstream_cmd is not None,
            "upstream_sau_bin": " ".join(upstream_cmd) if upstream_cmd else None,
            "engine_vendored": is_vendored_engine_available(),
            "engine_deps_ok": engine_deps["ok"],
            "engine_missing_deps": engine_deps["missing"],
            "python_executable": str(py_exe),
            "bundled_cli_path": bundled_cli,
            "bundled_mcp_path": bundled_mcp,
            "mcp_config": mcp_config,
        }

