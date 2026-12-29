"""Zero-dependency stdio MCP JSON-RPC 2.0 server for Sadou.

All tool calls proxy over authenticated loopback HTTP via DaemonClient
(auto-starting the daemon if stopped). Never touches SQLite directly.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

from sadou import __version__
from sadou.client import (
    DaemonClient,
    DaemonClientError,
    build_cover_map,
    ensure_within_limits,
    resolve_publish_targets,
)
from sadou.config import configure_utf8_stdio

MCP_PROTOCOL_VERSION = "2024-11-05"

TOOLS: list[dict[str, Any]] = [
    {
        "name": "sau_health",
        "description": "Check 撒豆自动投稿 (Sadou) daemon health (auto-starts daemon if stopped).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sau_platform_status",
        "description": "Read aggregated 21-platform community health status (read-only; never uploads user data).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "window": {"type": "string", "enum": ["24h", "7d", "30d"], "default": "24h"},
                "refresh": {"type": "boolean", "default": False},
            },
        },
    },
    {
        "name": "sau_detect_browsers",
        "description": "Detect locally installed Chrome / Edge / Brave executables.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sau_list_account_groups",
        "description": "List all configured account groups.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sau_create_account_group",
        "description": "Create an account group with optional default tags and AI declaration.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string"},
                "default_tags": {"type": "array", "items": {"type": "string"}},
                "default_ai_declaration": {"type": "boolean"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "sau_list_accounts",
        "description": "List all accounts and their passive health status.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "sau_create_account",
        "description": "Create an account with an isolated 0700 local browser profile.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "platform": {"type": "string"},
                "display_name": {"type": "string"},
                "group_id": {"type": "string"},
                "account_id": {"type": "string"},
            },
            "required": ["platform", "display_name"],
        },
    },
    {
        "name": "sau_plan_publish",
        "description": "Validate and return the resolved per-account publish plan (covers, AI declaration support, draft support, errors/warnings) without creating jobs. Requires either account_ids or group.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "video_path": {"type": "string"},
                "account_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "group": {
                    "type": "string",
                    "description": "Account group name or ID (selects all eligible accounts in the group, honoring excluded_platforms and default_tags).",
                },
                "title": {"type": "string"},
                "description": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "cover_map": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Multi-ratio or per-platform cover image paths, e.g. {'16:9': '...', '3:4': '...', '4:3': '...', '1:1': '...', 'default': '...'}.",
                },
                "cover_dir": {
                    "type": "string",
                    "description": "Directory containing ratio-named cover images (e.g. 16x9.jpg, 3x4.jpg, 4x3.jpg, 1x1.jpg) to auto-populate cover_map.",
                },
                "ai_declaration": {"type": "boolean"},
                "save_draft": {"type": "boolean"},
                "commit_mode": {
                    "type": "string",
                    "enum": ["manual", "auto"],
                    "description": "manual (default): the app fills in the platform's page and the user clicks publish. auto: the app clicks publish by itself, some platforms forbid this and the risk of account limits is higher; only use it when the user asked for it. WeChat official accounts are always manual.",
                },
                "repost_source": {
                    "type": "string",
                    "description": "Bilibili only: mark the video as a repost and give its original source.",
                },
                "scheduled_at": {"type": "string"},
                "dry_run": {"type": "boolean"},
            },
            "required": ["video_path"],
        },
    },
    {
        "name": "sau_publish_video",
        "description": "Submit a video publish batch across one or more target accounts or an account group. Requires either account_ids or group. By default nothing is published until the user clicks publish in the browser window the app opens (jobs wait in waiting_human), so tell the user to do that.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "video_path": {"type": "string"},
                "account_ids": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                "group": {
                    "type": "string",
                    "description": "Account group name or ID (selects all eligible accounts in the group, honoring excluded_platforms and default_tags).",
                },
                "title": {"type": "string"},
                "description": {"type": "string"},
                "tags": {"type": "array", "items": {"type": "string"}},
                "cover_map": {
                    "type": "object",
                    "additionalProperties": {"type": "string"},
                    "description": "Multi-ratio or per-platform cover image paths, e.g. {'16:9': '...', '3:4': '...', '4:3': '...', '1:1': '...', 'default': '...'}.",
                },
                "cover_dir": {
                    "type": "string",
                    "description": "Directory containing ratio-named cover images (e.g. 16x9.jpg, 3x4.jpg, 4x3.jpg, 1x1.jpg) to auto-populate cover_map.",
                },
                "ai_declaration": {"type": "boolean"},
                "save_draft": {"type": "boolean"},
                "commit_mode": {
                    "type": "string",
                    "enum": ["manual", "auto"],
                    "description": "manual (default): the app fills in the platform's page and the user clicks publish. auto: the app clicks publish by itself, some platforms forbid this and the risk of account limits is higher; only use it when the user asked for it. WeChat official accounts are always manual.",
                },
                "repost_source": {
                    "type": "string",
                    "description": "Bilibili only: mark the video as a repost and give its original source.",
                },
                "confirm_over_limit": {
                    "type": "boolean",
                    "description": "Set true only after the user agreed to post although an account is over the suggested posting frequency.",
                },
                "scheduled_at": {"type": "string"},
                "dry_run": {"type": "boolean"},
            },
            "required": ["video_path"],
        },
    },
    {
        "name": "sau_get_batch",
        "description": "Fetch a publish batch and all its platform jobs.",
        "inputSchema": {
            "type": "object",
            "properties": {"batch_id": {"type": "string"}},
            "required": ["batch_id"],
        },
    },
    {
        "name": "sau_list_jobs",
        "description": "List publish jobs filtered optionally by batch_id or status.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "batch_id": {"type": "string"},
                "status": {"type": "string"},
            },
        },
    },
    {
        "name": "sau_get_job_logs",
        "description": "Read structured logs for a specific publish job.",
        "inputSchema": {
            "type": "object",
            "properties": {"job_id": {"type": "string"}},
            "required": ["job_id"],
        },
    },
    {
        "name": "sau_retry_failed_batch",
        "description": "Retry ONLY failed jobs in a batch; skips success and unknown jobs.",
        "inputSchema": {
            "type": "object",
            "properties": {"batch_id": {"type": "string"}},
            "required": ["batch_id"],
        },
    },
    {
        "name": "sau_resolve_unknown_job",
        "description": "Manually resolve an unknown job to success or failed after verification.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "resolution": {"type": "string", "enum": ["success", "failed"]},
                "work_id": {"type": "string"},
                "work_url": {"type": "string"},
                "error_code": {"type": "string"},
                "note": {"type": "string"},
            },
            "required": ["job_id", "resolution"],
        },
    },
    {
        "name": "sau_cancel_job",
        "description": "Cancel an active non-terminal publish job.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "job_id": {"type": "string"},
                "reason": {"type": "string"},
            },
            "required": ["job_id"],
        },
    },
]


def _file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _dispatch_tool(client: DaemonClient, name: str, args: dict[str, Any]) -> Any:
    if name == "sau_health":
        return client.health(auto_start=True)
    if name == "sau_detect_browsers":
        return client.list_browsers()
    if name == "sau_list_account_groups":
        return client.list_groups()
    if name == "sau_create_account_group":
        return client.create_group(
            args["name"],
            default_tags=args.get("default_tags") or [],
            default_ai_declaration=bool(args.get("default_ai_declaration", False)),
        )
    if name == "sau_list_accounts":
        return client.list_accounts()
    if name == "sau_create_account":
        return client.create_account(
            args["platform"],
            args["display_name"],
            group_id=args.get("group_id"),
            account_id=args.get("account_id"),
        )
    if name == "sau_plan_publish":
        video_path = Path(args["video_path"]).expanduser().resolve()
        if not video_path.is_file():
            raise DaemonClientError(f"Video file not found: {video_path}")
        target_account_ids, resolved_tags = resolve_publish_targets(
            client,
            account_ids=args.get("account_ids"),
            group=args.get("group"),
            tags=list(args.get("tags") or []),
        )
        cover_map = build_cover_map(
            cover_dir=args.get("cover_dir"),
            cover_map=args.get("cover_map"),
        )
        return client.validate_batch(
            {
                "content_type": "video",
                "video_path": str(video_path),
                "title": str(args.get("title") or ""),
                "description": str(args.get("description") or ""),
                "tags": resolved_tags,
                "cover_map": cover_map,
                "publish_mode": "scheduled" if args.get("scheduled_at") else "automatic",
                "save_draft": bool(args.get("save_draft", False)),
                "ai_declaration": bool(args.get("ai_declaration", False)),
                "scheduled_at": args.get("scheduled_at"),
                "dry_run": bool(args.get("dry_run", False)),
                "check_file_exists": True,
                "account_ids": target_account_ids,
            }
        )
    if name == "sau_publish_video":
        video_path = Path(args["video_path"]).expanduser().resolve()
        if not video_path.is_file():
            raise DaemonClientError(f"Video file not found: {video_path}")
        sha = _file_sha256(video_path)
        title = str(args.get("title") or "")
        desc = str(args.get("description") or "")
        target_account_ids, resolved_tags = resolve_publish_targets(
            client,
            account_ids=args.get("account_ids"),
            group=args.get("group"),
            tags=list(args.get("tags") or []),
        )
        cover_map = build_cover_map(
            cover_dir=args.get("cover_dir"),
            cover_map=args.get("cover_map"),
        )
        ai_decl = bool(args.get("ai_declaration", False))
        save_draft = bool(args.get("save_draft", False))
        dry_run = bool(args.get("dry_run", False))
        commit_mode = str(args.get("commit_mode") or "manual")
        if commit_mode not in {"manual", "auto"}:
            raise DaemonClientError("commit_mode 只能是 manual 或 auto")
        repost_source = str(args.get("repost_source") or "").strip()
        ensure_within_limits(
            client,
            {
                "content_type": "video",
                "video_path": str(video_path),
                "title": title,
                "description": desc,
                "tags": resolved_tags,
                "cover_map": cover_map,
                "publish_mode": "scheduled" if args.get("scheduled_at") else "automatic",
                "save_draft": save_draft,
                "scheduled_at": args.get("scheduled_at"),
                "dry_run": dry_run,
                "account_ids": target_account_ids,
            },
            confirmed=args.get("confirm_over_limit") is True,
        )
        jobs = [
            {
                "account_id": aid,
                "payload": {
                    "title": title,
                    "description": desc,
                    "tags": resolved_tags,
                    "ai_declaration": ai_decl,
                    "save_draft": save_draft,
                    "commit_mode": commit_mode,
                    **({"repost_source": repost_source} if repost_source else {}),
                    "dry_run": dry_run,
                },
            }
            for aid in target_account_ids
        ]
        return client.create_batch(
            {
                "title_hint": title,
                "video_path": str(video_path),
                "video_sha256": sha,
                "cover_map": cover_map,
                "scheduled_at": args.get("scheduled_at"),
                "ai_declaration": ai_decl,
                "dry_run": dry_run,
                "jobs": jobs,
            }
        )
    if name == "sau_get_batch":
        return client.get_batch(args["batch_id"])
    if name == "sau_list_jobs":
        return client.list_jobs(batch_id=args.get("batch_id"), status=args.get("status"))
    if name == "sau_get_job_logs":
        return client.get_job_logs(args["job_id"])
    if name == "sau_retry_failed_batch":
        return client.retry_failed_batch(args["batch_id"])
    if name == "sau_resolve_unknown_job":
        return client.resolve_unknown_job(
            args["job_id"],
            resolution=args["resolution"],
            work_id=args.get("work_id"),
            work_url=args.get("work_url"),
            error_code=args.get("error_code"),
            note=str(args.get("note") or ""),
        )
    if name == "sau_cancel_job":
        return client.cancel_job(args["job_id"], reason=str(args.get("reason") or "Cancelled via MCP"))
    if name == "sau_platform_status":
        return client.get_platform_status(
            window=str(args.get("window") or "24h"),
            refresh=bool(args.get("refresh", False)),
        )
    raise DaemonClientError(f"Unknown MCP tool: {name}")


def _write_message(msg: dict[str, Any]) -> None:
    sys.stdout.write(json.dumps(msg, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def handle_rpc_message(client: DaemonClient, msg: dict[str, Any]) -> dict[str, Any] | None:
    msg_id = msg.get("id")
    method = msg.get("method", "")
    params = msg.get("params") or {}

    if method == "notifications/initialized":
        return None
    if method == "initialize":
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "sadou", "version": __version__},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": TOOLS}}
    if method == "tools/call":
        tool_name = params.get("name", "")
        tool_args = params.get("arguments") or {}
        try:
            data = _dispatch_tool(client, tool_name, tool_args)
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [
                        {"type": "text", "text": json.dumps(data, ensure_ascii=False, indent=2)}
                    ],
                    "isError": False,
                },
            }
        except Exception as exc:
            return {
                "jsonrpc": "2.0",
                "id": msg_id,
                "result": {
                    "content": [{"type": "text", "text": str(exc)}],
                    "isError": True,
                },
            }

    if msg_id is None:
        return None
    return {
        "jsonrpc": "2.0",
        "id": msg_id,
        "error": {"code": -32601, "message": f"Method not found: {method}"},
    }


def run_stdio_server(home_dir: Path | None = None) -> None:
    client = DaemonClient(home_dir=home_dir)
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError as exc:
            print(f"[sadou-mcp] invalid JSON: {exc}", file=sys.stderr)
            _write_message(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "Parse error"},
                }
            )
            continue
        response = handle_rpc_message(client, msg)
        if response is not None:
            _write_message(response)


def main(argv: list[str] | None = None) -> None:
    configure_utf8_stdio()
    parser = argparse.ArgumentParser(prog="sadou-mcp", description="撒豆自动投稿 (Sadou) stdio MCP server")
    parser.add_argument("--home", type=Path, default=None, help="Override ~/.sadou state dir")
    args = parser.parse_args(argv)
    run_stdio_server(home_dir=args.home)


if __name__ == "__main__":
    main()
