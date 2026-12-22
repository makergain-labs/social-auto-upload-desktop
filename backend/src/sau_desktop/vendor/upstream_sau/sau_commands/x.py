"""X / Twitter（官方 API v2 + OAuth 2.0 PKCE）的命令参数与执行逻辑。"""
from __future__ import annotations

import json
from pathlib import Path

from sau_commands.arguments import existing_file_path, parse_image_files, parse_tags, resolve_account_file
from uploader.x_uploader.main import (
    DEFAULT_X_OAUTH2_PORT,
    _write_result,
    compose_tweet_text,
    create_tweet,
    delete_tweet,
    load_x_credentials,
    refresh_oauth2_token,
    resolve_x_auth,
    run_oauth2_pkce_login,
    upload_image,
    upload_video,
    verify_tweet,
    x_check_auth,
)
from utils.sau_events import emit_sau_event


def register(platform_parsers):
    """声明 X API v2 命令、参数及合法选项（纯 OAuth 2.0，无需浏览器参数）。"""
    parser = platform_parsers.add_parser("x", help="X / Twitter official API v2 (OAuth 2.0 PKCE)")
    actions = parser.add_subparsers(dest="action", required=True)

    login = actions.add_parser("login", help="Verify existing OAuth 2.0 token or run PKCE login")
    login.add_argument("--account", required=True)
    login.add_argument("--port", type=int, default=DEFAULT_X_OAUTH2_PORT)
    login.add_argument("--no-browser", action="store_true")
    login.add_argument("--proxy", default=None, help="代理地址；不传时直连")

    check = actions.add_parser("check", help="Check X OAuth 2.0 credentials")
    check.add_argument("--account", required=True)
    check.add_argument("--proxy", default=None, help="代理地址；不传时直连")

    video = actions.add_parser("upload-video", help="通过 X API v2 发布视频帖子")
    video.add_argument("--account", required=True)
    video.add_argument("--file", required=True, type=existing_file_path)
    video.add_argument("--title", required=True)
    video.add_argument("--desc", default="")
    video.add_argument("--tags", default="")
    video.add_argument("--proxy", default=None, help="代理地址；不传时直连")
    video.add_argument("--result", type=Path)

    note = actions.add_parser("upload-note", help="通过 X API v2 发布图文帖子")
    note.add_argument("--account", required=True)
    note.add_argument("--images", required=True, nargs="+", type=existing_file_path)
    note.add_argument("--title", required=True)
    note.add_argument("--note", default="")
    note.add_argument("--tags", default="")
    note.add_argument("--proxy", default=None, help="代理地址；不传时直连")
    note.add_argument("--result", type=Path)

    for action_name in ("verify", "delete"):
        ap = actions.add_parser(action_name, help=f"X API v2 {action_name} tweet")
        ap.add_argument("--account", required=True)
        ap.add_argument("--post-url", required=True)
        ap.add_argument("--expected-text", default="")
        ap.add_argument("--proxy", default=None, help="代理地址；不传时直连")
        ap.add_argument("--result", type=Path)


def _ensure_ready_creds(creds_path: Path, proxy: str | None) -> dict:
    creds = load_x_credentials(creds_path)
    auth = resolve_x_auth(creds)
    if auth["write_mode"] is None:
        if auth.get("oauth2_refresh_token") and auth.get("oauth2_client_id"):
            return refresh_oauth2_token(creds_path, creds, proxy=proxy)
        raise RuntimeError("尚未完成 X OAuth 2.0 授权，请在「账号管理」配置 Client ID 并完成一键授权")
    return creds


async def run(args):
    creds_path = resolve_account_file("x", args.account)
    if args.action == "login":
        creds = load_x_credentials(creds_path)
        auth = resolve_x_auth(creds)
        if auth["write_mode"] or (auth.get("oauth2_refresh_token") and auth.get("oauth2_client_id")):
            res = x_check_auth(creds_path, proxy=args.proxy)
            label = f"@{res['username']}" if res.get("username") else res.get("user_id") or "ok"
            print(f"valid (oauth2, {label})")
            return 0
        cid = str(creds.get("oauth2_client_id") or "").strip()
        if not cid:
            raise RuntimeError("尚未配置 X OAuth 2.0 Client ID，请在「账号管理」填写后授权")
        res = run_oauth2_pkce_login(
            creds_path,
            client_id=cid,
            client_secret=str(creds.get("oauth2_client_secret") or "").strip(),
            port=args.port,
            proxy=args.proxy,
            open_browser=not args.no_browser,
        )
        print(f"valid (oauth2, @{res.get('username') or 'ok'})")
        return 0
    if args.action == "check":
        res = x_check_auth(creds_path, proxy=args.proxy)
        label = f"@{res['username']}" if res.get("username") else res.get("user_id") or "ok"
        print(f"valid (oauth2, {label})")
        return 0
    if args.action == "upload-video":
        creds = _ensure_ready_creds(creds_path, args.proxy)
        emit_sau_event("progress", percent=25, phase="uploading")
        media_id = upload_video(args.file, creds, creds_path=creds_path, proxy=args.proxy)
        creds = load_x_credentials(creds_path) or creds
        emit_sau_event("progress", percent=75, phase="filling_metadata")
        text = compose_tweet_text(args.title, args.desc, parse_tags(args.tags))
        res = create_tweet(text, [media_id], creds_path, creds, proxy=args.proxy)
        _write_result(args.result, res)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.action == "upload-note":
        creds = _ensure_ready_creds(creds_path, args.proxy)
        images = parse_image_files(args.images)
        if len(images) > 4:
            raise ValueError(f"X / Twitter 图文最多支持 4 张图片（当前 {len(images)} 张），已拒绝静默丢弃")
        emit_sau_event("progress", percent=25, phase="uploading")
        media_ids = []
        for img in images:
            media_ids.append(upload_image(img, creds, creds_path=creds_path, proxy=args.proxy))
            creds = load_x_credentials(creds_path) or creds
        emit_sau_event("progress", percent=75, phase="filling_metadata")
        text = compose_tweet_text(args.title, args.note, parse_tags(args.tags))
        res = create_tweet(text, media_ids, creds_path, creds, proxy=args.proxy)
        _write_result(args.result, res)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.action == "verify":
        res = verify_tweet(args.post_url, creds_path, proxy=args.proxy, result_file=args.result)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    if args.action == "delete":
        res = delete_tweet(args.post_url, creds_path, proxy=args.proxy, result_file=args.result)
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    raise RuntimeError(f"Unsupported X action: {args.action}")
