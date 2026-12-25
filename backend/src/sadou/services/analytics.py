"""Control-plane service mixin: analytics."""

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


class AnalyticsServiceMixin:
    """Mixin providing analytics domain operations for ControlPlaneService."""

    def analytics_overview(
        self,
        *,
        days: int | None = None,
        trend_range: str | None = None,
        month: str | None = None,
        group_id: str | None = None,
        content_type: str | None = None,
        include_dry_run: bool = False,
    ) -> dict[str, Any]:
        """Compute Beijing-time KPIs, trend series, and monthly calendar by group.

        By default, dry-run simulation records are excluded from real KPIs, trends,
        and calendar stats so simulations never masquerade as published works.
        """
        now_bj = datetime.now(BEIJING)
        today_date = now_bj.date()

        target_year = now_bj.year
        target_month = now_bj.month
        if month:
            m = re.fullmatch(r"(\d{4})-(\d{2})", month.strip())
            if m:
                y_val, mo_val = int(m.group(1)), int(m.group(2))
                if 2000 <= y_val <= 2100 and 1 <= mo_val <= 12:
                    target_year, target_month = y_val, mo_val
        month_str = f"{target_year:04d}-{target_month:02d}"
        month_days_count = calendar.monthrange(target_year, target_month)[1]

        filter_gid = group_id.strip() if group_id and group_id.strip() not in ("", "all") else None
        filter_ct = (
            content_type.strip().lower()
            if content_type and content_type.strip().lower() not in ("", "all")
            else None
        )

        with self.db.read() as conn:
            group_rows = conn.execute(
                "SELECT id, name FROM account_groups ORDER BY created_at ASC, id ASC"
            ).fetchall()
            member_rows = conn.execute(
                "SELECT group_id, account_id FROM account_group_members"
            ).fetchall()
            batch_rows = conn.execute(
                "SELECT * FROM publish_batches ORDER BY created_at DESC, id DESC"
            ).fetchall()
            job_rows = conn.execute(
                "SELECT * FROM publish_jobs ORDER BY created_at ASC, id ASC"
            ).fetchall()

        group_name_map: dict[str, str] = {r["id"]: r["name"] for r in group_rows}
        groups_list = [{"id": r["id"], "name": r["name"]} for r in group_rows]

        acc_to_groups: dict[str, list[str]] = {}
        for mr in member_rows:
            if mr["group_id"] in group_name_map:
                acc_to_groups.setdefault(mr["account_id"], []).append(mr["group_id"])

        jobs_by_batch: dict[str, list[dict[str, Any]]] = {}
        for jr in job_rows:
            j = _row_to_job(jr)
            jobs_by_batch.setdefault(j["batch_id"], []).append(j)

        def _bj_date_str(iso_raw: str | None) -> str:
            if not iso_raw:
                return today_date.isoformat()
            try:
                dt = datetime.fromisoformat(str(iso_raw).replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.astimezone(BEIJING).date().isoformat()
            except ValueError:
                return today_date.isoformat()

        enriched_batches: list[dict[str, Any]] = []
        dry_run_works = 0
        dry_run_jobs = 0
        for br in batch_rows:
            b = _row_to_batch(br)
            b_jobs = jobs_by_batch.get(b["id"], [])
            explicit_gids = [g for g in (b.get("group_ids") or []) if g in group_name_map]
            if explicit_gids:
                resolved_gids = _dedupe_ids(explicit_gids)
            else:
                derived: list[str] = []
                for j in b_jobs:
                    for gid in acc_to_groups.get(j["account_id"], []):
                        if gid not in derived:
                            derived.append(gid)
                resolved_gids = derived
            effective_ct = b.get("content_type") or "video"
            if filter_ct and effective_ct != filter_ct:
                continue
            if filter_gid and filter_gid not in resolved_gids:
                continue

            all_dry = bool(b_jobs) and all(_is_job_dry_run(j) for j in b_jobs)
            if not include_dry_run:
                dry_only_in_batch = [j for j in b_jobs if _is_job_dry_run(j)]
                if all_dry:
                    dry_run_works += 1
                    dry_run_jobs += len(dry_only_in_batch)
                    continue
                if dry_only_in_batch:
                    dry_run_jobs += len(dry_only_in_batch)
                    b_jobs = [j for j in b_jobs if not _is_job_dry_run(j)]

            date_key = _bj_date_str(b.get("scheduled_at") or b.get("created_at"))
            enriched_batches.append(
                {
                    "batch": b,
                    "jobs": b_jobs,
                    "group_ids": resolved_gids,
                    "group_names": [group_name_map[g] for g in resolved_gids if g in group_name_map],
                    "content_type": effective_ct,
                    "date": date_key,
                }
            )

        # KPI aggregation
        now_utc = datetime.now(timezone.utc)

        def _parse_dt(raw: str | None) -> datetime | None:
            if not raw:
                return None
            try:
                dt = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
                return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
            except ValueError:
                return None

        def _is_platform_draft_only(j: dict[str, Any]) -> bool:
            jp = j.get("payload") or {}
            return _is_draft_payload(jp) and not bool(jp.get("draft_published", False))

        def _is_scheduled_pending(j: dict[str, Any], b: dict[str, Any]) -> bool:
            jp = j.get("payload") or {}
            pm = _effective_publish_mode(jp, b.get("scheduled_at"))
            if j["status"] == "queued" and pm == "scheduled":
                return True
            if j["status"] == "success" and pm == "scheduled":
                strat = resolve_schedule_strategy(
                    j["platform"],
                    jp.get("schedule_strategy"),
                    content_type=str(b.get("content_type") or jp.get("content_type") or "video"),
                )
                due_dt = _parse_dt(resolve_job_scheduled_at(jp, b.get("scheduled_at")))
                if strat == "platform" and due_dt is not None and due_dt > now_utc:
                    return True
            return False

        def _is_confirmed_published(j: dict[str, Any], b: dict[str, Any]) -> bool:
            return (
                j["status"] == "success"
                and not _is_platform_draft_only(j)
                and not _is_scheduled_pending(j, b)
            )

        total_works = len(enriched_batches)
        total_jobs = sum(len(x["jobs"]) for x in enriched_batches)
        month_works = sum(1 for x in enriched_batches if x["date"].startswith(month_str))
        month_jobs = sum(len(x["jobs"]) for x in enriched_batches if x["date"].startswith(month_str))

        last_7_dates = {(today_date - timedelta(days=i)).isoformat() for i in range(7)}
        prev_7_dates = {(today_date - timedelta(days=i)).isoformat() for i in range(7, 14)}
        last_7d_works = sum(1 for x in enriched_batches if x["date"] in last_7_dates)
        last_7d_jobs = sum(len(x["jobs"]) for x in enriched_batches if x["date"] in last_7_dates)
        prev_7d_works = sum(1 for x in enriched_batches if x["date"] in prev_7_dates)
        prev_7d_jobs = sum(len(x["jobs"]) for x in enriched_batches if x["date"] in prev_7_dates)

        # Split exact metrics: confirmed published vs scheduled vs platform draft vs cancelled/failed
        published_works = 0
        published_jobs = 0
        month_published_works = 0
        month_published_jobs = 0
        last_7d_published_works = 0
        last_7d_published_jobs = 0
        prev_7d_published_works = 0
        prev_7d_published_jobs = 0
        scheduled_jobs = 0
        platform_draft_jobs = 0
        cancelled_jobs = 0
        failed_jobs = 0
        paused_jobs = 0

        def _job_effective_date(j: dict[str, Any], b: dict[str, Any]) -> str:
            jp = j.get("payload") or {}
            if jp.get("draft_published_at"):
                return _bj_date_str(str(jp["draft_published_at"]))
            if effective_publish_mode(jp, b.get("scheduled_at")) == "scheduled":
                resolved_sched = resolve_job_scheduled_at(jp, b.get("scheduled_at"))
                if resolved_sched:
                    return _bj_date_str(resolved_sched)
            if jp.get("published_at"):
                return _bj_date_str(str(jp["published_at"]))
            return _bj_date_str(b.get("created_at"))

        for x in enriched_batches:
            b = x["batch"]
            b_jobs = x["jobs"]
            pub_jobs_in_batch = [j for j in b_jobs if _is_confirmed_published(j, b)]
            if pub_jobs_in_batch:
                published_works += 1
                published_jobs += len(pub_jobs_in_batch)
                in_month = False
                in_last_7 = False
                in_prev_7 = False
                for pj in pub_jobs_in_batch:
                    eff_d = _job_effective_date(pj, b)
                    if eff_d.startswith(month_str):
                        month_published_jobs += 1
                        in_month = True
                    if eff_d in last_7_dates:
                        last_7d_published_jobs += 1
                        in_last_7 = True
                    if eff_d in prev_7_dates:
                        prev_7d_published_jobs += 1
                        in_prev_7 = True
                if in_month:
                    month_published_works += 1
                if in_last_7:
                    last_7d_published_works += 1
                if in_prev_7:
                    prev_7d_published_works += 1
            for j in b_jobs:
                if _is_scheduled_pending(j, b):
                    scheduled_jobs += 1
                if j["status"] == "success" and _is_platform_draft_only(j):
                    platform_draft_jobs += 1
                if j["status"] == "cancelled":
                    cancelled_jobs += 1
                if j["status"] == "failed":
                    failed_jobs += 1
                if j["status"] == "queued" and j.get("paused"):
                    paused_jobs += 1

        all_jobs_flat = [j for x in enriched_batches for j in x["jobs"]]
        # Success rate counts ONLY real public publish terminal outcomes
        # (excludes cancelled, platform-draft-only, and future native scheduled receipts).
        public_terminal_jobs = [
            j
            for x in enriched_batches
            for j in x["jobs"]
            if j["status"] in ("success", "failed", "unknown")
            and not _is_platform_draft_only(j)
            and not _is_scheduled_pending(j, x["batch"])
        ]
        success_jobs_total = sum(1 for j in public_terminal_jobs if j["status"] == "success")
        unknown_jobs_total = sum(1 for j in public_terminal_jobs if j["status"] == "unknown")
        terminal_jobs_total = len(public_terminal_jobs)
        success_rate = (
            round(success_jobs_total * 100.0 / terminal_jobs_total, 1)
            if terminal_jobs_total > 0
            else 0.0
        )
        attention_jobs = sum(1 for j in all_jobs_flat if _is_job_attention(j))
        active_jobs = sum(1 for j in all_jobs_flat if j["status"] in ("queued", "running"))

        # Trend series (supports legacy ?days=N and new ?range=7d|30d|90d|365d|all)
        effective_range = trend_range.strip().lower() if trend_range else None
        trend_granularity = "day"
        trend_list: list[dict[str, Any]] = []

        def _empty_bucket(key: str, label: str, range_label: str) -> dict[str, Any]:
            return {
                "date": key,
                "label": label,
                "range_label": range_label,
                "total_works": 0,
                "total_jobs": 0,
                "success_works": 0,
                "success_jobs": 0,
                "by_group": {g["id"]: {"works": 0, "jobs": 0} for g in groups_list},
                "_seen_works": set(),
                "_work_job_counts": {},
                "_seen_group_works": {g["id"]: set() for g in groups_list},
            }

        def _finalize_bucket(bucket: dict[str, Any]) -> dict[str, Any]:
            work_counts: dict[str, list[int]] = bucket.pop("_work_job_counts", {})
            bucket["success_works"] = sum(
                1 for tot, ok in work_counts.values() if tot > 0 and ok == tot
            )
            bucket.pop("_seen_works", None)
            bucket.pop("_seen_group_works", None)
            return bucket

        def _add_job_to_bucket(bucket: dict[str, Any], entry: dict[str, Any], job: dict[str, Any]) -> None:
            b = entry["batch"]
            bid = b["id"]
            if bid not in bucket["_seen_works"]:
                bucket["_seen_works"].add(bid)
                bucket["total_works"] += 1
            bucket["total_jobs"] += 1
            counts = bucket["_work_job_counts"].setdefault(bid, [0, 0])
            counts[0] += 1
            if _is_confirmed_published(job, b):
                bucket["success_jobs"] += 1
                counts[1] += 1
            for gid in entry["group_ids"]:
                if gid in bucket["by_group"]:
                    if bid not in bucket["_seen_group_works"][gid]:
                        bucket["_seen_group_works"][gid].add(bid)
                        bucket["by_group"][gid]["works"] += 1
                    bucket["by_group"][gid]["jobs"] += 1

        def _iter_entry_jobs_with_date() -> list[tuple[str, dict[str, Any], dict[str, Any]]]:
            items: list[tuple[str, dict[str, Any], dict[str, Any]]] = []
            for entry in enriched_batches:
                b = entry["batch"]
                for j in entry["jobs"]:
                    items.append((_job_effective_date(j, b), entry, j))
            return items

        effective_job_items = _iter_entry_jobs_with_date()

        def _build_daily_series(num_days: int) -> list[dict[str, Any]]:
            buckets_map: dict[str, dict[str, Any]] = {}
            keys_order: list[str] = []
            for offset in range(num_days - 1, -1, -1):
                d = today_date - timedelta(days=offset)
                dk = d.isoformat()
                keys_order.append(dk)
                buckets_map[dk] = _empty_bucket(dk, f"{d.month}/{d.day}", dk)
            for j_date, entry, job in effective_job_items:
                bucket = buckets_map.get(j_date)
                if bucket is not None:
                    _add_job_to_bucket(bucket, entry, job)
            return [_finalize_bucket(buckets_map[dk]) for dk in keys_order]

        def _build_weekly_series(num_weeks: int) -> list[dict[str, Any]]:
            windows: list[tuple[Any, Any, dict[str, Any]]] = []
            for w in range(num_weeks - 1, -1, -1):
                end_d = today_date - timedelta(days=w * 7)
                start_d = end_d - timedelta(days=6)
                bucket = _empty_bucket(
                    end_d.isoformat(),
                    f"{end_d.month}/{end_d.day}",
                    f"{start_d.isoformat()} ~ {end_d.isoformat()}",
                )
                windows.append((start_d, end_d, bucket))
            for j_date, entry, job in effective_job_items:
                try:
                    ed = datetime.strptime(j_date, "%Y-%m-%d").date()
                except ValueError:
                    continue
                for start_d, end_d, bucket in windows:
                    if start_d <= ed <= end_d:
                        _add_job_to_bucket(bucket, entry, job)
                        break
            return [_finalize_bucket(b) for _, _, b in windows]

        def _build_monthly_series(start_ym: tuple[int, int], end_ym: tuple[int, int]) -> list[dict[str, Any]]:
            buckets_map: dict[str, dict[str, Any]] = {}
            keys_order: list[str] = []
            cy, cm = start_ym
            ey, em = end_ym
            while (cy, cm) <= (ey, em):
                mk = f"{cy:04d}-{cm:02d}"
                keys_order.append(mk)
                lbl = f"{cy % 100}/{cm}" if start_ym[0] != end_ym[0] else f"{cm}月"
                buckets_map[mk] = _empty_bucket(mk, lbl, f"{cy} 年 {cm} 月")
                if cm == 12:
                    cy, cm = cy + 1, 1
                else:
                    cm += 1
            for j_date, entry, job in effective_job_items:
                mk = j_date[:7]
                bucket = buckets_map.get(mk)
                if bucket is not None:
                    _add_job_to_bucket(bucket, entry, job)
            return [_finalize_bucket(buckets_map[mk]) for mk in keys_order]

        if effective_range == "7d":
            trend_granularity = "day"
            trend_list = _build_daily_series(7)
        elif effective_range == "30d":
            trend_granularity = "day"
            trend_list = _build_daily_series(30)
        elif effective_range == "90d":
            trend_granularity = "week"
            trend_list = _build_weekly_series(13)
        elif effective_range == "365d":
            trend_granularity = "month"
            m_idx = today_date.year * 12 + (today_date.month - 1) - 11
            start_ym = (m_idx // 12, m_idx % 12 + 1)
            trend_list = _build_monthly_series(start_ym, (today_date.year, today_date.month))
        elif effective_range == "all":
            parsed_dates = []
            for j_date, _entry, _job in effective_job_items:
                try:
                    parsed_dates.append(datetime.strptime(j_date, "%Y-%m-%d").date())
                except ValueError:
                    pass
            earliest = min(parsed_dates) if parsed_dates else today_date
            span_days = max(0, (today_date - earliest).days)
            if span_days <= 30:
                trend_granularity = "day"
                trend_list = _build_daily_series(max(7, span_days + 1))
            elif span_days <= 120:
                trend_granularity = "week"
                trend_list = _build_weekly_series(max(4, (span_days + 6) // 7))
            else:
                trend_granularity = "month"
                trend_list = _build_monthly_series(
                    (earliest.year, earliest.month),
                    (today_date.year, today_date.month),
                )
        else:
            window = max(7, min(365, int(days if days is not None else 14)))
            trend_granularity = "day"
            trend_list = _build_daily_series(window)

        # Monthly calendar
        cal_days_map: dict[str, dict[str, Any]] = {}
        for day_num in range(1, month_days_count + 1):
            dk = f"{target_year:04d}-{target_month:02d}-{day_num:02d}"
            cal_days_map[dk] = {
                "date": dk,
                "day": day_num,
                "total_works": 0,
                "total_jobs": 0,
                "_group_agg": {},
                "by_content_type": {"video": 0, "image_note": 0, "article": 0, "audio": 0},
                "items": [],
            }

        for entry in enriched_batches:
            b = entry["batch"]
            all_b_jobs = entry["jobs"]
            # Group jobs by their effective Beijing date so cross-day per-account schedules appear accurately.
            jobs_by_date: dict[str, list[dict[str, Any]]] = {}
            for j in all_b_jobs:
                j_date = _job_effective_date(j, b)
                jobs_by_date.setdefault(j_date, []).append(j)
            if not jobs_by_date:
                jobs_by_date[entry["date"]] = []

            for job_date, b_jobs in jobs_by_date.items():
                cell = cal_days_map.get(job_date)
                if cell is None:
                    continue
                j_count = len(b_jobs)
                ok_cnt = sum(1 for j in b_jobs if j["status"] == "success")
                fail_cnt = sum(1 for j in b_jobs if j["status"] == "failed")
                att_cnt = sum(1 for j in b_jobs if _is_job_attention(j))

                cell["total_works"] += 1
                cell["total_jobs"] += j_count
                ct = entry["content_type"]
                cell["by_content_type"][ct] = cell["by_content_type"].get(ct, 0) + 1

                agg: dict[str, dict[str, Any]] = cell["_group_agg"]
                gids = entry["group_ids"]
                if gids:
                    for gid in gids:
                        if gid not in agg:
                            agg[gid] = {
                                "group_id": gid,
                                "group_name": group_name_map.get(gid, gid),
                                "works": 0,
                                "jobs": 0,
                            }
                        agg[gid]["works"] += 1
                        agg[gid]["jobs"] += j_count
                else:
                    ug_key = "__ungrouped__"
                    if ug_key not in agg:
                        agg[ug_key] = {
                            "group_id": ug_key,
                            "group_name": "未分组",
                            "works": 0,
                            "jobs": 0,
                        }
                    agg[ug_key]["works"] += 1
                    agg[ug_key]["jobs"] += j_count

                cell["items"].append(
                    {
                        "batch_id": b["id"],
                        "title_hint": b.get("title_hint") or "未命名稿件",
                        "content_type": ct,
                        "created_at": b.get("created_at"),
                        "group_ids": gids,
                        "group_names": entry["group_names"],
                        "total_jobs": j_count,
                        "success_jobs": ok_cnt,
                        "failed_jobs": fail_cnt,
                        "attention_jobs": att_cnt,
                        "jobs": [
                            {
                                "id": j["id"],
                                "account_id": j["account_id"],
                                "platform": j["platform"],
                                "status": j["status"],
                                "error_detail": j.get("error_detail"),
                                "work_url": j.get("work_url"),
                                "is_dry_run": _is_job_dry_run(j),
                                "paused": bool(j.get("paused", False)),
                                "attention_dismissed": _is_job_attention_dismissed(j),
                                "scheduled_at": resolve_job_scheduled_at(
                                    j.get("payload") or {},
                                    b.get("scheduled_at"),
                                ),
                                "schedule_strategy": (j.get("payload") or {}).get("schedule_strategy"),
                                "save_draft": bool((j.get("payload") or {}).get("save_draft", False)),
                                "draft_published": bool((j.get("payload") or {}).get("draft_published", False)),
                                "publish_mode": _effective_publish_mode(
                                    j.get("payload") or {},
                                    b.get("scheduled_at"),
                                ),
                            }
                            for j in b_jobs
                        ],
                    }
                )

        cal_days_out: list[dict[str, Any]] = []
        for day_num in range(1, month_days_count + 1):
            dk = f"{target_year:04d}-{target_month:02d}-{day_num:02d}"
            raw_cell = cal_days_map[dk]
            by_group_list = list(raw_cell.pop("_group_agg").values())
            by_group_list.sort(key=lambda item: (-item["works"], item["group_name"]))
            raw_cell["by_group"] = by_group_list
            raw_cell["attention_jobs"] = sum(
                int(it.get("attention_jobs") or 0) for it in raw_cell["items"]
            )
            cal_days_out.append(raw_cell)

        return {
            "groups": groups_list,
            "today": today_date.isoformat(),
            "kpi": {
                "month_works": month_works,
                "month_jobs": month_jobs,
                "last_7d_works": last_7d_works,
                "last_7d_jobs": last_7d_jobs,
                "prev_7d_works": prev_7d_works,
                "prev_7d_jobs": prev_7d_jobs,
                "success_rate": success_rate,
                "has_terminal_jobs": terminal_jobs_total > 0,
                "terminal_jobs_total": terminal_jobs_total,
                "success_jobs_total": success_jobs_total,
                "unknown_jobs": unknown_jobs_total,
                "attention_jobs": attention_jobs,
                "active_jobs": active_jobs,
                "total_works": total_works,
                "total_jobs": total_jobs,
                "published_works": published_works,
                "published_jobs": published_jobs,
                "month_published_works": month_published_works,
                "month_published_jobs": month_published_jobs,
                "last_7d_published_works": last_7d_published_works,
                "last_7d_published_jobs": last_7d_published_jobs,
                "prev_7d_published_works": prev_7d_published_works,
                "prev_7d_published_jobs": prev_7d_published_jobs,
                "scheduled_jobs": scheduled_jobs,
                "platform_draft_jobs": platform_draft_jobs,
                "cancelled_jobs": cancelled_jobs,
                "failed_jobs": failed_jobs,
                "paused_jobs": paused_jobs,
                "dry_run_works": dry_run_works,
                "dry_run_jobs": dry_run_jobs,
            },
            "trend_range": effective_range or f"{len(trend_list)}d",
            "trend_granularity": trend_granularity,
            "trend": trend_list,
            "calendar": {
                "month": month_str,
                "year": target_year,
                "month_num": target_month,
                "days": cal_days_out,
            },
        }

