"""Short-lived isolated runner entrypoint and backward-compatible facade.

All runner domain logic lives in ``sadou.runner.*``. When launched via
``SauAdapter`` with ``SAU_RUNNER_INPROCESS=1``, the vendored engine executes
in-process inside this isolated child process (single subprocess hop).
"""

from __future__ import annotations

import sys
import traceback

from sadou.config import configure_utf8_stdio
from sadou.protocol import RunnerRequest, make_error_event, make_log_event
from sadou.upstream_bridge import VENDORED_SAU_DIR
from sadou.runner.bilibili_login import (
    _build_bilibili_env_and_proxy,
    _commit_bilibili_credentials,
    _is_valid_png_bytes,
    _open_file_preview,
    _run_bilibili_gui_login,
    _run_bilibili_in_app_qr_login,
    _run_bilibili_terminal_login,
    _run_live_login,
)
from sadou.runner.clean_login import (
    _collect_clean_login_signals,
    _domain_matches,
    _evaluate_clean_login_auth,
    _extract_fb_page_asset_id,
    _extract_verified_identity_payload,
    _extract_yt_channel_id,
    _is_clean_login_authenticated,
    _parse_proxy_for_playwright,
    _run_verify_clean_login,
    _verify_clean_login_async,
    is_account_mismatch_error,
)
from sadou.runner.engine_exec import (
    _collect_posix_descendant_pids,
    _is_dry_run_work,
    _is_inprocess_engine_eligible,
    _run_delete_work,
    _run_live_publish,
    _run_publish_draft,
    _run_vendored_engine_in_process,
    _run_verify_work,
    _stream_upstream_command,
    _terminate_child_proc,
)
from sadou.runner.error_classifier import (
    _UPLOAD_PCT_RE,
    _classify_upstream_error,
    _infer_progress_from_log_line,
    _is_playwright_call_log_noise,
    _pick_error_summary_line,
)
from sadou.runner.events import (
    PLATFORM_LOGIN_URLS,
    _EXCEPTION_LINE_PREFIXES,
    _EXCEPTION_OR_NEGATION_TERMS,
    _FALLBACK_COMMIT_MARKERS,
    _STRUCTURED_COMMIT_PUBLISH_TARGETS,
    _chmod_private,
    _dry_run_work_id,
    _emit,
    _ensure_engine_ready,
    _is_exception_or_negation_line,
    _run_check_account,
    _run_dry_publish,
    _should_emit_fallback_commit,
    _validate_local_credential_file,
    _validate_official_api_credential,
)
from sadou.runner.profile_browser import (
    _has_incompatible_v10_cookies,
    _load_cookies_for_profile_seed,
    _normalize_cookies_for_persistent_seed,
    _open_browser_async,
    _purge_cookie_db_files,
    _run_open_browser,
    _run_seed_browser_profile,
    _seed_browser_profile_async,
    _unlink_migration_marker,
    has_syncable_local_cookies,
)


def execute_request(req: RunnerRequest) -> int:
    """Dispatch a validated RunnerRequest to the corresponding execution handler."""
    if req.action == "check_account":
        return _run_check_account(req)
    if req.action == "login_account":
        return _run_live_login(req)
    if req.action == "verify_clean_login":
        return _run_verify_clean_login(req)
    if req.action == "seed_browser_profile":
        return _run_seed_browser_profile(req)
    if req.action == "open_browser":
        return _run_open_browser(req)
    if req.action == "verify_work":
        return _run_verify_work(req)
    if req.action == "publish_draft":
        return _run_publish_draft(req)
    if req.action == "delete_work":
        return _run_delete_work(req)
    if req.dry_run:
        return _run_dry_publish(req)
    return _run_live_publish(req)


def main() -> None:
    configure_utf8_stdio()
    try:
        raw = sys.stdin.readline()
        if not raw.strip():
            _emit(make_error_event("user_input", "Empty stdin request"))
            raise SystemExit(1)
        request = RunnerRequest.model_validate_json(raw)
        exit_code = execute_request(request)
        raise SystemExit(exit_code)
    except SystemExit:
        raise
    except Exception as exc:
        tb = traceback.format_exc()
        print(f"[sau_runner] fatal error:\n{tb}", file=sys.stderr)
        _emit(make_log_event(tb, level="error"))
        _emit(make_error_event("engine_bug", f"Runner fatal error: {exc}", retryable=False))
        raise SystemExit(1)


if __name__ == "__main__":
    main()


__all__ = [
    "PLATFORM_LOGIN_URLS",
    "VENDORED_SAU_DIR",
    "execute_request",
    "has_syncable_local_cookies",
    "is_account_mismatch_error",
    "main",
    "_classify_upstream_error",
    "_infer_progress_from_log_line",
    "_is_inprocess_engine_eligible",
    "_run_vendored_engine_in_process",
    "_should_emit_fallback_commit",
    "_stream_upstream_command",
]
