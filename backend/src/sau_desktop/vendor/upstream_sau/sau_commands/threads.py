"""Threads 的命令参数与执行逻辑。"""
from __future__ import annotations

import json
from pathlib import Path

from sau_commands.arguments import (
    add_runtime_flags,
    existing_file_path,
    parse_image_files,
    parse_tags,
    resolve_account_file,
)
from uploader.meta_uploader.threads_uploader.main import (
    THREADS_PROXY,
    ThreadsUploader,
    threads_cookie_auth,
    threads_setup,
)


def register(platform_parsers):
    """声明 Threads 命令、参数及合法选项。"""
    parser = platform_parsers.add_parser("threads", help="Threads independent web operations")
    actions = parser.add_subparsers(dest="action", required=True)

    for action_name in ("login", "check"):
        action_parser = actions.add_parser(action_name, help=f"Threads {action_name}")
        action_parser.add_argument("--account", required=True)
        action_parser.add_argument("--proxy", default=THREADS_PROXY, help="代理地址；不传时直连")
        if action_name == "login":
            add_runtime_flags(action_parser)
            action_parser.set_defaults(headless=False)

    upload_video = actions.add_parser("upload-video", help="向 Threads 发布视频")
    upload_video.add_argument("--account", required=True)
    upload_video.add_argument("--file", required=True, type=existing_file_path)
    upload_video.add_argument("--title", required=True)
    upload_video.add_argument("--desc", default="")
    upload_video.add_argument("--tags", default="")
    upload_video.add_argument("--proxy", default=THREADS_PROXY, help="代理地址；不传时直连")
    upload_video.add_argument("--result", type=Path)
    add_runtime_flags(upload_video)
    upload_video.set_defaults(headless=False)

    upload_note = actions.add_parser("upload-note", help="向 Threads 发布图文")
    upload_note.add_argument("--account", required=True)
    upload_note.add_argument("--images", required=True, nargs="+", type=existing_file_path)
    upload_note.add_argument("--title", required=True)
    upload_note.add_argument("--note", default="")
    upload_note.add_argument("--tags", default="")
    upload_note.add_argument("--proxy", default=THREADS_PROXY, help="代理地址；不传时直连")
    upload_note.add_argument("--result", type=Path)
    add_runtime_flags(upload_note)
    upload_note.set_defaults(headless=False)


async def run(args):
    account_file = resolve_account_file("threads", args.account)
    if args.action == "login":
        result = await threads_setup(
            account_file, handle=True, proxy=args.proxy, headless=args.headless, return_detail=True
        )
        if not result.get("success"):
            raise RuntimeError(result.get("message", "Threads login failed"))
        print(f"Threads login flow completed: {result['account_file']}")
        return 0
    if args.action == "check":
        ok = await threads_cookie_auth(account_file, proxy=args.proxy)
        print("valid" if ok else "invalid")
        return 0 if ok else 1
    if args.action in {"upload-video", "upload-note"}:
        uploader = ThreadsUploader(
            account_file,
            title=args.title,
            description=args.desc if args.action == "upload-video" else args.note,
            tags=parse_tags(args.tags),
            video_file=args.file if args.action == "upload-video" else None,
            image_files=parse_image_files(args.images) if args.action == "upload-note" else None,
            proxy=args.proxy,
            headless=args.headless,
            result_file=args.result,
        )
        result = await uploader.upload()
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    raise RuntimeError(f"Unsupported Threads action: {args.action}")
