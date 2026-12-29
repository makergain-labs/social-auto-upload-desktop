"""sadou CLI: thin HTTP proxy over the local Sadou daemon."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from sadou.client import (
    DaemonClient,
    DaemonClientError,
    build_cover_map,
    ensure_within_limits,
    resolve_publish_targets,
)
from sadou.config import configure_utf8_stdio
from sadou.platforms import full_chrome_headless_platforms


def _compute_file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _emit(data: Any, *, as_json: bool) -> None:
    if as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
    else:
        print(json.dumps(data, ensure_ascii=False, indent=2))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sadou",
        description="撒豆自动投稿 (Sadou) CLI (all operations proxy to local Python daemon)",
    )
    parser.add_argument("--home", type=Path, default=None, help="Override ~/.sadou state dir")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON output")

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("health", help="Check daemon health (auto-starts daemon)")
    sub.add_parser("browsers", help="Detect installed local Chromium browsers")
    sub.add_parser("storage", help="Show exact local data/log paths and retention settings")

    logs_p = sub.add_parser("logs", help="Manage 7-day rotating logs and export")
    logs_sub = logs_p.add_subparsers(dest="logs_cmd", required=True)
    logs_prune = logs_sub.add_parser("prune", help="Delete logs older than N days (default 7)")
    logs_prune.add_argument("--days", type=int, default=7)
    logs_export = logs_sub.add_parser("export", help="Export sanitized logs archive (.zip)")
    logs_export.add_argument("--output", type=Path, required=True)

    daemon_p = sub.add_parser("daemon", help="Manage local daemon lifecycle")
    daemon_sub = daemon_p.add_subparsers(dest="daemon_cmd", required=True)
    daemon_sub.add_parser("status", help="Inspect daemon status without auto-start")
    daemon_sub.add_parser("ensure", help="Ensure daemon is running")
    daemon_sub.add_parser("shutdown", help="Gracefully stop running daemon")

    grp_p = sub.add_parser("groups", help="Manage account groups")
    grp_sub = grp_p.add_subparsers(dest="groups_cmd", required=True)
    grp_sub.add_parser("list", help="List account groups")
    grp_create = grp_sub.add_parser("create", help="Create an account group")
    grp_create.add_argument("--name", required=True)
    grp_create.add_argument("--tags", default="", help="Comma-separated default tags")
    grp_create.add_argument("--ai-declaration", action="store_true")

    acc_p = sub.add_parser("accounts", help="Manage accounts")
    acc_sub = acc_p.add_subparsers(dest="accounts_cmd", required=True)
    acc_sub.add_parser("list", help="List accounts")
    acc_create = acc_sub.add_parser("create", help="Create an account with isolated 0700 profile")
    acc_create.add_argument("--platform", required=True)
    acc_create.add_argument("--name", required=True)
    acc_create.add_argument("--group-id", default=None)
    acc_create.add_argument("--account-id", default=None)
    acc_check = acc_sub.add_parser("check", help="Check account login state (passive by default)")
    acc_check.add_argument("account_id")
    acc_check.add_argument("--online", action="store_true", help="Verify session against platform online")
    acc_login = acc_sub.add_parser("login", help="Launch interactive browser login")
    acc_login.add_argument("account_id")
    acc_del = acc_sub.add_parser("delete", help="Delete an account with no publish jobs")
    acc_del.add_argument("account_id")

    plan_p = sub.add_parser("plan", help="Validate and print resolved publish plan without creating jobs")
    plan_p.add_argument("--video", required=True, help="Path to video file")
    plan_p.add_argument("--account", action="append", default=[], dest="accounts", help="Target account ID (repeatable)")
    plan_p.add_argument("--group", default=None, help="Select all accounts in a named group (honors excluded_platforms)")
    plan_p.add_argument("--title", default="")
    plan_p.add_argument("--desc", default="")
    plan_p.add_argument("--tags", default="", help="Comma-separated tags")
    plan_p.add_argument("--cover", default=None, help="Optional default cover path")
    plan_p.add_argument(
        "--cover-dir",
        default=None,
        dest="cover_dir",
        help="Directory with ratio-named covers (16x9, 4x3, 3x4, 1x1, 9x16)",
    )
    plan_p.add_argument(
        "--cover-ratio",
        action="append",
        default=[],
        dest="cover_ratios",
        help="Explicit cover mapping KEY=PATH (repeatable, e.g. 16:9=/a.jpg or douyin=/b.jpg)",
    )
    plan_p.add_argument("--ai-declaration", action="store_true")
    plan_p.add_argument("--save-draft", action="store_true", dest="save_draft", help="Plan as platform draft (only supported platforms)")
    plan_p.add_argument(
        "--auto-publish",
        action="store_true",
        dest="auto_publish",
        help="Let the app click publish by itself (higher risk of account limits). Default: the app fills everything in and you click publish",
    )
    plan_p.add_argument(
        "--repost-source",
        default=None,
        dest="repost_source",
        help="Bilibili only: mark as repost and give the original source",
    )
    plan_p.add_argument("--scheduled-at", default=None, help="ISO-8601 UTC scheduled publish time")
    plan_p.add_argument("--dry-run", action="store_true")

    pub_p = sub.add_parser("publish", help="Submit a publish batch")
    pub_p.add_argument("--video", required=True, help="Path to video file")
    pub_p.add_argument("--account", action="append", default=[], dest="accounts", help="Target account ID (repeatable)")
    pub_p.add_argument("--group", default=None, help="Select all accounts in a named group (honors excluded_platforms)")
    pub_p.add_argument("--title", default="")
    pub_p.add_argument("--desc", default="")
    pub_p.add_argument("--tags", default="", help="Comma-separated tags")
    pub_p.add_argument("--cover", default=None, help="Optional default cover path")
    pub_p.add_argument(
        "--cover-dir",
        default=None,
        dest="cover_dir",
        help="Directory with ratio-named covers (16x9, 4x3, 3x4, 1x1, 9x16)",
    )
    pub_p.add_argument(
        "--cover-ratio",
        action="append",
        default=[],
        dest="cover_ratios",
        help="Explicit cover mapping KEY=PATH (repeatable, e.g. 16:9=/a.jpg or douyin=/b.jpg)",
    )
    pub_p.add_argument("--ai-declaration", action="store_true")
    pub_p.add_argument("--save-draft", action="store_true", dest="save_draft", help="Save to platform draft box (only supported platforms)")
    pub_p.add_argument(
        "--auto-publish",
        action="store_true",
        dest="auto_publish",
        help="Let the app click publish by itself (higher risk of account limits). Default: the app fills everything in and you click publish",
    )
    pub_p.add_argument(
        "--repost-source",
        default=None,
        dest="repost_source",
        help="Bilibili only: mark as repost and give the original source",
    )
    pub_p.add_argument(
        "--confirm-over-limit",
        action="store_true",
        dest="confirm_over_limit",
        help="Submit even if an account is over the suggested posting frequency",
    )
    pub_p.add_argument("--scheduled-at", default=None, help="ISO-8601 UTC scheduled publish time")
    pub_p.add_argument("--dry-run", action="store_true")

    pf_p = sub.add_parser(
        "preflight-page",
        help="Run real-page upload/fill/cover/declaration verification and STOP BEFORE clicking publish",
    )
    pf_p.add_argument("--video", required=True, help="Path to video file")
    pf_p.add_argument("--account", action="append", default=[], dest="accounts", help="Target account ID (repeatable)")
    pf_p.add_argument("--group", default=None, help="Select all accounts in a named group (honors excluded_platforms)")
    pf_p.add_argument("--title", default="")
    pf_p.add_argument("--desc", default="")
    pf_p.add_argument("--tags", default="", help="Comma-separated tags")
    pf_p.add_argument("--cover", default=None, help="Optional default cover path")
    pf_p.add_argument(
        "--cover-dir",
        default=None,
        dest="cover_dir",
        help="Directory with ratio-named covers (16x9, 4x3, 3x4, 1x1, 9x16)",
    )
    pf_p.add_argument(
        "--cover-ratio",
        action="append",
        default=[],
        dest="cover_ratios",
        help="Explicit cover mapping KEY=PATH (repeatable, e.g. 16:9=/a.jpg or douyin=/b.jpg)",
    )
    pf_p.add_argument("--ai-declaration", action="store_true")
    pf_p.add_argument("--output-dir", default=None, dest="output_dir", help="Directory for preflight screenshots and JSON reports")
    pf_p.add_argument("--headed", action="store_true", help="Run with visible browser UI instead of headless")
    pf_p.add_argument("--timeout", type=int, default=180, help="Per-account timeout in seconds (default 180)")

    bat_p = sub.add_parser("batches", help="Inspect or retry publish batches")
    bat_sub = bat_p.add_subparsers(dest="batches_cmd", required=True)
    bat_sub.add_parser("list", help="List publish batches")
    bat_get = bat_sub.add_parser("get", help="Get batch details")
    bat_get.add_argument("batch_id")
    bat_rf = bat_sub.add_parser("retry-failed", help="Retry ONLY failed jobs in a batch")
    bat_rf.add_argument("batch_id")

    job_p = sub.add_parser("jobs", help="Inspect and control publish jobs")
    job_sub = job_p.add_subparsers(dest="jobs_cmd", required=True)
    job_list = job_sub.add_parser("list", help="List jobs")
    job_list.add_argument("--batch-id", default=None)
    job_list.add_argument("--status", default=None)
    job_get = job_sub.add_parser("get", help="Get job details")
    job_get.add_argument("job_id")
    job_logs = job_sub.add_parser("logs", help="Get job logs")
    job_logs.add_argument("job_id")
    job_retry = job_sub.add_parser("retry", help="Retry a single failed job")
    job_retry.add_argument("job_id")
    job_cancel = job_sub.add_parser("cancel", help="Cancel an active job")
    job_cancel.add_argument("job_id")
    job_cancel.add_argument("--reason", default="Cancelled via sadou")
    job_resolve = job_sub.add_parser("resolve-unknown", help="Manually resolve an unknown job")
    job_resolve.add_argument("job_id")
    job_resolve.add_argument("--resolution", choices=("success", "failed"), required=True)
    job_resolve.add_argument("--work-id", default=None)
    job_resolve.add_argument("--work-url", default=None)
    job_resolve.add_argument("--error-code", default=None)
    job_resolve.add_argument("--note", default="")

    sub.add_parser("mcp", help="Run the stdio MCP JSON-RPC 2.0 server")

    upd_p = sub.add_parser("update", help="Check, configure, download, or install app updates")
    upd_sub = upd_p.add_subparsers(dest="update_cmd", required=True)
    upd_sub.add_parser("status", help="Show current version, channel, and update status")
    upd_check = upd_sub.add_parser("check", help="Check GitHub Releases for updates")
    upd_check.add_argument("--channel", choices=("stable", "beta"), default=None)
    upd_cfg = upd_sub.add_parser("config", help="Update channel and auto-update preferences")
    upd_cfg.add_argument("--channel", choices=("stable", "beta"), default=None)
    upd_cfg.add_argument("--auto-check", choices=("on", "off"), default=None)
    upd_cfg.add_argument("--auto-install", choices=("on", "off"), default=None)
    upd_sub.add_parser("download", help="Download and verify the available update package")
    upd_inst = upd_sub.add_parser("install", help="Launch installer when no publish job is active")
    upd_inst.add_argument("--defer-if-busy", action="store_true")

    status_p = sub.add_parser("status", help="Show live 21-platform community health status")
    status_p.add_argument("--window", choices=("24h", "7d", "30d"), default="24h")
    status_p.add_argument("--refresh", action="store_true", help="Bypass local cache and refresh")

    tel_p = sub.add_parser("telemetry", help="Manage transparent anonymous telemetry settings")
    tel_sub = tel_p.add_subparsers(dest="telemetry_cmd", required=True)
    tel_sub.add_parser("status", help="Show current privacy switches and JSON preview")
    tel_cfg = tel_sub.add_parser("config", help="Update telemetry privacy switches")
    tel_cfg.add_argument("--status-check", choices=("on", "off"), default=None, dest="status_check")
    tel_cfg.add_argument("--share", choices=("on", "off"), default=None)
    tel_cfg.add_argument("--endpoint", default=None)
    return parser


def _split_tags(raw: str) -> list[str]:
    return [part.strip() for part in raw.split(",") if part.strip()]


def _run_preflight_page(client: DaemonClient, args: argparse.Namespace) -> tuple[dict[str, Any], int]:
    """Run real-page stop-before-commit verification using isolated temporary credential copies."""
    import os
    import shutil
    import subprocess
    import tempfile

    from sadou.browser import detect_preferred_browser, resolve_headless_browser_executable
    from sadou.policies import resolve_cover_bundle_for_platform
    from sadou.upstream_bridge import VENDORED_SAU_CLI, VENDORED_SAU_DIR, account_credential_path

    video_path = Path(args.video).expanduser().resolve()
    if not video_path.is_file():
        raise DaemonClientError(f"Video file not found: {video_path}")
    cover_map = build_cover_map(
        cover=args.cover,
        cover_dir=args.cover_dir,
        cover_ratios=args.cover_ratios,
    )
    target_account_ids, tags = resolve_publish_targets(
        client,
        account_ids=args.accounts,
        group=args.group,
        tags=_split_tags(args.tags),
    )
    all_accounts = {str(a["id"]): a for a in client.list_accounts()}

    if args.output_dir:
        output_dir = Path(args.output_dir).expanduser().resolve()
    else:
        output_dir = (client.home_dir / "logs" / "preflight").resolve()
    output_dir.mkdir(parents=True, exist_ok=True)
    failures_dir = output_dir / "failures"
    failures_dir.mkdir(parents=True, exist_ok=True)

    preferred = detect_preferred_browser()
    chrome_exe = str(preferred.executable_path) if preferred is not None else ""
    headless_exe = resolve_headless_browser_executable(chrome_exe or None) or ""

    results: list[dict[str, Any]] = []
    all_ok = True

    with tempfile.TemporaryDirectory(prefix="sadou_preflight_") as tmp_root_raw:
        tmp_root = Path(tmp_root_raw)
        for acc_id in target_account_ids:
            acc = all_accounts.get(acc_id)
            if acc is None:
                results.append({"account_id": acc_id, "ok": False, "clicked_publish": False, "error": "Account not found"})
                all_ok = False
                continue
            platform = str(acc["platform"]).strip().lower()
            src_cred = account_credential_path(platform, acc["profile_dir"])
            if not src_cred.is_file():
                results.append({
                    "account_id": acc_id,
                    "platform": platform,
                    "display_name": acc.get("display_name"),
                    "ok": False,
                    "clicked_publish": False,
                    "error": f"Credential file missing: {src_cred}",
                })
                all_ok = False
                continue

            acc_tmp = tmp_root / acc_id
            acc_tmp.mkdir(parents=True, exist_ok=True)
            dst_cred = acc_tmp / src_cred.name
            shutil.copy2(src_cred, dst_cred)
            src_profile = Path(acc["profile_dir"]).expanduser()
            src_verified = src_profile / ".sau_verified_identity.json"
            if src_verified.is_file():
                shutil.copy2(src_verified, acc_tmp / src_verified.name)
            src_bp = src_profile / "browser_profile"
            dst_bp: Path | None = None
            if (
                platform == "youtube"
                or (src_bp / "Default" / "Device Bound Sessions").is_file()
            ) and src_bp.is_dir():
                dst_bp = acc_tmp / "browser_profile"
                shutil.copytree(
                    src_bp,
                    dst_bp,
                    ignore=shutil.ignore_patterns(
                        "Singleton*", "LOCK", "*.lock",
                        "Cache", "Code Cache", "GPUCache", "GrShaderCache", "ShaderCache",
                    ),
                )
            res_json_path = output_dir / f"{platform}_{acc_id}_result.json"

            cover_bundle = resolve_cover_bundle_for_platform(platform, cover_map)
            cover_path = cover_bundle.get("path")

            cmd = [
                sys.executable,
                str(VENDORED_SAU_CLI),
                platform,
                "upload-video",
                "--account",
                acc_id,
                "--file",
                str(video_path),
                "--title",
                args.title,
                "--stop-before-commit",
                "--preflight-dir",
                str(output_dir),
                "--headed" if args.headed else "--headless",
            ]
            if args.desc:
                cmd.extend(["--desc", args.desc])
            if tags:
                cmd.extend(["--tags", ",".join(tags)])
            if cover_path:
                cmd.extend(["--thumbnail", str(cover_path)])
            if platform in {"iqiyi", "tiktok"}:
                cmd.extend(["--result", str(res_json_path)])
            if platform == "iqiyi" and args.ai_declaration:
                cmd.append("--ai-declaration")
            if acc.get("proxy_url") and platform in {"iqiyi", "tiktok"}:
                cmd.extend(["--proxy", str(acc["proxy_url"])])

            env = os.environ.copy()
            prev_pp = env.get("PYTHONPATH", "")
            env["PYTHONPATH"] = f"{VENDORED_SAU_DIR}{os.pathsep}{prev_pp}" if prev_pp else str(VENDORED_SAU_DIR)
            env["SAU_UPSTREAM_DATA_DIR"] = str(acc_tmp / "engine-runtime")
            env["SAU_STORAGE_STATE"] = str(dst_cred)
            if dst_bp is not None:
                env.pop("SAU_DISABLE_PERSISTENT_PROFILE", None)
                env["SAU_BROWSER_USER_DATA_DIR"] = str(dst_bp)
            else:
                env["SAU_DISABLE_PERSISTENT_PROFILE"] = "1"
            env["SAU_STOP_BEFORE_COMMIT"] = "1"
            env["SAU_PREFLIGHT_DIR"] = str(output_dir)
            env["SAU_FAILURE_DIR"] = str(failures_dir)
            env["SAU_LOG_PLATFORM"] = platform
            env["SAU_LOG_ACTION"] = "preflight_page"
            env["SAU_LOG_JOB_ID"] = ""
            env["SAU_LOG_ACCOUNT_ID"] = acc_id
            env["SAU_HEADLESS"] = "0" if args.headed else "1"
            env["SAU_AI_DECLARATION"] = "1" if args.ai_declaration else "0"
            if chrome_exe:
                env["SAU_CHROME_EXECUTABLE"] = chrome_exe
            if headless_exe and headless_exe != chrome_exe and platform not in full_chrome_headless_platforms():
                env["SAU_HEADLESS_CHROME_EXECUTABLE"] = headless_exe
            else:
                env.pop("SAU_HEADLESS_CHROME_EXECUTABLE", None)
            if acc.get("proxy_url"):
                env["SAU_PROXY_URL"] = str(acc["proxy_url"])

            before_json = set(output_dir.glob(f"*_{platform}_preflight.json"))
            before_fail = set(failures_dir.glob(f"*_{platform}_preflight_page*.json"))
            try:
                proc = subprocess.run(
                    cmd,
                    env=env,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=max(30, int(args.timeout)),
                    check=False,
                )
            except subprocess.TimeoutExpired:
                results.append({
                    "account_id": acc_id,
                    "platform": platform,
                    "display_name": acc.get("display_name"),
                    "ok": False,
                    "ready_to_publish": False,
                    "clicked_publish": False,
                    "error": f"Timeout after {args.timeout}s",
                })
                all_ok = False
                continue

            new_reports = sorted(set(output_dir.glob(f"*_{platform}_preflight.json")) - before_json)
            new_fails = sorted(set(failures_dir.glob(f"*_{platform}_preflight_page*.json")) - before_fail)
            report_path = new_reports[-1] if new_reports else None
            report_data: dict[str, Any] = {}
            if report_path and report_path.is_file():
                try:
                    report_data = json.loads(report_path.read_text(encoding="utf-8"))
                except Exception:
                    report_data = {}
            audit = report_data.get("audit") or {}
            ready = bool(proc.returncode == 0 and audit.get("ready_to_publish", False))
            if not ready:
                all_ok = False
            tail_lines = [
                ln.strip()
                for ln in ((proc.stdout or "") + "\n" + (proc.stderr or "")).splitlines()
                if ln.strip() and not ln.strip().startswith("@@SAU_EVENT@@")
            ][-8:]
            entry: dict[str, Any] = {
                "account_id": acc_id,
                "platform": platform,
                "display_name": acc.get("display_name"),
                "ok": ready,
                "exit_code": proc.returncode,
                "ready_to_publish": bool(audit.get("ready_to_publish", False)),
                "clicked_publish": False,
                "publish_button_visible": audit.get("publish_button_visible"),
                "publish_button_enabled": audit.get("publish_button_enabled"),
                "visible_errors": audit.get("visible_errors") or [],
                "blocking_overlays": audit.get("blocking_overlays") or [],
                "screenshot": report_data.get("screenshot"),
                "report_json": str(report_path) if report_path else None,
                "failure_json": str(new_fails[-1]) if new_fails else None,
                "cover_used": str(cover_path) if cover_path else None,
                "log_tail": tail_lines,
            }
            results.append(entry)

    payload = {
        "mode": "stop_before_commit",
        "clicked_publish": False,
        "output_dir": str(output_dir),
        "all_ready": all_ok,
        "results": results,
    }
    return payload, (0 if all_ok else 1)


def main(argv: list[str] | None = None) -> None:
    configure_utf8_stdio()
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "mcp":
        from sadou.mcp_server import run_stdio_server

        run_stdio_server(home_dir=args.home)
        return

    client = DaemonClient(home_dir=args.home)
    try:
        if args.command == "health":
            result = client.health(auto_start=True)
        elif args.command == "browsers":
            result = client.list_browsers()
        elif args.command == "storage":
            result = client.storage_info()
        elif args.command == "logs":
            if args.logs_cmd == "prune":
                result = client.prune_logs(retention_days=args.days)
            else:
                result = client.export_logs_zip(args.output)
        elif args.command == "daemon":
            if args.daemon_cmd == "status":
                healthy = client.is_healthy()
                result = {"running": healthy, "home_dir": str(client.home_dir)}
            elif args.daemon_cmd == "ensure":
                result = client.ensure_running()
            else:
                result = client.shutdown()
        elif args.command == "groups":
            if args.groups_cmd == "list":
                result = client.list_groups()
            else:
                result = client.create_group(
                    args.name,
                    default_tags=_split_tags(args.tags),
                    default_ai_declaration=args.ai_declaration,
                )
        elif args.command == "accounts":
            if args.accounts_cmd == "list":
                result = client.list_accounts()
            elif args.accounts_cmd == "create":
                result = client.create_account(
                    args.platform,
                    args.name,
                    group_id=args.group_id,
                    account_id=args.account_id,
                )
            elif args.accounts_cmd == "check":
                result = client.check_account(args.account_id, online=args.online)
            elif args.accounts_cmd == "login":
                result = client.login_account(args.account_id)
            else:
                result = client.delete_account(args.account_id)
        elif args.command == "plan":
            video_path = Path(args.video).expanduser().resolve()
            if not video_path.is_file():
                raise DaemonClientError(f"Video file not found: {video_path}")
            cover_map = build_cover_map(
                cover=args.cover,
                cover_dir=args.cover_dir,
                cover_ratios=args.cover_ratios,
            )
            target_account_ids, tags = resolve_publish_targets(
                client,
                account_ids=args.accounts,
                group=args.group,
                tags=_split_tags(args.tags),
            )
            result = client.validate_batch(
                {
                    "content_type": "video",
                    "video_path": str(video_path),
                    "title": args.title,
                    "description": args.desc,
                    "tags": tags,
                    "cover_map": cover_map,
                    "publish_mode": "scheduled" if args.scheduled_at else "automatic",
                    "save_draft": bool(args.save_draft),
                    "ai_declaration": bool(args.ai_declaration),
                    "scheduled_at": args.scheduled_at,
                    "dry_run": bool(args.dry_run),
                    "check_file_exists": True,
                    "account_ids": target_account_ids,
                }
            )
        elif args.command == "publish":
            video_path = Path(args.video).expanduser().resolve()
            if not video_path.is_file():
                raise DaemonClientError(f"Video file not found: {video_path}")
            video_sha = _compute_file_sha256(video_path)
            cover_map = build_cover_map(
                cover=args.cover,
                cover_dir=args.cover_dir,
                cover_ratios=args.cover_ratios,
            )
            target_account_ids, tags = resolve_publish_targets(
                client,
                account_ids=args.accounts,
                group=args.group,
                tags=_split_tags(args.tags),
            )
            ensure_within_limits(
                client,
                {
                    "content_type": "video",
                    "video_path": str(video_path),
                    "title": args.title,
                    "description": args.desc,
                    "tags": tags,
                    "cover_map": cover_map,
                    "publish_mode": "scheduled" if args.scheduled_at else "automatic",
                    "save_draft": bool(args.save_draft),
                    "scheduled_at": args.scheduled_at,
                    "dry_run": bool(args.dry_run),
                    "account_ids": target_account_ids,
                },
                confirmed=bool(args.confirm_over_limit),
            )
            commit_mode = "auto" if args.auto_publish else "manual"
            jobs = [
                {
                    "account_id": acc_id,
                    "payload": {
                        "title": args.title,
                        "description": args.desc,
                        "tags": tags,
                        "ai_declaration": bool(args.ai_declaration),
                        "save_draft": bool(args.save_draft),
                        "commit_mode": commit_mode,
                        **({"repost_source": args.repost_source} if args.repost_source else {}),
                        "dry_run": bool(args.dry_run),
                    },
                }
                for acc_id in target_account_ids
            ]
            result = client.create_batch(
                {
                    "title_hint": args.title,
                    "video_path": str(video_path),
                    "video_sha256": video_sha,
                    "cover_map": cover_map,
                    "scheduled_at": args.scheduled_at,
                    "ai_declaration": bool(args.ai_declaration),
                    "dry_run": bool(args.dry_run),
                    "jobs": jobs,
                }
            )
        elif args.command == "preflight-page":
            result, rc = _run_preflight_page(client, args)
            _emit(result, as_json=args.as_json)
            if rc != 0:
                raise SystemExit(rc)
            return
        elif args.command == "batches":
            if args.batches_cmd == "list":
                result = client.list_batches()
            elif args.batches_cmd == "get":
                result = client.get_batch(args.batch_id)
            else:
                result = client.retry_failed_batch(args.batch_id)
        elif args.command == "jobs":
            if args.jobs_cmd == "list":
                result = client.list_jobs(batch_id=args.batch_id, status=args.status)
            elif args.jobs_cmd == "get":
                result = client.get_job(args.job_id)
            elif args.jobs_cmd == "logs":
                result = client.get_job_logs(args.job_id)
            elif args.jobs_cmd == "retry":
                result = client.retry_job(args.job_id)
            elif args.jobs_cmd == "cancel":
                result = client.cancel_job(args.job_id, reason=args.reason)
            else:
                result = client.resolve_unknown_job(
                    args.job_id,
                    resolution=args.resolution,
                    work_id=args.work_id,
                    work_url=args.work_url,
                    error_code=args.error_code,
                    note=args.note,
                )
        elif args.command == "update":
            if args.update_cmd == "status":
                result = client.get_update_state()
            elif args.update_cmd == "check":
                result = client.check_updates(channel=args.channel)
            elif args.update_cmd == "config":
                result = client.update_update_settings(
                    channel=args.channel,
                    auto_check=(args.auto_check == "on") if args.auto_check is not None else None,
                    auto_download_install=(
                        (args.auto_install == "on") if args.auto_install is not None else None
                    ),
                )
            elif args.update_cmd == "download":
                result = client.download_update(wait=True)
            else:
                result = client.install_update(defer_if_busy=bool(args.defer_if_busy))
        elif args.command == "status":
            result = client.get_platform_status(window=args.window, refresh=bool(args.refresh))
        elif args.command == "telemetry":
            if args.telemetry_cmd == "status":
                result = client.get_telemetry_state()
            else:
                result = client.update_telemetry_settings(
                    check_platform_status=(
                        (args.status_check == "on") if args.status_check is not None else None
                    ),
                    share_anonymous_telemetry=(
                        (args.share == "on") if args.share is not None else None
                    ),
                    endpoint_url=args.endpoint,
                )
        else:
            parser.error(f"Unknown command: {args.command}")
            return
    except DaemonClientError as exc:
        err_obj = {"error": str(exc), "status_code": exc.status_code}
        if args.as_json:
            print(json.dumps(err_obj, ensure_ascii=False), file=sys.stderr)
        else:
            print(f"[sadou] {exc}", file=sys.stderr)
        raise SystemExit(1)

    _emit(result, as_json=args.as_json)


if __name__ == "__main__":
    main()
