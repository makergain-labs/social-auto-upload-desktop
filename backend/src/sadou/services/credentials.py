"""Control-plane service mixin: official API & OAuth credentials (X / YouTube / Threads)."""

from __future__ import annotations

import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

from sadou.services.common import _utc_now


class CredentialsServiceMixin:
    """Mixin managing per-account OAuth/API credentials with shared JSON persistence helpers."""

    @staticmethod
    def _mask_secret(value: str | None) -> str | None:
        clean = str(value or "").strip()
        if not clean:
            return None
        if len(clean) <= 8:
            return "****"
        return f"{clean[:4]}****{clean[-4:]}"

    @staticmethod
    def _atomic_write_json(target_path: Path, data: dict[str, Any], prefix: str) -> None:
        target_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target_path.with_name(f".{prefix}.{uuid.uuid4().hex[:8]}.tmp")
        try:
            tmp_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            if os.name != "nt":
                try:
                    os.chmod(tmp_path, 0o600)
                except OSError:
                    pass
            tmp_path.replace(target_path)
            if os.name != "nt":
                try:
                    os.chmod(target_path, 0o600)
                except OSError:
                    pass
        finally:
            if tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass

    @staticmethod
    def _load_json_creds(creds_path: Path) -> dict[str, Any]:
        if not creds_path.is_file():
            return {}
        try:
            loaded = json.loads(creds_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                return loaded
        except (OSError, ValueError):
            pass
        return {}

    def _platform_creds_path(
        self,
        account_id: str,
        *,
        expected_platform: str,
        filename: str,
        error_message: str,
    ) -> tuple[dict[str, Any], Path]:
        account = self.get_account(account_id)
        if str(account.get("platform") or "").strip().lower() != expected_platform:
            raise ValueError(error_message)
        profile_dir = Path(str(account["profile_dir"])).expanduser()
        return account, profile_dir / filename

    def _delete_platform_creds(
        self,
        account_id: str,
        creds_path: Path,
        *,
        check_browser_fallback: bool,
    ) -> dict[str, Any]:
        if creds_path.is_file():
            creds_path.unlink()
        browser_exists = check_browser_fallback and (creds_path.parent / "storage_state.json").is_file()
        now = _utc_now()
        with self.db.transaction() as conn:
            if browser_exists:
                conn.execute(
                    "UPDATE accounts SET health_status = 'ok', last_checked_at = ? WHERE id = ?",
                    (now, account_id),
                )
            else:
                conn.execute(
                    "UPDATE accounts SET health_status = 'unknown', last_ok_at = NULL, last_checked_at = ? WHERE id = ?",
                    (now, account_id),
                )
            row = conn.execute("SELECT * FROM accounts WHERE id = ?", (account_id,)).fetchone()
            assert row is not None
            return self._enrich_accounts(conn, [row])[0]

    # ------------------------------------------------------------------
    # X / Twitter (OAuth 2.0 PKCE)
    # ------------------------------------------------------------------
    def _x_profile_path(self, account_id: str) -> tuple[dict[str, Any], Path]:
        return self._platform_creds_path(
            account_id,
            expected_platform="x",
            filename="x_credentials.json",
            error_message="仅 X / Twitter 账号支持配置 X API 密钥",
        )

    def get_x_credentials_status(self, account_id: str) -> dict[str, Any]:
        account, creds_path = self._x_profile_path(account_id)
        data = self._load_json_creds(creds_path)
        has_o2_access = bool(str(data.get("oauth2_access_token") or "").strip())
        has_o2_refresh = bool(str(data.get("oauth2_refresh_token") or "").strip())
        client_id = str(data.get("oauth2_client_id") or "").strip()
        has_client_secret = bool(str(data.get("oauth2_client_secret") or "").strip())
        configured = bool(has_o2_access or (has_o2_refresh and client_id))
        return {
            "account_id": account_id,
            "configured": configured,
            "has_oauth2_access_token": has_o2_access,
            "has_oauth2_refresh_token": has_o2_refresh,
            "oauth2_client_id_masked": self._mask_secret(client_id),
            "has_oauth2_client_secret": has_client_secret,
            "callback_uri": "http://127.0.0.1:8787/callback",
            "username": str(data.get("username") or "").strip() or None,
            "user_id": str(data.get("user_id") or "").strip() or None,
            "updated_at": str(data.get("updated_at") or "").strip() or None,
            "health_status": account.get("health_status"),
        }

    def get_x_oauth2_client_raw(self, account_id: str) -> tuple[Path, str, str]:
        """Internal helper returning (creds_path, client_id, client_secret) for PKCE authorize."""
        _account, creds_path = self._x_profile_path(account_id)
        data = self._load_json_creds(creds_path)
        return (
            creds_path,
            str(data.get("oauth2_client_id") or "").strip(),
            str(data.get("oauth2_client_secret") or "").strip(),
        )

    def save_x_credentials(
        self,
        account_id: str,
        payload: dict[str, Any],
        *,
        target_path: Path | None = None,
        reset_identity_on_token_change: bool = True,
    ) -> dict[str, Any]:
        _account, default_creds_path = self._x_profile_path(account_id)
        creds_path = target_path if target_path is not None else default_creds_path
        seed_path = default_creds_path if (target_path is not None and not target_path.is_file()) else creds_path
        existing = self._load_json_creds(seed_path)

        # Drop any legacy OAuth 1.0a keys on update
        for legacy_key in ("api_key", "api_secret", "access_token", "access_token_secret"):
            existing.pop(legacy_key, None)

        prev_access = str(existing.get("oauth2_access_token") or "").strip()
        prev_refresh = str(existing.get("oauth2_refresh_token") or "").strip()
        new_access_raw = payload.get("oauth2_access_token")
        new_access = str(new_access_raw).strip() if new_access_raw is not None else ""
        new_refresh_raw = payload.get("oauth2_refresh_token")
        new_refresh = str(new_refresh_raw).strip() if new_refresh_raw is not None else ""
        access_changed = bool(new_access and new_access != prev_access)
        refresh_changed = bool(new_refresh and new_refresh != prev_refresh)
        if reset_identity_on_token_change and (access_changed or refresh_changed):
            existing.pop("user_id", None)
            existing.pop("username", None)
            existing.pop("avatar_url", None)
            existing.pop("profile_image_url", None)
            if access_changed and not new_refresh:
                existing.pop("oauth2_refresh_token", None)
            if refresh_changed and not new_access:
                existing.pop("oauth2_access_token", None)

        for key in ("oauth2_client_id", "oauth2_client_secret", "oauth2_access_token", "oauth2_refresh_token"):
            if key in payload and payload[key] is not None:
                val = str(payload[key]).strip()
                if val:
                    existing[key] = val

        existing["updated_at"] = _utc_now()
        self._atomic_write_json(creds_path, existing, "x_credentials")
        return self.get_x_credentials_status(account_id)

    def delete_x_credentials(self, account_id: str) -> dict[str, Any]:
        _account, creds_path = self._x_profile_path(account_id)
        updated = self._delete_platform_creds(account_id, creds_path, check_browser_fallback=False)
        return {"account": updated, "status": self.get_x_credentials_status(account_id)}

    # ------------------------------------------------------------------
    # YouTube Data API v3 (OAuth 2.0 PKCE)
    # ------------------------------------------------------------------
    def _youtube_profile_path(self, account_id: str) -> tuple[dict[str, Any], Path]:
        return self._platform_creds_path(
            account_id,
            expected_platform="youtube",
            filename="youtube_api_credentials.json",
            error_message="仅 YouTube 账号支持配置 YouTube Data API v3 凭据",
        )

    def get_youtube_credentials_status(self, account_id: str) -> dict[str, Any]:
        account, creds_path = self._youtube_profile_path(account_id)
        browser_configured = (creds_path.parent / "storage_state.json").is_file()
        data = self._load_json_creds(creds_path)
        client_id = str(data.get("client_id") or "").strip()
        has_client_secret = bool(str(data.get("client_secret") or "").strip())
        has_access = bool(str(data.get("access_token") or "").strip())
        has_refresh = bool(str(data.get("refresh_token") or "").strip())
        configured = bool(has_access or (has_refresh and client_id and has_client_secret))
        return {
            "account_id": account_id,
            "configured": configured,
            "browser_configured": browser_configured,
            "has_access_token": has_access,
            "has_refresh_token": has_refresh,
            "client_id_masked": self._mask_secret(client_id),
            "has_client_secret": has_client_secret,
            "callback_uri": "http://127.0.0.1:8788/callback",
            "channel_id": str(data.get("channel_id") or "").strip() or None,
            "channel_title": str(data.get("channel_title") or "").strip() or None,
            "custom_url": str(data.get("custom_url") or "").strip() or None,
            "avatar_url": str(data.get("avatar_url") or "").strip() or None,
            "updated_at": str(data.get("updated_at") or "").strip() or None,
            "health_status": account.get("health_status"),
        }

    def get_youtube_oauth2_client_raw(self, account_id: str) -> tuple[Path, str, str]:
        _account, creds_path = self._youtube_profile_path(account_id)
        data = self._load_json_creds(creds_path)
        return (
            creds_path,
            str(data.get("client_id") or "").strip(),
            str(data.get("client_secret") or "").strip(),
        )

    def save_youtube_credentials(
        self,
        account_id: str,
        payload: dict[str, Any],
        *,
        target_path: Path | None = None,
        reset_identity_on_token_change: bool = True,
    ) -> dict[str, Any]:
        _account, default_creds_path = self._youtube_profile_path(account_id)
        creds_path = target_path if target_path is not None else default_creds_path
        seed_path = default_creds_path if (target_path is not None and not target_path.is_file()) else creds_path
        existing = self._load_json_creds(seed_path)

        merged = dict(payload)
        raw_json = str(merged.get("client_secret_json") or "").strip()
        if raw_json:
            from sadou.upstream_bridge import VENDORED_SAU_DIR

            if str(VENDORED_SAU_DIR) not in sys.path:
                sys.path.insert(0, str(VENDORED_SAU_DIR))
            from uploader.youtube_uploader.api import parse_google_client_secret_json

            parsed = parse_google_client_secret_json(raw_json)
            if not str(merged.get("client_id") or "").strip():
                merged["client_id"] = parsed["client_id"]
            if not str(merged.get("client_secret") or "").strip() and parsed.get("client_secret"):
                merged["client_secret"] = parsed["client_secret"]

        prev_access = str(existing.get("access_token") or "").strip()
        prev_refresh = str(existing.get("refresh_token") or "").strip()
        new_access = str(merged.get("access_token") or "").strip()
        new_refresh = str(merged.get("refresh_token") or "").strip()
        if reset_identity_on_token_change and (
            (new_access and new_access != prev_access) or (new_refresh and new_refresh != prev_refresh)
        ):
            for k in ("channel_id", "channel_title", "custom_url", "avatar_url"):
                existing.pop(k, None)

        for key in ("client_id", "client_secret", "access_token", "refresh_token"):
            if key in merged and merged[key] is not None:
                val = str(merged[key]).strip()
                if val:
                    existing[key] = val

        existing["updated_at"] = _utc_now()
        self._atomic_write_json(creds_path, existing, "youtube_api_credentials")
        return self.get_youtube_credentials_status(account_id)

    def delete_youtube_credentials(self, account_id: str) -> dict[str, Any]:
        _account, creds_path = self._youtube_profile_path(account_id)
        updated = self._delete_platform_creds(account_id, creds_path, check_browser_fallback=True)
        return {"account": updated, "status": self.get_youtube_credentials_status(account_id)}

    # ------------------------------------------------------------------
    # Threads Official API
    # ------------------------------------------------------------------
    def _threads_profile_path(self, account_id: str) -> tuple[dict[str, Any], Path]:
        return self._platform_creds_path(
            account_id,
            expected_platform="threads",
            filename="threads_api_credentials.json",
            error_message="仅 Threads 账号支持配置 Threads 官方 API 凭据",
        )

    def get_threads_credentials_status(self, account_id: str) -> dict[str, Any]:
        account, creds_path = self._threads_profile_path(account_id)
        browser_configured = (creds_path.parent / "storage_state.json").is_file()
        data = self._load_json_creds(creds_path)
        app_id = str(data.get("app_id") or "").strip()
        has_app_secret = bool(str(data.get("app_secret") or "").strip())
        has_access = bool(str(data.get("access_token") or "").strip())
        return {
            "account_id": account_id,
            "configured": has_access,
            "browser_configured": browser_configured,
            "has_access_token": has_access,
            "app_id_masked": self._mask_secret(app_id),
            "has_app_secret": has_app_secret,
            "media_base_url": str(data.get("media_base_url") or "").strip() or None,
            "user_id": str(data.get("user_id") or "").strip() or None,
            "username": str(data.get("username") or "").strip() or None,
            "name": str(data.get("name") or "").strip() or None,
            "avatar_url": str(data.get("avatar_url") or "").strip() or None,
            "expires_at": str(data.get("expires_at") or "").strip() or None,
            "updated_at": str(data.get("updated_at") or "").strip() or None,
            "health_status": account.get("health_status"),
        }

    def get_threads_app_raw(self, account_id: str) -> tuple[Path, str, str]:
        _account, creds_path = self._threads_profile_path(account_id)
        data = self._load_json_creds(creds_path)
        return (
            creds_path,
            str(data.get("app_id") or "").strip(),
            str(data.get("app_secret") or "").strip(),
        )

    def save_threads_credentials(
        self,
        account_id: str,
        payload: dict[str, Any],
        *,
        target_path: Path | None = None,
        reset_identity_on_token_change: bool = True,
    ) -> dict[str, Any]:
        _account, default_creds_path = self._threads_profile_path(account_id)
        creds_path = target_path if target_path is not None else default_creds_path
        seed_path = default_creds_path if (target_path is not None and not target_path.is_file()) else creds_path
        existing = self._load_json_creds(seed_path)

        prev_access = str(existing.get("access_token") or "").strip()
        new_access = str(payload.get("access_token") or "").strip()
        if reset_identity_on_token_change and new_access and new_access != prev_access:
            for k in ("user_id", "username", "name", "avatar_url", "expires_at"):
                existing.pop(k, None)

        for key in ("app_id", "app_secret", "access_token"):
            if key in payload and payload[key] is not None:
                val = str(payload[key]).strip()
                if val:
                    existing[key] = val

        if payload.get("clear_media_base_url"):
            existing.pop("media_base_url", None)
        elif "media_base_url" in payload and payload["media_base_url"] is not None:
            raw_base = str(payload["media_base_url"]).strip().rstrip("/")
            if raw_base:
                if not raw_base.startswith(("http://", "https://")):
                    raise ValueError("media_base_url 必须以 http:// 或 https:// 开头")
                existing["media_base_url"] = raw_base

        existing["updated_at"] = _utc_now()
        self._atomic_write_json(creds_path, existing, "threads_api_credentials")
        return self.get_threads_credentials_status(account_id)

    def delete_threads_credentials(self, account_id: str) -> dict[str, Any]:
        _account, creds_path = self._threads_profile_path(account_id)
        updated = self._delete_platform_creds(account_id, creds_path, check_browser_fallback=True)
        return {"account": updated, "status": self.get_threads_credentials_status(account_id)}
