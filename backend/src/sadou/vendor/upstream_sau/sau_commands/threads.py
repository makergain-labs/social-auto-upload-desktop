"""Threads 的命令参数与执行逻辑（支持官方 Threads API 与浏览器双模式）。"""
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
from uploader.meta_uploader.threads_uploader.api import (
    has_threads_api_credentials,
    load_threads_credentials,
    resolve_public_media_url,
    resolve_threads_api_creds_path,
    threads_api_check_auth,
    threads_api_publish,
)
from uploader.meta_uploader.threads_uploader.main import (
    THREADS_PROXY,
    ThreadsUploader,
    threads_cookie_auth,
    threads_setup,
)


def register(platform_parsers):
    """声明 Threads 命令、参数及合法选项。"""
    parser = platform_parsers.add_parser("threads", help="Threads operations (official API + browser)")
    actions = parser.add_subparsers(dest="action", required=True)

    for action_name in ("login", "check"):
        action_parser = actions.add_parser(action_name, help=f"Threads {action_name}")
        action_parser.add_argument("--account", required=True)
        action_parser.add_argument("--proxy", default=THREADS_PROXY, help="代理地址；不传时直连")
        action_parser.add_argument(
            "--mode",
            default="auto",
            choices=["auto", "api", "browser"],
            help="Auth mode: auto (prefer official API), api, or browser",
        )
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
    upload_video.add_argument("--mode", default="auto", choices=["auto", "api", "browser"])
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
    upload_note.add_argument("--mode", default="auto", choices=["auto", "api", "browser"])
    upload_note.add_argument("--result", type=Path)
    add_runtime_flags(upload_note)
    upload_note.set_defaults(headless=False)


def _should_use_api(account_file: Path, mode: str) -> bool:
    clean_mode = (mode or "auto").strip().lower()
    if clean_mode == "browser":
        return False
    creds_path = resolve_threads_api_creds_path(account_file)
    has_api = has_threads_api_credentials(creds_path)
    if clean_mode == "api":
        if not has_api:
            raise RuntimeError(
                f"尚未配置 Threads 官方 API 凭据：{creds_path}。请在「账号管理」填写 Long-Lived Access Token。"
            )
        return True
    return has_api


async def run(args):
    account_file = resolve_account_file("threads", args.account)
    mode = getattr(args, "mode", "auto")
    if args.action == "login":
        result = await threads_setup(
            account_file, handle=True, proxy=args.proxy, headless=args.headless, return_detail=True
        )
        if not result.get("success"):
            raise RuntimeError(result.get("message", "Threads login failed"))
        print(f"Threads login flow completed: {result['account_file']}")
        return 0
    if args.action == "check":
        if _should_use_api(account_file, mode):
            creds_path = resolve_threads_api_creds_path(account_file)
            info = threads_api_check_auth(creds_path, proxy=args.proxy)
            label = f"@{info['username']}" if info.get("username") else info.get("user_id") or "ok"
            print(f"valid (api, {label})")
            return 0
        ok = await threads_cookie_auth(account_file, proxy=args.proxy)
        print("valid" if ok else "invalid")
        return 0 if ok else 1
    if args.action in {"upload-video", "upload-note"}:
        if _should_use_api(account_file, mode):
            creds_path = resolve_threads_api_creds_path(account_file)
            creds = load_threads_credentials(creds_path)
            if args.action == "upload-video":
                pub_video_url = resolve_public_media_url(args.file, creds)
                if pub_video_url:
                    res = threads_api_publish(
                        creds_path,
                        title=args.title,
                        description=args.desc,
                        tags=parse_tags(args.tags),
                        video_url=pub_video_url,
                        proxy=args.proxy,
                        result_file=args.result,
                        stop_before_commit=bool(getattr(args, "stop_before_commit", False)),
                        preflight_dir=getattr(args, "preflight_dir", None),
                    )
                    print(json.dumps(res, ensure_ascii=False, indent=2))
                    return 0
            else:
                img_files = parse_image_files(args.images)
                pub_img_urls = [resolve_public_media_url(p, creds) for p in img_files]
                if pub_img_urls and all(pub_img_urls):
                    res = threads_api_publish(
                        creds_path,
                        title=args.title,
                        description=args.note,
                        tags=parse_tags(args.tags),
                        image_urls=[u for u in pub_img_urls if u],
                        proxy=args.proxy,
                        result_file=args.result,
                        stop_before_commit=bool(getattr(args, "stop_before_commit", False)),
                        preflight_dir=getattr(args, "preflight_dir", None),
                    )
                    print(json.dumps(res, ensure_ascii=False, indent=2))
                    return 0

            if mode == "api":
                raise RuntimeError(
                    "Threads 官方 API 上传本地视频/图片需要公网 HTTPS URL（请在账号 API 设置中配置 media_base_url 或传入 SAU_THREADS_MEDIA_URL）。"
                )
            if account_file.is_file():
                print(
                    "[Threads 双模式] 本地媒体未配置公网 HTTPS 地址（media_base_url），自动回退至已保存的浏览器登录态上传。"
                )
            else:
                raise RuntimeError(
                    "Threads 官方 API 不支持直接上传本地文件，需在 API 设置中填写公网 HTTPS 媒体前缀（media_base_url），或补充一次「浏览器登录」作为本地视频/图文备用通道。"
                )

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
