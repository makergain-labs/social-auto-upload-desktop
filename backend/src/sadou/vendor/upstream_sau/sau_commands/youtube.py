"""youtube 的命令参数与执行逻辑（支持官方 Data API v3 与浏览器双模式）。"""
from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from uploader.youtube_uploader.api import (
    has_youtube_api_credentials,
    resolve_youtube_api_creds_path,
    youtube_api_check_auth,
    youtube_api_upload_video,
)
from uploader.youtube_uploader.main import YouTubeVideo, cookie_auth as youtube_cookie_auth, youtube_setup
from sau_commands.arguments import (
    SCHEDULE_FORMAT,
    add_runtime_flags,
    existing_file_path,
    parse_tags,
    resolve_account_file,
    schedule_value,
)


def register(platform_parsers):
    """声明本平台命令、参数及合法选项。"""
    schedule_help = SCHEDULE_FORMAT.replace("%", "%%")
    youtube_parser = platform_parsers.add_parser("youtube", help="YouTube operations (official API v3 + browser)")
    youtube_actions = youtube_parser.add_subparsers(dest="action", required=True)

    for action_name in ("login", "check"):
        action_parser = youtube_actions.add_parser(action_name, help=f"YouTube {action_name}")
        action_parser.add_argument("--account", required=True, help="YouTube user-defined account_name")
        action_parser.add_argument(
            "--mode",
            default="auto",
            choices=["auto", "api", "browser"],
            help="Auth mode: auto (prefer official API), api, or browser",
        )
        action_parser.add_argument("--proxy", default=None, help="Optional proxy URL")
        if action_name == "login":
            add_runtime_flags(action_parser)

    youtube_upload_video_parser = youtube_actions.add_parser("upload-video", help="Upload one video to YouTube")
    youtube_upload_video_parser.add_argument("--account", required=True, help="YouTube user-defined account_name")
    youtube_upload_video_parser.add_argument("--file", required=True, type=existing_file_path, help="Video file path")
    youtube_upload_video_parser.add_argument("--title", required=True, help="Video title (<=100 chars)")
    youtube_upload_video_parser.add_argument("--desc", default="", help="Optional video description")
    youtube_upload_video_parser.add_argument("--tags", default="", help="Comma-separated tags, such as tag1,tag2")
    youtube_upload_video_parser.add_argument("--thumbnail", type=existing_file_path, help="Optional thumbnail image path")
    youtube_upload_video_parser.add_argument("--playlist", help="Optional playlist name to add the video to (for series)")
    youtube_upload_video_parser.add_argument(
        "--visibility", default="public", choices=["public", "unlisted", "private"], help="Video visibility")
    youtube_upload_video_parser.add_argument("--schedule", type=schedule_value, help=f"Schedule time in {schedule_help}")
    youtube_upload_video_parser.add_argument(
        "--mode",
        default="auto",
        choices=["auto", "api", "browser"],
        help="Upload mode: auto (prefer official API), api, or browser",
    )
    youtube_upload_video_parser.add_argument("--proxy", default=None, help="Optional proxy URL")
    youtube_upload_video_parser.add_argument("--result", type=Path, default=None, help="Optional receipt JSON path")
    add_runtime_flags(youtube_upload_video_parser)


@dataclass(slots=True)
class YouTubeVideoUploadRequest:
    account_name: str
    video_file: Path
    title: str
    description: str
    tags: list[str]
    thumbnail_file: Path | None = None
    playlist: str | None = None
    visibility: str = "public"
    schedule: datetime | int = 0
    debug: bool = True
    headless: bool = False
    mode: str = "auto"
    proxy: str | None = None
    result_file: Path | None = None
    stop_before_commit: bool = False
    preflight_dir: str | None = None


def _should_use_api(account_file: Path, mode: str) -> bool:
    clean_mode = (mode or "auto").strip().lower()
    if clean_mode == "browser":
        return False
    creds_path = resolve_youtube_api_creds_path(account_file)
    has_api = has_youtube_api_credentials(creds_path)
    if clean_mode == "api":
        if not has_api:
            raise RuntimeError(
                f"尚未配置 YouTube Data API v3 凭据：{creds_path}。请在「账号管理」完成官方 API 授权。"
            )
        return True
    return has_api


async def login_youtube_account(account_name: str, headless: bool = False) -> dict:
    account_file = resolve_account_file("youtube", account_name)
    return await youtube_setup(str(account_file), handle=True, return_detail=True, headless=headless)


async def check_youtube_account(account_name: str, *, mode: str = "auto", proxy: str | None = None) -> bool:
    account_file = resolve_account_file("youtube", account_name)
    if _should_use_api(account_file, mode):
        creds_path = resolve_youtube_api_creds_path(account_file)
        youtube_api_check_auth(creds_path, proxy=proxy)
        return True
    if not account_file.exists():
        return False
    return await youtube_cookie_auth(str(account_file))


async def upload_youtube_video(request: YouTubeVideoUploadRequest) -> Path | dict:
    account_file = resolve_account_file("youtube", request.account_name)
    if _should_use_api(account_file, request.mode):
        creds_path = resolve_youtube_api_creds_path(account_file)
        return youtube_api_upload_video(
            creds_path,
            video_file=request.video_file,
            title=request.title,
            description=request.description,
            tags=request.tags,
            thumbnail_file=request.thumbnail_file,
            visibility=request.visibility,
            schedule=request.schedule or None,
            proxy=request.proxy,
            result_file=request.result_file,
            stop_before_commit=request.stop_before_commit,
            preflight_dir=request.preflight_dir,
        )

    is_ready = await youtube_setup(str(account_file), handle=False)
    if not is_ready:
        raise RuntimeError(
            f"YouTube cookie is missing or expired: {account_file}. Run `sau youtube login --account {request.account_name}` first."
        )

    if request.schedule:
        raise ValueError(
            "YouTube 浏览器上传模式暂未实现原生定时参数，请接入官方 YouTube Data API v3 或使用本地队列定时调度（schedule_strategy=local）"
        )
    app = YouTubeVideo(
        request.title,
        str(request.video_file),
        request.tags,
        str(account_file),
        description=request.description,
        thumbnail_path=str(request.thumbnail_file) if request.thumbnail_file else None,
        playlist=request.playlist,
        visibility=request.visibility,
        debug=request.debug,
        headless=request.headless,
    )
    await app.main()
    return account_file


async def run(args):
    """执行本平台命令；发布结果由平台实现核验。"""
    if args.action == "login":
        result = await login_youtube_account(args.account, headless=args.headless)
        if not result["success"]:
            raise RuntimeError(result["message"])
        print(f"YouTube login flow completed: {result['account_file']}")
        return 0

    if args.action == "check":
        account_file = resolve_account_file("youtube", args.account)
        if _should_use_api(account_file, getattr(args, "mode", "auto")):
            creds_path = resolve_youtube_api_creds_path(account_file)
            info = youtube_api_check_auth(creds_path, proxy=getattr(args, "proxy", None))
            label = info.get("channel_title") or info.get("channel_id") or "ok"
            print(f"valid (api, {label})")
            return 0
        is_valid = await check_youtube_account(args.account, mode="browser")
        print("valid" if is_valid else "invalid")
        return 0 if is_valid else 1

    if args.action == "upload-video":
        request = YouTubeVideoUploadRequest(
            account_name=args.account,
            video_file=args.file,
            title=args.title,
            description=args.desc,
            tags=parse_tags(args.tags),
            thumbnail_file=args.thumbnail,
            playlist=args.playlist,
            visibility=args.visibility,
            schedule=args.schedule or 0,
            debug=args.debug,
            headless=args.headless,
            mode=getattr(args, "mode", "auto"),
            proxy=getattr(args, "proxy", None),
            result_file=getattr(args, "result", None),
            stop_before_commit=bool(getattr(args, "stop_before_commit", False)),
            preflight_dir=getattr(args, "preflight_dir", None),
        )
        res = await upload_youtube_video(request)
        if isinstance(res, dict):
            print(json.dumps(res, ensure_ascii=False, indent=2))
        else:
            print(f"YouTube video upload submitted: {request.video_file}")
        return 0

    raise RuntimeError(f"Unsupported YouTube action: {args.action}")
