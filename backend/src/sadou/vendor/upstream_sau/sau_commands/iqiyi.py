"""iqiyi (爱奇艺号) 的命令参数与执行逻辑。"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from sau_commands.arguments import (
    SCHEDULE_FORMAT,
    add_runtime_flags,
    existing_file_path,
    parse_tags,
    resolve_account_file,
)
from uploader.iqiyi_uploader.main import (
    IqiyiVideo,
    iqiyi_cookie_auth,
    iqiyi_setup,
)


def register(platform_parsers):
    """声明爱奇艺号子命令与参数。"""
    schedule_help = SCHEDULE_FORMAT.replace("%", "%%")
    parser = platform_parsers.add_parser("iqiyi", help="iQIYI Creator (爱奇艺号) operations")
    actions = parser.add_subparsers(dest="action", required=True)

    for action_name in ("login", "check"):
        action_parser = actions.add_parser(action_name, help=f"iQIYI {action_name}")
        action_parser.add_argument("--account", required=True, help="Account name")
        action_parser.add_argument("--proxy", default=None, help="Optional proxy URL")
        if action_name == "login":
            add_runtime_flags(action_parser)

    upload = actions.add_parser("upload-video", help="Upload one video to iQIYI Creator")
    upload.add_argument("--account", required=True, help="Account name")
    upload.add_argument("--file", required=True, type=existing_file_path, help="Video file path")
    upload.add_argument("--title", required=True, help="Video title (max 30 chars)")
    upload.add_argument("--desc", default="", help="Video description (max 500 chars)")
    upload.add_argument("--tags", default="", help="Comma-separated tags")
    upload.add_argument("--thumbnail", type=existing_file_path, default=None, help="Cover image path")
    upload.add_argument("--schedule", default=None, help=f"Schedule time ({schedule_help})")
    upload.add_argument("--ai-declaration", action="store_true", help="Declare AI-generated content")
    upload.add_argument("--prepare-only", action="store_true", help="Save as draft instead of publishing")
    upload.add_argument("--proxy", default=None, help="Optional proxy URL")
    upload.add_argument("--result", default=None, help="Output result JSON path")
    add_runtime_flags(upload)


@dataclass(slots=True)
class IqiyiVideoUploadRequest:
    account_name: str
    video_file: Path
    title: str
    description: str = ""
    tags: list[str] | None = None
    thumbnail_file: Path | None = None
    schedule: str | None = None
    ai_declaration: bool = False
    prepare_only: bool = False
    proxy: str | None = None
    result_file: str | None = None
    headless: bool = True


async def run(args):
    account_file = resolve_account_file("iqiyi", args.account)
    if args.action == "login":
        res = await iqiyi_setup(
            account_file,
            handle=True,
            proxy=args.proxy,
            headless=args.headless,
            return_detail=True,
        )
        if not res["success"]:
            raise RuntimeError(res.get("message") or "爱奇艺号登录失败")
        print(f"iQIYI login flow completed: {res['account_file']}")
        return 0

    if args.action == "check":
        valid = await iqiyi_cookie_auth(account_file, proxy=args.proxy)
        print("valid" if valid else "invalid")
        return 0 if valid else 1

    if args.action == "upload-video":
        is_ready = await iqiyi_setup(account_file, handle=False, proxy=args.proxy)
        if not is_ready:
            raise RuntimeError(
                f"iQIYI cookie is missing or expired: {account_file}. Run `sau iqiyi login --account {args.account}` first."
            )
        publish_date = None
        if args.schedule:
            publish_date = datetime.strptime(args.schedule.strip(), "%Y-%m-%d %H:%M")
        uploader = IqiyiVideo(
            title=args.title,
            file_path=args.file,
            account_file=account_file,
            description=args.desc,
            tags=parse_tags(args.tags),
            thumbnail_path=args.thumbnail,
            publish_date=publish_date,
            ai_declaration=bool(args.ai_declaration),
            prepare_only=bool(args.prepare_only),
            proxy=args.proxy,
            result_file=args.result,
            headless=args.headless,
        )
        await uploader.main()
        print(f"iQIYI video upload submitted: {args.file}")
        return 0

    raise RuntimeError(f"Unsupported iQIYI action: {args.action}")
