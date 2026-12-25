"""xiaoyuzhou (小宇宙播客) 的命令参数与执行逻辑。"""
from __future__ import annotations

from datetime import datetime

from sau_commands.arguments import (
    SCHEDULE_FORMAT,
    add_runtime_flags,
    existing_file_path,
    parse_tags,
    resolve_account_file,
)
from uploader.xiaoyuzhou_uploader.main import (
    XiaoyuzhouAudio,
    xiaoyuzhou_cookie_auth,
    xiaoyuzhou_setup,
)


def register(platform_parsers):
    """声明小宇宙播客子命令与参数。"""
    schedule_help = SCHEDULE_FORMAT.replace("%", "%%")
    parser = platform_parsers.add_parser("xiaoyuzhou", help="Xiaoyuzhou Podcast (小宇宙) operations")
    actions = parser.add_subparsers(dest="action", required=True)

    for action_name in ("login", "check"):
        action_parser = actions.add_parser(action_name, help=f"Xiaoyuzhou {action_name}")
        action_parser.add_argument("--account", required=True, help="Account name")
        action_parser.add_argument("--proxy", default=None, help="Optional proxy URL")
        if action_name == "login":
            add_runtime_flags(action_parser)

    upload = actions.add_parser("upload-audio", help="Upload one podcast audio episode to Xiaoyuzhou")
    upload.add_argument("--account", required=True, help="Account name")
    upload.add_argument("--file", required=True, type=existing_file_path, help="Audio file path")
    upload.add_argument("--title", required=True, help="Episode title (max 100 chars)")
    upload.add_argument("--desc", default="", help="Episode description / Shownotes")
    upload.add_argument("--tags", default="", help="Comma-separated tags")
    upload.add_argument("--thumbnail", type=existing_file_path, default=None, help="Square 1:1 cover image path")
    upload.add_argument("--channel", default=None, help="Target podcast show name")
    upload.add_argument("--schedule", default=None, help=f"Schedule time ({schedule_help})")
    upload.add_argument("--prepare-only", action="store_true", help="Save as draft instead of publishing")
    upload.add_argument("--proxy", default=None, help="Optional proxy URL")
    upload.add_argument("--result", default=None, help="Output result JSON path")
    add_runtime_flags(upload)


async def run(args):
    account_file = resolve_account_file("xiaoyuzhou", args.account)
    if args.action == "login":
        res = await xiaoyuzhou_setup(
            account_file,
            handle=True,
            proxy=args.proxy,
            headless=args.headless,
            return_detail=True,
        )
        if not res["success"]:
            raise RuntimeError(res.get("message") or "小宇宙登录失败")
        print(f"Xiaoyuzhou login flow completed: {res['account_file']}")
        return 0

    if args.action == "check":
        valid = await xiaoyuzhou_cookie_auth(account_file, proxy=args.proxy)
        print("valid" if valid else "invalid")
        return 0 if valid else 1

    if args.action == "upload-audio":
        is_ready = await xiaoyuzhou_setup(account_file, handle=False, proxy=args.proxy)
        if not is_ready:
            raise RuntimeError(
                f"Xiaoyuzhou cookie is missing or expired: {account_file}. Run `sau xiaoyuzhou login --account {args.account}` first."
            )
        publish_date = None
        if args.schedule:
            publish_date = datetime.strptime(args.schedule.strip(), "%Y-%m-%d %H:%M")
        uploader = XiaoyuzhouAudio(
            title=args.title,
            audio_path=args.file,
            account_file=account_file,
            description=args.desc,
            tags=parse_tags(args.tags),
            thumbnail_path=args.thumbnail,
            channel_name=args.channel,
            publish_date=publish_date,
            prepare_only=bool(args.prepare_only),
            proxy=args.proxy,
            result_file=args.result,
            headless=args.headless,
        )
        await uploader.main()
        print(f"Xiaoyuzhou audio episode submitted: {args.file}")
        return 0

    raise RuntimeError(f"Unsupported Xiaoyuzhou action: {args.action}")
