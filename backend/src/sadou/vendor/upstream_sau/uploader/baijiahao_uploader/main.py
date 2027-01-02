# -*- coding: utf-8 -*-
"""百家号（百度百家号）视频上传 + 扫码登录。

功能：
  - baijiahao_cookie_gen: headless 扫码登录（百度 passport 二维码）
  - cookie_auth: 验证 cookie 是否有效
  - baijiahao_setup: 统一入口（检查/触发登录）
  - BaiJiaHaoVideo: 视频上传类
"""
from __future__ import annotations

import asyncio
import inspect
import json as _json
import os
import re
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from typing import Any

from patchright.async_api import Page, Playwright, TimeoutError as PWTimeoutError, async_playwright

from utils import login_check
from conf import BASE_DIR, LOCAL_CHROME_HEADLESS, LOCAL_CHROME_PATH
from uploader.base_video import BaseVideoUploader
from utils.base_social_media import select_all_shortcut
from utils.log import baijiahao_logger
from utils.login_qrcode import build_login_qrcode_path, decode_qrcode_from_path, print_terminal_qrcode, remove_qrcode_file


BAIJIAHAO_LOGIN_URL = "https://baijiahao.baidu.com/builder/theme/bjh/login"
BAIJIAHAO_HOME_URL = "https://baijiahao.baidu.com/builder/rc/home"
BAIJIAHAO_PUBLISH_URL = "https://baijiahao.baidu.com/builder/rc/edit?type=videoV2"
# 发布成功后跳转到的 URL 前缀
BAIJIAHAO_SUCCESS_URL_PREFIX = "https://baijiahao.baidu.com/builder/rc/clue"
BAIJIAHAO_TIMEZONE = timezone(timedelta(hours=8))
BAIJIAHAO_SCHEDULE_MIN_LEAD = timedelta(hours=1)
BAIJIAHAO_SCHEDULE_MAX_LEAD = timedelta(days=7)

# 百度 passport 二维码图片选择器
QR_SELECTOR = 'img[src^="https://passport.baidu.com/v2/api/qrcode"]'


def _msg(emoji: str, text: str) -> str:
    return f"{emoji} {text}"


def _build_login_result(success: bool, status: str, message: str, account_file: str, qrcode: dict | None = None, current_url: str = "") -> dict:
    return {
        "success": success,
        "status": status,
        "message": message,
        "account_file": str(account_file),
        "qrcode": qrcode,
        "current_url": current_url,
    }


async def _emit_qrcode_callback(qrcode_callback, payload: dict):
    if not qrcode_callback:
        return
    callback_result = qrcode_callback(payload)
    if inspect.isawaitable(callback_result):
        await callback_result


def _build_launch_kwargs(headless: bool) -> dict:
    launch_kwargs = {"headless": headless}
    if LOCAL_CHROME_PATH:
        launch_kwargs["executable_path"] = LOCAL_CHROME_PATH
    return launch_kwargs


def _resolve_account_file(account_file: str | Path) -> str:
    path = Path(account_file).expanduser()
    if path.is_absolute():
        return str(path)
    if len(path.parts) == 1:
        return str((Path(BASE_DIR) / "cookies" / "baijiahao_uploader" / path).resolve())
    return str(path.resolve())


async def _grab_qr(page: Page, account_file: str) -> dict:
    """截取百度 passport 扫码登录二维码。

    百家号登录页点「登录」后弹出百度统一登录框，其中二维码是 img[src] 指向
    passport.baidu.com 的图片 URL，可以直接下载或截图。
    """
    qr = page.locator(QR_SELECTOR).first
    await qr.wait_for(state="attached", timeout=60000)

    qrcode_path = build_login_qrcode_path(account_file)
    qrcode_path.parent.mkdir(parents=True, exist_ok=True)

    # 优先直接下载高清图片 URL
    src = await qr.get_attribute("src")
    if src and src.startswith("https://"):
        try:
            resp = await page.context.request.get(src)
            qrcode_path.write_bytes(await resp.body())
        except Exception:
            await qr.screenshot(path=str(qrcode_path))
    else:
        await qr.screenshot(path=str(qrcode_path))

    qrcode_content = decode_qrcode_from_path(qrcode_path)
    baijiahao_logger.info(_msg("🖼️", f"二维码已保存到: {qrcode_path}"))
    if qrcode_content:
        print_terminal_qrcode(qrcode_content, qrcode_path, "百度APP/手机百度")
    else:
        baijiahao_logger.warning(_msg("😵", f"终端没法完整显示二维码，请打开 {qrcode_path} 扫码"))
    return {"image_path": str(qrcode_path), "image_data_url": ""}


async def _is_login_completed(page: Page) -> bool:
    """判断百度登录是否完成：URL 离开 login 页 或 出现 BDUSS cookie。"""
    if "login" in page.url.lower():
        # 还在登录页，检查 cookies
        cookies = await page.context.cookies()
        if any(c.get("name") in ("BDUSS", "STOKEN") for c in cookies):
            return True
        return False
    # 跳走了说明登录成功
    return True


async def baijiahao_cookie_gen(account_file, qrcode_callback=None, poll_interval: float = 1.5, max_checks: int = 240, headless: bool = LOCAL_CHROME_HEADLESS):
    """无头/有头扫码登录百家号，保存 cookie。

    流程：打开登录页 → 点「登录」按钮弹出百度 passport 登录框 → 截取二维码 → 等待扫码完成 → 保存 storage_state。
    返回标准 login result dict。
    """
    account_file = _resolve_account_file(account_file)
    Path(account_file).parent.mkdir(parents=True, exist_ok=True)
    qrcode_path = None
    result = _build_login_result(False, "failed", "百家号登录失败", account_file)

    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(**_build_launch_kwargs(headless=headless))
        context = await browser.new_context()
        try:
            page = await context.new_page()
            await page.goto(BAIJIAHAO_LOGIN_URL, timeout=60000, wait_until="domcontentloaded")
            try:
                await page.locator(f"{QR_SELECTOR}, text=登录").first.wait_for(
                    state="attached", timeout=8000
                )
            except Exception:
                await page.wait_for_timeout(1500)

            # 仅当二维码尚未直接出现时点击「登录」按钮触发百度 passport 弹窗
            if await page.locator(QR_SELECTOR).count() == 0:
                login_btn = page.get_by_text("登录", exact=True).first
                try:
                    await login_btn.click(timeout=3000)
                except Exception:
                    pass

            if headless:
                baijiahao_logger.info(_msg("🧍", "无头登录中：二维码已存为图片，请用百度APP扫码"))
            else:
                baijiahao_logger.info(_msg("🧍", "请在打开的浏览器中扫码登录百家号"))

            # 截取二维码
            qrcode_info = await _grab_qr(page, account_file)
            qrcode_path = Path(qrcode_info["image_path"]) if qrcode_info.get("image_path") else None
            await _emit_qrcode_callback(qrcode_callback, qrcode_info)

            baijiahao_logger.info(_msg("🧍", "请扫码，正在耐心等待登录完成"))

            # 轮询等待登录完成
            for _ in range(max_checks):
                if await _is_login_completed(page):
                    baijiahao_logger.info(_msg("🥳", f"扫码成功，当前页面: {page.url}"))
                    result = _build_login_result(True, "success", "百家号扫码登录成功", account_file, qrcode_info, page.url)
                    break
                await page.wait_for_timeout(int(poll_interval * 1000))
            else:
                result = _build_login_result(False, "timeout", "等待百家号扫码登录超时", account_file, qrcode_info, page.url)

            if result["success"]:
                await asyncio.sleep(1.5)
                await context.storage_state(path=account_file)
                from utils.account_identity import extract_and_write_platform_identity
                await extract_and_write_platform_identity(
                    "baijiahao", page, context, account_file, logger=baijiahao_logger
                )
                baijiahao_logger.success(_msg("🥳", f"cookie 已保存: {account_file}"))
        except Exception as exc:
            result = _build_login_result(False, "failed", str(exc), account_file, current_url=page.url if "page" in locals() else "")
        finally:
            if remove_qrcode_file(qrcode_path):
                baijiahao_logger.info(_msg("🧹", f"临时二维码文件已清理: {qrcode_path}"))
            if not result["success"]:
                baijiahao_logger.error(_msg("😢", f"登录失败: {result['message']}"))
            await context.close()
            await browser.close()
    return result


async def cookie_auth(account_file):
    """验证百家号 cookie 是否有效。访问后台首页，检测是否出现登录提示。"""
    account_file = _resolve_account_file(account_file)
    async with async_playwright() as playwright:
        browser = await playwright.chromium.launch(**_build_launch_kwargs(headless=True))
        try:
            context = await browser.new_context(storage_state=account_file)
            page = await context.new_page()
            await page.goto(BAIJIAHAO_HOME_URL, timeout=60000, wait_until="domcontentloaded")
            await page.wait_for_timeout(5000)

            # 登录失效时会跳到 /builder/theme/bjh/login，那一页不一定有“注册/登录百家号”这几个字
            on_login_page = "/login" in urlsplit(page.url).path
            if on_login_page or await page.get_by_text("注册/登录百家号").count():
                baijiahao_logger.info(_msg("🥹", "cookie 已失效"))
                return False
            else:
                baijiahao_logger.success(_msg("🥳", "cookie 有效"))
                from utils.account_identity import extract_and_write_platform_identity
                for attempt in range(2):
                    identity = await extract_and_write_platform_identity(
                        "baijiahao", page, context, account_file, logger=baijiahao_logger
                    )
                    if (identity or {}).get("platform_uid") or attempt:
                        break
                    await page.wait_for_timeout(2000)
                return True
        except Exception as exc:
            baijiahao_logger.warning(_msg("😵", f"cookie 校验出错，按失效处理: {exc}"))
            login_check.inconclusive(exc)
            return False
        finally:
            await browser.close()


async def baijiahao_setup(account_file, handle=False, return_detail=False, qrcode_callback=None, headless: bool = LOCAL_CHROME_HEADLESS):
    """统一入口：检查 cookie → 如无效且 handle=True 则触发扫码登录。"""
    account_file = _resolve_account_file(account_file)
    if not os.path.exists(account_file) or not await cookie_auth(account_file):
        if not handle:
            result = _build_login_result(False, "cookie_invalid", "cookie 文件不存在或已失效", account_file)
            return result if return_detail else False
        baijiahao_logger.info(_msg("🥹", "cookie 文件不存在或已失效，自动打开浏览器请扫码登录"))
        result = await baijiahao_cookie_gen(account_file, qrcode_callback=qrcode_callback, headless=headless)
        return result if return_detail else result["success"]

    result = _build_login_result(True, "cookie_valid", "cookie 有效", account_file)
    return result if return_detail else True


BAIJIAHAO_CREATION_STATEMENTS: tuple[str, ...] = (
    "无需声明",
    "含AI生成内容",
    "内容为转载",
    "含虚构演绎内容",
    "内容含营销信息",
    "个人观点，仅供参考",
)


def _resolve_baijiahao_creation_statement() -> str:
    """Resolve Baijiahao creation statement from env (defaulting to neutral '无需声明')."""
    explicit = os.environ.get("SAU_CREATION_STATEMENT", "").strip()
    if explicit in BAIJIAHAO_CREATION_STATEMENTS:
        return explicit
    if os.environ.get("SAU_AI_DECLARATION") == "1":
        return "含AI生成内容"
    return "无需声明"


def validate_baijiahao_schedule(
    value: datetime | int | str | None,
    now: datetime | None = None,
) -> datetime | None:
    """Validate Baijiahao native schedule time (Beijing time, [now + 1h, now + 7d]).

    Naive datetimes and ``YYYY-MM-DD HH:MM`` strings are interpreted as Beijing time (UTC+8).
    """
    if value is None or value == 0:
        return None
    if isinstance(value, str):
        raw = value.strip()
        if not raw:
            return None
        try:
            dt = datetime.strptime(raw, "%Y-%m-%d %H:%M")
        except ValueError:
            try:
                dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError(
                    f"百家号定时时间格式无效: {raw}（预期 YYYY-MM-DD HH:MM 或 ISO-8601）"
                ) from exc
    elif isinstance(value, datetime):
        dt = value
    else:
        raise ValueError("百家号定时时间必须为 datetime、ISO 字符串或 0")

    target = dt.replace(tzinfo=BAIJIAHAO_TIMEZONE) if dt.tzinfo is None else dt.astimezone(BAIJIAHAO_TIMEZONE)
    current = (
        datetime.now(BAIJIAHAO_TIMEZONE)
        if now is None
        else (now.replace(tzinfo=BAIJIAHAO_TIMEZONE) if now.tzinfo is None else now.astimezone(BAIJIAHAO_TIMEZONE))
    )
    if target <= current:
        raise ValueError("百家号定时发布时间必须晚于当前时间")
    if target < current + BAIJIAHAO_SCHEDULE_MIN_LEAD:
        raise ValueError("百家号定时发布需在当前时间 1 小时后")
    if target > current + BAIJIAHAO_SCHEDULE_MAX_LEAD:
        raise ValueError("百家号定时发布仅支持当前时间 7 天内")
    return target


def _parse_int_part(text: str) -> int | None:
    m = re.fullmatch(r"\s*(\d{1,2})\s*(?:点|时|分)?\s*", text or "")
    return int(m.group(1)) if m else None


class BaiJiaHaoVideo(BaseVideoUploader):
    """百家号视频上传。

    流程：打开发布页 → 上传视频文件 → 填标题 → 等待上传/转码完成 → 等封面生成 → 点击发布（或定时发布）。
    """

    MIN_SCHEDULE_LEAD_TIME = BAIJIAHAO_SCHEDULE_MIN_LEAD

    def __init__(
        self,
        title,
        file_path,
        tags,
        account_file,
        publish_date=0,
        desc: str | None = None,
        thumbnail_path: str | None = None,
        collection_name: str | None = None,
        debug: bool = True,
        headless: bool = LOCAL_CHROME_HEADLESS,
    ):
        self.title = title
        self.file_path = file_path
        self.tags = tags or []
        self.account_file = _resolve_account_file(account_file)
        self.publish_date = publish_date
        self.desc = desc or ""
        self.thumbnail_path = thumbnail_path
        self.collection_name = collection_name
        self.debug = debug
        self.headless = headless
        self.local_executable_path = LOCAL_CHROME_PATH
        self.max_title_length = 30

    async def validate_upload_args(self):
        if not os.path.exists(self.account_file):
            raise RuntimeError(f"cookie文件不存在，请先完成百家号登录: {self.account_file}")
        if not await cookie_auth(self.account_file):
            raise RuntimeError(f"cookie文件已失效，请先完成百家号登录: {self.account_file}")
        if not self.title or not str(self.title).strip():
            raise ValueError("视频标题不能为空")
        if not self.thumbnail_path:
            raise ValueError("百家号视频发布必须提供横版封面图（--thumbnail）")
        validate_baijiahao_schedule(self.publish_date)
        self.file_path = str(self.validate_video_file(self.file_path))
        self.thumbnail_path = str(self.validate_image_file(self.thumbnail_path))

    async def upload(self, playwright: Playwright) -> None:
        baijiahao_logger.info(_msg("🧍", "先检查 cookie 和视频文件"))
        await self.validate_upload_args()
        baijiahao_logger.info(_msg("🥳", "上传前检查通过"))

        browser = await playwright.chromium.launch(**_build_launch_kwargs(headless=self.headless))
        context = await browser.new_context(
            storage_state=self.account_file,
            timezone_id="Asia/Shanghai",
        )
        await context.grant_permissions(["geolocation"])

        try:
            page = await context.new_page()
            await page.goto(BAIJIAHAO_PUBLISH_URL, timeout=120000, wait_until="domcontentloaded")
            baijiahao_logger.info(_msg("🏃", f"开始上传视频: {self.title}"))

            # 等待发布页加载
            await page.wait_for_timeout(3000)

            # 1) 上传视频文件
            file_input = page.locator('input[type="file"][accept*="video"], input[type="file"][accept*="mp4"]').first
            if not await file_input.count():
                file_input = page.locator("div[class^='video-main-container'] input[type='file']").first
            if not await file_input.count():
                file_input = page.locator('input[type="file"]').first
            await file_input.wait_for(state="attached", timeout=30000)
            await file_input.set_input_files(self.file_path)
            baijiahao_logger.info(_msg("🏃", f"已选择视频文件: {self.file_path}"))

            # 2) 等待进入表单页面（contenteditable 标题区出现即表单渲染完毕）
            title_editor = page.locator('div[class*="contentEditable"]').first
            await title_editor.wait_for(state="visible", timeout=180000)
            await page.wait_for_timeout(1000)

            # 3) 填写标题
            await self._fill_title(page)

            # 4) 等待视频上传完成
            await self._wait_upload_complete(page)

            # 5) 上传横版封面（必填）
            await self._upload_thumbnail(page)

            # 6) 百家号「创作声明」为必选声明（对齐 Awesome：支持 SAU_CREATION_STATEMENT / AI 声明 / 默认「无需声明」）
            await self._select_creation_declaration(page)

            # 6.5) 提交前校验创作声明是否必填且已选择（若平台改版未选中则提前中止）
            await self._ensure_creation_declaration_ready(page)

            # 7) 选择合集（如有配置）
            await self._apply_collection(page)

            # 8) 点击发布
            await self._submit_publish(page)

            # 保存 cookie
            await context.storage_state(path=self.account_file)
            baijiahao_logger.success(_msg("🥳", "cookie 更新完毕"))
        finally:
            await context.close()
            await browser.close()

    async def _dismiss_blocking_popovers(self, page: Page) -> None:
        """关闭遮挡作品描述输入框的百家号提示气泡（如「新增智能文案」）。"""
        from utils.selector_registry import get_selectors

        popover_sels = get_selectors(
            "baijiahao",
            "blocking_popovers",
            (
                '.cheetah-popover-inner:has-text("新增智能文案")',
                'div[role="tooltip"].cheetah-popover-inner',
                '.cheetah-popover:not(.cheetah-popover-hidden) .cheetah-popover-inner',
            ),
        )
        popover_sel = ", ".join(popover_sels)
        close_selectors = get_selectors(
            "baijiahao",
            "popover_close_controls",
            (
                "button",
                '[role="button"]',
                '[aria-label*="关闭"]',
                '[aria-label*="close" i]',
                '[class*="close"]',
                'span[class*="icon"]',
                "svg",
                ':text-is("×")',
                ':text-is("✕")',
            ),
        )

        async def _popover_visible() -> bool:
            try:
                loc = page.locator(popover_sel).first
                return await loc.count() > 0 and await loc.is_visible(timeout=300)
            except Exception:
                return False

        if not await _popover_visible():
            return

        for attempt in range(3):
            popover = page.locator(popover_sel).first
            clicked_close = False
            for sel in close_selectors:
                try:
                    btn = popover.locator(sel).first
                    if await btn.count() > 0 and await btn.is_visible(timeout=300):
                        await btn.click(timeout=3000)
                        clicked_close = True
                        break
                except Exception:
                    continue

            if clicked_close:
                for _ in range(5):
                    if not await _popover_visible():
                        baijiahao_logger.info(_msg("ℹ️", "已关闭百家号提示气泡"))
                        return
                    await page.wait_for_timeout(300)

            try:
                await page.keyboard.press("Escape")
                await page.wait_for_timeout(300)
            except Exception:
                pass
            if not await _popover_visible():
                baijiahao_logger.info(_msg("ℹ️", "已关闭百家号提示气泡"))
                return

            try:
                neutral = page.locator('text="作品描述"').first
                if await neutral.count() > 0 and await neutral.is_visible(timeout=300):
                    await neutral.click(timeout=2000)
                    await page.wait_for_timeout(300)
            except Exception:
                pass
            if not await _popover_visible():
                baijiahao_logger.info(_msg("ℹ️", "已关闭百家号提示气泡"))
                return

            if attempt < 2:
                await page.wait_for_timeout(200)

        if await _popover_visible():
            raise RuntimeError(
                "百家号「新增智能文案」提示气泡未能关闭，遮挡作品描述输入框，已中止提交"
            )

    async def _fill_title(self, page: Page) -> None:
        title = (self.title or "").strip()
        if len(title) < 9:
            raise ValueError(f"百家号标题最少需要 9 个字符（当前 {len(title)} 个），已拒绝自动改写")
        if len(title) > self.max_title_length:
            raise ValueError(
                f"百家号标题最多 {self.max_title_length} 个字符（当前 {len(title)} 个），已拒绝自动截断"
            )

        title_field = page.locator(
            'div[data-lexical-editor="true"][contenteditable="true"], div[class*="contentEditable"]'
        ).first
        await title_field.wait_for(state="visible", timeout=15000)

        # 先关闭可能遮挡输入框的提示气泡（「新增智能文案」等）
        await self._dismiss_blocking_popovers(page)

        # 清空原有内容（可能自动填了文件名），再输入标题
        await title_field.click()
        await page.keyboard.press(select_all_shortcut())
        await page.keyboard.press("Backspace")
        filled_ok = False
        try:
            await title_field.fill(title)
            if hasattr(title_field, "inner_text"):
                try:
                    current_text = (await title_field.inner_text() or "").strip()
                    filled_ok = title in current_text
                except Exception:
                    filled_ok = True
            else:
                filled_ok = True
        except Exception:
            filled_ok = False

        if not filled_ok and hasattr(page, "keyboard") and hasattr(page.keyboard, "insert_text"):
            await title_field.click()
            await page.keyboard.press(select_all_shortcut())
            await page.keyboard.press("Backspace")
            await page.keyboard.insert_text(title)
        baijiahao_logger.info(_msg("🏷️", f"标题已填写: {title}"))

    async def _wait_upload_complete(self, page: Page, timeout: int = 600) -> None:
        """等待视频真正上传完成。

        百度真实上传进度是一段百分比文字（9%…99%，上传完成后消失，本文件实测约 35s）。
        旧实现用 'div .cover-overlay:has-text("上传中")' 判断——经实测该元素恒不存在，
        导致选完文件立即误判"上传完毕"（约 4s）。大文件此时其实还在后台上传，随后点
        发布会被百度以"确保视频已经上传完毕"拒绝（产出 0 作品）。改为跟踪百分比进度：
        出现过进度且进度消失/达 100% 才算真正上传完成。
        """
        import re as _re
        start = time.monotonic()
        seen_progress = False
        gone_count = 0
        while True:
            if time.monotonic() - start > timeout:
                baijiahao_logger.warning(_msg("⚠️", f"等待上传超时（>{timeout}s），继续后续步骤"))
                return

            body = ""
            try:
                body = await page.inner_text("body")
            except Exception:
                pass

            if "上传失败" in body:
                raise RuntimeError("视频上传失败")

            m = _re.search(r'(\d{1,3})\s*%', body)
            pct = int(m.group(1)) if m else None

            if pct is not None and pct < 100:
                seen_progress = True
                gone_count = 0
                baijiahao_logger.info(_msg("🏃", f"上传中 {pct}%"))
                await asyncio.sleep(2)
                continue

            if seen_progress:
                # 进度百分比已消失/到 100%，连续两次确认后判为上传完成
                gone_count += 1
                if gone_count >= 2:
                    baijiahao_logger.success(_msg("🥳", "视频上传完毕"))
                    return
                await asyncio.sleep(2)
                continue

            # 一直没出现过进度：小文件可能秒传完成；给 15s 窗口后放行
            if time.monotonic() - start > 15:
                baijiahao_logger.success(_msg("🥳", "视频上传完毕"))
                return
            await asyncio.sleep(2)

    async def _upload_thumbnail(self, page: Page) -> None:
        """上传横版封面（必填）。

        流程：点击「选择封面」→ 弹窗中点「上传」按钮 → 设置图片文件 → 等待上传完成 → 确认。
        如果没有提供 thumbnail_path，等待系统自动生成封面即可。
        """
        if not self.thumbnail_path:
            # 没有自定义封面，等系统自动生成
            await self._wait_cover_ready(page)
            return

        try:
            from utils.selector_registry import get_selectors

            # 1) 点击「设置封面 / 选择封面」入口（参考 Awesome：短超时遍历多个文案候选，避免卡死 30s）
            cover_entry = None
            for entry_sel in get_selectors(
                "baijiahao",
                "cover_entries",
                (
                    '[data-testid="select-cover"]',
                    'text="设置封面"',
                    'text="选择封面"',
                    'text="上传封面"',
                    'text="编辑封面"',
                ),
            ):
                loc = page.locator(entry_sel).first
                try:
                    if await loc.count() > 0 and await loc.is_visible(timeout=1500):
                        cover_entry = loc
                        break
                except Exception:
                    continue
            if cover_entry is None:
                raise RuntimeError("未找到百家号封面设置入口（设置封面/选择封面/上传封面/编辑封面）")
            await cover_entry.scroll_into_view_if_needed(timeout=5000)
            await cover_entry.click(timeout=10000)
            baijiahao_logger.info(_msg("🏃", "已点击封面设置入口"))
            await page.wait_for_timeout(1500)

            # 确定搜索作用域：若弹出了封面弹窗则优先在弹窗内查找
            scope: Any = page
            for modal_sel in ('.cheetah-modal-wrap:visible', '[role="dialog"]:visible'):
                try:
                    m = page.locator(modal_sel).last
                    if await m.count() > 0 and await m.is_visible(timeout=400):
                        scope = m
                        break
                except Exception:
                    continue

            # 2) 弹窗中找「上传」按钮并点击（如存在）
            upload_btn = scope.locator('button:has-text("上传"), div:has-text("上传"):not(:has(*)):visible').first
            try:
                if await upload_btn.count() > 0 and await upload_btn.is_visible(timeout=1500):
                    await upload_btn.click(timeout=8000)
                    await page.wait_for_timeout(1000)
            except Exception:
                pass

            # 3) 设置图片文件到 file input
            img_input = scope.locator(
                'input[type="file"][accept*="image"], input[type="file"][accept*="jpg"], input[type="file"][accept*="png"]'
            ).first
            if not await img_input.count():
                img_input = page.locator(
                    'input[type="file"][accept*="image"], input[type="file"][accept*="jpg"], input[type="file"][accept*="png"]'
                ).first
            if not await img_input.count():
                img_input = page.locator('input[type="file"]').last
            await img_input.set_input_files(self.thumbnail_path)
            baijiahao_logger.info(_msg("🏃", f"已选择封面图片: {self.thumbnail_path}"))

            # 4) 等待并点击确认/完成按钮（如有裁剪弹窗）
            confirm_btn = scope.locator('button:has-text("确定"), button:has-text("完成"), button:has-text("确认")').first
            confirmed = False
            try:
                await confirm_btn.wait_for(state="visible", timeout=15000)
                await confirm_btn.click(timeout=8000)
                await page.wait_for_timeout(1000)
                confirmed = True
            except PWTimeoutError:
                baijiahao_logger.debug("封面确认按钮未出现，可能本次流程无需裁剪确认")

            if confirmed:
                baijiahao_logger.success(_msg("🖼️", "封面已上传"))
            else:
                raise RuntimeError("封面确认按钮未出现，无法确认封面是否生效")
        except Exception as exc:
            baijiahao_logger.warning(_msg("⚠️", f"封面上传失败: {exc}，尝试等待系统自动封面"))
            # fallback：等系统自动生成
            await self._wait_cover_ready(page)

    async def _select_creation_declaration(self, page: Page, statement: str | None = None) -> bool:
        """选择百家号「创作声明」并回读确认（参考 Awesome `_set_baijiahao_creation_statement`）。

        默认在未显式指定时选择中性的「无需声明」，开启 AI 声明时选择「含AI生成内容」。
        """
        target = (statement or _resolve_baijiahao_creation_statement()).strip()
        if target not in BAIJIAHAO_CREATION_STATEMENTS:
            baijiahao_logger.warning(_msg("⚠️", f"未知百家号创作声明选项: {target}，跳过"))
            return False

        try:
            trigger = page.locator('input[placeholder="请选择创作声明"]').first
            if not await trigger.count():
                return False
            try:
                cur_val = (await trigger.input_value() or "").strip()
                if cur_val == target:
                    baijiahao_logger.info(_msg("🏷️", f"百家号创作声明已为「{target}」"))
                    return True
            except Exception:
                pass

            try:
                await trigger.scroll_into_view_if_needed(timeout=3000)
            except Exception:
                pass
            await self._dismiss_blocking_popovers(page)
            await trigger.click(timeout=8000)

            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                dialog = None
                for dlg_sel in (
                    '[role="dialog"]:has-text("必选声明"):visible',
                    '.cheetah-modal-wrap:visible',
                ):
                    try:
                        cand = page.locator(dlg_sel).first
                        if await cand.count() > 0 and await cand.is_visible(timeout=300):
                            dialog = cand
                            break
                    except Exception:
                        continue
                if dialog is None:
                    await page.wait_for_timeout(150)
                    continue

                await self._dismiss_blocking_popovers(page)
                option = None
                for opt_sel in (f':text-is("{target}")', f':text("{target}")'):
                    try:
                        o_cand = dialog.locator(opt_sel).first
                        if await o_cand.count() > 0 and await o_cand.is_visible(timeout=500):
                            option = o_cand
                            break
                    except Exception:
                        continue
                if option is None and hasattr(dialog, "get_by_text"):
                    try:
                        o_cand = dialog.get_by_text(target, exact=True).first
                        if await o_cand.count() > 0 and await o_cand.is_visible(timeout=500):
                            option = o_cand
                    except Exception:
                        pass
                if option is None:
                    baijiahao_logger.warning(_msg("⚠️", f"百家号创作声明弹窗中未找到选项「{target}」"))
                    return False

                await option.click(timeout=5000)
                await page.wait_for_timeout(300)

                confirm_btn = dialog.locator('button:has-text("确定")').first
                if await confirm_btn.count() and await confirm_btn.is_visible(timeout=500):
                    await confirm_btn.click(timeout=5000)
                    try:
                        await dialog.wait_for(state="hidden", timeout=5000)
                    except Exception:
                        await page.wait_for_timeout(500)
                else:
                    await page.keyboard.press("Escape")
                    await page.wait_for_timeout(300)

                try:
                    readback = (await trigger.input_value() or "").strip()
                    if readback == target or (readback and "请选择" not in readback):
                        baijiahao_logger.success(_msg("🏷️", f"已选择百家号创作声明「{readback}」"))
                        return True
                except Exception:
                    return True
                return False

            baijiahao_logger.warning(_msg("⚠️", "等待百家号创作声明弹窗超时"))
            return False
        except Exception as exc:
            try:
                await page.keyboard.press("Escape")
                await page.wait_for_timeout(300)
            except Exception:
                pass
            baijiahao_logger.warning(_msg("⚠️", f"选择创作声明「{target}」失败: {exc}"))
            return False

    async def _check_ai_declaration(self, page: Page) -> None:
        """选择「含AI生成内容」创作声明（向后兼容封装）。"""
        await self._select_creation_declaration(page, "含AI生成内容")

    async def _apply_collection(self, page: Page) -> None:
        """选择合集（cheetah-select 下拉搜索框）。

        placeholder: "选择同主题的合集，可获得更多播放机会"
        有 collection_name 时点开下拉 → 搜索/选中目标合集；没有则跳过。
        """
        if not self.collection_name:
            return
        try:
            # 定位合集下拉框（通过 placeholder 文案）
            select_box = page.locator('.cheetah-select:has(.cheetah-select-selection-placeholder:has-text("选择同主题的合集"))').first
            if not await select_box.count():
                select_box = page.locator('.cheetah-select-selection-placeholder:has-text("合集")').locator('xpath=ancestor::div[contains(@class,"cheetah-select")]').first
            if not await select_box.count():
                baijiahao_logger.warning(_msg("⚠️", "未找到合集选择器，跳过"))
                return

            await select_box.scroll_into_view_if_needed()
            await select_box.click(timeout=8000)
            await page.wait_for_timeout(1500)

            # 在搜索框中输入合集名（触发搜索过滤）
            search_input = select_box.locator('input.cheetah-select-selection-search-input').first
            if await search_input.count():
                await search_input.fill(self.collection_name)
                await page.wait_for_timeout(1500)

            # 从下拉选项中选中目标合集
            option = page.locator(f'[role="option"]:has-text("{self.collection_name}"), .cheetah-select-item:has-text("{self.collection_name}")').first
            if await option.count():
                await option.click(timeout=5000)
                await page.wait_for_timeout(500)
                baijiahao_logger.success(_msg("🥳", f"已选择合集：{self.collection_name}"))
            else:
                baijiahao_logger.warning(_msg("⚠️", f"账号中无「{self.collection_name}」合集，跳过"))
                await page.keyboard.press("Escape")
        except Exception as exc:
            baijiahao_logger.warning(_msg("⚠️", f"选择合集失败，跳过: {exc}"))

    async def _wait_cover_ready(self, page: Page, timeout: int = 120) -> None:
        """等待百家号自动生成封面图。"""
        start = time.monotonic()
        while True:
            if time.monotonic() - start > timeout:
                baijiahao_logger.warning(_msg("⚠️", "等待封面生成超时，继续发布"))
                return
            if await page.locator("div.cheetah-spin-container img").count():
                baijiahao_logger.info(_msg("🖼️", "封面已生成"))
                return
            baijiahao_logger.info(_msg("🏃", "等待封面生成..."))
            await asyncio.sleep(3)

    async def _inspect_creation_declaration(self, page: Page) -> dict[str, bool]:
        """Inspect whether Baijiahao's creation declaration field is present, required, and selected."""
        result = await page.evaluate(
            """() => {
                const input = document.querySelector('input[placeholder*="请选择创作声明"]');
                let container = null;
                if (input) {
                    container = input.closest('.cheetah-form-item, [class*="form-item"], [class*="declare"]') || input.parentElement;
                } else {
                    for (const el of document.querySelectorAll('label, span, div')) {
                        if (el.children.length > 0) continue;
                        const txt = (el.innerText || '').trim();
                        if (txt === '创作声明' || txt === '*创作声明') {
                            container = el.closest('.cheetah-form-item, [class*="form-item"], [class*="declare"]') || el.parentElement?.parentElement;
                            break;
                        }
                    }
                }
                if (!container) {
                    return { present: false, required: false, selected: false };
                }
                const placeholder = (input?.getAttribute('placeholder') || '').trim();
                const inputVal = (input?.value || '').trim();
                const hasInputSelection = Boolean(inputVal && inputVal !== placeholder && !inputVal.includes('请选择'));
                const checkedEl = container.querySelector('input[type="radio"]:checked, input[type="checkbox"]:checked, .cheetah-tag, [class*="selected-item"]');
                const selected = hasInputSelection || Boolean(checkedEl);
                const requiredByAttr = Boolean(
                    container.classList?.contains('cheetah-form-item-required') ||
                    container.querySelector('.cheetah-form-item-required, [aria-required="true"], input[required]') ||
                    (container.innerText || '').includes('*')
                );
                const required = Boolean(input) || requiredByAttr;
                return { present: true, required, selected };
            }"""
        )
        if not isinstance(result, dict):
            return {"present": False, "required": False, "selected": False}
        return {
            "present": bool(result.get("present")),
            "required": bool(result.get("required")),
            "selected": bool(result.get("selected")),
        }

    async def _ensure_creation_declaration_ready(self, page: Page) -> None:
        """Stop BEFORE commit_point if Baijiahao requires a creation declaration and none is selected.

        Never selects a default declaration on the user's behalf.
        """
        state = await self._inspect_creation_declaration(page)
        if state.get("required") and not state.get("selected"):
            msg = (
                "百家号要求选择「创作声明类型」，当前未选择（未默认代选，已在点击发布前中止；"
                "请开启 AI 声明或在百家号页面手动选择创作声明类型后重试）"
            )
            baijiahao_logger.error(_msg("⛔", msg))
            raise ValueError(msg)

    async def _read_select_text(self, select_loc: Any) -> str:
        """Read displayed text from a Cheetah Select control."""
        try:
            item = select_loc.locator(".cheetah-select-selection-item, .ant-select-selection-item").first
            if await item.count() > 0:
                txt = (await item.inner_text() or "").strip()
                if txt:
                    return txt
        except Exception:
            pass
        try:
            return (await select_loc.inner_text() or "").strip()
        except Exception:
            return ""

    async def _find_exact_option_in_dropdown(
        self,
        dropdown: Any,
        candidates: tuple[str, ...],
        field_label: str,
    ) -> Any | None:
        """Find an option whose trimmed text exactly matches one of ``candidates``."""
        option_sel = (
            ".cheetah-select-item-option, .ant-select-item-option, [role=\"option\"]"
        )
        candidate_set = {c.strip() for c in candidates if c and c.strip()}

        async def _scan_current() -> Any | None:
            opts = dropdown.locator(option_sel)
            cnt = await opts.count()
            for idx in range(cnt):
                opt = opts.nth(idx) if hasattr(opts, "nth") and cnt > 1 else opts.first
                try:
                    if hasattr(opt, "is_visible") and not await opt.is_visible(timeout=200):
                        continue
                except Exception:
                    continue
                try:
                    txt = (await opt.inner_text() or "").strip()
                except Exception:
                    continue
                if txt in candidate_set:
                    return opt
            return None

        match = await _scan_current()
        if match is not None:
            return match

        # Ant Design / Cheetah Select uses virtualized lists (.rc-virtual-list-holder).
        # Scroll from top to bottom in steps until the target option is mounted.
        holder = dropdown.locator(".rc-virtual-list-holder").first
        try:
            has_holder = await holder.count() > 0 and hasattr(holder, "evaluate")
        except Exception:
            has_holder = False
        if not has_holder:
            return None

        try:
            metrics = await holder.evaluate(
                """(el) => ({ scrollHeight: el.scrollHeight || 0, clientHeight: el.clientHeight || 0 })"""
            )
            scroll_height = int((metrics or {}).get("scrollHeight") or 0)
            client_height = int((metrics or {}).get("clientHeight") or 0)
        except Exception:
            return None

        if scroll_height <= client_height or client_height <= 0:
            return None

        step = max(client_height - 40, 120)
        pos = 0
        max_pos = max(scroll_height - client_height, 0)
        for _ in range(40):
            try:
                await holder.evaluate("(el, top) => { el.scrollTop = top; el.dispatchEvent(new Event('scroll')); }", pos)
            except Exception:
                break
            await asyncio.sleep(0.08)
            match = await _scan_current()
            if match is not None:
                return match
            if pos >= max_pos:
                break
            pos = min(pos + step, max_pos)

        baijiahao_logger.warning(
            _msg("⚠️", f"百家号定时下拉框「{field_label}」未找到选项: {' / '.join(candidates)}")
        )
        return None

    async def _is_option_disabled(self, opt: Any) -> bool:
        if not hasattr(opt, "get_attribute"):
            return False
        try:
            aria = str(await opt.get_attribute("aria-disabled") or "").lower()
            if aria == "true":
                return True
            cls = str(await opt.get_attribute("class") or "").lower()
            if "disabled" in cls:
                return True
        except Exception:
            pass
        return False

    async def _select_cheetah_dropdown_option(
        self,
        page: Page,
        select_loc: Any,
        candidates: tuple[str, ...],
        field_label: str,
    ) -> str:
        """Open a Cheetah Select dropdown, pick exact candidate option, and verify readback."""
        candidate_set = {c.strip() for c in candidates if c and c.strip()}
        cur_text = await self._read_select_text(select_loc)
        if cur_text in candidate_set:
            return cur_text

        trigger = select_loc
        try:
            inner = select_loc.locator(".cheetah-select-selector, .ant-select-selector").first
            if await inner.count() > 0:
                trigger = inner
        except Exception:
            pass

        if hasattr(trigger, "scroll_into_view_if_needed"):
            try:
                await trigger.scroll_into_view_if_needed(timeout=3000)
            except Exception:
                pass
        await trigger.click(timeout=5000)
        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(200)

        dropdown: Any = None
        for dd_sel in (
            ".cheetah-select-dropdown:not(.cheetah-select-dropdown-hidden):visible",
            "[role=\"listbox\"]:visible",
            ".ant-select-dropdown:not(.ant-select-dropdown-hidden):visible",
        ):
            try:
                cand = page.locator(dd_sel).last
                if await cand.count() > 0 and await cand.is_visible(timeout=400):
                    dropdown = cand
                    break
            except Exception:
                continue
        if dropdown is None:
            dropdown = page

        opt = await self._find_exact_option_in_dropdown(dropdown, candidates, field_label)
        if opt is None:
            raise RuntimeError(
                f"百家号定时发文「{field_label}」下拉框中未找到目标选项（候选：{' / '.join(candidates)}）"
            )
        if await self._is_option_disabled(opt):
            opt_text = (await opt.inner_text() or "").strip()
            raise RuntimeError(
                f"百家号定时发文「{field_label}」选项「{opt_text}」当前不可选（可能超出平台 1 小时～7 天窗口）"
            )

        if hasattr(opt, "scroll_into_view_if_needed"):
            try:
                await opt.scroll_into_view_if_needed(timeout=2000)
            except Exception:
                pass
        await opt.click(timeout=5000)
        if hasattr(page, "wait_for_timeout"):
            await page.wait_for_timeout(200)

        readback = await self._read_select_text(select_loc)
        if readback not in candidate_set:
            raise RuntimeError(
                f"百家号定时发文「{field_label}」回读校验失败：期望 {' / '.join(candidates)}，实际为「{readback or '空'}」"
            )
        return readback

    async def _verify_schedule_readback(
        self,
        date_sel: Any,
        hour_sel: Any,
        minute_sel: Any,
        target: datetime,
    ) -> tuple[bool, str]:
        date_val = await self._read_select_text(date_sel)
        hour_val = await self._read_select_text(hour_sel)
        minute_val = await self._read_select_text(minute_sel)
        expected_dates = {target.strftime("%Y-%m-%d"), f"{target.year}-{target.month}-{target.day}"}
        date_ok = date_val in expected_dates
        hour_ok = _parse_int_part(hour_val) == target.hour
        min_ok = _parse_int_part(minute_val) == target.minute
        return (date_ok and hour_ok and min_ok), f"{date_val} {hour_val} {minute_val}".strip()

    async def _open_and_configure_schedule_modal(
        self,
        page: Page,
        target: datetime,
    ) -> tuple[Any, Any, str]:
        """Click bottom '定时发布', configure Date/Hour/Minute inside '定时发文' modal, and verify readback."""
        from utils.selector_registry import get_selectors

        open_btn = None
        for sel in get_selectors(
            "baijiahao",
            "schedule_open_buttons",
            (
                '[data-testid="schedule-btn"]',
                '[data-testid="timing-btn"]',
                'button:text-is("定时发布")',
                'button:has-text("定时发布")',
            ),
        ):
            cand = page.locator(sel).first
            try:
                if await cand.count() > 0 and await cand.is_visible(timeout=500):
                    open_btn = cand
                    break
            except Exception:
                continue
        if open_btn is None:
            raise RuntimeError("未找到百家号底部「定时发布」按钮")

        if hasattr(open_btn, "scroll_into_view_if_needed"):
            try:
                await open_btn.scroll_into_view_if_needed(timeout=3000)
            except Exception:
                pass
        await open_btn.click(timeout=10000)
        baijiahao_logger.info(_msg("🕒", "已点击百家号「定时发布」按钮，等待「定时发文」弹窗"))

        modal = None
        last_tip: str | None = None
        modal_sels = get_selectors(
            "baijiahao",
            "schedule_modals",
            (
                '.cheetah-modal-wrap:visible:has-text("定时发文")',
                '[role="dialog"]:visible:has-text("定时发文")',
                '.cheetah-modal:visible:has-text("定时发文")',
                '.cheetah-modal-wrap:visible:has-text("定时")',
                '[role="dialog"]:visible:has-text("定时")',
            ),
        )
        err_sels = ", ".join(
            get_selectors(
                "baijiahao",
                "form_errors",
                (".cheetah-message-error", ".cheetah-message-warning", ".cheetah-form-item-explain-error"),
            )
        )
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            for m_sel in modal_sels:
                try:
                    cand = page.locator(m_sel).first
                    if await cand.count() > 0 and await cand.is_visible(timeout=300):
                        modal = cand
                        break
                except Exception:
                    continue
            if modal is not None:
                break

            try:
                err_toast = page.locator(err_sels).first
                if await err_toast.count() > 0 and await err_toast.is_visible(timeout=200):
                    txt = (await err_toast.inner_text() or "").strip()
                    if txt:
                        last_tip = txt
                        break
            except Exception:
                pass

            if hasattr(page, "wait_for_timeout"):
                await page.wait_for_timeout(250)

        if modal is None:
            if last_tip:
                raise RuntimeError(
                    f"百家号「定时发文」弹窗未打开，平台提示：{last_tip}"
                )
            raise RuntimeError("点击「定时发布」后未检测到百家号「定时发文」弹窗（8s）")

        selects = modal.locator('.cheetah-select, [role="combobox"]')
        sel_count = await selects.count()
        if sel_count < 3:
            raise RuntimeError(
                f"百家号「定时发文」弹窗内下拉框数量不足（期望 3 个，实际 {sel_count} 个）"
            )
        date_sel = selects.nth(0)
        hour_sel = selects.nth(1)
        minute_sel = selects.nth(2)

        date_candidates = (target.strftime("%Y-%m-%d"), f"{target.year}-{target.month}-{target.day}")
        hour_candidates = (f"{target.hour}点", f"{target.hour:02d}点", f"{target.hour:02d}", str(target.hour))
        minute_candidates = (f"{target.minute}分", f"{target.minute:02d}分", f"{target.minute:02d}", str(target.minute))

        # Strict order: Date -> Hour -> Minute so selecting a future date unlocks all hours/minutes.
        await self._select_cheetah_dropdown_option(page, date_sel, date_candidates, "日期")
        await self._select_cheetah_dropdown_option(page, hour_sel, hour_candidates, "小时")
        await self._select_cheetah_dropdown_option(page, minute_sel, minute_candidates, "分钟")

        ok, readback = await self._verify_schedule_readback(date_sel, hour_sel, minute_sel, target)
        if not ok:
            # Retry Hour/Minute once in case changing Date asynchronously reset them.
            await self._select_cheetah_dropdown_option(page, hour_sel, hour_candidates, "小时")
            await self._select_cheetah_dropdown_option(page, minute_sel, minute_candidates, "分钟")
            ok, readback = await self._verify_schedule_readback(date_sel, hour_sel, minute_sel, target)
        if not ok:
            raise RuntimeError(
                f"百家号定时发文时间回读不一致：期望 {target.strftime('%Y-%m-%d %H:%M')}，实际为「{readback}」"
            )

        confirm_btn = None
        for c_sel in get_selectors(
            "baijiahao",
            "schedule_confirm_buttons",
            (
                'button.cheetah-btn-primary:has-text("定时发布")',
                'button:text-is("定时发布")',
                'button:has-text("定时发布")',
                'button.cheetah-btn-primary:has-text("确定")',
                'button:text-is("确定")',
            ),
        ):
            loc = modal.locator(c_sel)
            cand = loc.last if ("has-text" in c_sel and hasattr(loc, "last")) else loc.first
            try:
                if await cand.count() > 0:
                    confirm_btn = cand
                    break
            except Exception:
                continue
        if confirm_btn is None:
            raise RuntimeError("百家号「定时发文」弹窗中未找到确认发布按钮")
        await confirm_btn.wait_for(state="visible", timeout=10000)

        baijiahao_logger.info(_msg("🕒", f"百家号定时发文时间已确认回读: {readback}"))
        return modal, confirm_btn, readback

    async def _wait_for_publish_outcome(self, page: Page, *, is_scheduled: bool) -> None:
        """Wait up to 30s for Baijiahao redirect, success toast, security check, or error tip."""
        from utils.manual_publish import confirm_seconds, is_window_visible, wait_for_user_check

        last_platform_tip: str | None = None
        start = time.monotonic()
        while time.monotonic() - start < confirm_seconds(30):
            url = page.url
            if BAIJIAHAO_SUCCESS_URL_PREFIX in url or "/rc/content" in url or "/rc/home" in url:
                baijiahao_logger.success(_msg("🥳", "视频定时发布已提交" if is_scheduled else "视频发布成功"))
                return
            security_check = page.locator('text="百度安全验证"')
            if await security_check.count():
                if not is_window_visible():
                    raise RuntimeError("出现百度安全验证，需人工处理")
                await wait_for_user_check(
                    page,
                    security_check.first,
                    reason="security_check",
                    message="百家号要做安全验证。请在打开的窗口里完成验证",
                )
                start = time.monotonic()
            if is_scheduled:
                try:
                    ok_toast = page.locator(".cheetah-message-success").first
                    if await ok_toast.count() > 0 and await ok_toast.is_visible():
                        ok_text = (await ok_toast.inner_text() or "").strip()
                        if any(k in ok_text for k in ("定时发布成功", "发布成功", "定时成功")):
                            baijiahao_logger.success(_msg("🥳", f"视频定时发布成功：{ok_text}"))
                            return
                except Exception:
                    pass
            error_toast = page.locator(
                '.cheetah-message-error, .cheetah-message-warning, .cheetah-form-item-explain-error'
            ).first
            if await error_toast.count() and await error_toast.is_visible():
                err_text = (await error_toast.inner_text() or "").strip()
                if err_text and err_text != last_platform_tip:
                    last_platform_tip = err_text
                    baijiahao_logger.warning(_msg("⚠️", f"发布提示: {err_text}"))
            await page.wait_for_timeout(1000)

        if BAIJIAHAO_SUCCESS_URL_PREFIX in page.url or "/rc/content" in page.url:
            baijiahao_logger.success(_msg("🥳", "视频定时发布已提交" if is_scheduled else "视频发布成功"))
        elif last_platform_tip:
            raise RuntimeError(
                f"发布后未跳转到成功页面（30s），平台提示：{last_platform_tip}，当前 URL: {page.url}"
            )
        else:
            raise RuntimeError(f"发布后未跳转到成功页面（30s），当前 URL: {page.url}")

    async def _submit_publish(self, page: Page) -> None:
        """点击发布或定时发布按钮并确认成功。"""
        # 确保没有残留弹窗遮挡
        modal = page.locator('.cheetah-modal-wrap:visible').first
        if await modal.count():
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(1000)

        from utils.publish_helpers import (
            dismiss_platform_interstitials,
            finalize_stop_before_commit,
            is_stop_before_commit,
        )
        from utils.manual_publish import commit_click
        from utils.selector_registry import get_selectors

        await dismiss_platform_interstitials(page, "baijiahao")

        target_schedule = validate_baijiahao_schedule(self.publish_date)
        if target_schedule is not None:
            _sched_modal, confirm_btn, readback = await self._open_and_configure_schedule_modal(
                page, target_schedule
            )
            sched_str = target_schedule.strftime("%Y-%m-%d %H:%M")
            if is_stop_before_commit():
                await finalize_stop_before_commit(
                    page,
                    platform="baijiahao",
                    publish_btn=confirm_btn,
                    checks={
                        "title": self.title,
                        "scheduled_at": sched_str,
                        "schedule_readback": readback,
                    },
                    ignore_overlays=(".cheetah-modal-wrap:visible",),
                )
                return

            await commit_click(
                page, confirm_btn, message=f"即将点击百家号定时发布确认按钮（{sched_str}）", force=True
            )
            baijiahao_logger.info(_msg("🏃", f"已点击百家号定时发布确认按钮（{sched_str}）"))
            await self._wait_for_publish_outcome(page, is_scheduled=True)
            return

        # 百家号立即发布按钮有 data-testid="publish-btn"
        publish_btn = None
        for p_sel in get_selectors(
            "baijiahao",
            "publish_buttons",
            ('[data-testid="publish-btn"]', 'button:text-is("发布")', 'button:has-text("发布")'),
        ):
            cand = page.locator(p_sel).last if p_sel == 'button:has-text("发布")' else page.locator(p_sel).first
            try:
                if await cand.count() > 0:
                    publish_btn = cand
                    break
            except Exception:
                continue
        if publish_btn is None:
            publish_btn = page.locator('[data-testid="publish-btn"]').first
        await publish_btn.wait_for(state="visible", timeout=15000)

        if is_stop_before_commit():
            await finalize_stop_before_commit(
                page,
                platform="baijiahao",
                publish_btn=publish_btn,
                checks={"title": self.title},
            )
            return

        await commit_click(page, publish_btn, message="即将点击百家号发布按钮", force=True)
        baijiahao_logger.info(_msg("🏃", "已点击发布按钮"))
        await self._wait_for_publish_outcome(page, is_scheduled=False)

    async def main(self):
        async with async_playwright() as playwright:
            await self.upload(playwright)
