"""Thin facade composing domain mixins into ControlPlaneService.

All domain implementations live in ``sadou.services.*``. This module preserves
100% backward-compatible imports for existing callers and tests.
"""

from __future__ import annotations

from pathlib import Path

from sadou.config import ensure_secure_dir
from sadou.db import Database
from sadou.services.accounts import AccountsServiceMixin
from sadou.services.ai import AIServiceMixin
from sadou.services.analytics import AnalyticsServiceMixin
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
from sadou.services.credentials import CredentialsServiceMixin
from sadou.services.drafts_templates import DraftsTemplatesServiceMixin
from sadou.services.identity import (
    _PLATFORM_COOKIE_DOMAINS,
    _cookie_domain_matches,
    _extract_identity_from_profile,
    _inspect_account_auth_modes,
    _is_placeholder_display_name,
    _resolve_synced_display_name,
)
from sadou.services.maintenance import MaintenanceServiceMixin
from sadou.services.publishing import PublishingServiceMixin
from sadou.services.settings_store import SettingsServiceMixin
from sadou.state_machine import compute_idempotency_key


class ControlPlaneService(
    AccountsServiceMixin,
    CredentialsServiceMixin,
    PublishingServiceMixin,
    AIServiceMixin,
    AnalyticsServiceMixin,
    MaintenanceServiceMixin,
    DraftsTemplatesServiceMixin,
    SettingsServiceMixin,
):
    """High-level control plane operations backed by a single-writer Database."""

    def __init__(self, db: Database, profiles_dir: Path) -> None:
        self.db = db
        self.profiles_dir = Path(profiles_dir)
        ensure_secure_dir(self.profiles_dir, mode=0o700)


__all__ = [
    "ControlPlaneService",
    "JSON_SCHEMA_VERSION",
    "VALID_PUBLISH_MODES",
    "effective_publish_mode",
    "find_missing_batch_media",
    "resolve_job_scheduled_at",
    "compute_idempotency_key",
    "_PLATFORM_COOKIE_DOMAINS",
    "_cookie_domain_matches",
    "_extract_identity_from_profile",
    "_inspect_account_auth_modes",
    "_is_job_dry_run",
    "_is_placeholder_display_name",
    "_resolve_synced_display_name",
]
