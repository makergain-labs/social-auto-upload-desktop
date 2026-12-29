"""Real NativeApiAdapter executing pure-HTTP official API platforms (X, YouTube, Threads)."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

from sadou.adapters._engine_loader import load_engine_module
from sadou.adapters.base import EngineAdapter, EventCallback, RunnerResult
from sadou.platforms import native_api_platforms
from sadou.protocol import (
    RunnerEvent,
    RunnerRequest,
    make_commit_point_event,
    make_error_event,
    make_log_event,
    make_progress_event,
    make_receipt_event,
    make_waiting_human_event,
)
from sadou.risk_signals import detect_risk_signal
from sadou.runner.events import _chmod_private
from sadou.upstream_bridge import parse_result_json

_NATIVE_SUPPORTED_ACTIONS: dict[str, frozenset[str]] = {
    "x": frozenset({"check_account", "publish_video", "publish_note", "verify_work", "delete_work"}),
    "youtube": frozenset({"check_account", "publish_video"}),
    "threads": frozenset({"check_account", "publish_video", "publish_note"}),
    "bilibili": frozenset({"check_account", "publish_video"}),
}


def _classify_api_error(exc: Exception) -> tuple[str, str]:
    msg = str(exc).strip() or f"{type(exc).__name__}"
    low = msg.lower()
    if detect_risk_signal(msg) is not None:
        return "platform_risk", msg
    if any(k in low for k in ("401", "403", "unauthorized", "forbidden", "token", "oauth", "授权", "凭据", "expired", "invalid_grant")):
        return "auth_required", msg
    if any(k in low for k in ("429", "rate limit", "too many requests", "quota", "限流", "配额")):
        return "platform_risk", msg
    if isinstance(exc, (ValueError, FileNotFoundError)) or any(k in low for k in ("不存在", "不能为空", "最多支持", "无效")):
        return "user_input", msg
    if any(k in low for k in ("timeout", "timed out", "connection", "network", "dns", "ssl", "eof", "502", "503", "504", "网络", "超时")):
        return "network", msg
    return "engine_bug", msg


class _ConfirmAborted(RuntimeError):
    """用户没有点“确认发布”，内容没有发出去。"""

    def __init__(self, message: str, *, cancelled: bool = False) -> None:
        super().__init__(message)
        self.cancelled = cancelled


def _wait_for_app_confirm(request: RunnerRequest, cancel_event: asyncio.Event | None) -> None:
    deadline = time.monotonic() + request.manual_wait_seconds
    path = Path(request.control_path) if request.control_path else None
    while time.monotonic() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            raise _ConfirmAborted("任务已取消", cancelled=True)
        if path is not None:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = None
            if isinstance(data, dict) and data.get("confirm") is True:
                return
        time.sleep(0.2)
    raise _ConfirmAborted("等了很久没有点「确认发布」，这条没有发出去。想发的话点「重试」")


def _write_result_json(result_path: Path | None, payload: dict[str, Any]) -> None:
    if result_path is None:
        return
    try:
        result_path.parent.mkdir(parents=True, exist_ok=True)
        result_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        _chmod_private(result_path)
    except OSError:
        pass


class NativeApiAdapter(EngineAdapter):
    """Zero-browser HTTP API adapter for X API v2, YouTube Data API v3, and Threads API."""

    name = "native_api"
    supported_platforms = native_api_platforms()

    def can_handle(self, request: RunnerRequest) -> bool:
        """Return True when this request should execute natively via HTTP API instead of Playwright."""
        if request.dry_run:
            return False
        plat = (request.platform or "").strip().lower()
        if plat not in self.supported_platforms:
            return False
        allowed_actions = _NATIVE_SUPPORTED_ACTIONS.get(plat, frozenset())
        if request.action not in allowed_actions:
            return False

        profile = Path(request.profile_dir).expanduser()
        if plat == "x":
            return True
        if plat == "bilibili":
            return True
        if plat == "youtube":
            creds_file = profile / "youtube_api_credentials.json"
            return creds_file.is_file() and self._has_valid_json_token(
                creds_file, ("access_token", "refresh_token")
            )
        if plat == "threads":
            creds_file = profile / "threads_api_credentials.json"
            if not creds_file.is_file() or not self._has_valid_json_token(creds_file, ("access_token",)):
                return False
            if request.action == "check_account":
                return True
            # Threads official API requires public HTTPS URLs (media_base_url).
            # If absent, let browser fallback (SauAdapter) handle local uploads.
            try:
                data = json.loads(creds_file.read_text(encoding="utf-8"))
                return bool(isinstance(data, dict) and str(data.get("media_base_url") or "").strip())
            except (OSError, ValueError):
                return False
        return False

    @staticmethod
    def _has_valid_json_token(path: Path, keys: tuple[str, ...]) -> bool:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return False
            return any(bool(str(data.get(k) or "").strip()) for k in keys)
        except (OSError, ValueError):
            return False

    async def run(
        self,
        request: RunnerRequest,
        on_event: EventCallback,
        *,
        cancel_event: asyncio.Event | None = None,
    ) -> RunnerResult:
        loop = asyncio.get_running_loop()
        event_queue: asyncio.Queue[RunnerEvent | None] = asyncio.Queue()

        def emit_sync(evt: RunnerEvent) -> None:
            if evt.event == "commit_point" and request.commit_mode == "manual":
                # 没有网页可点的平台：素材先传好，停在提交前，等用户在撒豆里点“确认发布”
                emit_sync(
                    make_waiting_human_event(
                        "confirm_publish_app",
                        "内容准备好了。请在撒豆里看一遍，再点「确认发布」",
                    )
                )
                _wait_for_app_confirm(request, cancel_event)
            loop.call_soon_threadsafe(event_queue.put_nowait, evt)

        saw_receipt = False
        saw_error = False
        saw_commit_point = False
        cancelled = False

        async def _drain_events() -> None:
            nonlocal saw_receipt, saw_error, saw_commit_point
            while True:
                evt = await event_queue.get()
                if evt is None:
                    break
                if evt.event == "commit_point":
                    saw_commit_point = True
                elif evt.event == "receipt":
                    saw_receipt = True
                elif evt.event == "error":
                    saw_error = True
                await on_event(evt)

        drain_task = asyncio.create_task(_drain_events())

        def _worker() -> int:
            nonlocal cancelled
            try:
                if cancel_event is not None and cancel_event.is_set():
                    cancelled = True
                    emit_sync(make_error_event("user_input", "任务已取消", retryable=False))
                    return 130
                plat = (request.platform or "").strip().lower()
                emit_sync(make_log_event(f"[NativeApiAdapter] 通过官方 API 执行 {plat} / {request.action}"))
                emit_sync(make_progress_event(10, "checking_auth"))
                if plat == "x":
                    return self._run_x(request, emit_sync, cancel_event)
                if plat == "youtube":
                    return self._run_youtube(request, emit_sync, cancel_event)
                if plat == "threads":
                    return self._run_threads(request, emit_sync, cancel_event)
                if plat == "bilibili":
                    return self._run_bilibili(request, emit_sync, cancel_event)
                emit_sync(make_error_event("engine_bug", f"Unsupported native API platform: {plat}", retryable=False))
                return 1
            except _ConfirmAborted as exc:
                cancelled = exc.cancelled
                emit_sync(make_error_event("user_input", str(exc), retryable=False))
                return 130 if exc.cancelled else 1
            except Exception as exc:
                code, msg = _classify_api_error(exc)
                emit_sync(make_log_event(f"[NativeApiAdapter] API 调用异常 ({code}): {msg}", level="error"))
                emit_sync(make_error_event(code, msg, retryable=False))
                return 1
            finally:
                loop.call_soon_threadsafe(event_queue.put_nowait, None)

        try:
            exit_code = await asyncio.to_thread(_worker)
            await drain_task
        except BaseException:
            if not drain_task.done():
                drain_task.cancel()
            raise

        return RunnerResult(
            exit_code=exit_code,
            saw_receipt=saw_receipt,
            saw_error=saw_error,
            saw_commit_point=saw_commit_point,
            cancelled=cancelled,
        )

    def _run_x(self, req: RunnerRequest, emit, cancel_event: asyncio.Event | None) -> int:
        x_mod = load_engine_module("uploader.x_uploader.main")
        creds_path = Path(req.profile_dir).expanduser() / "x_credentials.json"
        proxy = req.proxy_url
        result_path = Path(req.result_json_path) if req.result_json_path else None

        if req.action == "check_account":
            res = x_mod.x_check_auth(creds_path, proxy=proxy)
            label = f"@{res['username']}" if res.get("username") else res.get("user_id") or "ok"
            emit(make_receipt_event(status="success", message=f"X OAuth 2.0 校验通过（{label}）"))
            return 0

        if req.action == "verify_work":
            res = x_mod.verify_tweet(req.work_url or "", creds_path, proxy=proxy, result_file=result_path)
            _write_result_json(result_path, res)
            emit(make_receipt_event(status="success", work_id=res.get("content_id") or req.work_id, work_url=res.get("url") or req.work_url, message="X 帖子核验完成"))
            return 0

        if req.action == "delete_work":
            res = x_mod.delete_tweet(req.work_url or "", creds_path, proxy=proxy, result_file=result_path)
            _write_result_json(result_path, res)
            emit(make_receipt_event(status="success", work_id=req.work_id, work_url=req.work_url, message="X 帖子已删除"))
            return 0

        creds = x_mod.load_x_credentials(creds_path)
        auth = x_mod.resolve_x_auth(creds)
        if auth["write_mode"] is None:
            if auth.get("oauth2_refresh_token") and auth.get("oauth2_client_id"):
                creds = x_mod.refresh_oauth2_token(creds_path, creds, proxy=proxy)
            else:
                emit(make_error_event("auth_required", "尚未完成 X OAuth 2.0 授权，请在「账号管理」配置 Client ID 并完成一键授权"))
                return 1

        media_ids: list[str] = []
        emit(make_progress_event(25, "uploading"))
        if req.action == "publish_video":
            if not req.video_path or not Path(req.video_path).is_file():
                emit(make_error_event("user_input", f"视频文件不存在：{req.video_path}"))
                return 1
            media_ids.append(x_mod.upload_video(Path(req.video_path), creds, creds_path=creds_path, proxy=proxy))
        elif req.action == "publish_note":
            images = [Path(p) for p in req.media_paths]
            if not images:
                emit(make_error_event("user_input", "图文发布至少需要 1 张图片"))
                return 1
            if len(images) > 4:
                emit(make_error_event("user_input", f"X / Twitter 图文最多支持 4 张图片（当前 {len(images)} 张），已拒绝静默丢弃"))
                return 1
            for img in images:
                if cancel_event is not None and cancel_event.is_set():
                    emit(make_error_event("user_input", "任务已取消"))
                    return 130
                media_ids.append(x_mod.upload_image(img, creds, creds_path=creds_path, proxy=proxy))
                creds = x_mod.load_x_credentials(creds_path) or creds

        if cancel_event is not None and cancel_event.is_set():
            emit(make_error_event("user_input", "任务已取消"))
            return 130

        creds = x_mod.load_x_credentials(creds_path) or creds
        emit(make_progress_event(75, "filling_metadata"))
        text = x_mod.compose_tweet_text(req.title, req.description, list(req.tags or []))
        emit(make_commit_point_event("即将通过 X API v2 创建帖子"))
        res = x_mod.create_tweet(text, media_ids, creds_path, creds, proxy=proxy)
        _write_result_json(result_path, res)
        wid, wurl = parse_result_json(result_path) if result_path else (None, None)
        emit(make_progress_event(100, "verifying"))
        emit(
            make_receipt_event(
                status="success",
                work_id=wid or str(res.get("tweet_id") or res.get("content_id") or "") or None,
                work_url=wurl or res.get("url") or res.get("post_url"),
                message="X API v2 发布成功",
            )
        )
        return 0

    def _run_youtube(self, req: RunnerRequest, emit, cancel_event: asyncio.Event | None) -> int:
        yt_mod = load_engine_module("uploader.youtube_uploader.api")
        creds_path = Path(req.profile_dir).expanduser() / "youtube_api_credentials.json"
        proxy = req.proxy_url
        result_path = Path(req.result_json_path) if req.result_json_path else None

        if req.action == "check_account":
            info = yt_mod.youtube_api_check_auth(creds_path, proxy=proxy)
            label = info.get("channel_title") or info.get("channel_id") or "ok"
            emit(make_receipt_event(status="success", message=f"YouTube API v3 校验通过（{label}）"))
            return 0

        if not req.video_path or not Path(req.video_path).is_file():
            emit(make_error_event("user_input", f"视频文件不存在：{req.video_path}"))
            return 1
        if cancel_event is not None and cancel_event.is_set():
            emit(make_error_event("user_input", "任务已取消"))
            return 130

        is_platform_sched = req.publish_mode == "scheduled" and req.schedule_strategy == "platform"
        if is_platform_sched and not req.scheduled_at:
            emit(
                make_error_event(
                    "user_input",
                    "YouTube 平台定时发布缺少有效的 scheduled_at，已拒绝立即发布",
                )
            )
            return 1

        emit(make_progress_event(25, "uploading"))
        emit(
            make_commit_point_event(
                "即将通过 YouTube Data API v3 提交定时视频"
                if is_platform_sched
                else "即将通过 YouTube Data API v3 提交视频"
            )
        )
        res = yt_mod.youtube_api_upload_video(
            creds_path,
            video_file=Path(req.video_path),
            title=req.title,
            description=req.description,
            tags=list(req.tags or []),
            thumbnail_file=Path(req.cover_path) if req.cover_path and Path(req.cover_path).is_file() else None,
            visibility="public",
            schedule=req.scheduled_at if is_platform_sched else None,
            proxy=proxy,
            result_file=result_path,
        )
        _write_result_json(result_path, res)
        emit(make_progress_event(100, "verifying"))
        emit(
            make_receipt_event(
                status="success",
                work_id=str(res.get("video_id") or res.get("content_id") or "") or None,
                work_url=res.get("url") or res.get("video_url"),
                message="YouTube Data API v3 定时发布已排期" if is_platform_sched else "YouTube Data API v3 发布成功",
            )
        )
        return 0

    def _run_threads(self, req: RunnerRequest, emit, cancel_event: asyncio.Event | None) -> int:
        th_mod = load_engine_module("uploader.meta_uploader.threads_uploader.api")
        creds_path = Path(req.profile_dir).expanduser() / "threads_api_credentials.json"
        proxy = req.proxy_url
        result_path = Path(req.result_json_path) if req.result_json_path else None

        if req.action == "check_account":
            info = th_mod.threads_api_check_auth(creds_path, proxy=proxy)
            label = f"@{info['username']}" if info.get("username") else info.get("user_id") or "ok"
            emit(make_receipt_event(status="success", message=f"Threads 官方 API 校验通过（{label}）"))
            return 0

        creds = th_mod.load_threads_credentials(creds_path)
        if cancel_event is not None and cancel_event.is_set():
            emit(make_error_event("user_input", "任务已取消"))
            return 130

        emit(make_progress_event(30, "uploading"))
        if req.action == "publish_video":
            pub_url = th_mod.resolve_public_media_url(Path(req.video_path or ""), creds)
            if not pub_url:
                emit(make_error_event("user_input", "Threads 官方 API 上传需要公网 HTTPS 视频地址（media_base_url）"))
                return 1
            emit(make_commit_point_event("即将通过 Threads 官方 API 发布视频"))
            res = th_mod.threads_api_publish(
                creds_path,
                title=req.title,
                description=req.description,
                tags=list(req.tags or []),
                video_url=pub_url,
                proxy=proxy,
                result_file=result_path,
            )
        else:
            pub_urls = [th_mod.resolve_public_media_url(Path(p), creds) for p in req.media_paths]
            if not pub_urls or not all(pub_urls):
                emit(make_error_event("user_input", "Threads 官方 API 上传需要公网 HTTPS 图片地址（media_base_url）"))
                return 1
            emit(make_commit_point_event("即将通过 Threads 官方 API 发布图文"))
            res = th_mod.threads_api_publish(
                creds_path,
                title=req.title,
                description=req.description,
                tags=list(req.tags or []),
                image_urls=[u for u in pub_urls if u],
                proxy=proxy,
                result_file=result_path,
            )
        _write_result_json(result_path, res)
        emit(make_progress_event(100, "verifying"))
        emit(
            make_receipt_event(
                status="success",
                work_id=str(res.get("content_id") or res.get("id") or "") or None,
                work_url=res.get("url") or res.get("permalink"),
                message="Threads 官方 API 发布成功",
            )
        )
        return 0

    def _run_bilibili(self, req: RunnerRequest, emit, cancel_event: asyncio.Event | None) -> int:
        from datetime import datetime

        from sadou.upstream_bridge import resolve_bilibili_tid

        bili_mod = load_engine_module("uploader.bilibili_uploader.native_client")
        profile = Path(req.profile_dir).expanduser()
        creds_path = profile / "biliup_cookies.json"
        if not creds_path.is_file():
            legacy = profile / "cookies.json"
            if legacy.is_file():
                creds_path = legacy
        proxy = req.proxy_url
        result_path = Path(req.result_json_path) if req.result_json_path else None

        if req.action == "check_account":
            res = bili_mod.bilibili_check_auth(creds_path, proxy=proxy, timeout=15.0)
            if res.get("valid"):
                try:
                    id_mod = load_engine_module("utils.account_identity")
                    id_mod.fetch_and_write_bilibili_identity(creds_path, proxy_url=proxy)
                except Exception:
                    pass
                uname = str(res.get("uname") or res.get("mid") or "ok").strip()
                suffix = "（已自动续期）" if res.get("refreshed") else ""
                emit(make_receipt_event(status="success", message=f"B 站在线登录态校验通过（{uname}）{suffix}"))
                return 0
            err_code = "network" if res.get("network_error") else "auth_required"
            emit(make_error_event(err_code, str(res.get("reason") or "B 站登录态已失效，请重新扫码登录")))
            return 1

        if not req.video_path or not Path(req.video_path).is_file():
            emit(make_error_event("user_input", f"视频文件不存在：{req.video_path}"))
            return 1
        if cancel_event is not None and cancel_event.is_set():
            emit(make_error_event("user_input", "任务已取消"))
            return 130

        tid = resolve_bilibili_tid(req.category)
        publish_date: datetime | None = None
        if req.schedule_strategy == "platform" and req.scheduled_at:
            try:
                publish_date = datetime.fromisoformat(str(req.scheduled_at).replace("Z", "+00:00"))
            except ValueError as exc:
                emit(make_error_event("user_input", f"定时发布时间格式无效：{req.scheduled_at} ({exc})"))
                return 1

        thumb = Path(req.cover_path) if req.cover_path and Path(req.cover_path).is_file() else None
        res = bili_mod.bilibili_publish_video(
            creds_path,
            video_file=Path(req.video_path),
            title=req.title,
            description=req.description,
            tid=tid,
            tags=list(req.tags or []),
            thumbnail_file=thumb,
            publish_date=publish_date,
            repost_source=(req.repost_source or "").strip() or None,
            proxy=proxy,
            result_file=result_path,
            on_progress=lambda pct, phase, msg="": emit(make_progress_event(pct, phase, msg)),
            on_commit_point=lambda: emit(make_commit_point_event("即将通过 B 站原生接口提交视频投稿")),
            cancel_check=lambda: bool(cancel_event is not None and cancel_event.is_set()),
        )
        _write_result_json(result_path, res)
        emit(make_progress_event(100, "verifying"))
        msg = "B 站预检完成（未提交）" if res.get("status") == "preflight_ready" else "B 站原生接口投稿成功"
        emit(
            make_receipt_event(
                status="success",
                work_id=res.get("work_id"),
                work_url=res.get("work_url"),
                message=msg,
            )
        )
        return 0
