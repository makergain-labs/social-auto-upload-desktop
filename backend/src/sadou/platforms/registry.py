"""Unified declarative Platform Registry (Single Source of Truth).

Every backend subsystem (adapters, upstream bridge, browser profile handling,
embedded session sync, scheduler retry guards, identity cookie matching) and
external sync artifacts (``engine-manifest.json``, ``telemetry-worker/src/worker.js``)
derive their platform sets and metadata from ``PLATFORM_REGISTRY``.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class PlatformSpec:
    """Declarative specification for one supported publishing platform."""

    key: str
    display_name: str
    region: Literal["domestic", "overseas"]
    login_url: str
    creator_url: str
    supported_in_v01: bool = True
    selectable: bool = True
    auto_publish_enabled: bool = True
    risk_level: Literal["normal", "high"] = "normal"
    auth_modes: tuple[str, ...] = ("browser",)
    execution_channels: tuple[str, ...] = ("browser",)
    uses_browser_profile: bool = True
    supports_embedded_sync: bool = True
    unsafe_timeout_api_retry: bool = False
    has_runtime_flags: bool = True
    login_has_runtime_flags: bool = True
    prefer_full_chrome_headless: bool = False
    cookie_domains: tuple[str, ...] = ()
    embedded_sync_domains: tuple[str, ...] = ()

    def to_manifest_entry(self) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "display_name": self.display_name,
            "region": self.region,
            "login_url": self.login_url,
            "creator_url": self.creator_url,
            "supported_in_v01": self.supported_in_v01,
        }
        if not self.selectable:
            entry["selectable"] = False
        if not self.auto_publish_enabled:
            entry["auto_publish_enabled"] = False
        if self.risk_level != "normal":
            entry["risk_level"] = self.risk_level
        return entry

    def to_telemetry_entry(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "display_name": self.display_name,
            "region": self.region,
            "high_risk": self.risk_level == "high",
        }

    def to_public_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "display_name": self.display_name,
            "region": self.region,
            "login_url": self.login_url,
            "creator_url": self.creator_url,
            "supported_in_v01": self.supported_in_v01,
            "selectable": self.selectable,
            "auto_publish_enabled": self.auto_publish_enabled,
            "risk_level": self.risk_level,
            "auth_modes": list(self.auth_modes),
            "execution_channels": list(self.execution_channels),
            "uses_browser_profile": self.uses_browser_profile,
            "supports_embedded_sync": self.supports_embedded_sync,
        }


_ORDERED_SPECS: tuple[PlatformSpec, ...] = (
    # --- Domestic ---
    PlatformSpec(
        key="douyin",
        display_name="抖音",
        region="domestic",
        login_url="https://creator.douyin.com/",
        creator_url="https://creator.douyin.com/creator-micro/content/upload",
        cookie_domains=("douyin.com",),
        embedded_sync_domains=("douyin.com", "bytedance.com", "snssdk.com"),
    ),
    PlatformSpec(
        key="tencent",
        display_name="视频号",
        region="domestic",
        login_url="https://channels.weixin.qq.com/",
        creator_url="https://channels.weixin.qq.com/platform/post/create",
        prefer_full_chrome_headless=True,
        cookie_domains=("weixin.qq.com", "qq.com"),
    ),
    PlatformSpec(
        key="bilibili",
        display_name="B 站",
        region="domestic",
        login_url="https://passport.bilibili.com/login",
        creator_url="https://member.bilibili.com/platform/upload/video/frame",
        auth_modes=("qr_cli", "browser"),
        execution_channels=("native_api",),
        uses_browser_profile=False,
        supports_embedded_sync=False,
        has_runtime_flags=False,
        login_has_runtime_flags=False,
    ),
    PlatformSpec(
        key="kuaishou",
        display_name="快手",
        region="domestic",
        login_url="https://cp.kuaishou.com/",
        creator_url="https://cp.kuaishou.com/article/publish/video",
        cookie_domains=("kuaishou.com",),
    ),
    PlatformSpec(
        key="baijiahao",
        display_name="百家号",
        region="domestic",
        login_url="https://baijiahao.baidu.com/",
        creator_url="https://baijiahao.baidu.com/builder/rc/edit?type=videoV2",
        cookie_domains=("baidu.com",),
    ),
    PlatformSpec(
        key="toutiao",
        display_name="今日头条",
        region="domestic",
        login_url="https://mp.toutiao.com/",
        creator_url="https://mp.toutiao.com/profile_v4/xigua/upload-video",
        cookie_domains=("toutiao.com",),
        embedded_sync_domains=("toutiao.com", "snssdk.com"),
    ),
    PlatformSpec(
        key="wechat",
        display_name="微信公众号",
        region="domestic",
        login_url="https://mp.weixin.qq.com/",
        creator_url="https://mp.weixin.qq.com/",
        login_has_runtime_flags=False,
        cookie_domains=("weixin.qq.com",),
    ),
    PlatformSpec(
        key="weibo",
        display_name="微博",
        region="domestic",
        login_url="https://weibo.com/login.php",
        creator_url="https://weibo.com/upload/channel",
        cookie_domains=("weibo.com", "weibo.cn"),
    ),
    PlatformSpec(
        key="dayu",
        display_name="大鱼号",
        region="domestic",
        login_url="https://mp.dayu.com/",
        creator_url="https://mp.dayu.com/dashboard/index",
        login_has_runtime_flags=False,
        cookie_domains=("dayu.com", "uc.cn"),
    ),
    PlatformSpec(
        key="zhihu",
        display_name="知乎",
        region="domestic",
        login_url="https://www.zhihu.com/signin",
        creator_url="https://zhuanlan.zhihu.com/write",
        login_has_runtime_flags=False,
        cookie_domains=("zhihu.com",),
    ),
    PlatformSpec(
        key="alipay",
        display_name="支付宝生活号",
        region="domestic",
        login_url="https://c.alipay.com/",
        creator_url="https://c.alipay.com/",
        cookie_domains=("alipay.com",),
    ),
    PlatformSpec(
        key="hupu",
        display_name="虎扑",
        region="domestic",
        login_url="https://my.hupu.com/",
        creator_url="https://bbs.hupu.com/",
        cookie_domains=("hupu.com",),
    ),
    PlatformSpec(
        key="xueqiu",
        display_name="雪球",
        region="domestic",
        login_url="https://xueqiu.com/",
        creator_url="https://mp.xueqiu.com/",
        login_has_runtime_flags=False,
        cookie_domains=("xueqiu.com",),
    ),
    PlatformSpec(
        key="xiaohongshu",
        display_name="小红书",
        region="domestic",
        login_url="https://creator.xiaohongshu.com/login",
        creator_url="https://creator.xiaohongshu.com/publish/publish",
        selectable=False,
        auto_publish_enabled=False,
        risk_level="high",
        cookie_domains=("xiaohongshu.com",),
    ),
    # --- Overseas ---
    PlatformSpec(
        key="youtube",
        display_name="YouTube",
        region="overseas",
        login_url="https://accounts.google.com/",
        creator_url="https://studio.youtube.com/",
        auth_modes=("oauth2", "browser"),
        execution_channels=("native_api", "browser"),
        unsafe_timeout_api_retry=True,
        embedded_sync_domains=("youtube.com", "google.com"),
    ),
    PlatformSpec(
        key="tiktok",
        display_name="TikTok",
        region="overseas",
        login_url="https://www.tiktok.com/login",
        creator_url="https://www.tiktok.com/creator-center/upload",
        cookie_domains=("tiktok.com",),
    ),
    PlatformSpec(
        key="instagram",
        display_name="Instagram",
        region="overseas",
        login_url="https://www.instagram.com/accounts/login/",
        creator_url="https://www.instagram.com/",
        cookie_domains=("instagram.com",),
    ),
    PlatformSpec(
        key="facebook",
        display_name="Facebook 个人",
        region="overseas",
        login_url="https://www.facebook.com/login",
        creator_url="https://www.facebook.com/",
        cookie_domains=("facebook.com",),
    ),
    PlatformSpec(
        key="facebook-page",
        display_name="Facebook 专页",
        region="overseas",
        login_url="https://business.facebook.com/",
        creator_url="https://business.facebook.com/latest/composer",
        cookie_domains=("facebook.com",),
    ),
    PlatformSpec(
        key="x",
        display_name="X / Twitter",
        region="overseas",
        login_url="https://x.com/i/flow/login",
        creator_url="https://x.com/compose/post",
        auth_modes=("oauth2",),
        execution_channels=("native_api",),
        uses_browser_profile=False,
        supports_embedded_sync=False,
        unsafe_timeout_api_retry=True,
        has_runtime_flags=False,
        login_has_runtime_flags=False,
    ),
    PlatformSpec(
        key="threads",
        display_name="Threads",
        region="overseas",
        login_url="https://www.threads.net/login",
        creator_url="https://www.threads.net/",
        auth_modes=("api_token", "browser"),
        execution_channels=("native_api", "browser"),
        unsafe_timeout_api_retry=True,
        cookie_domains=("threads.net", "threads.com", "instagram.com"),
    ),
    # --- Additional Domestic ---
    PlatformSpec(
        key="iqiyi",
        display_name="爱奇艺",
        region="domestic",
        login_url="https://creator.iqiyi.com/",
        creator_url="https://creator.iqiyi.com/",
        cookie_domains=("iqiyi.com",),
    ),
    PlatformSpec(
        key="xiaoyuzhou",
        display_name="小宇宙",
        region="domestic",
        login_url="https://podcaster.xiaoyuzhoufm.com/podcast",
        creator_url="https://podcaster.xiaoyuzhoufm.com/podcast",
        cookie_domains=("xiaoyuzhoufm.com",),
    ),
)

PLATFORM_REGISTRY: dict[str, PlatformSpec] = {spec.key: spec for spec in _ORDERED_SPECS}


def get_platform_spec(platform: str) -> PlatformSpec:
    key = (platform or "").strip().lower()
    if key not in PLATFORM_REGISTRY:
        raise ValueError(f"Unsupported platform: {platform!r}")
    return PLATFORM_REGISTRY[key]


def list_platform_specs() -> list[PlatformSpec]:
    return list(_ORDERED_SPECS)


def all_platform_keys() -> frozenset[str]:
    return frozenset(PLATFORM_REGISTRY.keys())


def non_browser_profile_platforms() -> frozenset[str]:
    return frozenset(s.key for s in _ORDERED_SPECS if not s.uses_browser_profile)


def unsupported_embedded_sync_platforms() -> frozenset[str]:
    return frozenset(s.key for s in _ORDERED_SPECS if not s.supports_embedded_sync)


def unsafe_timeout_api_platforms() -> frozenset[str]:
    return frozenset(s.key for s in _ORDERED_SPECS if s.unsafe_timeout_api_retry)


def native_api_platforms() -> frozenset[str]:
    return frozenset(s.key for s in _ORDERED_SPECS if "native_api" in s.execution_channels)


def runtime_flag_platforms() -> frozenset[str]:
    return frozenset(s.key for s in _ORDERED_SPECS if s.has_runtime_flags)


def login_runtime_flag_platforms() -> frozenset[str]:
    return frozenset(s.key for s in _ORDERED_SPECS if s.login_has_runtime_flags)


def full_chrome_headless_platforms() -> frozenset[str]:
    return frozenset(s.key for s in _ORDERED_SPECS if s.prefer_full_chrome_headless)


def platform_cookie_domains_map() -> dict[str, tuple[str, ...]]:
    return {s.key: s.cookie_domains for s in _ORDERED_SPECS if s.cookie_domains}


def platform_embedded_sync_domains(platform: str) -> tuple[str, ...]:
    key = (platform or "").strip().lower()
    spec = PLATFORM_REGISTRY.get(key)
    if spec is None:
        return ()
    return spec.embedded_sync_domains or spec.cookie_domains


def export_manifest_platforms() -> dict[str, dict[str, Any]]:
    return {s.key: s.to_manifest_entry() for s in _ORDERED_SPECS}


def export_telemetry_platforms() -> list[dict[str, Any]]:
    return [s.to_telemetry_entry() for s in _ORDERED_SPECS]
