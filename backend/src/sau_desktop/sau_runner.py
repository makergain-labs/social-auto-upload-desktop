"""Short-lived subprocess executor implementing the JSON Lines protocol.

Reads a single JSON RunnerRequest from stdin and emits strictly one JSON event
per line on stdout. Diagnostics are written exclusively to stderr.
"""

from __future__ import annotations

import hashlib
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import TextIO

from sau_desktop.browser import ProfileLockError, acquire_profile_lock
from sau_desktop.protocol import (
    RunnerEvent,
    RunnerRequest,
    make_commit_point_event,
    make_error_event,
    make_log_event,
    make_progress_event,
    make_receipt_event,
    make_waiting_human_event,
)

PLATFORM_LOGIN_URLS: dict[str, str] = {
    "douyin": "https://creator.douyin.com/",
    "bilibili": "https://passport.bilibili.com/login",
    "xiaohongshu": "https://creator.xiaohongshu.com/login",
    "tencent": "https://channels.weixin.qq.com/",
    "kuaishou": "https://cp.kuaishou.com/",
    "baijiahao": "https://baijiahao.baidu.com/",
    "toutiao": "https://mp.toutiao.com/",
    "wechat": "https://mp.weixin.qq.com/",
    "weibo": "https://weibo.com/login.php",
    "tiktok": "https://www.tiktok.com/login",
    "youtube": "https://accounts.google.com/",
    "instagram": "https://www.instagram.com/accounts/login/",
    "x": "https://x.com/i/flow/login",
    "threads": "https://www.threads.net/login",
}


def _emit(event: RunnerEvent, stream: TextIO | None = None) -> None:
    target = sys.stdout if stream is None else stream
    target.write(event.to_jsonl() + "\n")
    target.flush()


def _dry_run_work_id(req: RunnerRequest) -> str:
    seed = f"{req.job_id}:{req.platform}:{req.content_type}:{req.title}:{req.video_path or ''}:{len(req.media_paths)}:{len(req.content_body)}"
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:10]
    return f"dryrun_{req.platform}_{digest}"


def _run_dry_publish(req: RunnerRequest) -> int:
    profile = Path(req.profile_dir)
    if not profile.exists():
        _emit(make_error_event("user_input", f"Profile directory does not exist: {profile}"))
        return 1

    ct_label = {"video": "视频", "image_note": "图文", "article": "文章"}.get(
        req.content_type, req.content_type
    )
    if req.content_type == "video" and req.video_path:
        video = Path(req.video_path)
        if not video.exists():
            _emit(make_error_event("user_input", f"Video file not found: {video}"))
            return 1
    elif req.content_type == "image_note":
        for img_path in req.media_paths:
            if not Path(img_path).exists():
                _emit(make_error_event("user_input", f"Image file not found: {img_path}"))
                return 1
    elif req.content_type == "article" and not req.content_body.strip():
        _emit(make_error_event("user_input", "Article content body is empty"))
        return 1

    _emit(make_log_event(f"[dry_run] 初始化 {req.platform} {ct_label}任务：{req.title or '(无标题)'}"))
    if req.content_type == "image_note":
        _emit(make_log_event(f"[dry_run] 图文素材共 {len(req.media_paths)} 张图片"))
    elif req.content_type == "article":
        _emit(
            make_log_event(
                f"[dry_run] 文章主题 {req.article_theme} · 正文 {len(req.content_body)} 字符"
            )
        )
    _emit(make_progress_event(10, "preparing"))
    time.sleep(0.02)

    _emit(make_log_event(f"[dry_run] 使用隔离 Profile：{profile}"))
    _emit(make_progress_event(45, "uploading"))
    time.sleep(0.02)

    if req.ai_declaration:
        _emit(make_log_event("[dry_run] 已启用 AI 生成内容声明"))
    _emit(make_progress_event(80, "filling_metadata"))
    time.sleep(0.02)

    _emit(make_commit_point_event("[dry_run] 模拟即将点击发布按钮"))
    _emit(make_progress_event(100, "verifying"))
    work_id = _dry_run_work_id(req)
    _emit(
        make_receipt_event(
            status="success",
            work_id=work_id,
            work_url=f"https://dry-run.sau-desktop.local/{req.platform}/{work_id}",
            message=f"[dry_run] {ct_label}模拟投稿成功，未向平台发送真实请求",
        )
    )
    return 0


def _run_check_account(req: RunnerRequest) -> int:
    profile = Path(req.profile_dir)
    state_file = profile / "storage_state.json"
    _emit(make_log_event(f"被动检测账号登录态：{profile}"))
    if not state_file.is_file() or state_file.stat().st_size == 0:
        _emit(
            make_error_event(
                "auth_required",
                "未发现有效的登录态文件 (storage_state.json)，请手动扫码登录",
                retryable=False,
            )
        )
        return 1

    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        has_cookies = bool(data.get("cookies")) if isinstance(data, dict) else False
    except (OSError, ValueError):
        _emit(make_error_event("auth_required", "登录态文件损坏，请重新扫码登录"))
        return 1

    if not has_cookies:
        _emit(make_error_event("auth_required", "登录态中不含有效 Cookie，请重新扫码登录"))
        return 1

    mtime = datetime.fromtimestamp(state_file.stat().st_mtime, tz=timezone.utc).isoformat()
    _emit(
        make_receipt_event(
            status="success",
            message=f"本地登录态存在（最后更新：{mtime}）",
        )
    )
    return 0


def _run_live_login(req: RunnerRequest) -> int:
    login_url = PLATFORM_LOGIN_URLS.get(req.platform.lower())
    if not login_url:
        _emit(make_error_event("user_input", f"不支持的平台：{req.platform}"))
        return 1
    if not req.chrome_executable:
        _emit(make_error_event("user_input", "未检测到本机 Chrome/Edge/Brave，请先安装浏览器"))
        return 1

    try:
        from patchright.sync_api import sync_playwright
    except ImportError:
        _emit(
            make_error_event(
                "engine_bug",
                "当前环境未安装 patchright 驱动，无法打开扫码浏览器；请使用完整安装包或安装可选依赖。",
                retryable=False,
            )
        )
        return 1

    profile = Path(req.profile_dir)
    profile.mkdir(parents=True, exist_ok=True)
    _emit(make_log_event(f"正在打开 {req.platform} 登录页：{login_url}"))
    _emit(make_waiting_human_event("qr_login", "请在弹出的独立浏览器窗口中完成扫码登录"))

    try:
        lock_ctx = acquire_profile_lock(profile)
        lock_ctx.__enter__()
    except ProfileLockError as exc:
        _emit(make_error_event("platform_risk", f"该账号浏览器目录正被占用，请关闭重复窗口后重试：{exc}"))
        return 1

    try:
        with sync_playwright() as p:
            from sau_desktop.policies import playwright_proxy_config

            launch_kwargs = {
                "user_data_dir": str(profile),
                "executable_path": req.chrome_executable,
                "headless": False,
            }
            proxy_cfg = playwright_proxy_config(req.proxy_url)
            if proxy_cfg is not None:
                launch_kwargs["proxy"] = proxy_cfg
            context = p.chromium.launch_persistent_context(**launch_kwargs)
            try:
                page = context.pages[0] if context.pages else context.new_page()
                page.goto(login_url, wait_until="domcontentloaded", timeout=60_000)
                # Poll until the user closes the browser window (never page.pause() per PR #335).
                deadline = time.monotonic() + req.timeout_seconds
                while time.monotonic() < deadline:
                    if not context.pages:
                        break
                    time.sleep(1.0)
                state_path = profile / "storage_state.json"
                context.storage_state(path=str(state_path))
                if state_path.exists():
                    import os

                    if os.name != "nt":
                        os.chmod(state_path, 0o600)
                _emit(make_receipt_event(status="success", message="登录态已保存至本机 0700 目录"))
                return 0
            finally:
                context.close()
    finally:
        lock_ctx.__exit__(None, None, None)


def _run_live_publish(req: RunnerRequest) -> int:
    if req.content_type == "video":
        if not req.video_path or not Path(req.video_path).is_file():
            _emit(make_error_event("user_input", f"视频文件不存在：{req.video_path}"))
            return 1
    elif req.content_type == "image_note":
        if not req.media_paths or any(not Path(p).is_file() for p in req.media_paths):
            _emit(make_error_event("user_input", "图文投稿缺少有效图片文件"))
            return 1
    elif req.content_type == "article":
        if not req.content_body.strip():
            _emit(make_error_event("user_input", "文章正文不能为空"))
            return 1
    if not req.chrome_executable:
        _emit(make_error_event("user_input", "未检测到本机 Chrome/Edge/Brave，请先安装浏览器"))
        return 1

    profile = Path(req.profile_dir)
    try:
        lock_ctx = acquire_profile_lock(profile)
        lock_ctx.__enter__()
    except ProfileLockError as exc:
        _emit(make_error_event("platform_risk", f"该账号浏览器目录正被占用，请稍后重试：{exc}"))
        return 1

    try:
        try:
            import social_auto_upload  # noqa: F401
            import patchright  # noqa: F401
        except ImportError:
            _emit(
                make_error_event(
                    "engine_bug",
                    "当前运行环境尚未打包上游 social-auto-upload / patchright 引擎。"
                    "可开启 dry_run 演练模式验证全链路，或在发布环境安装 patchright>=1.64.4 及上游引擎。",
                    retryable=False,
                )
            )
            return 1

        _emit(make_log_event(f"已加载上游引擎，准备发布至 {req.platform}"))
        _emit(make_progress_event(5, "initializing"))
        _emit(
            make_error_event(
                "engine_bug",
                f"平台 '{req.platform}' 的实时上传器适配器桥接尚未在此构建中启用，请先使用 dry_run 验证。",
                retryable=False,
            )
        )
        return 1
    finally:
        lock_ctx.__exit__(None, None, None)


def execute_request(req: RunnerRequest) -> int:
    """Dispatch a validated RunnerRequest to the corresponding execution handler."""
    if req.action == "check_account":
        return _run_check_account(req)
    if req.action == "login_account":
        return _run_live_login(req)
    if req.dry_run:
        return _run_dry_publish(req)
    return _run_live_publish(req)


def main() -> None:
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
        print(f"[sau_runner] fatal error: {exc}", file=sys.stderr)
        _emit(make_error_event("engine_bug", f"Runner fatal error: {exc}", retryable=False))
        raise SystemExit(1)


if __name__ == "__main__":
    main()
