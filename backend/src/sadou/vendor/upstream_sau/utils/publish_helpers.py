"""Shared publishing helpers inspired by Awesome-short-video-maker.

Provides:
- Unified interstitial/popover cleanup (`dismiss_platform_interstitials`).
- Real-page pre-submit form audit (`audit_pre_submit_form`).
- Zero-publish `stop-before-commit` finalizer (`finalize_stop_before_commit`).
"""

from __future__ import annotations

import json
import os
import re
import tempfile
from pathlib import Path
from typing import Any

from utils.failure_capture import capture_preflight_snapshot
from utils.sau_events import emit_sau_event
from utils.selector_registry import get_selectors


def is_stop_before_commit() -> bool:
    """Return True when real-page preflight mode should stop before clicking publish."""
    raw = os.environ.get("SAU_STOP_BEFORE_COMMIT", "").strip().lower()
    return raw in {"1", "true", "yes", "on"}


def get_preflight_dir() -> Path:
    """Return output directory for stop-before-commit screenshots and JSON reports."""
    raw = os.environ.get("SAU_PREFLIGHT_DIR", "").strip()
    if raw:
        return Path(raw).expanduser().resolve()
    failure_dir = os.environ.get("SAU_FAILURE_DIR", "").strip()
    if failure_dir:
        return Path(failure_dir).expanduser().resolve() / "preflight"
    return (Path(tempfile.gettempdir()) / "sadou-preflight").resolve()


async def _is_loc_visible(loc: Any, timeout_ms: int = 250) -> bool:
    try:
        return await loc.count() > 0 and await loc.is_visible(timeout=timeout_ms)
    except Exception:
        return False


async def dismiss_platform_interstitials(page: Any, platform: str) -> list[str]:
    """Dismiss common non-blocking notices, popovers, surveys, or onboarding overlays."""
    plat = (platform or "").strip().lower()
    dismissed: list[str] = []

    if plat == "baijiahao":
        for sel in get_selectors("baijiahao", "notice_dismiss_buttons", ('button:has-text("我知道了")',)):
            try:
                loc = page.locator(sel).first
                if await _is_loc_visible(loc, 250):
                    await loc.click(timeout=2000)
                    dismissed.append(sel)
                    if hasattr(page, "wait_for_timeout"):
                        await page.wait_for_timeout(200)
            except Exception:
                continue

        popover_sels = get_selectors(
            "baijiahao",
            "blocking_popovers",
            (
                '.cheetah-popover-inner:has-text("新增智能文案")',
                'div[role="tooltip"].cheetah-popover-inner',
                '.cheetah-popover:not(.cheetah-popover-hidden) .cheetah-popover-inner',
            ),
        )
        close_sels = get_selectors(
            "baijiahao",
            "popover_close_controls",
            ("button", '[role="button"]', '[class*="close"]', "svg", ':text-is("×")', ':text-is("✕")'),
        )
        popover_expr = ", ".join(popover_sels)
        for _ in range(3):
            try:
                pop = page.locator(popover_expr).first
                if not await _is_loc_visible(pop, 250):
                    break
            except Exception:
                break
            closed_one = False
            for c_sel in close_sels:
                try:
                    btn = pop.locator(c_sel).first
                    if await _is_loc_visible(btn, 250):
                        await btn.click(timeout=2500)
                        dismissed.append(c_sel)
                        closed_one = True
                        break
                except Exception:
                    continue
            if not closed_one and hasattr(page, "keyboard"):
                try:
                    await page.keyboard.press("Escape")
                    dismissed.append("Escape")
                except Exception:
                    pass
            if hasattr(page, "wait_for_timeout"):
                await page.wait_for_timeout(250)
        return dismissed

    if plat == "kuaishou":
        try:
            dialogs = page.locator("[role='dialog']:visible")
            if await dialogs.count() > 0:
                d_txt = ""
                try:
                    d_txt = (await dialogs.first.inner_text() or "").strip()
                except Exception:
                    d_txt = ""
                if re.search(r"满意度|使用体验|问卷", d_txt):
                    for sel in get_selectors(
                        "kuaishou",
                        "survey_dialog_dismiss_buttons",
                        ("button:has-text('暂不评价')", "button:has-text('以后再说')", "button:has-text('关闭')"),
                    ):
                        try:
                            btn = dialogs.first.locator(sel).first
                            if await _is_loc_visible(btn, 200):
                                await btn.click(timeout=1500)
                                dismissed.append(sel)
                                break
                        except Exception:
                            continue
        except Exception:
            pass
        for sel in get_selectors("kuaishou", "notice_dismiss_buttons", ("button:has-text('我知道了')",)):
            try:
                loc = page.locator(sel).first
                if await _is_loc_visible(loc, 200):
                    await loc.click(timeout=1500)
                    dismissed.append(sel)
            except Exception:
                continue
        return dismissed

    if plat == "douyin":
        for sel in get_selectors("douyin", "notice_dismiss_buttons", ("button:has-text('我知道了')",)):
            try:
                loc = page.locator(sel).first
                if await _is_loc_visible(loc, 200):
                    await loc.click(timeout=1500)
                    dismissed.append(sel)
            except Exception:
                continue
        if hasattr(page, "evaluate"):
            try:
                removed = await page.evaluate(
                    """() => {
                        const nodes = document.querySelectorAll('.shepherd-element, .shepherd-modal-overlay-container');
                        nodes.forEach((n) => n.remove());
                        return nodes.length;
                    }"""
                )
                if removed:
                    dismissed.append("shepherd-overlay")
            except Exception:
                pass
        return dismissed

    if plat == "toutiao":
        for sel in get_selectors(
            "toutiao",
            "notice_dismiss_buttons",
            ("button:has-text('我知道了')", "[role='button']:has-text('我知道了')", ":text-is('我知道了')"),
        ):
            try:
                loc = page.locator(sel).first
                if await _is_loc_visible(loc, 250):
                    await loc.click(timeout=1500)
                    dismissed.append(sel)
                    if hasattr(page, "wait_for_timeout"):
                        await page.wait_for_timeout(200)
            except Exception:
                continue
        return dismissed

    if plat == "tiktok":
        overlay_sels = get_selectors(
            "tiktok",
            "overlay_selectors",
            ("#react-joyride-portal .react-joyride__overlay", ".react-joyride__overlay"),
        )
        dismiss_sels = get_selectors("tiktok", "overlay_dismiss_selectors", ())
        for _ in range(3):
            any_vis = False
            for o_sel in overlay_sels:
                if await _is_loc_visible(page.locator(o_sel).first, 200):
                    any_vis = True
                    break
            if not any_vis:
                break
            clicked = False
            for d_sel in dismiss_sels:
                try:
                    btn = page.locator(d_sel).first
                    if await _is_loc_visible(btn, 200):
                        await btn.click(timeout=2000)
                        dismissed.append(d_sel)
                        clicked = True
                        break
                except Exception:
                    continue
            if not clicked and hasattr(page, "keyboard"):
                try:
                    await page.keyboard.press("Escape")
                    dismissed.append("Escape")
                except Exception:
                    pass
            if hasattr(page, "wait_for_timeout"):
                await page.wait_for_timeout(250)
        return dismissed

    return dismissed


async def audit_pre_submit_form(
    page: Any,
    platform: str,
    *,
    publish_btn: Any | None = None,
    ignore_overlays: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Audit publish button availability, visible form errors, and blocking overlays."""
    plat = (platform or "").strip().lower()
    publish_visible = False
    publish_enabled = False

    if publish_btn is not None:
        try:
            publish_visible = await _is_loc_visible(publish_btn, 400)
        except Exception:
            publish_visible = False
        if publish_visible:
            disabled_attr = None
            aria_disabled = None
            cls = ""
            if hasattr(publish_btn, "get_attribute"):
                try:
                    disabled_attr = await publish_btn.get_attribute("disabled")
                    aria_disabled = await publish_btn.get_attribute("aria-disabled")
                    cls = str(await publish_btn.get_attribute("class") or "")
                except Exception:
                    pass
            is_disabled = False
            if hasattr(publish_btn, "is_disabled"):
                try:
                    is_disabled = bool(await publish_btn.is_disabled())
                except Exception:
                    is_disabled = False
            publish_enabled = (
                not is_disabled
                and disabled_attr is None
                and str(aria_disabled or "").lower() != "true"
                and "is-disabled" not in cls.lower()
                and "ant-btn-disabled" not in cls.lower()
                and "weui-desktop-btn_disabled" not in cls.lower()
                and not re.search(r"(^|\s)disabled(\s|$)", cls.lower())
            )

    visible_errors: list[str] = []
    seen_errors: set[str] = set()
    for err_sel in get_selectors(plat, "form_errors", ()):
        try:
            loc = page.locator(err_sel)
            cnt = await loc.count()
            for idx in range(min(cnt, 5)):
                item = loc.nth(idx) if hasattr(loc, "nth") and cnt > 1 else loc.first
                if await _is_loc_visible(item, 200):
                    txt = (await item.inner_text() or "").strip()
                    txt = re.sub(r"\s+", " ", txt)[:160]
                    if txt and txt not in seen_errors and not any(
                        ok_w in txt for ok_w in ("发布成功", "提交成功", "保存成功", "上传成功", "未发现问题")
                    ):
                        seen_errors.add(txt)
                        visible_errors.append(txt)
        except Exception:
            continue

    blocking_overlays: list[str] = []
    overlay_sels = list(get_selectors(plat, "blocking_overlays", ()))
    if plat == "baijiahao":
        for p_sel in get_selectors(plat, "blocking_popovers", ()):
            if p_sel not in overlay_sels:
                overlay_sels.append(p_sel)
    ignored = set(ignore_overlays)
    for o_sel in overlay_sels:
        if o_sel in ignored:
            continue
        try:
            loc = page.locator(o_sel).first
            if await _is_loc_visible(loc, 200):
                blocking_overlays.append(o_sel)
        except Exception:
            continue

    ready = bool(
        publish_visible
        and publish_enabled
        and not visible_errors
        and not blocking_overlays
    )
    return {
        "platform": plat,
        "publish_button_visible": publish_visible,
        "publish_button_enabled": publish_enabled,
        "visible_errors": visible_errors,
        "blocking_overlays": blocking_overlays,
        "ready_to_publish": ready,
    }


async def finalize_stop_before_commit(
    page: Any,
    *,
    platform: str,
    publish_btn: Any | None = None,
    checks: dict[str, Any] | None = None,
    result_file: Path | None = None,
    ignore_overlays: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Capture a full-page preflight snapshot and return WITHOUT emitting commit_point or clicking publish."""
    audit = await audit_pre_submit_form(
        page, platform, publish_btn=publish_btn, ignore_overlays=ignore_overlays
    )
    out_dir = get_preflight_dir()
    snap = await capture_preflight_snapshot(
        page,
        platform=platform,
        output_dir=out_dir,
        checks=checks or {},
        audit=audit,
    )
    payload: dict[str, Any] = {
        "platform": (platform or "").strip().lower(),
        "status": "preflight_ready" if audit["ready_to_publish"] else "preflight_blocked",
        "clicked_publish": False,
        "audit": audit,
        "checks": checks or {},
        "screenshot": snap.get("screenshot"),
        "report_json": snap.get("report_json"),
    }
    if result_file is not None:
        rf = Path(result_file)
        rf.parent.mkdir(parents=True, exist_ok=True)
        rf.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary = (
        f"[{platform}] stop-before-commit 实页预检完成："
        f"status={payload['status']}, publish_visible={audit['publish_button_visible']}, "
        f"publish_enabled={audit['publish_button_enabled']}, "
        f"errors={len(audit['visible_errors'])}, overlays={len(audit['blocking_overlays'])}"
    )
    emit_sau_event("log", level="info" if audit["ready_to_publish"] else "warning", message=summary)

    if not audit["ready_to_publish"]:
        reasons: list[str] = []
        if not audit["publish_button_visible"]:
            reasons.append("发布按钮不可见")
        elif not audit["publish_button_enabled"]:
            reasons.append("发布按钮处于禁用状态")
        if audit["visible_errors"]:
            reasons.append("页面报错: " + "；".join(audit["visible_errors"][:3]))
        if audit["blocking_overlays"]:
            reasons.append("遮挡浮层: " + ", ".join(audit["blocking_overlays"][:3]))
        raise RuntimeError(f"[{platform}] 实页预检未通过（未点击发布）: " + " | ".join(reasons))

    return payload
