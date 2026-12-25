# -*- coding: utf-8 -*-
"""Shared fail-soft account identity (UID / nickname / avatar) extraction helpers.

Persists `.sau_verified_identity.json` next to each account's credential file,
bound to the live file's SHA-256 so stale snapshots are ignored after credential
updates or account switches.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import requests

BILIBILI_NAV_URL = "https://api.bilibili.com/x/web-interface/nav"
_BROWSER_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
)
DOUYIN_USER_INFO_API = "https://creator.douyin.com/web/api/media/user/info/"
TENCENT_AUTH_DATA_API = "https://channels.weixin.qq.com/cgi-bin/mmfinderassistant-bin/auth/auth_data"
XIAOHONGSHU_USER_INFO_API = "https://creator.xiaohongshu.com/api/galaxy/user/info"
TOUTIAO_MEDIA_INFO_API = "https://mp.toutiao.com/mp/agw/media/get_media_info"
BAIJIAHAO_APPINFO_API = "https://baijiahao.baidu.com/builder/app/appinfo"
WEIBO_PROFILE_INFO_API = "https://weibo.com/ajax/profile/info"
XIAOYUZHOU_PROFILE_API = "https://podcaster-api.xiaoyuzhoufm.com/v1/profile/get"
TIKTOK_STUDIO_USER_API = "https://www.tiktok.com/tiktokstudio/api/web/user?aid=1988"

_DEFAULT_NICKNAME_BLACKLIST: frozenset[str] = frozenset(
    {
        "头像",
        "用户头像",
        "个人中心",
        "创作中心",
        "创作者中心",
        "创作者服务平台",
        "快手创作者服务平台",
        "抖音创作者中心",
        "小红书创作服务平台",
        "视频号助手",
        "头条号",
        "百家号",
        "微信公众号",
        "大鱼号",
        "知乎",
        "雪球",
        "微博",
        "虎扑",
        "生活号",
        "账号管理",
        "机构服务",
        "登录",
        "注册",
        "首页",
        "我的",
        "YouTube Studio",
        "TikTok Studio",
        "Meta Business Suite",
        "Profile",
        "Account",
        "Home",
    }
)


def normalize_avatar_url(raw: str | None) -> str | None:
    """Normalize protocol-relative avatar URLs and reject invalid or data URLs."""
    val = str(raw or "").strip()
    if not val:
        return None
    if val.startswith("//"):
        val = "https:" + val
    if val.lower().startswith("data:"):
        return None
    if re.match(r"^https?://", val, re.IGNORECASE) and len(val) <= 2048:
        return val
    return None


def clean_nickname(
    raw: str | None,
    *,
    extra_blacklist: Iterable[str] = (),
) -> str | None:
    """Collapse whitespace and discard generic UI labels or implausible strings."""
    text = re.sub(r"\s+", " ", str(raw or "")).strip()
    if not (1 <= len(text) <= 64):
        return None
    if text.startswith(("http://", "https://")):
        return None
    if text in _DEFAULT_NICKNAME_BLACKLIST:
        return None
    if extra_blacklist and text in set(extra_blacklist):
        return None
    return text


def _domain_matches(domain: str, suffixes: tuple[str, ...]) -> bool:
    clean = (domain or "").strip().lower().lstrip(".")
    if not clean:
        return False
    return any(clean == s or clean.endswith("." + s) for s in suffixes)


def extract_cookie_uid(
    cookies: list[dict[str, Any]],
    *,
    names: tuple[str, ...],
    domains: tuple[str, ...],
    case_sensitive: bool = False,
) -> str | None:
    """Extract the first matching non-empty cookie value scoped to allowed domains."""
    if not names or not domains:
        return None
    targets = set(names) if case_sensitive else {n.lower() for n in names}
    ordered = list(names)
    by_name: dict[str, str] = {}
    for ck in cookies:
        if not isinstance(ck, dict):
            continue
        raw_name = str(ck.get("name") or "").strip()
        cmp_name = raw_name if case_sensitive else raw_name.lower()
        if cmp_name not in targets:
            continue
        if not _domain_matches(str(ck.get("domain") or ""), domains):
            continue
        val = str(ck.get("value") or "").strip()
        if val and cmp_name not in by_name:
            by_name[cmp_name] = val
    for name in ordered:
        key = name if case_sensitive else name.lower()
        if key in by_name:
            return by_name[key]
    return None


def write_verified_identity_snapshot(
    account_file: str | Path,
    *,
    platform: str,
    uid: str | None = None,
    nickname: str | None = None,
    avatar_url: str | None = None,
) -> bool:
    """Atomically write `.sau_verified_identity.json` bound to `account_file` SHA-256."""
    norm_plat = str(platform or "").strip().lower()
    clean_uid = str(uid or "").strip() or None
    clean_nick = clean_nickname(nickname)
    clean_avatar = normalize_avatar_url(avatar_url)
    if not norm_plat or not (clean_uid or clean_nick or clean_avatar):
        return False
    acc_path = Path(account_file)
    if not acc_path.is_file():
        return False
    try:
        state_sha = hashlib.sha256(acc_path.read_bytes()).hexdigest()
    except OSError:
        return False
    snap_path = acc_path.parent / ".sau_verified_identity.json"
    tmp_path = snap_path.with_name(f".sau_verified_identity.{os.getpid()}.tmp")
    payload = {
        "platform": norm_plat,
        "platform_uid": clean_uid,
        "platform_nickname": clean_nick,
        "platform_avatar_url": clean_avatar,
        "storage_state_sha256": state_sha,
        "verified_at": datetime.now(timezone.utc).isoformat(),
    }
    try:
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        if os.name != "nt":
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
        tmp_path.replace(snap_path)
        return True
    except OSError:
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return False


def _first_srcset_url(raw: str | None) -> str | None:
    text = str(raw or "").strip()
    if not text:
        return None
    first = text.split(",", 1)[0].strip()
    if not first:
        return None
    return first.split()[0].strip()


async def scrape_dom_identity(
    page: Any,
    *,
    name_selectors: tuple[str, ...] = (),
    avatar_selectors: tuple[str, ...] = (),
    bg_selectors: tuple[str, ...] = (),
    alt_cleanup: Callable[[str], str] | None = None,
) -> tuple[str | None, str | None]:
    """Best-effort scrape visible nickname & avatar URL from the current page DOM."""
    nickname: str | None = None
    avatar_url: str | None = None

    for sel in name_selectors:
        try:
            loc = page.locator(sel).first
            if await loc.count() > 0 and await loc.is_visible(timeout=500):
                val = clean_nickname(await loc.inner_text(timeout=500))
                if val:
                    nickname = val
                    break
        except Exception:
            continue

    for sel in avatar_selectors:
        try:
            loc = page.locator(sel).first
            if await loc.count() > 0 and await loc.is_visible(timeout=500):
                candidate: str | None = None
                for attr in ("src", "href", "xlink:href", "data-src"):
                    try:
                        candidate = normalize_avatar_url(await loc.get_attribute(attr, timeout=500))
                    except Exception:
                        candidate = None
                    if candidate:
                        break
                if not candidate:
                    try:
                        candidate = normalize_avatar_url(
                            _first_srcset_url(await loc.get_attribute("srcset", timeout=500))
                        )
                    except Exception:
                        candidate = None
                if candidate:
                    avatar_url = candidate
                if nickname is None:
                    try:
                        raw_alt = str(await loc.get_attribute("alt", timeout=500) or "").strip()
                    except Exception:
                        raw_alt = ""
                    if raw_alt:
                        cleaned_alt = alt_cleanup(raw_alt) if alt_cleanup else raw_alt
                        alt_name = clean_nickname(cleaned_alt)
                        if alt_name:
                            nickname = alt_name
                if avatar_url:
                    break
        except Exception:
            continue

    if avatar_url is None and bg_selectors:
        try:
            joined = ", ".join(bg_selectors)
            bg_url = await page.evaluate(
                """(selector) => {
                    let els;
                    try { els = document.querySelectorAll(selector); } catch (e) { return null; }
                    for (const el of els) {
                        const bg = (getComputedStyle(el).backgroundImage || "");
                        const m = bg.match(/url\\(["']?([^"')]+)["']?\\)/i);
                        if (m && m[1] && !m[1].toLowerCase().startsWith("data:")) return m[1];
                    }
                    return null;
                }""",
                joined,
            )
            avatar_url = normalize_avatar_url(bg_url)
        except Exception:
            pass

    return nickname, avatar_url


def _strip_instagram_alt(raw: str) -> str:
    text = raw.strip()
    text = re.sub(r"的头像$", "", text).strip()
    text = re.sub(r"'s profile picture$", "", text, flags=re.IGNORECASE).strip()
    return text


def _strip_zhihu_alt(raw: str) -> str:
    text = raw.strip()
    if text.startswith("点击打开") and text.endswith("的主页"):
        return text.removeprefix("点击打开").removesuffix("的主页").strip()
    return text


@dataclass(frozen=True)
class PlatformIdentitySpec:
    cookie_uid_names: tuple[str, ...] = ()
    cookie_domains: tuple[str, ...] = ()
    name_selectors: tuple[str, ...] = ()
    avatar_selectors: tuple[str, ...] = ()
    bg_selectors: tuple[str, ...] = ()
    fallback_url: str | None = None
    api_kind: str | None = None
    alt_cleanup: Callable[[str], str] | None = None


PLATFORM_IDENTITY_SPECS: dict[str, PlatformIdentitySpec] = {
    "kuaishou": PlatformIdentitySpec(
        cookie_uid_names=("userId",),
        cookie_domains=("kuaishou.com",),
        name_selectors=(
            ".user-info-name",
            "[class*='user-info'] [class*='name']",
            "[class*='account'] [class*='name']",
            "[class*='nickname']",
            "[class*='user-name']",
        ),
        avatar_selectors=(
            "[class*='user-info'] [class*='avatar'] img",
            "[class*='account'] [class*='avatar'] img",
            "[class*='avatar'] img",
            "img[class*='avatar']",
        ),
        bg_selectors=(
            "[class*='user-info'] [class*='avatar']",
            "[class*='account'] [class*='avatar']",
            "[class*='avatar']",
        ),
        fallback_url="https://cp.kuaishou.com/profile",
    ),
    "douyin": PlatformIdentitySpec(
        cookie_uid_names=("uid_tt", "uid_tt_ss"),
        cookie_domains=("douyin.com",),
        name_selectors=(
            "[class*='account-center'] [class*='name']",
            "[class*='user-info'] [class*='name']",
            "[class*='user-name']",
            "[class*='userName']",
            "[class*='account-name']",
        ),
        avatar_selectors=(
            "[class*='account-center'] [class*='avatar'] img",
            "[class*='user-info'] [class*='avatar'] img",
            "[class*='avatar'] img",
            "img[class*='avatar']",
        ),
        bg_selectors=(
            "[class*='account-center'] [class*='avatar']",
            "[class*='user-info'] [class*='avatar']",
            "[class*='avatar']",
        ),
        fallback_url="https://creator.douyin.com/creator-micro/home",
        api_kind="douyin",
    ),
    "tencent": PlatformIdentitySpec(
        cookie_uid_names=("wxuin",),
        cookie_domains=("weixin.qq.com", "qq.com"),
        name_selectors=(
            ".weui-desktop-account__nickname",
            "[class*='account'] [class*='name']",
            "[class*='nickname']",
            "[class*='user-name']",
            "[class*='userName']",
        ),
        avatar_selectors=(
            ".weui-desktop-account__avatar img",
            "[class*='account'] [class*='avatar'] img",
            "[class*='avatar'] img",
            "img[class*='avatar']",
        ),
        bg_selectors=(
            ".weui-desktop-account__avatar",
            "[class*='account'] [class*='avatar']",
            "[class*='avatar']",
        ),
        fallback_url="https://channels.weixin.qq.com/platform",
        api_kind="tencent",
    ),
    "xiaohongshu": PlatformIdentitySpec(
        name_selectors=(
            "[class*='user-info'] [class*='name']",
            "[class*='account'] [class*='name']",
            "[class*='user-name']",
            "[class*='userName']",
            "[class*='nickname']",
        ),
        avatar_selectors=(
            "[class*='user-info'] [class*='avatar'] img",
            "[class*='account'] [class*='avatar'] img",
            "[class*='avatar'] img",
            "img[class*='avatar']",
        ),
        bg_selectors=(
            "[class*='user-info'] [class*='avatar']",
            "[class*='account'] [class*='avatar']",
            "[class*='avatar']",
        ),
        fallback_url="https://creator.xiaohongshu.com/new/home",
        api_kind="xiaohongshu",
    ),
    "toutiao": PlatformIdentitySpec(
        name_selectors=(
            "[class*='user-info'] [class*='name']",
            "[class*='account'] [class*='name']",
            "[class*='user-name']",
            "[class*='nickname']",
        ),
        avatar_selectors=(
            "[class*='user-info'] [class*='avatar'] img",
            "[class*='account'] [class*='avatar'] img",
            "[class*='avatar'] img",
            "img[class*='avatar']",
        ),
        bg_selectors=(
            "[class*='user-info'] [class*='avatar']",
            "[class*='account'] [class*='avatar']",
            "[class*='avatar']",
        ),
        fallback_url="https://mp.toutiao.com/profile_v4/index",
        api_kind="toutiao",
    ),
    "baijiahao": PlatformIdentitySpec(
        name_selectors=(
            "[class*='user-info'] [class*='name']",
            "[class*='account'] [class*='name']",
            "[class*='user-name']",
            "[class*='nickname']",
        ),
        avatar_selectors=(
            "[class*='user-info'] [class*='avatar'] img",
            "[class*='account'] [class*='avatar'] img",
            "[class*='avatar'] img",
            "img[class*='avatar']",
        ),
        bg_selectors=(
            "[class*='user-info'] [class*='avatar']",
            "[class*='account'] [class*='avatar']",
            "[class*='avatar']",
        ),
        fallback_url="https://baijiahao.baidu.com/builder/rc/home",
        api_kind="baijiahao",
    ),
    "weibo": PlatformIdentitySpec(
        cookie_uid_names=("uid",),
        cookie_domains=("weibo.com", "weibo.cn"),
        name_selectors=(
            "a[href*='/u/'] [class*='name']",
            "[class*='user'] [class*='name']",
            "[class*='ProfileHeader'] [class*='name']",
        ),
        avatar_selectors=(
            "a[href*='/u/'] img",
            "[class*='woo-avatar-img']",
            "[class*='avatar'] img",
        ),
        bg_selectors=("[class*='avatar']",),
        api_kind="weibo",
    ),
    "dayu": PlatformIdentitySpec(
        name_selectors=(".header-info .name",),
        avatar_selectors=(".header-info img", "[class*='avatar'] img"),
        bg_selectors=(".header-info [class*='avatar']",),
    ),
    "iqiyi": PlatformIdentitySpec(
        cookie_uid_names=("P00003",),
        cookie_domains=("iqiyi.com",),
        name_selectors=(
            "[class*='user-info'] [class*='name']",
            "[class*='account'] [class*='name']",
            "[class*='nickname']",
            "[class*='userName']",
        ),
        avatar_selectors=(
            "[class*='user-info'] img",
            "[class*='avatar'] img",
            "img[class*='avatar']",
        ),
        bg_selectors=("[class*='avatar']",),
    ),
    "xiaoyuzhou": PlatformIdentitySpec(
        name_selectors=(
            "[class*='mantine-Avatar-root'] ~ [class*='mantine-Text-root']",
            "[class*='buttonText']",
            "[class*='podcast'] [class*='name']",
            "[class*='podcast'] [class*='title']",
            "[class*='user'] [class*='name']",
            "[class*='nickname']",
        ),
        avatar_selectors=(
            "img.mantine-Avatar-image",
            ".mantine-Avatar-root img",
            "img[src*='xyzcdn.net']",
            "[class*='podcast'] img",
            "[class*='avatar'] img",
            "img[class*='avatar']",
        ),
        bg_selectors=("[class*='avatar']",),
        api_kind="xiaoyuzhou",
    ),
    "zhihu": PlatformIdentitySpec(
        avatar_selectors=("button.AppHeader-profileEntry img[alt^='点击打开'][alt$='的主页']",),
        alt_cleanup=_strip_zhihu_alt,
    ),
    "wechat": PlatformIdentitySpec(
        name_selectors=(
            ".weui-desktop-account__nickname",
            ".account_nickname",
            "#account_nickname",
        ),
        avatar_selectors=(
            ".weui-desktop-account__avatar img",
            ".weui-desktop-account__img",
            "[class*='account'] img",
        ),
    ),
    "xueqiu": PlatformIdentitySpec(
        name_selectors=("nav .header-user[data-id] span",),
        avatar_selectors=("nav .header-user img", "[class*='avatar'] img"),
    ),
    "alipay": PlatformIdentitySpec(
        name_selectors=(
            "[class*='account'] [class*='name']",
            "[class*='user'] [class*='name']",
            "[class*='header'] [class*='name']",
        ),
        avatar_selectors=(
            "[class*='avatar'] img",
            "[class*='header'] img",
        ),
        bg_selectors=("[class*='avatar']",),
    ),
    "hupu": PlatformIdentitySpec(
        name_selectors=(
            "[class*='user'] [class*='name']",
            "[class*='nickname']",
            "[class*='header'] [class*='name']",
        ),
        avatar_selectors=(
            "[class*='avatar'] img",
            "[class*='user'] img",
        ),
        bg_selectors=("[class*='avatar']",),
    ),
    "tiktok": PlatformIdentitySpec(
        cookie_uid_names=("uid_tt",),
        cookie_domains=("tiktok.com",),
        name_selectors=(
            "[data-e2e*='user-name']",
            "[class*='user-name']",
            "[class*='nickname']",
        ),
        avatar_selectors=(
            "img[src*='avt-'][src*='tiktokcdn']",
            "img[src*='tiktokcdn'][src*='cropcenter']",
            "img[src*='avt-']",
            "[data-e2e*='avatar'] img",
            "[class*='avatar'] img",
            "header img",
        ),
        bg_selectors=("[data-e2e*='avatar']", "[class*='avatar']"),
        api_kind="tiktok",
    ),
    "youtube": PlatformIdentitySpec(
        name_selectors=(
            "#channel-title",
            "ytcp-entity-page #entity-name",
            "#account-name",
        ),
        avatar_selectors=(
            "#avatar-btn img",
            "yt-img-shadow#avatar img",
            "ytcp-img-with-fallback#avatar img",
        ),
    ),
    "instagram": PlatformIdentitySpec(
        cookie_uid_names=("ds_user_id",),
        cookie_domains=("instagram.com",),
        avatar_selectors=(
            "[aria-selected] img",
            "a[href] img[alt*='的头像']",
            "a[href] img[alt*='profile picture']",
        ),
        alt_cleanup=_strip_instagram_alt,
    ),
    "facebook": PlatformIdentitySpec(
        cookie_uid_names=("c_user",),
        cookie_domains=("facebook.com",),
        avatar_selectors=(
            "[aria-label*='你的个人主页'] image",
            "[aria-label*='Your profile'] image",
            "[aria-label*='账号'] image",
            "[aria-label*='Account'] image",
            "a[href*='/me/'] img",
            "svg image[preserveAspectRatio]",
        ),
    ),
    "facebook-page": PlatformIdentitySpec(
        avatar_selectors=(
            "[data-testid*='page'] img",
            "[role='banner'] img",
            "a[href*='/latest/home'] img",
            "[class*='avatar'] img",
        ),
    ),
    "threads": PlatformIdentitySpec(
        cookie_uid_names=("ds_user_id",),
        cookie_domains=("threads.net", "threads.com"),
        avatar_selectors=(
            "a[href^='/@'][aria-label*='个人主页'] img",
            "a[href^='/@'][aria-label*='Profile'] img",
            "a[href^='/@'] img",
        ),
    ),
}


async def fetch_api_identity(
    api_kind: str,
    context: Any,
    *,
    uid: str | None = None,
    page: Any = None,
) -> tuple[str | None, str | None, str | None]:
    """Call platform's own lightweight session API to read (uid_hint, nickname, avatar_url)."""
    req = getattr(context, "request", None)
    if req is None and page is None:
        return None, None, None
    try:
        if api_kind == "douyin":
            resp = await req.get(DOUYIN_USER_INFO_API, timeout=5000)
            if not resp.ok:
                return None, None, None
            data = await resp.json()
            user = data.get("user") if isinstance(data, dict) else None
            if not isinstance(user, dict):
                return None, None, None
            nick = clean_nickname(user.get("nickname"))
            avatar: str | None = None
            for field in ("avatar_larger", "avatar_medium", "avatar_thumb"):
                obj = user.get(field)
                if isinstance(obj, dict):
                    urls = obj.get("url_list")
                    if isinstance(urls, list) and urls:
                        avatar = normalize_avatar_url(urls[0])
                        if avatar:
                            break
            if not avatar:
                avatar = normalize_avatar_url(user.get("avatar_url"))
            return None, nick, avatar

        if api_kind == "tencent":
            resp = await req.post(
                TENCENT_AUTH_DATA_API,
                headers={
                    "Content-Type": "application/json",
                    "Origin": "https://channels.weixin.qq.com",
                    "Referer": "https://channels.weixin.qq.com/platform",
                },
                data="{}",
                timeout=5000,
            )
            if not resp.ok:
                return None, None, None
            payload = await resp.json()
            if not isinstance(payload, dict) or payload.get("errCode") != 0:
                return None, None, None
            data = payload.get("data")
            user = (data.get("finderUser") or data.get("user")) if isinstance(data, dict) else None
            if not isinstance(user, dict):
                return None, None, None
            uid_hint = str(user.get("finderUsername") or user.get("uniqId") or "").strip() or None
            nick = clean_nickname(user.get("nickname"))
            avatar = normalize_avatar_url(user.get("headImgUrl") or user.get("avatarUrl"))
            return uid_hint, nick, avatar

        if api_kind == "xiaohongshu":
            resp = await req.get(XIAOHONGSHU_USER_INFO_API, timeout=5000)
            if not resp.ok:
                return None, None, None
            payload = await resp.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, dict):
                return None, None, None
            nick = clean_nickname(data.get("userName") or data.get("nickName") or data.get("name"))
            avatar = normalize_avatar_url(data.get("userAvatar") or data.get("avatar") or data.get("image"))
            return None, nick, avatar

        if api_kind == "toutiao":
            resp = await req.get(TOUTIAO_MEDIA_INFO_API, timeout=5000)
            if not resp.ok:
                return None, None, None
            payload = await resp.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, dict):
                return None, None, None
            media = data.get("media") if isinstance(data.get("media"), dict) else {}
            user = data.get("user") if isinstance(data.get("user"), dict) else {}
            nick = clean_nickname(media.get("display_name") or user.get("screen_name"))
            avatar = normalize_avatar_url(
                media.get("https_avatar_url")
                or media.get("https_display_avatar_url")
                or user.get("https_avatar_url")
            )
            return None, nick, avatar

        if api_kind == "baijiahao":
            if req is None:
                return None, None, None
            resp = await req.get(BAIJIAHAO_APPINFO_API, timeout=5000)
            if not resp.ok:
                return None, None, None
            payload = await resp.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            user = data.get("user") if isinstance(data, dict) else None
            if not isinstance(user, dict):
                return None, None, None
            uid_hint = str(user.get("app_id") or user.get("userid") or user.get("id") or "").strip() or None
            nick = clean_nickname(user.get("name") or user.get("display_name"))
            avatar = normalize_avatar_url(user.get("avatar") or user.get("avatar_unify"))
            return uid_hint, nick, avatar

        if api_kind == "xiaoyuzhou":
            if req is None:
                return None, None, None
            cookies: list[dict[str, Any]] = []
            try:
                cookies = await context.cookies("https://podcaster.xiaoyuzhoufm.com")
            except TypeError:
                cookies = await context.cookies()
            except Exception:
                try:
                    cookies = await context.cookies()
                except Exception:
                    cookies = []
            if not cookies:
                try:
                    cookies = await context.cookies()
                except Exception:
                    cookies = []
            token = ""
            for ck in cookies:
                if not isinstance(ck, dict):
                    continue
                if str(ck.get("name") or "").strip() == "x-jike-access-token":
                    val = str(ck.get("value") or "").strip()
                    if val:
                        token = val
                        break
            if not token:
                return None, None, None
            resp = await req.get(
                XIAOYUZHOU_PROFILE_API,
                headers={
                    "x-jike-access-token": token,
                    "Origin": "https://podcaster.xiaoyuzhoufm.com",
                    "Referer": "https://podcaster.xiaoyuzhoufm.com/",
                },
                timeout=6000,
            )
            if not resp.ok:
                return None, None, None
            payload = await resp.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            if not isinstance(data, dict):
                return None, None, None
            uid_hint = str(data.get("uid") or "").strip() or None
            nick = clean_nickname(data.get("nickname"))
            avatar_obj = data.get("avatar") if isinstance(data.get("avatar"), dict) else {}
            picture = avatar_obj.get("picture") if isinstance(avatar_obj.get("picture"), dict) else {}
            avatar: str | None = None
            for field in ("smallPicUrl", "middlePicUrl", "picUrl", "thumbnailUrl", "largePicUrl"):
                avatar = normalize_avatar_url(picture.get(field))
                if avatar:
                    break
            return uid_hint, nick, avatar

        if api_kind == "tiktok":
            payload: Any = None
            if page is not None:
                try:
                    payload = await page.evaluate(
                        """async () => {
                            try {
                                const r = await fetch("/tiktokstudio/api/web/user?aid=1988", {credentials: "include"});
                                if (!r.ok) return null;
                                return await r.json();
                            } catch (e) {
                                return null;
                            }
                        }"""
                    )
                except Exception:
                    payload = None
            if payload is None and req is not None:
                resp = await req.get(
                    TIKTOK_STUDIO_USER_API,
                    headers={"Referer": "https://www.tiktok.com/tiktokstudio/upload?lang=en"},
                    timeout=6000,
                )
                if resp.ok:
                    payload = await resp.json()
            if not isinstance(payload, dict):
                return None, None, None
            ubi = payload.get("userBaseInfo") if isinstance(payload.get("userBaseInfo"), dict) else {}
            uprof = ubi.get("UserProfile") if isinstance(ubi.get("UserProfile"), dict) else {}
            user_base = uprof.get("UserBase") if isinstance(uprof.get("UserBase"), dict) else {}
            uid_hint = str(payload.get("userId") or user_base.get("Id") or "").strip() or None
            nick = clean_nickname(user_base.get("NickName") or user_base.get("UniqId"))
            avatar = None
            avatars = user_base.get("Avatars")
            if isinstance(avatars, list):
                for entry in avatars:
                    if not isinstance(entry, dict):
                        continue
                    url_info = entry.get("UrlInfo") if isinstance(entry.get("UrlInfo"), dict) else {}
                    url_list = url_info.get("UrlList")
                    if isinstance(url_list, list):
                        for cand in url_list:
                            avatar = normalize_avatar_url(cand)
                            if avatar:
                                break
                    if avatar:
                        break
            if not avatar:
                avatar_uris = user_base.get("AvatarUris")
                if isinstance(avatar_uris, dict):
                    for cand in avatar_uris.values():
                        avatar = normalize_avatar_url(cand)
                        if avatar:
                            break
            return uid_hint, nick, avatar

        if api_kind == "weibo":
            if not uid:
                return None, None, None
            resp = await req.get(
                f"{WEIBO_PROFILE_INFO_API}?uid={uid}",
                headers={"Referer": "https://weibo.com/"},
                timeout=5000,
            )
            if not resp.ok:
                return None, None, None
            payload = await resp.json()
            data = payload.get("data") if isinstance(payload, dict) else None
            user = data.get("user") if isinstance(data, dict) else None
            if not isinstance(user, dict):
                return None, None, None
            nick = clean_nickname(user.get("screen_name"))
            avatar = normalize_avatar_url(
                user.get("avatar_hd") or user.get("avatar_large") or user.get("profile_image_url")
            )
            return None, nick, avatar
    except Exception:
        return None, None, None
    return None, None, None


def _proxy_dict(proxy_url: str | None) -> dict[str, str | None]:
    clean = str(proxy_url or "").strip()
    if not clean:
        return {"http": None, "https": None}
    return {"http": clean, "https": clean}


def fetch_and_write_bilibili_identity(
    bili_cookie_file: str | Path,
    *,
    proxy_url: str | None = None,
) -> bool:
    """Fetch Bilibili nav profile using `biliup_cookies.json` and persist hash-bound snapshot."""
    try:
        cookie_path = Path(bili_cookie_file)
        if not cookie_path.is_file():
            return False
        raw = json.loads(cookie_path.read_text(encoding="utf-8", errors="replace"))
        cookies_info = raw.get("cookie_info", {}).get("cookies", []) if isinstance(raw, dict) else []
        if not isinstance(cookies_info, list):
            return False
        cookie_dict: dict[str, str] = {}
        dede_uid: str | None = None
        for ck in cookies_info:
            if not isinstance(ck, dict):
                continue
            name = str(ck.get("name") or "").strip()
            val = str(ck.get("value") or "").strip()
            if not name:
                continue
            cookie_dict[name] = val
            if name.lower() == "dedeuserid" and val:
                dede_uid = val
        if not cookie_dict:
            return False
        clean_proxy = str(proxy_url or "").strip()
        with requests.Session() as session:
            session.trust_env = False
            if clean_proxy:
                session.proxies = {"http": clean_proxy, "https": clean_proxy}
            resp = session.get(
                BILIBILI_NAV_URL,
                cookies=cookie_dict,
                headers={
                    "User-Agent": _BROWSER_USER_AGENT,
                    "Referer": "https://www.bilibili.com/",
                    "Accept": "application/json",
                },
                timeout=8,
            )
        if not resp.ok:
            return False
        payload = resp.json()
        data = payload.get("data") if isinstance(payload, dict) else None
        if not isinstance(data, dict) or data.get("isLogin") is not True:
            return False
        uid = dede_uid or (str(data.get("mid") or "").strip() or None)
        nickname = clean_nickname(data.get("uname"))
        avatar_url = normalize_avatar_url(data.get("face"))
        return write_verified_identity_snapshot(
            cookie_path,
            platform="bilibili",
            uid=uid,
            nickname=nickname,
            avatar_url=avatar_url,
        )
    except Exception:
        return False


async def extract_and_write_platform_identity(
    platform: str,
    page: Any,
    context: Any,
    account_file: str | Path,
    *,
    known_uid: str | None = None,
    known_nickname: str | None = None,
    known_avatar_url: str | None = None,
    allow_fallback_goto: bool = True,
    logger: Any = None,
) -> dict[str, str | None] | None:
    """Fail-soft extraction of UID/nickname/avatar (DOM -> API -> optional fallback page)."""
    plat = str(platform or "").strip().lower()
    spec = PLATFORM_IDENTITY_SPECS.get(plat)
    if spec is None:
        return None
    try:
        uid = str(known_uid or "").strip() or None
        nickname = clean_nickname(known_nickname)
        avatar_url = normalize_avatar_url(known_avatar_url)

        if not uid and spec.cookie_uid_names and spec.cookie_domains:
            try:
                cookies = await context.cookies()
                uid = extract_cookie_uid(
                    cookies,
                    names=spec.cookie_uid_names,
                    domains=spec.cookie_domains,
                )
            except Exception:
                pass

        if not nickname or not avatar_url:
            dom_nick, dom_avatar = await scrape_dom_identity(
                page,
                name_selectors=spec.name_selectors,
                avatar_selectors=spec.avatar_selectors,
                bg_selectors=spec.bg_selectors,
                alt_cleanup=spec.alt_cleanup,
            )
            nickname = nickname or dom_nick
            avatar_url = avatar_url or dom_avatar

        if spec.api_kind and (not uid or not nickname or not avatar_url):
            api_uid, api_nick, api_avatar = await fetch_api_identity(
                spec.api_kind,
                context,
                uid=uid,
                page=page,
            )
            if not uid and api_uid:
                uid = api_uid
            nickname = nickname or api_nick
            avatar_url = avatar_url or api_avatar

        if (
            allow_fallback_goto
            and spec.fallback_url
            and (not nickname or not avatar_url)
        ):
            try:
                await page.goto(spec.fallback_url, wait_until="domcontentloaded", timeout=8000)
                await page.wait_for_timeout(1500)
                fb_nick, fb_avatar = await scrape_dom_identity(
                    page,
                    name_selectors=spec.name_selectors,
                    avatar_selectors=spec.avatar_selectors,
                    bg_selectors=spec.bg_selectors,
                    alt_cleanup=spec.alt_cleanup,
                )
                nickname = nickname or fb_nick
                avatar_url = avatar_url or fb_avatar
            except Exception:
                pass

        if not (uid or nickname or avatar_url):
            return None

        wrote = write_verified_identity_snapshot(
            account_file,
            platform=plat,
            uid=uid,
            nickname=nickname,
            avatar_url=avatar_url,
        )
        if not wrote:
            return None
        return {
            "platform_uid": uid,
            "platform_nickname": nickname,
            "platform_avatar_url": avatar_url,
        }
    except Exception as exc:
        if logger is not None:
            try:
                logger.warning(f"⚠️ 提取 {plat} 账号昵称/头像失败（不影响登录）: {exc}")
            except Exception:
                pass
        return None
