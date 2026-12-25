"""Control-plane service mixin: ai."""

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


class AIServiceMixin:
    """Mixin providing ai domain operations for ControlPlaneService."""

    def _ai_secrets_path(self) -> Path:
        return Path(self.db.db_path).parent / "ai_secrets.json"


    def _load_ai_secrets(self) -> dict[str, str]:
        p = self._ai_secrets_path()
        if not p.is_file():
            return {}
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return {str(k): str(v) for k, v in raw.items() if isinstance(v, str) and v.strip()}
        except Exception:
            pass
        return {}


    def _save_ai_secrets(self, secrets_map: dict[str, str]) -> None:
        write_secure_file(
            self._ai_secrets_path(),
            json.dumps(secrets_map, indent=2, ensure_ascii=False) + "\n",
            mode=0o600,
        )


    def _enrich_ai_provider(
        self, row_dict: dict[str, Any], secrets_map: dict[str, str] | None = None
    ) -> dict[str, Any]:
        smap = secrets_map if secrets_map is not None else self._load_ai_secrets()
        raw_key = smap.get(row_dict["id"], "")
        return {
            **row_dict,
            "has_api_key": bool(raw_key),
            "api_key_masked": mask_api_key(raw_key) if raw_key else None,
        }


    def upsert_ai_provider(
        self,
        *,
        provider_id: str | None = None,
        name: str,
        kind: str,
        base_url: str = "",
        model: str = "",
        keychain_ref: str = "",
        api_key: str | None = None,
        clear_api_key: bool = False,
        enabled: bool = True,
    ) -> dict[str, Any]:
        pid = provider_id or _new_id("aip")
        clean_base_url = str(base_url or "").strip()
        if clean_base_url:
            # Validate scheme/host early while preserving user-provided base_url
            normalize_chat_completions_url(clean_base_url)
        clean_model = str(model or "").strip()

        existing = self.db.fetchone("SELECT * FROM ai_providers WHERE id = ?", (pid,))
        secrets_map = self._load_ai_secrets()
        effective_ref = keychain_ref
        if clear_api_key:
            secrets_map.pop(pid, None)
            self._save_ai_secrets(secrets_map)
            effective_ref = ""
        elif api_key is not None and str(api_key).strip():
            secrets_map[pid] = str(api_key).strip()
            self._save_ai_secrets(secrets_map)
            effective_ref = f"local_secret:{pid}"
        elif existing is not None and not keychain_ref:
            effective_ref = str(existing["keychain_ref"] or "")

        with self.db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO ai_providers (id, name, kind, base_url, model, keychain_ref, enabled)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                    name = excluded.name,
                    kind = excluded.kind,
                    base_url = excluded.base_url,
                    model = excluded.model,
                    keychain_ref = excluded.keychain_ref,
                    enabled = excluded.enabled
                """,
                (pid, name, kind, clean_base_url, clean_model, effective_ref, int(bool(enabled))),
            )
            row = conn.execute("SELECT * FROM ai_providers WHERE id = ?", (pid,)).fetchone()
        assert row is not None
        return self._enrich_ai_provider(_row_to_ai_provider(row), secrets_map)


    def delete_ai_provider(self, provider_id: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM ai_providers WHERE id = ?", (provider_id,))
        secrets_map = self._load_ai_secrets()
        if provider_id in secrets_map:
            secrets_map.pop(provider_id, None)
            self._save_ai_secrets(secrets_map)


    def list_ai_providers(self) -> list[dict[str, Any]]:
        rows = self.db.fetchall("SELECT * FROM ai_providers ORDER BY id ASC")
        secrets_map = self._load_ai_secrets()
        return [self._enrich_ai_provider(_row_to_ai_provider(r), secrets_map) for r in rows]


    def test_ai_provider(
        self,
        *,
        provider_id: str | None = None,
        base_url: str = "",
        model: str = "",
        api_key: str | None = None,
    ) -> dict[str, Any]:
        secrets_map = self._load_ai_secrets()
        resolved_base = str(base_url or "").strip()
        resolved_model = str(model or "").strip()
        resolved_key = str(api_key or "").strip()
        if provider_id:
            row = self.db.fetchone("SELECT * FROM ai_providers WHERE id = ?", (provider_id,))
            if row is not None:
                if not resolved_base:
                    resolved_base = str(row["base_url"] or "")
                if not resolved_model:
                    resolved_model = str(row["model"] or "")
                if not resolved_key:
                    resolved_key = secrets_map.get(provider_id, "")
        return test_openai_compatible_provider(
            base_url=resolved_base or DEFAULT_DEEPSEEK_BASE_URL,
            api_key=resolved_key,
            model=resolved_model or DEFAULT_DEEPSEEK_MODEL,
        )


    def optimize_publish_content(
        self,
        *,
        content_type: str = "video",
        scope: str = "all",
        mode: str = "auto",
        polish_common: bool = True,
        provider_id: str | None = None,
        title: str = "",
        short_title: str = "",
        description: str = "",
        tags: list[str] | None = None,
        category: str = "",
        platforms: list[str] | None = None,
    ) -> dict[str, Any]:
        uniq_platforms: list[str] = []
        seen_p: set[str] = set()
        for p in platforms or []:
            pk = str(p or "").strip().lower()
            if pk and pk not in seen_p:
                seen_p.add(pk)
                uniq_platforms.append(pk)

        def _run_rule_fallback(reason: str | None = None) -> dict[str, Any]:
            by_plat: dict[str, dict[str, Any]] = {}
            for pk in uniq_platforms:
                by_plat[pk] = optimize_platform_rules(
                    pk,
                    content_type=content_type,
                    title=title,
                    short_title=short_title,
                    description=description,
                    tags=tags,
                    category=category,
                )
            return {
                "used_engine": "rule",
                "provider_name": None,
                "model": None,
                "fallback_reason": reason,
                "common": None,
                "by_platform": by_plat,
            }

        if mode == "rule":
            return _run_rule_fallback()

        secrets_map = self._load_ai_secrets()
        rows = self.db.fetchall("SELECT * FROM ai_providers ORDER BY id ASC")
        chosen: sqlite3.Row | None = None
        if provider_id:
            for r in rows:
                if r["id"] == provider_id and bool(r["enabled"]) and secrets_map.get(r["id"]):
                    chosen = r
                    break
        if chosen is None:
            for r in rows:
                if bool(r["enabled"]) and secrets_map.get(r["id"]):
                    chosen = r
                    break

        if chosen is None:
            if mode == "ai":
                raise ValueError("请先在「AI 模型配置」中填写并启用 API Key（默认支持 DeepSeek）")
            return _run_rule_fallback("尚未配置 AI API Key，已使用本地规则引擎智能精简")

        try:
            ai_res = optimize_publish_with_ai(
                base_url=str(chosen["base_url"] or DEFAULT_DEEPSEEK_BASE_URL),
                api_key=secrets_map[chosen["id"]],
                model=str(chosen["model"] or DEFAULT_DEEPSEEK_MODEL),
                content_type=content_type,
                title=title,
                short_title=short_title,
                description=description,
                tags=tags,
                category=category,
                platforms=uniq_platforms,
                polish_common=(polish_common and scope == "all"),
            )
            return {
                "used_engine": "ai",
                "provider_name": str(chosen["name"] or ""),
                "model": ai_res["model"],
                "fallback_reason": None,
                "common": ai_res["common"],
                "by_platform": ai_res["by_platform"],
            }
        except Exception as exc:
            safe_err = redact_secrets(str(exc))[:180]
            logger.warning("AI publish optimization failed, falling back to rules: %s", safe_err)
            if mode == "ai":
                raise ValueError(f"AI 优化失败：{safe_err}") from exc
            return _run_rule_fallback(f"AI 调用失败（{safe_err}），已自动切换本地规则精简")

