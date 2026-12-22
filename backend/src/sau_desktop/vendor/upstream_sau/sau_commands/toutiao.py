"""今日头条（Toutiao）的命令参数与执行逻辑。"""
from __future__ import annotations

import json
from pathlib import Path

from sau_commands.arguments import (
    SCHEDULE_FORMAT,
    add_runtime_flags,
    existing_file_path,
    parse_image_files,
    parse_tags,
    resolve_account_file,
    schedule_value,
)
from uploader.toutiao_uploader.main import (
    ToutiaoUploader,
    toutiao_cookie_auth,
    toutiao_setup,
)
from utils.article_render import ARTICLE_THEMES


def register(platform_parsers):
    """声明今日头条命令、参数及合法选项。"""
    schedule_help = SCHEDULE_FORMAT.replace("%", "%%")
    parser = platform_parsers.add_parser("toutiao", help="Toutiao (今日头条) publishing operations")
    actions = parser.add_subparsers(dest="action", required=True)

    for action_name in ("login", "check"):
        action_parser = actions.add_parser(action_name, help=f"Toutiao {action_name}")
        action_parser.add_argument("--account", required=True)
        action_parser.add_argument("--proxy", default=None, help="代理地址；不传时直连")
        if action_name == "login":
            add_runtime_flags(action_parser)
            action_parser.set_defaults(headless=False)

    video = actions.add_parser("upload-video", help="向今日头条发布视频")
    video.add_argument("--account", required=True)
    video.add_argument("--file", required=True, type=existing_file_path)
    video.add_argument("--title", required=True)
    video.add_argument("--desc", default="")
    video.add_argument("--tags", default="")
    video.add_argument("--thumbnail", type=existing_file_path)
    video.add_argument("--schedule", type=schedule_value, help=f"定时发布时间 ({schedule_help})")
    video.add_argument("--prepare-only", action="store_true", help="仅填写不提交发布")
    video.add_argument("--proxy", default=None, help="代理地址；不传时直连")
    video.add_argument("--result", type=Path)
    add_runtime_flags(video)

    note = actions.add_parser("upload-note", help="向今日头条发布微头条图文")
    note.add_argument("--account", required=True)
    note.add_argument("--images", required=True, nargs="+", type=existing_file_path)
    note.add_argument("--title", required=True)
    note.add_argument("--note", default="")
    note.add_argument("--tags", default="")
    note.add_argument("--prepare-only", action="store_true", help="仅填写不提交发布")
    note.add_argument("--proxy", default=None, help="代理地址；不传时直连")
    note.add_argument("--result", type=Path)
    add_runtime_flags(note)

    article = actions.add_parser("upload-article", help="向今日头条发布长文章")
    article.add_argument("--account", required=True)
    article.add_argument("--title", required=True)
    article.add_argument("--content-file", required=True, type=existing_file_path)
    article.add_argument("--theme", choices=ARTICLE_THEMES, default="default")
    article.add_argument("--cover", type=existing_file_path)
    article.add_argument("--prepare-only", action="store_true", help="仅填写不提交发布")
    article.add_argument("--proxy", default=None, help="代理地址；不传时直连")
    article.add_argument("--result", type=Path)
    add_runtime_flags(article)


async def run(args):
    account_file = resolve_account_file("toutiao", args.account)
    if args.action == "login":
        result = await toutiao_setup(
            account_file, handle=True, proxy=args.proxy, headless=args.headless, return_detail=True
        )
        if not result.get("success"):
            raise RuntimeError(result.get("message", "Toutiao login failed"))
        print(f"Toutiao login flow completed: {result['account_file']}")
        return 0
    if args.action == "check":
        ok = await toutiao_cookie_auth(account_file, proxy=args.proxy)
        print("valid" if ok else "invalid")
        return 0 if ok else 1
    if args.action == "upload-video":
        uploader = ToutiaoUploader(
            account_file,
            title=args.title,
            description=args.desc,
            tags=parse_tags(args.tags),
            video_file=args.file,
            thumbnail=args.thumbnail,
            publish_date=args.schedule or 0,
            prepare_only=args.prepare_only,
            proxy=args.proxy,
            headless=args.headless,
            result_file=args.result,
        )
        print(json.dumps(await uploader.upload_video(), ensure_ascii=False, indent=2))
        return 0
    if args.action == "upload-note":
        uploader = ToutiaoUploader(
            account_file,
            title=args.title,
            description=args.note,
            tags=parse_tags(args.tags),
            image_files=parse_image_files(args.images),
            prepare_only=args.prepare_only,
            proxy=args.proxy,
            headless=args.headless,
            result_file=args.result,
        )
        print(json.dumps(await uploader.upload_note(), ensure_ascii=False, indent=2))
        return 0
    if args.action == "upload-article":
        uploader = ToutiaoUploader(
            account_file,
            title=args.title,
            content_file=args.content_file,
            theme=args.theme,
            thumbnail=args.cover,
            prepare_only=args.prepare_only,
            proxy=args.proxy,
            headless=args.headless,
            result_file=args.result,
        )
        print(json.dumps(await uploader.upload_article(), ensure_ascii=False, indent=2))
        return 0
    raise RuntimeError(f"Unsupported Toutiao action: {args.action}")
