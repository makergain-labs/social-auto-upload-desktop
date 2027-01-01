"""Control-plane service mixin: publishing."""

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
    auto_publish_closed_message,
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
    MANUAL_ONLY_PLATFORMS,
    VALID_COMMIT_MODES,
    resolve_commit_mode,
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
from sadou.video_limits import check_video_limits


def _waiting_failure_code(payload_json: str | None) -> str:
    """等用户操作时中断，失败原因取决于当时在等什么。"""
    waiting = json.loads(payload_json or "{}").get("waiting")
    reason = str(waiting.get("reason") or "") if isinstance(waiting, dict) else ""
    if reason in {"confirm_publish", "confirm_publish_app"}:
        return ErrorCode.USER_INPUT.value
    if reason in {"sms_code", "security_check"}:
        return ErrorCode.PLATFORM_RISK.value
    return ErrorCode.AUTH_REQUIRED.value


class PublishingServiceMixin:
    """Mixin providing publishing domain operations for ControlPlaneService."""

    def _append_log(
        self,
        conn: sqlite3.Connection,
        job_id: str,
        level: str,
        message: str,
        ts: str | None = None,
    ) -> None:
        conn.execute(
            "INSERT INTO job_logs (job_id, ts, level, message) VALUES (?, ?, ?, ?)",
            (job_id, ts or _utc_now(), level, strip_ansi(message)),
        )


    def _fetch_job_row(self, conn: sqlite3.Connection, job_id: str) -> sqlite3.Row:
        row = conn.execute("SELECT * FROM publish_jobs WHERE id = ?", (job_id,)).fetchone()
        if row is None:
            raise NotFoundError(f"Job not found: {job_id}")
        return row


    def recover_stale_jobs(self) -> dict[str, int]:
        """Recover orphaned running/waiting_human jobs on daemon startup.

        - All `running` jobs become `unknown` (never blindly queued or failed).
        - `waiting_human` jobs become `unknown` if clicked_publish=1, else `failed(auth_required)`.
        """
        now = _utc_now()
        running_to_unknown = 0
        waiting_human_to_unknown = 0
        waiting_human_to_failed = 0

        with self.db.transaction() as conn:
            running_rows = conn.execute(
                "SELECT id FROM publish_jobs WHERE status = ?",
                (JobStatus.RUNNING.value,),
            ).fetchall()
            for row in running_rows:
                job_id = row["id"]
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        lease_until = NULL,
                        error_detail = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        JobStatus.UNKNOWN.value,
                        "Daemon restarted while job was running; manual verification required before retrying",
                        now,
                        job_id,
                    ),
                )
                self._append_log(
                    conn,
                    job_id,
                    "warning",
                    "Recovered stale running job as unknown after daemon restart",
                    ts=now,
                )
                running_to_unknown += 1

            waiting_rows = conn.execute(
                "SELECT id, clicked_publish, payload_json FROM publish_jobs WHERE status = ?",
                (JobStatus.WAITING_HUMAN.value,),
            ).fetchall()
            for row in waiting_rows:
                job_id = row["id"]
                if row["clicked_publish"]:
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            lease_until = NULL,
                            error_detail = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            JobStatus.UNKNOWN.value,
                            "Daemon restarted while waiting for human verification after commit point; manual verification required",
                            now,
                            job_id,
                        ),
                    )
                    self._append_log(
                        conn,
                        job_id,
                        "warning",
                        "Recovered stale waiting_human job (post-commit) as unknown after daemon restart",
                        ts=now,
                    )
                    waiting_human_to_unknown += 1
                else:
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            error_code = ?,
                            error_detail = ?,
                            lease_until = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            JobStatus.FAILED.value,
                            _waiting_failure_code(row["payload_json"]),
                            (
                                "撒豆重启过，发布窗口已经关闭，这条没有发出去。想发的话点「重试」"
                                if _waiting_failure_code(row["payload_json"]) == ErrorCode.USER_INPUT.value
                                else "Daemon restarted while waiting for human verification"
                            ),
                            now,
                            job_id,
                        ),
                    )
                    self._append_log(
                        conn,
                        job_id,
                        "warning",
                        "Recovered stale waiting_human job (pre-commit) as failed:auth_required after daemon restart",
                        ts=now,
                    )
                    waiting_human_to_failed += 1

            # Recover interrupted platform-draft publish attempts conservatively as unknown,
            # because the daemon may have crashed after handoff before persisting the commit event.
            stale_draft_rows = conn.execute(
                "SELECT id, status, clicked_publish, payload_json FROM publish_jobs WHERE payload_json LIKE '%draft_publishing_in_progress%'"
            ).fetchall()
            for row in stale_draft_rows:
                job_id = row["id"]
                payload = json.loads(row["payload_json"] or "{}")
                if not payload.pop("draft_publishing_in_progress", None):
                    continue
                payload.pop("draft_publish_committed", None)
                payload.pop("draft_publish_attempt_id", None)
                payload["draft_publish_uncertain"] = True
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        payload_json = ?,
                        error_detail = COALESCE(error_detail, ?),
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        JobStatus.UNKNOWN.value,
                        json.dumps(payload, sort_keys=True, ensure_ascii=False),
                        "Daemon restarted while publishing platform draft; manual verification required",
                        now,
                        job_id,
                    ),
                )
                self._append_log(
                    conn,
                    job_id,
                    "warning",
                    "Recovered interrupted platform draft publish as unknown after daemon restart",
                    ts=now,
                )

        return {
            "running_to_unknown": running_to_unknown,
            "waiting_human_to_unknown": waiting_human_to_unknown,
            "waiting_human_to_failed": waiting_human_to_failed,
        }


    def list_batches(self) -> list[dict[str, Any]]:
        with self.db.read() as conn:
            batch_rows = conn.execute(
                "SELECT * FROM publish_batches ORDER BY created_at DESC, id DESC"
            ).fetchall()
            job_rows = conn.execute(
                "SELECT * FROM publish_jobs ORDER BY created_at ASC, id ASC"
            ).fetchall()
        jobs_by_batch: dict[str, list[dict[str, Any]]] = {}
        for jrow in job_rows:
            job = _row_to_job(jrow)
            jobs_by_batch.setdefault(job["batch_id"], []).append(job)
        results: list[dict[str, Any]] = []
        for brow in batch_rows:
            item = _row_to_batch(brow)
            item["jobs"] = jobs_by_batch.get(item["id"], [])
            results.append(item)
        return results


    def append_job_log(self, job_id: str, level: str, message: str) -> dict[str, Any]:
        now = _utc_now()
        safe_msg = redact_secrets(message)
        with self.db.transaction() as conn:
            self._fetch_job_row(conn, job_id)
            cur = conn.execute(
                "INSERT INTO job_logs (job_id, ts, level, message) VALUES (?, ?, ?, ?)",
                (job_id, now, level, safe_msg),
            )
            row = conn.execute("SELECT * FROM job_logs WHERE id = ?", (cur.lastrowid,)).fetchone()
        assert row is not None
        return _row_to_log(row)


    def create_batch_with_jobs(
        self,
        *,
        title_hint: str = "",
        content_type: str = "video",
        video_path: str = "",
        video_sha256: str = "",
        media_paths: list[str] | None = None,
        content_body: str = "",
        article_theme: str = "modern",
        group_ids: list[str] | None = None,
        jobs_spec: list[dict[str, Any]],
        cover_map: dict[str, str] | None = None,
        scheduled_at: str | None = None,
        ai_declaration: bool = False,
        tag_overflow_policy: str = "strict",
        composer_snapshot: dict[str, Any] | None = None,
        allow_past_schedule: bool = False,
        initial_status: JobStatus = JobStatus.QUEUED,
    ) -> dict[str, Any]:
        if initial_status not in (JobStatus.DRAFT, JobStatus.VALIDATING, JobStatus.QUEUED):
            raise ValueError(
                f"initial_status must be draft, validating, or queued, got '{initial_status.value}'"
            )
        clean_ct = (content_type or "video").strip().lower()
        if clean_ct not in CONTENT_TYPE_LABELS:
            raise ValueError(f"Unsupported content_type: {clean_ct}")
        clean_media = [str(m).strip() for m in (media_paths or []) if str(m).strip()]
        clean_body = str(content_body or "")
        clean_theme = (article_theme or "modern").strip() or "modern"
        clean_group_ids = _dedupe_ids(group_ids)

        effective_path = video_path.strip()
        effective_sha = video_sha256.strip()
        if clean_ct == "video":
            if not effective_path:
                raise ValueError("video_path must not be empty")
            if not effective_sha:
                raise ValueError("video_sha256 must not be empty")
        elif clean_ct == "audio":
            if not effective_path:
                raise ValueError("音频投稿必须提供音频文件路径")
            if not effective_sha:
                p_audio = Path(effective_path).expanduser()
                if p_audio.is_file():
                    effective_sha = hashlib.sha256(p_audio.read_bytes()).hexdigest()
                else:
                    canonical = json.dumps(
                        {
                            "content_type": "audio",
                            "audio_path": effective_path,
                            "title": title_hint.strip(),
                        },
                        sort_keys=True,
                        ensure_ascii=False,
                    )
                    effective_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        elif clean_ct == "image_note":
            if not clean_media:
                raise ValueError("图文投稿至少需要添加 1 张图片")
            if not effective_path:
                effective_path = clean_media[0]
            if not effective_sha:
                canonical = json.dumps(
                    {
                        "content_type": "image_note",
                        "media_paths": clean_media,
                        "title": title_hint.strip(),
                        "body": clean_body.strip(),
                    },
                    sort_keys=True,
                    ensure_ascii=False,
                )
                effective_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
        else:  # article
            if not clean_body.strip() and not effective_path:
                raise ValueError("文章正文不能为空")
            if not effective_sha:
                canonical = json.dumps(
                    {
                        "content_type": "article",
                        "title": title_hint.strip(),
                        "body": clean_body.strip(),
                        "theme": clean_theme,
                    },
                    sort_keys=True,
                    ensure_ascii=False,
                )
                effective_sha = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

        if not jobs_spec:
            raise ValueError("jobs_spec must contain at least one job")

        batch_id = _new_id("bat")
        now = _utc_now()
        seen_keys_in_batch: set[str] = set()

        with self.db.transaction() as conn:
            prepared_jobs: list[tuple[str, str, str, str, str]] = []
            for spec in jobs_spec:
                account_id = str(spec["account_id"]).strip()
                raw_plat = spec.get("platform")
                platform = str(raw_plat).strip().lower() if raw_plat else ""
                if not isinstance(spec.get("payload") or {}, dict):
                    raise ValueError("job payload must be a JSON object")
                raw_payload = dict(spec.get("payload") or {})
                payload = dict(raw_payload)

                if "tags" in payload and payload["tags"] is not None:
                    if not isinstance(payload["tags"], list) or any(
                        not isinstance(t, str) for t in payload["tags"]
                    ):
                        raise ValueError("payload.tags 必须为字符串列表")
                if "scheduled_at" in payload and payload["scheduled_at"] is not None and not isinstance(
                    payload["scheduled_at"], str
                ):
                    raise ValueError("payload.scheduled_at 必须为 ISO-8601 字符串")
                for _str_field in ("title", "description"):
                    if _str_field in payload and payload[_str_field] is not None and not isinstance(
                        payload[_str_field], str
                    ):
                        raise ValueError(f"payload.{_str_field} 必须为字符串")

                acc_row = conn.execute(
                    "SELECT id, platform FROM accounts WHERE id = ?", (account_id,)
                ).fetchone()
                if acc_row is None:
                    raise NotFoundError(f"Account not found: {account_id}")
                acc_platform = str(acc_row["platform"]).lower()
                if platform and platform != acc_platform:
                    raise ValueError(
                        f"任务平台「{platform}」与账号所属平台「{acc_platform}」不一致，已阻止创建"
                    )
                platform = acc_platform

                eff_tag_overflow = str(
                    payload.get("tag_overflow_policy") or tag_overflow_policy or "strict"
                ).strip().lower()
                if eff_tag_overflow == "auto_fit" and isinstance(payload.get("tags"), list):
                    tag_res = resolve_tags_for_platform(
                        platform,
                        payload["tags"],
                        policy="auto_fit",
                        content_type=clean_ct,
                    )
                    if tag_res["changed"]:
                        payload["original_tags"] = list(payload["tags"])
                        payload["tags_skipped"] = tag_res["skipped"]
                    payload["tags"] = tag_res["applied"]
                    payload["tag_overflow_policy"] = "auto_fit"

                policy = get_platform_policy(platform)
                if clean_ct not in policy.supported_content_types:
                    ct_label = CONTENT_TYPE_LABELS[clean_ct]
                    raise ValueError(f"{policy.label}暂不支持「{ct_label}」投稿")

                eff_sched = payload.get("scheduled_at") or scheduled_at
                has_eff_sched = eff_sched is not None and bool(str(eff_sched).strip())
                raw_mode = payload.get("publish_mode")
                has_explicit_mode = raw_mode is not None and bool(str(raw_mode).strip())
                if not has_explicit_mode:
                    eff_mode = "scheduled" if has_eff_sched else "automatic"
                else:
                    eff_mode = str(raw_mode).strip().lower()
                if eff_mode not in VALID_PUBLISH_MODES:
                    raise ValueError(
                        f"无效的发布模式「{eff_mode}」，仅支持 automatic / scheduled / manual"
                    )
                if has_explicit_mode and eff_mode == "automatic" and has_eff_sched:
                    raise ValueError(
                        "publish_mode='automatic' 不能同时设置定时时间 scheduled_at，请改用 publish_mode='scheduled' 或清空 scheduled_at"
                    )
                # Preserve legacy idempotency keys when callers omit publish_mode,
                # and drop whitespace-only values so dispatch/claim never diverge.
                if has_explicit_mode:
                    payload["publish_mode"] = eff_mode
                else:
                    payload.pop("publish_mode", None)
                if eff_mode == "manual":
                    payload["save_draft"] = True
                if payload.get("commit_mode") is not None:
                    raw_commit = str(payload["commit_mode"]).strip().lower()
                    if raw_commit not in VALID_COMMIT_MODES:
                        raise ValueError("commit_mode 只能是 manual（手动发布）或 auto（自动发布）")
                    payload["commit_mode"] = "manual" if platform in MANUAL_ONLY_PLATFORMS else raw_commit
                raw_assets = payload.get("article_assets")
                if raw_assets is not None:
                    if not isinstance(raw_assets, list) or any(
                        not (isinstance(a, str) or (isinstance(a, dict) and isinstance(a.get("path"), str)))
                        for a in raw_assets
                    ):
                        raise ValueError("article_assets 参数格式无效，必须为文件路径列表")
                    normalized_assets: list[str] = []
                    for a in raw_assets:
                        raw_p = a if isinstance(a, str) else a.get("path", "")
                        clean_p = str(raw_p).strip()
                        if clean_p:
                            normalized_assets.append(clean_p)
                    payload["article_assets"] = normalized_assets
                if clean_ct == "image_note" and platform == "x" and len(clean_media) > 4:
                    raise ValueError(f"X / Twitter 图文最多支持 4 张图片（当前 {len(clean_media)} 张）")
                if eff_mode == "scheduled":
                    _parse_and_validate_schedule(
                        eff_sched,
                        require_future=not allow_past_schedule,
                    )
                    payload["scheduled_at"] = str(eff_sched).strip()
                    payload["schedule_strategy"] = resolve_schedule_strategy(
                        platform, payload.get("schedule_strategy"), content_type=clean_ct
                    )

                is_dry_run = bool(payload.get("dry_run", False))
                wants_draft = bool(payload.get("save_draft", False)) or eff_mode == "manual"
                if wants_draft and not is_dry_run and not policy.supports_draft_for(clean_ct):
                    ct_label = CONTENT_TYPE_LABELS[clean_ct]
                    raise ValueError(
                        f"本软件还没接入 {policy.label} 的「{ct_label}」草稿功能，没有提交，也没有公开发布"
                    )
                if not is_dry_run:
                    if initial_status is not JobStatus.DRAFT:
                        self.assert_no_profile_dir_conflict(account_id, conn=conn, action_label="创建发布任务")
                        self.assert_account_not_quarantined(account_id, conn=conn, action_label="创建发布任务")
                    req_channel = str(payload.get("channel_name") or "").strip()
                    if req_channel and not policy.supports_channel_name:
                        raise ValueError(
                            f"{policy.label} 暂不支持通过参数指定品牌频道/主页「{req_channel}」，已阻止提交"
                        )
                    if bool(payload.get("paid_promotion", False)) and not policy.supports_paid_promotion:
                        raise ValueError(
                            f"{policy.label} 暂不支持自动开启「付费推广声明」，已阻止提交"
                        )
                    eff_ai = bool(payload.get("ai_declaration", ai_declaration))
                    if (
                        eff_ai
                        and not policy.supports_ai_declaration_for(clean_ct)
                        and not bool(payload.get("allow_unsupported_ai_declaration", False))
                    ):
                        raise ValueError(
                            f"{policy.label} 暂不支持自动传递「AI 生成内容声明」，为避免漏标已阻止提交；请取消该项或在平台后台手动声明"
                        )
                # Left over from versions that let callers unlock a closed platform.
                payload.pop("allow_high_risk_auto_publish", None)
                if not policy.auto_publish_enabled and not is_dry_run:
                    raise ValueError(auto_publish_closed_message(policy))

                canonical_payload = _canonical_idempotency_payload(
                    payload,
                    platform=platform,
                    batch_scheduled_at=scheduled_at,
                )
                idem_key = compute_idempotency_key(effective_sha, account_id, platform, canonical_payload)
                legacy_idem_key = compute_idempotency_key(effective_sha, account_id, platform, raw_payload)
                if idem_key in seen_keys_in_batch or legacy_idem_key in seen_keys_in_batch:
                    raise DuplicateJobError(
                        existing_job_id="(within same batch)",
                        existing_status=initial_status.value,
                        idempotency_key=idem_key,
                    )
                existing = _find_duplicate_active_job(
                    conn,
                    video_sha256=effective_sha,
                    account_id=account_id,
                    platform=platform,
                    canonical_key=idem_key,
                    extra_keys=(legacy_idem_key,),
                )
                if existing is not None:
                    raise DuplicateJobError(
                        existing_job_id=existing["id"],
                        existing_status=existing["status"],
                        idempotency_key=idem_key,
                    )
                seen_keys_in_batch.add(idem_key)
                seen_keys_in_batch.add(legacy_idem_key)
                job_id = _new_id("job")
                payload_json = json.dumps(_stamp_json_v(payload), sort_keys=True, ensure_ascii=False)
                prepared_jobs.append((job_id, account_id, platform, payload_json, idem_key))

            conn.execute(
                """
                INSERT INTO publish_batches (
                    id, title_hint, content_type, video_path, video_sha256,
                    media_paths_json, content_body, article_theme, group_ids_json,
                    cover_map_json, scheduled_at, ai_declaration, composer_snapshot_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    batch_id,
                    title_hint,
                    clean_ct,
                    effective_path,
                    effective_sha,
                    json.dumps(clean_media, ensure_ascii=False),
                    clean_body,
                    clean_theme,
                    json.dumps(clean_group_ids, ensure_ascii=False),
                    json.dumps(cover_map or {}, ensure_ascii=False),
                    scheduled_at,
                    int(bool(ai_declaration)),
                    json.dumps(_stamp_json_v(composer_snapshot), ensure_ascii=False),
                    now,
                ),
            )

            for job_id, account_id, platform, payload_json, idem_key in prepared_jobs:
                conn.execute(
                    """
                    INSERT INTO publish_jobs (
                        id, batch_id, account_id, platform, payload_json, status,
                        idempotency_key, clicked_publish, created_at, updated_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0, ?, ?)
                    """,
                    (
                        job_id,
                        batch_id,
                        account_id,
                        platform,
                        payload_json,
                        initial_status.value,
                        idem_key,
                        now,
                        now,
                    ),
                )
                self._append_log(
                    conn,
                    job_id,
                    "info",
                    f"Job created with status '{initial_status.value}'",
                    ts=now,
                )

            batch_row = conn.execute(
                "SELECT * FROM publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()
            job_rows = conn.execute(
                "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
                (batch_id,),
            ).fetchall()

        assert batch_row is not None
        result = _row_to_batch(batch_row)
        result["jobs"] = [_row_to_job(r) for r in job_rows]
        return result


    def get_batch(self, batch_id: str) -> dict[str, Any]:
        with self.db.read() as conn:
            batch_row = conn.execute(
                "SELECT * FROM publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()
            if batch_row is None:
                raise NotFoundError(f"Batch not found: {batch_id}")
            job_rows = conn.execute(
                "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
                (batch_id,),
            ).fetchall()
        result = _row_to_batch(batch_row)
        result["jobs"] = [_row_to_job(r) for r in job_rows]
        return result


    def get_job(self, job_id: str) -> dict[str, Any]:
        row = self.db.fetchone("SELECT * FROM publish_jobs WHERE id = ?", (job_id,))
        if row is None:
            raise NotFoundError(f"Job not found: {job_id}")
        return _row_to_job(row)


    def list_jobs(
        self,
        *,
        batch_id: str | None = None,
        status: JobStatus | None = None,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if batch_id is not None:
            clauses.append("batch_id = ?")
            params.append(batch_id)
        if status is not None:
            clauses.append("status = ?")
            params.append(status.value)
        sql = "SELECT * FROM publish_jobs"
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        # 同一批或紧挨着创建的任务时间会相同；id 是随机的，按它排会打乱投稿先后
        sql += " ORDER BY created_at ASC, rowid ASC"
        rows = self.db.fetchall(sql, tuple(params))
        return [_row_to_job(r) for r in rows]


    def get_job_logs(self, job_id: str) -> list[dict[str, Any]]:
        self.get_job(job_id)  # Ensure job exists
        rows = self.db.fetchall(
            "SELECT * FROM job_logs WHERE job_id = ? ORDER BY id ASC", (job_id,)
        )
        return [_row_to_log(r) for r in rows]


    def transition_job(
        self,
        job_id: str,
        target_status: JobStatus,
        *,
        error_code: ErrorCode | None = None,
        error_detail: str | None = None,
        work_id: str | None = None,
        work_url: str | None = None,
        lease_until: str | None = None,
        log_level: str = "info",
        log_message: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            clicked_publish = bool(row["clicked_publish"])
            validate_transition(
                current,
                target_status,
                clicked_publish=clicked_publish,
            )

            next_lease = lease_until if target_status in (JobStatus.RUNNING, JobStatus.WAITING_HUMAN) else None
            if target_status is JobStatus.SUCCESS:
                batch_sched_row = conn.execute(
                    "SELECT scheduled_at FROM publish_batches WHERE id = ?",
                    (row["batch_id"],),
                ).fetchone()
                batch_sched = batch_sched_row["scheduled_at"] if batch_sched_row else None
                jp = json.loads(row["payload_json"] or "{}")
                if not _is_draft_payload(jp) and effective_publish_mode(jp, batch_sched) != "scheduled":
                    jp["published_at"] = now
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            payload_json = ?,
                            error_code = COALESCE(?, error_code),
                            error_detail = COALESCE(?, error_detail),
                            work_id = COALESCE(?, work_id),
                            work_url = COALESCE(?, work_url),
                            lease_until = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            target_status.value,
                            json.dumps(jp, sort_keys=True, ensure_ascii=False),
                            error_code.value if error_code is not None else None,
                            error_detail,
                            work_id,
                            work_url,
                            next_lease,
                            now,
                            job_id,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            error_code = COALESCE(?, error_code),
                            error_detail = COALESCE(?, error_detail),
                            work_id = COALESCE(?, work_id),
                            work_url = COALESCE(?, work_url),
                            lease_until = ?,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            target_status.value,
                            error_code.value if error_code is not None else None,
                            error_detail,
                            work_id,
                            work_url,
                            next_lease,
                            now,
                            job_id,
                        ),
                    )
            else:
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        error_code = COALESCE(?, error_code),
                        error_detail = COALESCE(?, error_detail),
                        work_id = COALESCE(?, work_id),
                        work_url = COALESCE(?, work_url),
                        lease_until = ?,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        target_status.value,
                        error_code.value if error_code is not None else None,
                        error_detail,
                        work_id,
                        work_url,
                        next_lease,
                        now,
                        job_id,
                    ),
                )
            self._append_log(
                conn,
                job_id,
                log_level,
                log_message or f"Status transitioned '{current.value}' -> '{target_status.value}'",
                ts=now,
            )
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def mark_commit_point(
        self,
        job_id: str,
        message: str = "即将点击发布按钮",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            if JobStatus(row["status"]) is not JobStatus.RUNNING:
                raise InvalidTransitionError(
                    f"Cannot mark commit_point while job status is '{row['status']}'"
                )
            conn.execute(
                "UPDATE publish_jobs SET clicked_publish = 1, updated_at = ? WHERE id = ?",
                (now, job_id),
            )
            self._append_log(conn, job_id, "info", f"commit_point: {message}", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def _merge_job_payload(self, job_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            payload.update(fields)
            conn.execute(
                "UPDATE publish_jobs SET payload_json = ? WHERE id = ?",
                (json.dumps(payload, sort_keys=True, ensure_ascii=False), job_id),
            )
            return _row_to_job(self._fetch_job_row(conn, job_id))


    def record_risk_signal(self, job_id: str, signal: str) -> dict[str, Any]:
        """记下平台给出的风控信号，任务中心据此说明原因。"""
        return self._merge_job_payload(job_id, {"risk_signal": signal})


    def record_risk_feedback(self, job_id: str, signal: str) -> dict[str, Any]:
        """记下用户在发布之后发现的情况。"""
        updated = self._merge_job_payload(job_id, {"risk_feedback": signal})
        self.append_job_log(job_id, "info", f"用户反馈发布后的情况：{signal}")
        return updated


    def pause_account_queue(self, account_id: str, *, reason: str) -> list[dict[str, Any]]:
        """把这个账号还在排队的投稿先停下来，等用户自己继续。"""
        paused: list[dict[str, Any]] = []
        for job in self.list_jobs(status=JobStatus.QUEUED):
            if job["account_id"] != account_id or job.get("paused"):
                continue
            if bool((job.get("payload") or {}).get("dry_run")):
                continue
            try:
                paused.append(self.pause_job(job["id"], reason=reason))
            except (InvalidTransitionError, NotFoundError, ValueError):
                continue
        return paused


    def enter_waiting_human(
        self,
        job_id: str,
        reason: str,
        message: str,
    ) -> dict[str, Any]:
        self._merge_job_payload(
            job_id, {"waiting": {"reason": reason, "message": message, "since": _utc_now()}}
        )
        return self.transition_job(
            job_id,
            JobStatus.WAITING_HUMAN,
            log_level="warning",
            log_message=f"waiting_human ({reason}): {message}",
        )


    def resume_from_waiting_human(
        self,
        job_id: str,
        *,
        lease_until: str | None = None,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current is not JobStatus.WAITING_HUMAN:
                raise InvalidTransitionError(
                    f"Only waiting_human jobs can resume, got '{current.value}'"
                )
            validate_transition(current, JobStatus.RUNNING, clicked_publish=bool(row["clicked_publish"]))
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?, lease_until = ?, updated_at = ?
                WHERE id = ?
                """,
                (JobStatus.RUNNING.value, lease_until, now, job_id),
            )
            self._append_log(conn, job_id, "info", "Resumed from waiting_human -> running", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def timeout_waiting_human(
        self,
        job_id: str,
        detail: str = "Human verification timed out",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current is not JobStatus.WAITING_HUMAN:
                raise InvalidTransitionError(
                    f"Only waiting_human jobs can time out, got '{current.value}'"
                )
            if row["clicked_publish"]:
                target = JobStatus.UNKNOWN
                err_code = None
                msg = f"waiting_human timed out after commit point -> unknown: {detail}"
            else:
                target = JobStatus.FAILED
                err_code = _waiting_failure_code(row["payload_json"])
                msg = f"waiting_human timed out -> failed:{err_code}: {detail}"
            validate_transition(current, target, clicked_publish=bool(row["clicked_publish"]))
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?, error_code = ?, error_detail = ?, lease_until = NULL, updated_at = ?
                WHERE id = ?
                """,
                (target.value, err_code, detail, now, job_id),
            )
            self._append_log(conn, job_id, "warning", msg, ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def handle_runner_crash(
        self,
        job_id: str,
        detail: str,
        *,
        error_code: ErrorCode = ErrorCode.ENGINE_BUG,
        ambiguous: bool = False,
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current is not JobStatus.RUNNING:
                raise InvalidTransitionError(
                    f"handle_runner_crash only applies to running jobs, got '{current.value}'"
                )
            if row["clicked_publish"] or ambiguous:
                target = JobStatus.UNKNOWN
                err_code_val = error_code.value if not row["clicked_publish"] else None
                msg = f"Runner crashed/disconnected -> unknown: {detail}"
            else:
                target = JobStatus.FAILED
                err_code_val = error_code.value
                msg = f"Runner crashed before commit point -> failed:{err_code_val}: {detail}"
            validate_transition(current, target, clicked_publish=bool(row["clicked_publish"]))
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?, error_code = ?, error_detail = ?, lease_until = NULL, updated_at = ?
                WHERE id = ?
                """,
                (target.value, err_code_val, detail, now, job_id),
            )
            self._append_log(conn, job_id, "error", msg, ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def resolve_unknown_job(
        self,
        job_id: str,
        resolution: JobStatus,
        *,
        work_id: str | None = None,
        work_url: str | None = None,
        error_code: ErrorCode | None = None,
        error_detail: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            existing_payload = json.loads(row["payload_json"] or "{}")
            if existing_payload.get("draft_publishing_in_progress"):
                raise InvalidTransitionError(
                    "平台草稿发布仍在进行中，请等待本次执行结束后再人工核对"
                )
            validate_transition(
                current,
                resolution,
                manual_resolution=True,
                clicked_publish=bool(row["clicked_publish"]),
            )
            if resolution is JobStatus.FAILED:
                payload = dict(existing_payload)
                payload_changed = _clear_attention_dismissed(payload)
                for _k in (
                    "draft_publish_uncertain",
                    "draft_publishing_in_progress",
                    "draft_publish_committed",
                    "draft_publish_attempt_id",
                ):
                    if payload.pop(_k, None) is not None:
                        payload_changed = True
                if payload_changed:
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            payload_json = ?,
                            error_code = ?,
                            error_detail = ?,
                            clicked_publish = 0,
                            lease_until = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            JobStatus.FAILED.value,
                            json.dumps(payload, sort_keys=True, ensure_ascii=False),
                            error_code.value if error_code is not None else None,
                            error_detail or note or "Manually marked failed after verification",
                            now,
                            job_id,
                        ),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            error_code = ?,
                            error_detail = ?,
                            clicked_publish = 0,
                            lease_until = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            JobStatus.FAILED.value,
                            error_code.value if error_code is not None else None,
                            error_detail or note or "Manually marked failed after verification",
                            now,
                            job_id,
                        ),
                    )
            else:
                payload = dict(existing_payload)
                dismiss_cleared = _clear_attention_dismissed(payload)
                is_draft_uncertain = bool(
                    payload.get("draft_publish_uncertain")
                    or payload.get("draft_publish_committed")
                    or payload.get("draft_publishing_in_progress")
                )
                if is_draft_uncertain:
                    payload.pop("draft_publish_uncertain", None)
                    payload.pop("draft_publishing_in_progress", None)
                    payload.pop("draft_publish_committed", None)
                    payload.pop("draft_publish_attempt_id", None)
                    payload["origin_save_draft"] = True
                    payload["save_draft"] = False
                    payload["draft_published"] = True
                    payload["draft_published_at"] = now
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET status = ?,
                            payload_json = ?,
                            work_id = COALESCE(?, work_id),
                            work_url = COALESCE(?, work_url),
                            error_code = NULL,
                            error_detail = NULL,
                            lease_until = NULL,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            JobStatus.SUCCESS.value,
                            json.dumps(payload, sort_keys=True, ensure_ascii=False),
                            work_id,
                            work_url,
                            now,
                            job_id,
                        ),
                    )
                else:
                    batch_sched_row = conn.execute(
                        "SELECT scheduled_at FROM publish_batches WHERE id = ?",
                        (row["batch_id"],),
                    ).fetchone()
                    batch_sched = batch_sched_row["scheduled_at"] if batch_sched_row else None
                    if not _is_draft_payload(payload) and effective_publish_mode(payload, batch_sched) != "scheduled":
                        payload["published_at"] = now
                        conn.execute(
                            """
                            UPDATE publish_jobs
                            SET status = ?,
                                payload_json = ?,
                                work_id = COALESCE(?, work_id),
                                work_url = COALESCE(?, work_url),
                                error_code = NULL,
                                error_detail = NULL,
                                lease_until = NULL,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (
                                JobStatus.SUCCESS.value,
                                json.dumps(payload, sort_keys=True, ensure_ascii=False),
                                work_id,
                                work_url,
                                now,
                                job_id,
                            ),
                        )
                    elif dismiss_cleared:
                        conn.execute(
                            """
                            UPDATE publish_jobs
                            SET status = ?,
                                payload_json = ?,
                                work_id = COALESCE(?, work_id),
                                work_url = COALESCE(?, work_url),
                                error_code = NULL,
                                error_detail = NULL,
                                lease_until = NULL,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (
                                JobStatus.SUCCESS.value,
                                json.dumps(payload, sort_keys=True, ensure_ascii=False),
                                work_id,
                                work_url,
                                now,
                                job_id,
                            ),
                        )
                    else:
                        conn.execute(
                            """
                            UPDATE publish_jobs
                            SET status = ?,
                                work_id = COALESCE(?, work_id),
                                work_url = COALESCE(?, work_url),
                                error_code = NULL,
                                error_detail = NULL,
                                lease_until = NULL,
                                updated_at = ?
                            WHERE id = ?
                            """,
                            (JobStatus.SUCCESS.value, work_id, work_url, now, job_id),
                        )
            suffix = f" ({note})" if note else ""
            self._append_log(
                conn,
                job_id,
                "info",
                f"Manually resolved unknown -> '{resolution.value}'{suffix}",
                ts=now,
            )
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def cancel_job(self, job_id: str, reason: str = "Cancelled by user") -> dict[str, Any]:
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current not in CANCELLABLE_STATUSES:
                raise InvalidTransitionError(
                    f"Job in status '{current.value}' cannot be cancelled"
                )
            validate_transition(
                current,
                JobStatus.CANCELLED,
                clicked_publish=bool(row["clicked_publish"]),
            )
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?, error_detail = ?, lease_until = NULL, updated_at = ?
                WHERE id = ?
                """,
                (JobStatus.CANCELLED.value, reason, now, job_id),
            )
            self._append_log(conn, job_id, "info", f"Job cancelled: {reason}", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def dismiss_job_attention(self, job_id: str, *, reason: str = "") -> dict[str, Any]:
        """Dismiss attention reminder for an unresolved failed, unknown, or unconfirmed job."""
        now = _utc_now()
        clean_reason = reason.strip()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            job = _row_to_job(row)
            is_eligible = (
                (not _is_job_dry_run(job))
                and (
                    job["status"] in (JobStatus.FAILED.value, JobStatus.UNKNOWN.value)
                    or _is_job_unconfirmed(job)
                )
            )
            if not is_eligible:
                raise InvalidTransitionError("仅正式投稿的失败、待核对或未确认任务支持忽略提醒")
            payload = dict(job.get("payload") or {})
            if bool(payload.get("attention_dismissed", False)):
                if clean_reason and payload.get("attention_dismissed_reason") != clean_reason:
                    payload["attention_dismissed_reason"] = clean_reason
                    conn.execute(
                        "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
                    )
                    updated = self._fetch_job_row(conn, job_id)
                    return _row_to_job(updated)
                return job
            payload["attention_dismissed"] = True
            payload["attention_dismissed_at"] = now
            if clean_reason:
                payload["attention_dismissed_reason"] = clean_reason
            conn.execute(
                "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
            )
            log_msg = (
                f"已忽略该任务异常提醒（{clean_reason}）"
                if clean_reason
                else "已忽略该任务异常提醒"
            )
            self._append_log(conn, job_id, "info", log_msg, ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def restore_job_attention(self, job_id: str) -> dict[str, Any]:
        """Restore attention reminder for a previously dismissed job."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            if _clear_attention_dismissed(payload):
                conn.execute(
                    "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
                )
                self._append_log(conn, job_id, "info", "已恢复该任务异常提醒", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def bulk_dismiss_job_attention(
        self,
        *,
        job_ids: list[str] | None = None,
        batch_ids: list[str] | None = None,
        all_attention: bool = False,
        reason: str = "",
    ) -> dict[str, Any]:
        """Bulk-dismiss attention reminders while preserving records and skipping waiting_human."""
        clean_job_ids = [str(j).strip() for j in (job_ids or []) if str(j).strip()]
        clean_batch_ids = [str(b).strip() for b in (batch_ids or []) if str(b).strip()]
        if not all_attention and not clean_job_ids and not clean_batch_ids:
            raise ValueError("必须指定 all_attention、job_ids 或 batch_ids")

        now = _utc_now()
        clean_reason = reason.strip()
        dismissed_job_ids: list[str] = []
        skipped_waiting_human = 0
        skipped_other = 0

        with self.db.transaction() as conn:
            rows_by_id: dict[str, sqlite3.Row] = {}
            if all_attention:
                for r in conn.execute("SELECT * FROM publish_jobs").fetchall():
                    rows_by_id[str(r["id"])] = r
            if clean_job_ids:
                placeholders = ", ".join("?" for _ in clean_job_ids)
                for r in conn.execute(
                    f"SELECT * FROM publish_jobs WHERE id IN ({placeholders})",
                    tuple(clean_job_ids),
                ).fetchall():
                    rows_by_id[str(r["id"])] = r
            if clean_batch_ids:
                placeholders = ", ".join("?" for _ in clean_batch_ids)
                for r in conn.execute(
                    f"SELECT * FROM publish_jobs WHERE batch_id IN ({placeholders})",
                    tuple(clean_batch_ids),
                ).fetchall():
                    rows_by_id[str(r["id"])] = r

            for r in rows_by_id.values():
                job = _row_to_job(r)
                if _is_job_dry_run(job):
                    skipped_other += 1
                    continue
                if job["status"] == JobStatus.WAITING_HUMAN.value:
                    skipped_waiting_human += 1
                    continue
                if not _is_job_dismissible_attention(job):
                    skipped_other += 1
                    continue
                payload = dict(job.get("payload") or {})
                payload["attention_dismissed"] = True
                payload["attention_dismissed_at"] = now
                if clean_reason:
                    payload["attention_dismissed_reason"] = clean_reason
                conn.execute(
                    "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job["id"]),
                )
                log_msg = (
                    f"已批量忽略该任务异常提醒（{clean_reason}）"
                    if clean_reason
                    else "已批量忽略该任务异常提醒"
                )
                self._append_log(conn, job["id"], "info", log_msg, ts=now)
                dismissed_job_ids.append(job["id"])

        return {
            "dismissed_job_ids": dismissed_job_ids,
            "skipped_waiting_human": skipped_waiting_human,
            "skipped_other": skipped_other,
        }


    def pause_job(self, job_id: str, reason: str = "用户暂停排期") -> dict[str, Any]:
        """Pause a queued job so the scheduler skips it until resumed or rescheduled."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current is not JobStatus.QUEUED:
                raise InvalidTransitionError(
                    f"仅排队中（queued）的任务可暂停（当前状态：{current.value}）"
                )
            conn.execute(
                "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE id = ?",
                (now, job_id),
            )
            self._append_log(conn, job_id, "info", f"任务已暂停：{reason}", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def resume_job(self, job_id: str) -> dict[str, Any]:
        """Resume a paused queued job after validating its schedule is still in the future."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current is not JobStatus.QUEUED:
                raise InvalidTransitionError(
                    f"仅排队中（queued）的已暂停任务可恢复（当前状态：{current.value}）"
                )
            self.assert_no_profile_dir_conflict(str(row["account_id"]), conn=conn, action_label="恢复任务")
            payload = json.loads(row["payload_json"] or "{}")
            if not bool(payload.get("dry_run", False)):
                self.assert_account_not_quarantined(str(row["account_id"]), conn=conn, action_label="恢复任务")
                acc_plat_row = conn.execute(
                    "SELECT platform FROM accounts WHERE id = ?", (row["account_id"],)
                ).fetchone()
                if acc_plat_row is None or str(acc_plat_row["platform"]).lower() != str(row["platform"]).lower():
                    raise ValueError("任务平台与账号所属平台不一致，已阻止恢复任务")
            batch_row = conn.execute(
                "SELECT scheduled_at FROM publish_batches WHERE id = ?", (row["batch_id"],)
            ).fetchone()
            batch_sched = batch_row["scheduled_at"] if batch_row else None
            eff_sched = resolve_job_scheduled_at(payload, batch_sched)
            eff_mode = _effective_publish_mode(payload, batch_sched)
            if eff_mode == "scheduled":
                try:
                    _parse_and_validate_schedule(eff_sched, require_future=True)
                except ValueError as exc:
                    raise ValueError(
                        "原定定时时间已过或无效，请先点击「改期」设置新时间后再继续"
                    ) from exc
            conn.execute(
                "UPDATE publish_jobs SET paused = 0, updated_at = ? WHERE id = ?",
                (now, job_id),
            )
            self._append_log(conn, job_id, "info", "任务已恢复排期", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def claim_queued_job(
        self,
        job_id: str,
        *,
        lease_until: str,
        expected_scheduled_at: str | None,
        expected_publish_mode: str,
        log_message: str,
    ) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Atomically verify paused/schedule snapshot and claim a queued job as running.

        Returns (running_job, fresh_batch) on success, or None if the job was paused,
        cancelled, already claimed, or rescheduled since the scheduler snapshot.
        """
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            if JobStatus(row["status"]) is not JobStatus.QUEUED:
                return None
            if "paused" in row.keys() and bool(row["paused"]):
                return None
            conflicts = self.get_profile_dir_conflict(str(row["account_id"]), conn=conn)
            if conflicts:
                conn.execute(
                    "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE id = ?",
                    (now, job_id),
                )
                self._append_log(
                    conn,
                    job_id,
                    "error",
                    f"检测到与「{'、'.join(conflicts)}」共用 Profile 目录，已自动暂停并阻止执行",
                    ts=now,
                )
                return None
            payload = json.loads(row["payload_json"] or "{}")
            if not bool(payload.get("dry_run", False)):
                acc_q = conn.execute(
                    "SELECT platform, health_status FROM accounts WHERE id = ?", (row["account_id"],)
                ).fetchone()
                if acc_q is None or str(acc_q["health_status"]) == "auth_required":
                    conn.execute(
                        "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE id = ?",
                        (now, job_id),
                    )
                    self._append_log(
                        conn,
                        job_id,
                        "error",
                        "账号处于待核验/隔离状态（auth_required），已自动暂停并阻止发布",
                        ts=now,
                    )
                    return None
                if str(acc_q["platform"]).lower() != str(row["platform"]).lower():
                    conn.execute(
                        "UPDATE publish_jobs SET paused = 1, updated_at = ? WHERE id = ?",
                        (now, job_id),
                    )
                    self._append_log(
                        conn,
                        job_id,
                        "error",
                        f"任务平台（{row['platform']}）与账号平台（{acc_q['platform']}）不一致，已自动暂停并阻止发布",
                        ts=now,
                    )
                    return None
            batch_row = conn.execute(
                "SELECT * FROM publish_batches WHERE id = ?", (row["batch_id"],)
            ).fetchone()
            if batch_row is None:
                return None
            cur_sched = resolve_job_scheduled_at(payload, batch_row["scheduled_at"])
            cur_mode = _effective_publish_mode(payload, batch_row["scheduled_at"])
            if cur_mode != expected_publish_mode:
                return None
            if (cur_sched or None) != (expected_scheduled_at or None):
                return None
            validate_transition(
                JobStatus.QUEUED,
                JobStatus.RUNNING,
                clicked_publish=bool(row["clicked_publish"]),
            )
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?, lease_until = ?, updated_at = ?
                WHERE id = ?
                """,
                (JobStatus.RUNNING.value, lease_until, now, job_id),
            )
            self._append_log(conn, job_id, "info", log_message, ts=now)
            updated_row = self._fetch_job_row(conn, job_id)
            job_out = _row_to_job(updated_row)
            batch_out = _row_to_batch(batch_row)
        return job_out, batch_out


    def fail_queued_job_if_matches(
        self,
        job_id: str,
        *,
        expected_scheduled_at: str | None,
        expected_publish_mode: str,
        detail: str,
    ) -> dict[str, Any] | None:
        """Atomically transition a queued job to failed only if its pause/schedule snapshot still matches."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            if JobStatus(row["status"]) is not JobStatus.QUEUED:
                return None
            if "paused" in row.keys() and bool(row["paused"]):
                return None
            batch_row = conn.execute(
                "SELECT scheduled_at FROM publish_batches WHERE id = ?", (row["batch_id"],)
            ).fetchone()
            batch_sched = batch_row["scheduled_at"] if batch_row else None
            payload = json.loads(row["payload_json"] or "{}")
            cur_sched = resolve_job_scheduled_at(payload, batch_sched)
            cur_mode = _effective_publish_mode(payload, batch_sched)
            if cur_mode != expected_publish_mode:
                return None
            if (cur_sched or None) != (expected_scheduled_at or None):
                return None
            conn.execute(
                """
                UPDATE publish_jobs
                SET status = ?,
                    error_code = ?,
                    error_detail = ?,
                    lease_until = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (JobStatus.FAILED.value, ErrorCode.USER_INPUT.value, detail, now, job_id),
            )
            self._append_log(conn, job_id, "warning", detail, ts=now)
            updated_row = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated_row)


    def claim_draft_publish(self, job_id: str) -> dict[str, Any]:
        """Atomically persist an in-progress claim and attempt ID before publishing a platform draft."""
        now = _utc_now()
        attempt_id = _new_id("dpa")
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            job = _row_to_job(row)
            payload = dict(job.get("payload") or {})
            if not _is_job_dry_run(job):
                if payload.get("draft_published"):
                    raise InvalidTransitionError("该平台草稿已正式发布，请勿重复操作")
                if payload.get("draft_publish_uncertain") or job["status"] == JobStatus.UNKNOWN.value:
                    raise InvalidTransitionError("该草稿发布结果待核对（unknown），请先到平台核验后再决定后续操作")
                if payload.get("draft_publishing_in_progress"):
                    raise InvalidTransitionError("该平台草稿正在发布中，请勿重复提交")
                if not _is_draft_payload(payload):
                    raise InvalidTransitionError("该任务不是待发布的平台草稿")
                if job["status"] != JobStatus.SUCCESS.value:
                    raise InvalidTransitionError("仅已成功存入平台草稿箱的任务允许正式发布，请先核对或重新存稿")
                batch_row = conn.execute(
                    "SELECT video_sha256 FROM publish_batches WHERE id = ?",
                    (row["batch_id"],),
                ).fetchone()
                if batch_row is not None:
                    pub_canon = _public_idempotency_payload_from_draft(
                        payload, platform=str(row["platform"])
                    )
                    pub_key = compute_idempotency_key(
                        str(batch_row["video_sha256"]),
                        str(row["account_id"]),
                        str(row["platform"]),
                        pub_canon,
                    )
                    conflict = _find_duplicate_active_job(
                        conn,
                        video_sha256=str(batch_row["video_sha256"]),
                        account_id=str(row["account_id"]),
                        platform=str(row["platform"]),
                        canonical_key=pub_key,
                        exclude_job_id=job_id,
                    )
                    if conflict is not None:
                        raise DuplicateJobError(
                            existing_job_id=conflict["id"],
                            existing_status=conflict["status"],
                            idempotency_key=pub_key,
                        )
            payload["draft_publishing_in_progress"] = True
            payload["draft_publish_attempt_id"] = attempt_id
            payload.pop("draft_publish_committed", None)
            conn.execute(
                "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
            )
            self._append_log(conn, job_id, "info", "开始正式发布平台草稿（已锁定防止重复操作）", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def mark_draft_publish_commit_point(
        self,
        job_id: str,
        message: str = "即将点击发布草稿",
        *,
        attempt_id: str | None = None,
    ) -> dict[str, Any]:
        """Persist post-commit uncertainty immediately so crashes cannot allow duplicate draft publish."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            if not payload.get("draft_publishing_in_progress"):
                return _row_to_job(row)
            if attempt_id is not None and payload.get("draft_publish_attempt_id") != attempt_id:
                return _row_to_job(row)
            payload["draft_publish_committed"] = True
            payload["draft_publish_uncertain"] = True
            conn.execute(
                """
                UPDATE publish_jobs
                SET payload_json = ?,
                    status = ?,
                    clicked_publish = 1,
                    error_detail = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps(payload, sort_keys=True, ensure_ascii=False),
                    JobStatus.UNKNOWN.value,
                    message,
                    now,
                    job_id,
                ),
            )
            self._append_log(conn, job_id, "info", f"draft_commit_point: {message}", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    @staticmethod
    def _validate_retry_schedule(
        platform: str,
        payload: dict[str, Any],
        batch_scheduled_at: str | None,
    ) -> str | None:
        if bool(payload.get("dry_run", False)):
            return None
        eff_mode = effective_publish_mode(payload, batch_scheduled_at)
        if eff_mode != "scheduled":
            return None
        eff_sched = resolve_job_scheduled_at(payload, batch_scheduled_at)
        check = validate_publish_payload(
            platform,
            content_type=str(payload.get("content_type") or "video"),
            title=str(payload.get("title") or "retry"),
            publish_mode="scheduled",
            schedule_strategy=payload.get("schedule_strategy"),
            scheduled_at=eff_sched,
        )
        for err in check.get("errors") or []:
            if "定时发布" in str(err):
                return str(err)
        return None


    def retry_job(self, job_id: str, *, switch_to_immediate: bool = False) -> dict[str, Any]:
        """Explicitly requeue a failed job. Never retries unknown/success/other states."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            if payload.get("draft_publishing_in_progress"):
                raise InvalidTransitionError("平台草稿正在发布中，无法重试")
            if payload.get("draft_published"):
                raise InvalidTransitionError("该平台草稿已正式发布，请勿重试以免重复投稿")
            current = JobStatus(row["status"])
            validate_transition(
                current,
                JobStatus.QUEUED,
                allow_retry=True,
                clicked_publish=bool(row["clicked_publish"]),
            )
            self.assert_no_profile_dir_conflict(str(row["account_id"]), conn=conn, action_label="重试任务")
            if not bool(payload.get("dry_run", False)):
                self.assert_account_not_quarantined(str(row["account_id"]), conn=conn, action_label="重试任务")
                acc_plat_row = conn.execute(
                    "SELECT platform FROM accounts WHERE id = ?", (row["account_id"],)
                ).fetchone()
                if acc_plat_row is None or str(acc_plat_row["platform"]).lower() != str(row["platform"]).lower():
                    raise ValueError("任务平台与账号所属平台不一致，已阻止重试任务")
            batch_row = conn.execute(
                "SELECT video_sha256, scheduled_at FROM publish_batches WHERE id = ?", (row["batch_id"],)
            ).fetchone()
            assert batch_row is not None
            eff_batch_sched = batch_row["scheduled_at"]
            payload_updated = _clear_attention_dismissed(payload)
            if switch_to_immediate:
                payload["publish_mode"] = "automatic"
                payload["scheduled_at"] = None
                payload["schedule_cleared"] = True
                payload.pop("schedule_strategy", None)
                eff_batch_sched = None
                payload_updated = True
            else:
                sched_err = self._validate_retry_schedule(str(row["platform"]), payload, eff_batch_sched)
                if sched_err:
                    raise ValueError(f"{sched_err}；请点击「改为立即发布并重投」或重新设置定时时间")
            canon_retry_payload = _canonical_idempotency_payload(
                payload,
                platform=str(row["platform"]),
                batch_scheduled_at=eff_batch_sched,
            )
            canon_retry_key = compute_idempotency_key(
                str(batch_row["video_sha256"]),
                str(row["account_id"]),
                str(row["platform"]),
                canon_retry_payload,
            )
            conflict = _find_duplicate_active_job(
                conn,
                video_sha256=str(batch_row["video_sha256"]),
                account_id=str(row["account_id"]),
                platform=str(row["platform"]),
                canonical_key=canon_retry_key,
                extra_keys=(str(row["idempotency_key"]),),
                exclude_job_id=job_id,
            )
            if conflict is not None:
                raise DuplicateJobError(
                    existing_job_id=conflict["id"],
                    existing_status=conflict["status"],
                    idempotency_key=canon_retry_key,
                )
            if payload_updated:
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        payload_json = ?,
                        idempotency_key = ?,
                        error_code = NULL,
                        error_detail = NULL,
                        clicked_publish = 0,
                        lease_until = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        JobStatus.QUEUED.value,
                        json.dumps(payload, ensure_ascii=False, sort_keys=True),
                        canon_retry_key,
                        now,
                        job_id,
                    ),
                )
                self._append_log(
                    conn,
                    job_id,
                    "info",
                    "Job switched to immediate publish and retried: failed -> queued",
                    ts=now,
                )
            else:
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        error_code = NULL,
                        error_detail = NULL,
                        clicked_publish = 0,
                        lease_until = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (JobStatus.QUEUED.value, now, job_id),
                )
                self._append_log(conn, job_id, "info", "Job explicitly retried: failed -> queued", ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def retry_failed_in_batch(self, batch_id: str) -> dict[str, Any]:
        """Retry ONLY failed jobs in a batch; explicitly skip success, unknown, and all others."""
        now = _utc_now()
        retried_job_ids: list[str] = []
        skipped: list[dict[str, str]] = []

        with self.db.transaction() as conn:
            batch_row = conn.execute(
                "SELECT id, video_sha256, scheduled_at FROM publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()
            if batch_row is None:
                raise NotFoundError(f"Batch not found: {batch_id}")

            job_rows = conn.execute(
                "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
                (batch_id,),
            ).fetchall()

            for row in job_rows:
                job_id = row["id"]
                status = JobStatus(row["status"])
                payload = json.loads(row["payload_json"] or "{}")
                if payload.get("draft_publishing_in_progress"):
                    skipped.append(
                        {"job_id": job_id, "status": status.value, "reason": "平台草稿正在发布中，无法重试"}
                    )
                    continue
                if payload.get("draft_published"):
                    skipped.append(
                        {"job_id": job_id, "status": status.value, "reason": "该平台草稿已正式发布，请勿重试以免重复投稿"}
                    )
                    continue
                if status is JobStatus.FAILED and payload.get("attention_dismissed"):
                    skipped.append(
                        {
                            "job_id": job_id,
                            "status": status.value,
                            "reason": "该失败任务已忽略，如需补投请单条点击「重新投稿」",
                        }
                    )
                    continue
                if status is not JobStatus.FAILED:
                    reason = (
                        "unknown status requires manual verification; never auto-retried"
                        if status is JobStatus.UNKNOWN
                        else f"status is '{status.value}', only 'failed' jobs are retried"
                    )
                    skipped.append(
                        {"job_id": job_id, "status": status.value, "reason": reason}
                    )
                    continue

                sched_err = self._validate_retry_schedule(
                    str(row["platform"]),
                    payload,
                    batch_row["scheduled_at"],
                )
                if sched_err:
                    skipped.append(
                        {
                            "job_id": job_id,
                            "status": status.value,
                            "reason": f"{sched_err}，请改为立即发布或重新设置时间",
                        }
                    )
                    continue

                canon_retry_payload = _canonical_idempotency_payload(
                    payload,
                    platform=str(row["platform"]),
                    batch_scheduled_at=batch_row["scheduled_at"],
                )
                canon_retry_key = compute_idempotency_key(
                    str(batch_row["video_sha256"]),
                    str(row["account_id"]),
                    str(row["platform"]),
                    canon_retry_payload,
                )
                conflict = _find_duplicate_active_job(
                    conn,
                    video_sha256=str(batch_row["video_sha256"]),
                    account_id=str(row["account_id"]),
                    platform=str(row["platform"]),
                    canonical_key=canon_retry_key,
                    extra_keys=(str(row["idempotency_key"]),),
                    exclude_job_id=job_id,
                )
                if conflict is not None:
                    skipped.append(
                        {
                            "job_id": job_id,
                            "status": status.value,
                            "reason": (
                                f"active duplicate job {conflict['id']} exists "
                                f"with status '{conflict['status']}'"
                            ),
                        }
                    )
                    continue

                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET status = ?,
                        error_code = NULL,
                        error_detail = NULL,
                        clicked_publish = 0,
                        lease_until = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (JobStatus.QUEUED.value, now, job_id),
                )
                self._append_log(
                    conn,
                    job_id,
                    "info",
                    "Job retried via batch retry-failed: failed -> queued",
                    ts=now,
                )
                retried_job_ids.append(job_id)

        return {"batch_id": batch_id, "retried_job_ids": retried_job_ids, "skipped": skipped}


    def validate_batch_preflight(
        self,
        *,
        content_type: str = "video",
        video_path: str = "",
        media_paths: list[str] | None = None,
        content_body: str = "",
        title: str = "",
        short_title: str | None = None,
        description: str = "",
        tags: list[str] | None = None,
        tag_overflow_policy: str = "strict",
        cover_map: dict[str, str] | None = None,
        publish_mode: str | None = None,
        save_draft: bool = False,
        ai_declaration: bool = False,
        channel_name: str | None = None,
        paid_promotion: bool = False,
        schedule_strategy: str | None = None,
        scheduled_at: str | None = None,
        platform_scheduled_at: dict[str, str] | None = None,
        per_account_overrides: dict[str, dict[str, Any]] | None = None,
        dry_run: bool = False,
        check_file_exists: bool = True,
        account_ids: list[str],
    ) -> dict[str, Any]:
        results: list[dict[str, Any]] = []
        has_errors = False
        now = datetime.now(timezone.utc)
        since_24h = (now - timedelta(hours=24)).isoformat()
        overrides = platform_scheduled_at or {}
        acct_overrides = per_account_overrides or {}

        has_any_sched_hint = bool(
            (scheduled_at and str(scheduled_at).strip())
            or any(str(v).strip() for v in overrides.values())
            or any(str((ov or {}).get("scheduled_at") or "").strip() for ov in acct_overrides.values())
        )
        if publish_mode is None or not str(publish_mode).strip():
            resolved_mode = "scheduled" if has_any_sched_hint else "automatic"
        else:
            resolved_mode = str(publish_mode).strip().lower()
            if resolved_mode == "automatic" and has_any_sched_hint:
                raise ValueError(
                    "publish_mode='automatic' 不能同时设置定时时间 scheduled_at，请改用定时发布模式或清空时间"
                )
        if resolved_mode not in VALID_PUBLISH_MODES:
            raise ValueError(
                f"无效的发布模式「{resolved_mode}」，仅支持 automatic / scheduled / manual"
            )

        video_checks: dict[str, tuple[list[str], list[str]]] = {}
        for aid in account_ids:
            acc = self.get_account(aid)
            platform = acc["platform"]
            ov = acct_overrides.get(aid) or {}

            eff_title = str(ov.get("title")) if ov.get("title") is not None and str(ov.get("title")).strip() else title
            eff_short_title = (
                str(ov.get("short_title"))
                if ov.get("short_title") is not None and str(ov.get("short_title")).strip()
                else short_title
            )
            eff_desc = (
                str(ov.get("description"))
                if ov.get("description") is not None and str(ov.get("description")).strip()
                else description
            )
            eff_tags = list(ov["tags"]) if isinstance(ov.get("tags"), list) and len(ov["tags"]) > 0 else list(tags or [])
            explicit_cover = str(ov.get("cover_path") or "").strip() or None
            eff_save_draft = bool(ov.get("save_draft", save_draft)) or resolved_mode == "manual"
            eff_ai_decl = bool(ov.get("ai_declaration", ai_declaration))
            eff_channel = (
                str(ov.get("channel_name")).strip()
                if ov.get("channel_name") is not None and str(ov.get("channel_name")).strip()
                else (str(channel_name).strip() if channel_name and str(channel_name).strip() else None)
            )
            eff_paid = bool(ov.get("paid_promotion", paid_promotion))

            eff_schedule = (
                ov.get("scheduled_at")
                or overrides.get(aid)
                or overrides.get(platform)
                or scheduled_at
            )
            if resolved_mode != "scheduled":
                eff_schedule = None
            eff_strategy = (
                resolve_schedule_strategy(platform, schedule_strategy, content_type=content_type)
                if eff_schedule
                else None
            )

            eff_tag_policy = (
                "auto_fit"
                if str(tag_overflow_policy or "").strip().lower() == "auto_fit"
                else "strict"
            )
            tag_res = resolve_tags_for_platform(
                platform,
                eff_tags,
                policy=eff_tag_policy,
                content_type=content_type,
            )
            resolved_eff_tags = tag_res["applied"] if eff_tag_policy == "auto_fit" else eff_tags
            skipped_tags = tag_res["skipped"] if eff_tag_policy == "auto_fit" else []

            check = validate_publish_payload(
                platform,
                content_type=content_type,
                video_path=video_path,
                media_paths=media_paths,
                content_body=content_body,
                title=eff_title,
                short_title=eff_short_title,
                description=eff_desc,
                tags=eff_tags,
                tag_overflow_policy=eff_tag_policy,
                publish_mode=resolved_mode,
                save_draft=eff_save_draft,
                ai_declaration=eff_ai_decl,
                channel_name=eff_channel,
                paid_promotion=eff_paid,
                scheduled_at=eff_schedule,
                schedule_strategy=eff_strategy,
                cover_map=cover_map,
                explicit_cover_path=explicit_cover,
                dry_run=dry_run,
                check_file_exists=check_file_exists,
                now=now,
            )

            needs_login = acc["health_status"] != "ok"
            if not dry_run and needs_login:
                check["errors"].append("账号尚未登录或登录态未核验，请先扫码登录或检查登录状态")
            elif dry_run and needs_login:
                check["warnings"].append("该账号尚未登录，模拟投稿可继续，正式发布前需先扫码登录")

            policy = get_platform_policy(platform)
            # video_errors 单独列出：命令行和 AI 助手提交时据此直接拦下
            video_errors: list[str] = []
            if content_type == "video" and check_file_exists:
                if platform not in video_checks:
                    video_checks[platform] = check_video_limits(policy, video_path)
                video_problems, video_notes = video_checks[platform]
                if dry_run:
                    check["warnings"].extend(f"{p}，正式发布会被拦下" for p in video_problems)
                else:
                    video_errors = list(video_problems)
                    check["errors"].extend(video_problems)
                check["warnings"].extend(video_notes)

            recent_rows = self.db.fetchall(
                """
                SELECT j.id, j.platform, j.work_id, j.work_url, j.payload_json, j.updated_at,
                       b.scheduled_at AS batch_scheduled_at
                FROM publish_jobs j
                JOIN publish_batches b ON b.id = j.batch_id
                WHERE j.account_id = ? AND j.status = 'success'
                ORDER BY j.updated_at DESC
                LIMIT 100
                """,
                (aid,),
            )
            real_recent_dts: list[datetime] = []
            for r in recent_rows:
                rp = json.loads(r["payload_json"] or "{}")
                if _is_job_dry_run(
                    {"work_id": r["work_id"], "work_url": r["work_url"], "payload": rp}
                ):
                    continue
                if _is_draft_payload(rp) and not bool(rp.get("draft_published", False)):
                    continue
                r_mode = effective_publish_mode(rp, r["batch_scheduled_at"])
                r_sched_raw = resolve_job_scheduled_at(rp, r["batch_scheduled_at"])
                r_strat = resolve_schedule_strategy(
                    str(r["platform"]),
                    rp.get("schedule_strategy"),
                    content_type=str(rp.get("content_type") or "video"),
                )
                pub_raw: str | None = None
                if rp.get("draft_published_at"):
                    pub_raw = str(rp["draft_published_at"])
                elif r_mode == "scheduled" and r_sched_raw:
                    try:
                        due_dt = datetime.fromisoformat(r_sched_raw.replace("Z", "+00:00"))
                        if due_dt.tzinfo is None:
                            due_dt = due_dt.replace(tzinfo=timezone.utc)
                        if r_strat == "platform" and due_dt > now:
                            continue
                        pub_raw = due_dt.astimezone(timezone.utc).isoformat()
                    except ValueError:
                        pub_raw = str(rp.get("published_at") or r["updated_at"])
                else:
                    pub_raw = str(rp.get("published_at") or r["updated_at"])
                if not pub_raw:
                    continue
                try:
                    pub_dt = datetime.fromisoformat(pub_raw.replace("Z", "+00:00"))
                    if pub_dt.tzinfo is None:
                        pub_dt = pub_dt.replace(tzinfo=timezone.utc)
                    pub_dt = pub_dt.astimezone(timezone.utc)
                except ValueError:
                    continue
                if now - timedelta(hours=24) <= pub_dt <= now:
                    real_recent_dts.append(pub_dt)
            real_recent_dts.sort(reverse=True)
            # limit_warnings 单独列出：界面、命令行和 AI 助手提交前要先让人确认
            limit_warnings: list[str] = []
            if len(real_recent_dts) >= policy.max_per_24h:
                limit_warnings.append(
                    f"该账号 24 小时内已成功发布 {len(real_recent_dts)} 条（建议上限 {policy.max_per_24h} 条）"
                )
            if real_recent_dts:
                gap = (now - real_recent_dts[0]).total_seconds()
                if 0 <= gap < policy.min_interval_seconds:
                    mins = max(1, int(policy.min_interval_seconds // 60))
                    limit_warnings.append(f"距上次发布不足建议间隔 {mins} 分钟，注意平台风控")
            check["warnings"].extend(limit_warnings)

            if content_type == "image_note":
                first_img = next((str(m).strip() for m in (media_paths or []) if str(m).strip()), None)
                resolved_cover = {
                    "path": first_img,
                    "slot": "first_image",
                    "slot_label": "首图封面",
                    "source": "first_image" if first_img else "none",
                    "fallback": False,
                    "fallback_reason": None,
                    "ready": bool(first_img),
                    "effective_files": (
                        [{"slot": "first_image", "slot_label": "首图封面", "path": first_img, "fallback": False}]
                        if first_img
                        else []
                    ),
                }
            else:
                bundle = resolve_cover_bundle_for_platform(
                    platform,
                    cover_map,
                    explicit_cover_path=explicit_cover,
                )
                resolved_cover = {
                    "path": bundle["path"],
                    "slot": bundle["slot"],
                    "slot_label": bundle["slot_label"],
                    "source": bundle["source"],
                    "fallback": bundle["fallback"],
                    "fallback_reason": bundle["fallback_reason"],
                    "ready": bundle["ready"],
                    "effective_files": bundle["effective_files"],
                }

            supports_ai_decl = policy.supports_ai_declaration_for(content_type)
            ai_decl_status = "off" if not eff_ai_decl else ("auto" if supports_ai_decl else "unsupported")

            if check["errors"]:
                has_errors = True
            results.append(
                {
                    "account_id": aid,
                    "display_name": acc["display_name"],
                    "platform": platform,
                    "health_status": acc["health_status"],
                    "needs_login": needs_login,
                    "effective_title": eff_title,
                    "effective_description": eff_desc,
                    "effective_tags": resolved_eff_tags,
                    "skipped_tags": skipped_tags,
                    "effective_save_draft": eff_save_draft,
                    "ai_declaration_requested": eff_ai_decl,
                    "ai_declaration_status": ai_decl_status,
                    "effective_channel_name": eff_channel,
                    "effective_paid_promotion": eff_paid,
                    "supports_draft": policy.supports_draft_for(content_type),
                    "supports_ai_declaration": supports_ai_decl,
                    "resolved_cover": resolved_cover,
                    "schedule_strategy": eff_strategy,
                    "effective_scheduled_at": eff_schedule,
                    "errors": check["errors"],
                    "warnings": check["warnings"],
                    "limit_warnings": limit_warnings,
                    "video_errors": video_errors,
                }
            )
        return {"ok": not has_errors, "accounts": results}


    def apply_verify_result(
        self,
        job_id: str,
        *,
        ok: bool,
        work_url: str | None = None,
        message: str = "",
    ) -> dict[str, Any]:
        job = self.get_job(job_id)
        now = _utc_now()
        msg = (message or "").strip()
        if re.search(r"审核|review|转码|processing|pending", msg, re.IGNORECASE):
            ver_status = "under_review"
        elif re.search(r"定时|排期|scheduled", msg, re.IGNORECASE):
            ver_status = "scheduled"
        elif ok:
            ver_status = "confirmed"
        else:
            ver_status = "unconfirmed"

        if ok and job["status"] == JobStatus.UNKNOWN.value:
            resolved = self.resolve_unknown_job(
                job_id,
                JobStatus.SUCCESS,
                work_url=work_url or job.get("work_url"),
                note=msg or "线上核验确认已发布成功",
            )
            with self.db.transaction() as conn:
                row = self._fetch_job_row(conn, job_id)
                payload = json.loads(row["payload_json"] or "{}")
                payload["verification_status"] = ver_status
                payload["verified_at"] = now
                payload["verify_message"] = msg or "线上核验确认已发布成功"
                _clear_attention_dismissed(payload)
                conn.execute(
                    "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                    (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
                )
            return self.get_job(resolved["id"])

        level = "info" if ok else "warning"
        self.append_job_log(job_id, level, f"线上核验（{ver_status}）：{msg or ('通过' if ok else '未确认')}")
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            payload["verification_status"] = ver_status
            payload["verified_at"] = now
            payload["verify_message"] = msg or ("线上核验通过" if ok else "线上核验未确认")
            _clear_attention_dismissed(payload)
            conn.execute(
                """
                UPDATE publish_jobs
                SET payload_json = ?,
                    work_url = COALESCE(?, work_url),
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps(payload, sort_keys=True, ensure_ascii=False),
                    work_url if (work_url and not job.get("work_url")) else None,
                    now,
                    job_id,
                ),
            )
        return self.get_job(job_id)


    def list_job_evidence(self, job_id: str, settings: Settings) -> list[dict[str, Any]]:
        """List evidence screenshots/records attached to a publish job."""
        job = self.get_job(job_id)
        payload = job.get("payload") or {}
        items: list[dict[str, Any]] = []
        seen_paths: set[str] = set()
        for entry in payload.get("evidence_files") or []:
            if not isinstance(entry, dict):
                continue
            p = str(entry.get("path") or "").strip()
            if not p or p in seen_paths:
                continue
            seen_paths.add(p)
            items.append(
                {
                    "path": p,
                    "label": str(entry.get("label") or Path(p).name),
                    "uploaded_at": str(entry.get("uploaded_at") or ""),
                    "exists": Path(p).is_file(),
                }
            )
        ev_dir = settings.home_dir / "evidence" / job_id
        if ev_dir.is_dir():
            for child in sorted(ev_dir.iterdir()):
                if child.is_file() and child.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp"):
                    cp = str(child.resolve())
                    if cp not in seen_paths:
                        seen_paths.add(cp)
                        items.append(
                            {
                                "path": cp,
                                "label": child.name,
                                "uploaded_at": datetime.fromtimestamp(
                                    child.stat().st_mtime, tz=timezone.utc
                                ).isoformat(),
                                "exists": True,
                            }
                        )
        return items


    def attach_job_evidence(
        self,
        job_id: str,
        *,
        verification_status: str | None = None,
        note: str = "",
        evidence_path: str | None = None,
        evidence_label: str = "",
    ) -> dict[str, Any]:
        """Persist manual verification status and/or screenshot evidence on a publish job."""
        allowed_statuses = {"confirmed", "under_review", "scheduled", "unconfirmed"}
        if verification_status is not None and verification_status not in allowed_statuses:
            raise ValueError(f"无效的核验状态: {verification_status}")
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            if verification_status is not None:
                payload["verification_status"] = verification_status
                payload["verified_at"] = now
                _clear_attention_dismissed(payload)
            if note.strip():
                payload["verify_message"] = note.strip()
            elif verification_status is not None and not payload.get("verify_message"):
                payload["verify_message"] = f"手动更新核验状态：{verification_status}"
            if evidence_path and evidence_path.strip():
                ev_list = list(payload.get("evidence_files") or [])
                ev_list.append(
                    {
                        "path": evidence_path.strip(),
                        "label": evidence_label.strip() or Path(evidence_path.strip()).name,
                        "uploaded_at": now,
                    }
                )
                payload["evidence_files"] = ev_list[-20:]
            conn.execute(
                "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
            )
            log_parts = []
            if verification_status:
                log_parts.append(f"状态→{verification_status}")
            if evidence_path:
                log_parts.append(f"上传回执截图 {Path(evidence_path).name}")
            if note.strip():
                log_parts.append(note.strip())
            self._append_log(
                conn,
                job_id,
                "info",
                "回执与证据更新：" + ("；".join(log_parts) if log_parts else "已记录"),
                ts=now,
            )
        return self.get_job(job_id)


    def apply_publish_draft_result(
        self,
        job_id: str,
        *,
        ok: bool,
        work_url: str | None = None,
        message: str = "",
        saw_commit_point: bool = False,
        attempt_id: str | None = None,
    ) -> dict[str, Any]:
        """Update platform draft job state only after a confirmed publish receipt."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            if attempt_id is not None and payload.get("draft_publish_attempt_id") != attempt_id:
                self._append_log(
                    conn,
                    job_id,
                    "warning",
                    f"忽略过期的草稿发布回执（attempt_id={attempt_id}）：{message or '未匹配当前尝试'}",
                    ts=now,
                )
                return _row_to_job(row)
            current = JobStatus(row["status"])
            if ok:
                payload.pop("draft_publishing_in_progress", None)
                payload.pop("draft_publish_attempt_id", None)
                payload.pop("draft_publish_committed", None)
                if current in (JobStatus.SUCCESS, JobStatus.UNKNOWN):
                    payload["origin_save_draft"] = True
                    payload["save_draft"] = False
                    payload["draft_published"] = True
                    payload["draft_published_at"] = now
                    payload.pop("draft_publish_uncertain", None)
                    new_payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False)
                    next_status = JobStatus.SUCCESS.value
                    conn.execute(
                        """
                        UPDATE publish_jobs
                        SET payload_json = ?,
                            status = ?,
                            work_url = COALESCE(?, work_url),
                            error_code = CASE WHEN ? = 'unknown' THEN NULL ELSE error_code END,
                            error_detail = CASE WHEN ? = 'unknown' THEN NULL ELSE error_detail END,
                            updated_at = ?
                        WHERE id = ?
                        """,
                        (new_payload_json, next_status, work_url, current.value, current.value, now, job_id),
                    )
                    self._append_log(
                        conn,
                        job_id,
                        "info",
                        f"平台草稿已正式发布：{message or '完成'}",
                        ts=now,
                    )
                else:
                    conn.execute(
                        "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
                    )
                    self._append_log(
                        conn,
                        job_id,
                        "warning",
                        f"收到平台草稿成功回执，但任务当前状态为 {current.value}，未自动覆盖状态：{message or '请人工核对'}",
                        ts=now,
                    )
            elif saw_commit_point or payload.get("draft_publish_committed"):
                payload.pop("draft_publishing_in_progress", None)
                payload.pop("draft_publish_attempt_id", None)
                payload.pop("draft_publish_committed", None)
                payload["draft_publish_uncertain"] = True
                new_payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False)
                err_msg = (
                    f"平台草稿发布已过提交点但未收到成功回执，已转为待核对状态：{message or '连接中断'}"
                )
                conn.execute(
                    """
                    UPDATE publish_jobs
                    SET payload_json = ?,
                        status = ?,
                        clicked_publish = 1,
                        error_detail = ?,
                        lease_until = NULL,
                        updated_at = ?
                    WHERE id = ?
                    """,
                    (new_payload_json, JobStatus.UNKNOWN.value, err_msg, now, job_id),
                )
                self._append_log(conn, job_id, "warning", err_msg, ts=now)
            else:
                changed = False
                for _k in ("draft_publishing_in_progress", "draft_publish_attempt_id", "draft_publish_committed"):
                    if payload.pop(_k, None) is not None:
                        changed = True
                if changed:
                    conn.execute(
                        "UPDATE publish_jobs SET payload_json = ?, updated_at = ? WHERE id = ?",
                        (json.dumps(payload, sort_keys=True, ensure_ascii=False), now, job_id),
                    )
                self._append_log(
                    conn,
                    job_id,
                    "warning",
                    f"平台草稿发布未确认完成，请先核对线上状态：{message or '未完成'}",
                    ts=now,
                )
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def record_work_deleted(self, job_id: str, *, message: str, permanent: bool = False) -> dict[str, Any]:
        mode = "彻底永久删除" if permanent else "移至回收站"
        self.append_job_log(job_id, "warning", f"线上作品操作（{mode}）：{message}")
        return self.get_job(job_id)


    def mark_draft_published_manual(
        self,
        job_id: str,
        *,
        work_url: str | None = None,
        work_id: str | None = None,
        note: str = "",
    ) -> dict[str, Any]:
        """Record that a user manually published a saved platform draft in the creator backend."""
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            payload = json.loads(row["payload_json"] or "{}")
            is_draft = bool(
                payload.get("save_draft")
                or payload.get("origin_save_draft")
                or str(payload.get("publish_mode") or "").lower() == "manual"
            )
            if not is_draft:
                raise InvalidTransitionError("该任务不是平台草稿任务，无法标记草稿已发布")
            if payload.get("draft_published"):
                raise InvalidTransitionError("该平台草稿已标记为正式发布")
            payload["origin_save_draft"] = True
            payload["save_draft"] = False
            payload["draft_published"] = True
            payload["draft_published_at"] = now
            payload.pop("draft_publish_uncertain", None)
            payload.pop("draft_publishing_in_progress", None)
            payload.pop("draft_publish_attempt_id", None)
            payload.pop("draft_publish_committed", None)
            clean_url = work_url.strip() if work_url and work_url.strip() else None
            clean_wid = work_id.strip() if work_id and work_id.strip() else None
            conn.execute(
                """
                UPDATE publish_jobs
                SET payload_json = ?,
                    status = ?,
                    work_url = COALESCE(?, work_url),
                    work_id = COALESCE(?, work_id),
                    error_code = NULL,
                    error_detail = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    json.dumps(payload, sort_keys=True, ensure_ascii=False),
                    JobStatus.SUCCESS.value,
                    clean_url,
                    clean_wid,
                    now,
                    job_id,
                ),
            )
            detail = note.strip() or "用户已在平台后台手动正式发布该草稿"
            if clean_url:
                detail = f"{detail}（链接：{clean_url}）"
            self._append_log(conn, job_id, "info", detail, ts=now)
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def reschedule_job(
        self,
        job_id: str,
        *,
        scheduled_at: str | None,
        publish_mode: str = "scheduled",
    ) -> dict[str, Any]:
        clean_mode = str(publish_mode or "").strip().lower()
        if clean_mode not in VALID_PUBLISH_MODES:
            raise ValueError(
                f"无效的发布模式「{clean_mode}」，仅支持 automatic / scheduled / manual"
            )
        now = _utc_now()
        with self.db.transaction() as conn:
            row = self._fetch_job_row(conn, job_id)
            current = JobStatus(row["status"])
            if current not in (JobStatus.QUEUED, JobStatus.FAILED):
                raise InvalidTransitionError(
                    f"仅排队中或失败的任务可修改时间（当前状态：{current.value}）"
                )
            self.assert_no_profile_dir_conflict(str(row["account_id"]), conn=conn, action_label="修改任务排期")
            _rs_payload = json.loads(row["payload_json"] or "{}")
            if not bool(_rs_payload.get("dry_run", False)):
                self.assert_account_not_quarantined(str(row["account_id"]), conn=conn, action_label="修改任务排期")
                acc_plat_row = conn.execute(
                    "SELECT platform FROM accounts WHERE id = ?", (row["account_id"],)
                ).fetchone()
                if acc_plat_row is None or str(acc_plat_row["platform"]).lower() != str(row["platform"]).lower():
                    raise ValueError("任务平台与账号所属平台不一致，已阻止修改排期")
            batch_row = conn.execute(
                "SELECT * FROM publish_batches WHERE id = ?", (row["batch_id"],)
            ).fetchone()
            assert batch_row is not None
            payload = json.loads(row["payload_json"] or "{}")
            if _is_draft_payload(payload) and not payload.get("draft_published"):
                raise InvalidTransitionError(
                    "平台草稿任务不能通过改期直接转为公开发布，请先在草稿箱核对发布或新建投稿"
                )
            payload["publish_mode"] = clean_mode
            if clean_mode == "scheduled":
                _parse_and_validate_schedule(scheduled_at, require_future=True)
                clean_sched = str(scheduled_at).strip()
                strategy = resolve_schedule_strategy(
                    str(row["platform"]),
                    payload.get("schedule_strategy"),
                    content_type=str(batch_row["content_type"] or "video"),
                )
                # Enforce native platform scheduling policy (lead time, max window, minute step).
                policy_check = validate_publish_payload(
                    str(row["platform"]),
                    content_type=str(batch_row["content_type"] or "video"),
                    video_path=str(batch_row["video_path"] or ""),
                    media_paths=json.loads(batch_row["media_paths_json"] or "[]"),
                    content_body=str(batch_row["content_body"] or ""),
                    title=str(payload.get("title") or batch_row["title_hint"] or ""),
                    description=str(payload.get("description") or ""),
                    tags=list(payload.get("tags") or []),
                    publish_mode="scheduled",
                    scheduled_at=clean_sched,
                    schedule_strategy=strategy,
                    dry_run=True,
                    check_file_exists=False,
                )
                sched_errors = [
                    e for e in policy_check["errors"] if ("定时" in e or "分钟" in e or "未来" in e or "提前" in e)
                ]
                if sched_errors:
                    raise ValueError(sched_errors[0])
                payload["scheduled_at"] = clean_sched
                payload["schedule_strategy"] = strategy
                payload.pop("schedule_cleared", None)
            else:
                payload["scheduled_at"] = None
                payload["schedule_cleared"] = True
                payload.pop("schedule_strategy", None)

            canonical_payload = _canonical_idempotency_payload(
                payload,
                platform=str(row["platform"]),
                batch_scheduled_at=batch_row["scheduled_at"],
            )
            new_idem_key = compute_idempotency_key(
                str(batch_row["video_sha256"]),
                str(row["account_id"]),
                str(row["platform"]),
                canonical_payload,
            )
            conflict = _find_duplicate_active_job(
                conn,
                video_sha256=str(batch_row["video_sha256"]),
                account_id=str(row["account_id"]),
                platform=str(row["platform"]),
                canonical_key=new_idem_key,
                exclude_job_id=job_id,
            )
            if conflict is not None:
                raise DuplicateJobError(
                    existing_job_id=conflict["id"],
                    existing_status=conflict["status"],
                    idempotency_key=new_idem_key,
                )

            new_payload_json = json.dumps(payload, sort_keys=True, ensure_ascii=False)
            next_status = JobStatus.QUEUED.value if current is JobStatus.FAILED else current.value
            conn.execute(
                """
                UPDATE publish_jobs
                SET payload_json = ?,
                    idempotency_key = ?,
                    status = ?,
                    paused = 0,
                    error_code = CASE WHEN ? = 'failed' THEN NULL ELSE error_code END,
                    error_detail = CASE WHEN ? = 'failed' THEN NULL ELSE error_detail END,
                    clicked_publish = 0,
                    lease_until = NULL,
                    updated_at = ?
                WHERE id = ?
                """,
                (new_payload_json, new_idem_key, next_status, current.value, current.value, now, job_id),
            )
            self._append_log(
                conn,
                job_id,
                "info",
                f"已调整发布时间：{scheduled_at or '立即发布'}（模式：{clean_mode}）",
                ts=now,
            )
            updated = self._fetch_job_row(conn, job_id)
        return _row_to_job(updated)


    def relink_batch_media(
        self,
        batch_id: str,
        *,
        video_path: str,
        video_sha256: str = "",
        target_job_id: str | None = None,
    ) -> dict[str, Any]:
        clean_path = str(video_path or "").strip()
        if not clean_path:
            raise ValueError("文件路径不能为空")
        clean_sha = str(video_sha256 or "").strip()

        def _is_job_relinkable(row: sqlite3.Row) -> bool:
            st = str(row["status"])
            jp = json.loads(row["payload_json"] or "{}")
            if st not in ("failed", "cancelled", "queued"):
                return False
            if bool(row["clicked_publish"]) or bool(jp.get("draft_publishing_in_progress")):
                return False
            return True

        def _ensure_job_relinkable(row: sqlite3.Row) -> None:
            st = str(row["status"])
            jp = json.loads(row["payload_json"] or "{}")
            if st not in ("failed", "cancelled", "queued"):
                raise InvalidTransitionError(
                    f"不能更换已完成、待核对或执行中任务的素材（任务 {row['id']} 状态：{st}）"
                )
            if bool(row["clicked_publish"]) or bool(jp.get("draft_publishing_in_progress")):
                raise InvalidTransitionError(
                    f"任务 {row['id']} 已进入发布提交阶段，禁止更换素材文件"
                )

        # Fail fast via read-only checks before hashing large files outside the writer transaction.
        pre_batch = self.db.fetchone(
            "SELECT id FROM publish_batches WHERE id = ?", (batch_id,)
        )
        if pre_batch is None:
            raise NotFoundError(f"Batch not found: {batch_id}")
        pre_jobs = self.db.fetchall(
            "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
            (batch_id,),
        )
        if target_job_id:
            pre_target = next((r for r in pre_jobs if r["id"] == target_job_id), None)
            if pre_target is None:
                raise NotFoundError(f"Job not found in batch: {target_job_id}")
            _ensure_job_relinkable(pre_target)
        else:
            for r in pre_jobs:
                _ensure_job_relinkable(r)

        target_file = Path(clean_path).expanduser()
        if not target_file.is_file():
            raise ValueError("指定的替换视频文件不存在或无法读取")
        hasher = hashlib.sha256()
        with target_file.open("rb") as fh:
            for chunk in iter(lambda: fh.read(65536), b""):
                hasher.update(chunk)
        actual_sha = hasher.hexdigest()
        if clean_sha and clean_sha != actual_sha:
            raise ValueError("提供的文件校验值与磁盘文件实际内容不一致，请重新选择文件")
        next_sha = actual_sha

        now = _utc_now()
        with self.db.transaction() as conn:
            batch_row = conn.execute(
                "SELECT * FROM publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()
            if batch_row is None:
                raise NotFoundError(f"Batch not found: {batch_id}")
            orig_sha = str(batch_row["video_sha256"])
            orig_path = str(batch_row["video_path"])
            all_jobs = conn.execute(
                "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
                (batch_id,),
            ).fetchall()

            def _load_snapshot_dict() -> dict[str, Any]:
                try:
                    parsed = json.loads(batch_row["composer_snapshot_json"] or "{}")
                    return parsed if isinstance(parsed, dict) else {}
                except ValueError:
                    return {}

            target_row: sqlite3.Row | None = None
            other_jobs: list[sqlite3.Row] = []
            if target_job_id:
                target_row = next((r for r in all_jobs if r["id"] == target_job_id), None)
                if target_row is None:
                    raise NotFoundError(f"Job not found in batch: {target_job_id}")
                _ensure_job_relinkable(target_row)
                other_jobs = [r for r in all_jobs if r["id"] != target_job_id]
            else:
                for r in all_jobs:
                    _ensure_job_relinkable(r)

            has_protected_sibling = any(not _is_job_relinkable(r) for r in other_jobs)
            should_split_target = bool(
                target_row is not None
                and other_jobs
                and (next_sha != orig_sha or clean_path != orig_path or has_protected_sibling)
            )

            # Isolate replacement when changing media hash or when sibling jobs are protected.
            if should_split_target and target_row is not None:
                target_payload = json.loads(target_row["payload_json"] or "{}")
                target_acc_id = str(target_row["account_id"])
                canonical_target = _canonical_idempotency_payload(
                    target_payload,
                    platform=str(target_row["platform"]),
                    batch_scheduled_at=batch_row["scheduled_at"],
                )
                new_idem = compute_idempotency_key(
                    next_sha,
                    target_acc_id,
                    str(target_row["platform"]),
                    canonical_target,
                )
                conflict = _find_duplicate_active_job(
                    conn,
                    video_sha256=next_sha,
                    account_id=target_acc_id,
                    platform=str(target_row["platform"]),
                    canonical_key=new_idem,
                    exclude_job_id=target_job_id,
                )
                if conflict is not None:
                    raise DuplicateJobError(
                        existing_job_id=conflict["id"],
                        existing_status=conflict["status"],
                        idempotency_key=new_idem,
                    )
                orig_snap = _load_snapshot_dict()
                new_snap: dict[str, Any] = {}
                if orig_snap:
                    new_snap = dict(orig_snap)
                    new_snap["videoPath"] = clean_path
                    new_snap["videoSha"] = next_sha
                    new_snap["videoFilename"] = Path(clean_path).name
                    new_snap["selectedIds"] = [target_acc_id]
                    new_snap["selectedGroupIds"] = []
                    orig_ovs = orig_snap.get("accountOverrides")
                    if isinstance(orig_ovs, dict):
                        new_snap["accountOverrides"] = (
                            {target_acc_id: orig_ovs[target_acc_id]}
                            if target_acc_id in orig_ovs
                            else {}
                        )
                    trimmed_snap = dict(orig_snap)
                    if isinstance(orig_snap.get("selectedIds"), list):
                        trimmed_snap["selectedIds"] = [
                            aid for aid in orig_snap["selectedIds"] if aid != target_acc_id
                        ]
                    if isinstance(orig_snap.get("accountOverrides"), dict):
                        trimmed_snap["accountOverrides"] = {
                            k: v
                            for k, v in orig_snap["accountOverrides"].items()
                            if k != target_acc_id
                        }
                    conn.execute(
                        "UPDATE publish_batches SET composer_snapshot_json = ? WHERE id = ?",
                        (json.dumps(trimmed_snap, ensure_ascii=False), batch_id),
                    )
                new_batch_id = _new_id("bat")
                conn.execute(
                    """
                    INSERT INTO publish_batches (
                        id, title_hint, content_type, video_path, video_sha256,
                        media_paths_json, content_body, article_theme, group_ids_json,
                        cover_map_json, scheduled_at, ai_declaration, composer_snapshot_json, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        new_batch_id,
                        batch_row["title_hint"],
                        batch_row["content_type"],
                        clean_path,
                        next_sha,
                        batch_row["media_paths_json"],
                        batch_row["content_body"],
                        batch_row["article_theme"],
                        batch_row["group_ids_json"],
                        batch_row["cover_map_json"],
                        batch_row["scheduled_at"],
                        batch_row["ai_declaration"],
                        json.dumps(new_snap, ensure_ascii=False),
                        now,
                    ),
                )
                conn.execute(
                    "UPDATE publish_jobs SET batch_id = ?, idempotency_key = ?, updated_at = ? WHERE id = ?",
                    (new_batch_id, new_idem, now, target_job_id),
                )
                self._append_log(
                    conn,
                    target_job_id,
                    "info",
                    f"已独立关联新素材文件（未影响原批次其他账号）：{clean_path}",
                    ts=now,
                )
                new_batch_row = conn.execute(
                    "SELECT * FROM publish_batches WHERE id = ?", (new_batch_id,)
                ).fetchone()
                new_job_rows = conn.execute(
                    "SELECT * FROM publish_jobs WHERE batch_id = ?", (new_batch_id,)
                ).fetchall()
                assert new_batch_row is not None
                result = _row_to_batch(new_batch_row)
                result["jobs"] = [_row_to_job(r) for r in new_job_rows]
                return result

            if next_sha != orig_sha:
                if not target_job_id and len(all_jobs) > 1:
                    raise ValueError(
                        "该批次包含多个账号任务，无法整批替换为不同视频文件；请指定 target_job_id 或单独新建投稿"
                    )
                for r in all_jobs:
                    _ensure_job_relinkable(r)
                for r in all_jobs:
                    j_payload = json.loads(r["payload_json"] or "{}")
                    canonical_j = _canonical_idempotency_payload(
                        j_payload,
                        platform=str(r["platform"]),
                        batch_scheduled_at=batch_row["scheduled_at"],
                    )
                    new_idem = compute_idempotency_key(
                        next_sha, str(r["account_id"]), str(r["platform"]), canonical_j
                    )
                    conflict = _find_duplicate_active_job(
                        conn,
                        video_sha256=next_sha,
                        account_id=str(r["account_id"]),
                        platform=str(r["platform"]),
                        canonical_key=new_idem,
                        exclude_job_id=str(r["id"]),
                    )
                    if conflict is not None:
                        raise DuplicateJobError(
                            existing_job_id=conflict["id"],
                            existing_status=conflict["status"],
                            idempotency_key=new_idem,
                        )
                    conn.execute(
                        "UPDATE publish_jobs SET idempotency_key = ?, updated_at = ? WHERE id = ?",
                        (new_idem, now, r["id"]),
                    )

            updated_snap = _load_snapshot_dict()
            if updated_snap:
                updated_snap["videoPath"] = clean_path
                updated_snap["videoSha"] = next_sha
                updated_snap["videoFilename"] = Path(clean_path).name
                conn.execute(
                    "UPDATE publish_batches SET video_path = ?, video_sha256 = ?, composer_snapshot_json = ? WHERE id = ?",
                    (clean_path, next_sha, json.dumps(updated_snap, ensure_ascii=False), batch_id),
                )
            else:
                conn.execute(
                    "UPDATE publish_batches SET video_path = ?, video_sha256 = ? WHERE id = ?",
                    (clean_path, next_sha, batch_id),
                )
            failed_rows = conn.execute(
                "SELECT id FROM publish_jobs WHERE batch_id = ? AND status = 'failed'",
                (batch_id,),
            ).fetchall()
            for r in failed_rows:
                self._append_log(conn, r["id"], "info", f"已重新关联素材文件：{clean_path}", ts=now)
            updated_batch = conn.execute(
                "SELECT * FROM publish_batches WHERE id = ?", (batch_id,)
            ).fetchone()
            job_rows = conn.execute(
                "SELECT * FROM publish_jobs WHERE batch_id = ? ORDER BY created_at ASC, id ASC",
                (batch_id,),
            ).fetchall()
        assert updated_batch is not None
        result = _row_to_batch(updated_batch)
        result["jobs"] = [_row_to_job(r) for r in job_rows]
        return result

