"""Platform publishing policies, cover slot planning, schedule checks, and proxy safety.

Synthesizes battle-tested multi-platform publishing rules and
dreammis/social-auto-upload PRs (#315, #323, #326, #327).
"""

from __future__ import annotations

import calendar
import os
import random
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import unquote, urlsplit, urlunsplit

BEIJING = timezone(timedelta(hours=8))
ALLOWED_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})
URL_PATTERN = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
TENCENT_SHORT_TITLE_ALLOWED = re.compile(r'^[℃\u4E00-\u9FA5A-Za-z0-9《》"“”:：+?？%\s]+$')

COVER_SLOT_LABELS: dict[str, str] = {
    "portrait_3_4": "3:4 竖版封面",
    "landscape_4_3": "4:3 横版封面",
    "landscape_16_9": "16:9 横版封面",
    "square_1_1": "1:1 方形封面",
    "custom": "自定义封面",
}

BAIJIAHAO_CREATION_STATEMENTS: tuple[str, ...] = (
    "无需声明",
    "含AI生成内容",
    "内容为转载",
    "含虚构演绎内容",
    "内容含营销信息",
    "个人观点，仅供参考",
)


CONTENT_TYPE_LABELS: dict[str, str] = {
    "video": "视频",
    "image_note": "图文",
    "article": "文章",
    "audio": "音频",
}


@dataclass(frozen=True)
class PlatformPolicy:
    key: str
    label: str
    title_max_chars: int | None
    title_min_chars: int | None = None
    description_max_chars: int | None = None
    tag_max_count: int | None = None
    tag_max_chars: int | None = None
    required_covers: tuple[str, ...] = ()
    supported_content_types: tuple[str, ...] = ("video",)
    draft_content_types: tuple[str, ...] = ()
    ai_declaration_content_types: tuple[str, ...] = ()
    ai_declaration_support: Literal["supported", "unsupported", "unknown"] | None = None
    scheduled_content_types: tuple[str, ...] | None = None
    supports_channel_name: bool = False
    supports_paid_promotion: bool = False
    supports_publish_draft: bool = False
    engine_supported: bool = True
    supports_verify: bool = True
    supports_draft: bool = True
    supports_delete: bool = False
    categories: tuple[str, ...] = ()
    schedule_min_lead_seconds: int | None = None
    schedule_max_lead_seconds: int | None = None
    schedule_minute_step: int | None = None
    schedule_max_calendar_months: int | None = None
    disallow_bare_urls_in_desc: bool = False
    auto_publish_enabled: bool = True
    selectable: bool = True
    disabled_reason: str = ""
    risk_level: str = "normal"  # "normal" | "high"
    min_interval_seconds: int = 30 * 60
    max_per_24h: int = 6
    # 视频文件限制，只填上传程序里已有的数值；没填不代表平台没有限制。
    video_min_bytes: int | None = None
    video_max_bytes: int | None = None
    video_min_seconds: int | None = None
    video_max_seconds: int | None = None
    video_portrait_max_bytes: int | None = None
    video_portrait_max_seconds: int | None = None
    notes: str = ""

    def supports_draft_for(self, content_type: str) -> bool:
        ct = (content_type or "video").strip().lower()
        return ct in self.draft_content_types

    def supports_ai_declaration_for(self, content_type: str) -> bool:
        ct = (content_type or "video").strip().lower()
        return ct in self.ai_declaration_content_types

    def supports_platform_schedule_for(self, content_type: str | None = None) -> bool:
        if not self.supports_platform_schedule:
            return False
        if self.scheduled_content_types is None:
            return True
        ct = (content_type or "video").strip().lower()
        return ct in self.scheduled_content_types

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["required_covers"] = list(self.required_covers)
        payload["supported_content_types"] = list(self.supported_content_types)
        payload["draft_content_types"] = list(self.draft_content_types)
        payload["ai_declaration_content_types"] = list(self.ai_declaration_content_types)
        ai_support = self.ai_declaration_support
        if ai_support is None:
            ai_support = "supported" if self.ai_declaration_content_types else "unknown"
        payload["ai_declaration_support"] = ai_support
        payload["categories"] = list(self.categories)
        payload["supports_draft"] = bool(self.draft_content_types)
        payload["supports_platform_schedule"] = bool(
            self.schedule_min_lead_seconds is not None
            or self.schedule_max_lead_seconds is not None
            or self.schedule_max_calendar_months is not None
        )
        return payload

    @property
    def supports_platform_schedule(self) -> bool:
        return bool(
            self.schedule_min_lead_seconds is not None
            or self.schedule_max_lead_seconds is not None
            or self.schedule_max_calendar_months is not None
        )


PLATFORM_POLICIES: dict[str, PlatformPolicy] = {
    "douyin": PlatformPolicy(
        key="douyin",
        label="抖音",
        title_max_chars=30,
        description_max_chars=1000,
        tag_max_count=5,
        required_covers=("portrait_3_4", "landscape_4_3"),
        supported_content_types=("video", "image_note"),
        ai_declaration_content_types=("video",),
        supports_verify=False,
        supports_draft=False,
        schedule_min_lead_seconds=7200,
        schedule_max_lead_seconds=14 * 86400,
        notes="默认关闭旧版脚本注入，避免上传卡在「文件解析中 0%」；支持横竖双封面。",
    ),
    "bilibili": PlatformPolicy(
        key="bilibili",
        label="B 站",
        title_max_chars=80,
        description_max_chars=2000,
        tag_max_count=10,
        tag_max_chars=20,
        required_covers=("landscape_4_3", "landscape_16_9"),
        supported_content_types=("video",),
        ai_declaration_support="unsupported",
        supports_verify=False,
        supports_draft=False,
        categories=(
            "财经商业", "数码", "软件应用", "计算机技术", "科学科普", "职业职场",
            "人文历史", "社科·法律·心理", "校园学习", "日常", "搞笑", "出行",
            "家居房产", "娱乐杂谈", "影视杂谈", "AI影像", "单机游戏", "电子竞技",
            "美食记录", "汽车生活", "新能源车", "健身", "穿搭", "原创音乐",
        ),
        schedule_min_lead_seconds=300,
        schedule_max_lead_seconds=15 * 86400,
        schedule_minute_step=5,
        notes="通过内置 biliup 通道提交；支持 B 站官方子分区选择与模板复用、定时需按 5 分钟步进，支持自定义封面。",
    ),
    "tencent": PlatformPolicy(
        key="tencent",
        label="视频号",
        title_min_chars=6,
        title_max_chars=16,
        description_max_chars=1000,
        required_covers=("portrait_3_4",),
        supported_content_types=("video",),
        draft_content_types=("video",),
        ai_declaration_content_types=("video",),
        supports_verify=False,
        supports_draft=True,
        schedule_min_lead_seconds=7200,
        schedule_max_calendar_months=1,
        notes="短标题自动将「」转为引号并清除零宽字符；定时上限为 1 个自然月，支持保存草稿。",
    ),
    "xiaohongshu": PlatformPolicy(
        key="xiaohongshu",
        label="小红书",
        title_max_chars=20,
        description_max_chars=1000,
        tag_max_count=10,
        tag_max_chars=30,
        required_covers=("landscape_4_3",),
        supported_content_types=("video", "image_note"),
        supports_verify=False,
        supports_draft=False,
        schedule_min_lead_seconds=7200,
        schedule_max_lead_seconds=14 * 86400,
        auto_publish_enabled=False,
        selectable=False,
        disabled_reason="小红书对自动化工具限制很严，容易影响账号，所以本软件暂不支持用它投稿。",
        risk_level="high",
        min_interval_seconds=3 * 3600,
        max_per_24h=2,
        notes="小红书对自动化工具限制很严，容易影响账号，所以本软件暂不支持用它投稿。",
    ),
    "kuaishou": PlatformPolicy(
        key="kuaishou",
        label="快手",
        title_max_chars=None,
        description_max_chars=500,
        required_covers=("portrait_3_4",),
        supported_content_types=("video", "image_note"),
        ai_declaration_content_types=("video", "image_note"),
        supports_verify=False,
        supports_draft=False,
        schedule_min_lead_seconds=7200,
        schedule_max_lead_seconds=14 * 86400,
        notes="描述长度建议计入标题与 #话题；定时发布需提前至少 2 小时且提交前将自动回读核验时间；支持自动勾选「作者声明 → 内容为AI生成」。",
    ),
    "baijiahao": PlatformPolicy(
        key="baijiahao",
        label="百家号",
        title_min_chars=9,
        title_max_chars=30,
        description_max_chars=None,
        tag_max_count=10,
        required_covers=("portrait_3_4",),
        supported_content_types=("video",),
        ai_declaration_content_types=("video",),
        scheduled_content_types=("video",),
        supports_verify=False,
        supports_draft=False,
        schedule_min_lead_seconds=3600,
        schedule_max_lead_seconds=7 * 86400,
        notes="当前仅接入视频发布，标题需 9~30 字；支持平台定时排期（提前 1 小时至 7 天内，定时发布后不可修改）。创作声明可选：" + " / ".join(BAIJIAHAO_CREATION_STATEMENTS),
    ),
    "tiktok": PlatformPolicy(
        key="tiktok",
        label="TikTok",
        title_max_chars=150,
        description_max_chars=2200,
        required_covers=("portrait_3_4",),
        supported_content_types=("video", "image_note"),
        engine_supported=True,
        supports_verify=False,
        supports_draft=False,
        schedule_min_lead_seconds=900,
        schedule_max_lead_seconds=10 * 86400,
        schedule_minute_step=5,
        notes="已接入 TikTok Studio 视频与图文发布、自定义封面及定时排期；登录与发片自动透传账号代理。",
    ),
    "youtube": PlatformPolicy(
        key="youtube",
        label="YouTube",
        title_max_chars=100,
        description_max_chars=5000,
        required_covers=("landscape_16_9",),
        supported_content_types=("video",),
        scheduled_content_types=("video",),
        supports_verify=False,
        supports_draft=False,
        schedule_min_lead_seconds=900,
        disallow_bare_urls_in_desc=True,
        notes="简介尽量避免裸外链网址；登录使用有界面浏览器并自动透传账号代理。支持平台定时发布（提前至少 15 分钟，官方 API publishAt 与浏览器 Studio 定时双通道均已接入）。",
    ),
    "toutiao": PlatformPolicy(
        key="toutiao",
        label="今日头条",
        title_max_chars=30,
        description_max_chars=400,
        tag_max_count=5,
        tag_max_chars=12,
        required_covers=("landscape_16_9",),
        supported_content_types=("video", "article", "image_note"),
        draft_content_types=("video", "image_note", "article"),
        scheduled_content_types=("video",),
        engine_supported=True,
        supports_verify=False,
        supports_draft=True,
        schedule_min_lead_seconds=7200,
        schedule_max_lead_seconds=7 * 86400,
        notes="已接入头条号视频（标题≤30字、标签≤5个，含 16:9 封面与定时排期）、微头条图文及长文章发布（图文/文章定时采用本地队列调度）。",
    ),
    "wechat": PlatformPolicy(
        key="wechat",
        label="微信公众号",
        title_max_chars=64,
        description_max_chars=1000,
        required_covers=("landscape_16_9",),
        supported_content_types=("article",),
        draft_content_types=(),
        supports_verify=False,
        supports_draft=False,
        notes="支持图文文章发布（暂不支持自动保存至远端草稿箱，如需暂存请保存本地草稿），建议提供横版封面。",
    ),
    "weibo": PlatformPolicy(
        key="weibo",
        label="微博",
        title_max_chars=80,
        description_max_chars=2000,
        required_covers=("landscape_16_9",),
        supported_content_types=("video",),
        ai_declaration_content_types=("video",),
        supports_verify=False,
        supports_draft=False,
        supports_delete=False,
        notes="支持横版视频投稿与话题标签；定时排期采用本机到点执行。",
    ),
    "dayu": PlatformPolicy(
        key="dayu",
        label="大鱼号",
        title_min_chars=5,
        title_max_chars=60,
        description_max_chars=1000,
        required_covers=("landscape_16_9",),
        supported_content_types=("video", "article"),
        draft_content_types=("video", "article"),
        ai_declaration_content_types=("video", "article"),
        supports_verify=True,
        supports_draft=True,
        categories=("科技", "互联网", "数码", "财经", "职场", "教育", "文化", "生活", "影视", "游戏"),
        schedule_min_lead_seconds=7200,
        schedule_max_lead_seconds=7 * 86400,
        schedule_minute_step=5,
        # 与 dayu_uploader/main.py 的 validate_upload_args 一致
        video_min_seconds=5,
        video_max_bytes=10 * 1024**3,
        video_portrait_max_bytes=5 * 1024**3,
        video_portrait_max_seconds=30 * 60,
        notes="标题 5~60 字；视频发布必填封面，定时需提前 2 小时且按 5 分钟步进（7 天内）。",
    ),
    "zhihu": PlatformPolicy(
        key="zhihu",
        label="知乎",
        title_max_chars=100,
        description_max_chars=1000,
        required_covers=("landscape_16_9",),
        supported_content_types=("video", "article"),
        draft_content_types=("video", "article"),
        ai_declaration_content_types=("video",),
        supports_verify=True,
        supports_draft=True,
        supports_delete=False,
        schedule_min_lead_seconds=1800,
        schedule_max_lead_seconds=48 * 3600,
        # 与 zhihu_uploader/constants.py 一致；恰好 100 KB 也会被拒绝，所以加 1
        video_min_bytes=100 * 1024 + 1,
        video_max_bytes=20 * 1024**3,
        video_max_seconds=4 * 3600,
        categories=("科技", "互联网", "人工智能", "数码", "商业", "职场", "教育", "生活", "文化", "科学"),
        notes="支持文章保留原位插图及视频原创/领域分类声明；支持核验与仅填写不发布。",
    ),
    "alipay": PlatformPolicy(
        key="alipay",
        label="支付宝生活号",
        title_max_chars=50,
        description_max_chars=1000,
        required_covers=("portrait_3_4",),
        supported_content_types=("video",),
        ai_declaration_content_types=("video",),
        supports_verify=False,
        supports_draft=False,
        notes="支持竖版视频发布；定时排期采用本机到点执行。",
    ),
    "hupu": PlatformPolicy(
        key="hupu",
        label="虎扑",
        title_max_chars=60,
        description_max_chars=2000,
        required_covers=("landscape_16_9",),
        supported_content_types=("video",),
        ai_declaration_content_types=("video",),
        supports_verify=False,
        supports_draft=False,
        notes="支持视频投稿；定时排期采用本机到点执行。",
    ),
    "iqiyi": PlatformPolicy(
        key="iqiyi",
        label="爱奇艺",
        title_max_chars=30,
        title_min_chars=5,
        description_max_chars=500,
        tag_max_count=5,
        tag_max_chars=20,
        required_covers=("landscape_16_9",),
        supported_content_types=("video",),
        draft_content_types=("video",),
        ai_declaration_content_types=("video",),
        scheduled_content_types=("video",),
        supports_verify=False,
        supports_draft=True,
        schedule_min_lead_seconds=3600,
        schedule_max_lead_seconds=14 * 86400,
        notes="通过爱奇艺号（creator.iqiyi.com）网页端上传视频，支持 16:9 封面、AI 声明与草稿。",
    ),
    "xiaoyuzhou": PlatformPolicy(
        key="xiaoyuzhou",
        label="小宇宙",
        title_max_chars=100,
        description_max_chars=10000,
        tag_max_count=5,
        required_covers=("square_1_1",),
        supported_content_types=("audio",),
        draft_content_types=("audio",),
        ai_declaration_support="unsupported",
        supports_channel_name=True,
        scheduled_content_types=("audio",),
        supports_verify=False,
        supports_draft=True,
        schedule_min_lead_seconds=4 * 3600,
        schedule_max_lead_seconds=14 * 86400,
        notes="支持小宇宙直接托管播客单集（MP3/M4A + 1:1 封面），定时窗口 4 小时至 14 天。",
    ),
    "xueqiu": PlatformPolicy(
        key="xueqiu",
        label="雪球",
        title_max_chars=80,
        description_max_chars=5000,
        required_covers=("landscape_16_9",),
        supported_content_types=("article",),
        draft_content_types=("article",),
        ai_declaration_content_types=("article",),
        supports_verify=True,
        supports_draft=True,
        notes="支持专栏长文发布、线上核验与远端草稿准备。",
    ),
    "facebook": PlatformPolicy(
        key="facebook",
        label="Facebook 个人",
        title_max_chars=None,
        description_max_chars=63206,
        supported_content_types=("video", "image_note"),
        supports_verify=True,
        supports_draft=False,
        supports_delete=True,
        notes="支持个人主页视频与多图发布、核验及移至垃圾箱/永久删除。",
    ),
    "facebook-page": PlatformPolicy(
        key="facebook-page",
        label="Facebook 专页",
        title_max_chars=None,
        description_max_chars=63206,
        supported_content_types=("video", "image_note"),
        supports_channel_name=True,
        supports_verify=True,
        supports_draft=False,
        supports_delete=True,
        schedule_min_lead_seconds=1200,
        schedule_max_lead_seconds=75 * 86400,
        notes="支持专页视频与图文定时发布（提前 20 分钟至 75 天内）、核验及删除。",
    ),
    "instagram": PlatformPolicy(
        key="instagram",
        label="Instagram",
        title_max_chars=None,
        description_max_chars=2200,
        required_covers=("landscape_16_9",),
        supported_content_types=("video", "image_note"),
        supports_verify=True,
        supports_draft=False,
        supports_delete=True,
        notes="支持 Reels 视频与单图/轮播发布、核验及移至最近删除；定时采用本机到点执行。",
    ),
    "x": PlatformPolicy(
        key="x",
        label="X / Twitter",
        title_max_chars=None,
        description_max_chars=280,
        supported_content_types=("video", "image_note"),
        ai_declaration_support="unsupported",
        engine_supported=True,
        supports_verify=True,
        supports_draft=False,
        supports_delete=True,
        notes="通过 X API v2 + OAuth 2.0（PKCE 一键浏览器授权与自动续期）发布视频与图文，无需浏览器 Cookie，凭证仅保存在本机。",
    ),
    "threads": PlatformPolicy(
        key="threads",
        label="Threads",
        title_max_chars=None,
        description_max_chars=500,
        supported_content_types=("video", "image_note"),
        engine_supported=True,
        supports_verify=False,
        supports_draft=False,
        supports_delete=False,
        notes="已接入 Threads 视频与图文发布；登录与发片自动透传账号代理，定时排期采用本机到点执行。",
    ),
}


def get_platform_policy(platform: str) -> PlatformPolicy:
    key = platform.strip().lower()
    if key in PLATFORM_POLICIES:
        return PLATFORM_POLICIES[key]
    return PlatformPolicy(key=key, label=platform, title_max_chars=None)


def normalize_platform_title(platform: str, title: str) -> str:
    text = str(title or "").strip()
    if platform.strip().lower() == "tencent":
        return text.translate(
            str.maketrans({"「": "“", "」": "”", "『": "“", "』": "”", "\u200b": None})
        ).strip()
    return text


def sanitize_tencent_short_title(short_title: str | None) -> str | None:
    """Normalize optional Channels short title (PR #292 & PR #297).

    Returns None when omitted or blank so callers NEVER auto-derive a short title
    from the main title (which triggers platform special-character rejections).
    """
    if short_title is None:
        return None
    cleaned = str(short_title).strip()
    if not cleaned:
        return None
    cleaned = cleaned.translate(
        str.maketrans(
            {
                "「": "“",
                "」": "”",
                "『": "“",
                "』": "”",
                ",": " ",
                "，": " ",
                "\u200b": None,
            }
        )
    )
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    if not cleaned:
        return None
    if len(cleaned) < 6 or len(cleaned) > 16:
        raise ValueError(f"视频号短标题需为 6~16 个字符（当前 {len(cleaned)} 字符）")
    if not TENCENT_SHORT_TITLE_ALLOWED.fullmatch(cleaned):
        raise ValueError("视频号短标题包含不支持的特殊符号")
    return cleaned


def plan_covers_for_platform(platform: str, cover_map: dict[str, str] | None) -> dict[str, Any]:
    """Resolve optimal cover slot mapping and fallbacks for a target platform."""
    key = platform.strip().lower()
    policy = get_platform_policy(key)
    covers = {k: v for k, v in (cover_map or {}).items() if str(v).strip()}
    # Support both normalized keys ("16:9", "4:3", "3:4") and Awesome-style keys.
    by_ratio = {
        "portrait_3_4": covers.get("portrait_3_4") or covers.get("3:4"),
        "landscape_4_3": covers.get("landscape_4_3") or covers.get("4:3"),
        "landscape_16_9": covers.get("landscape_16_9") or covers.get("16:9"),
        "square_1_1": covers.get("square_1_1") or covers.get("1:1"),
    }
    fallback_any = covers.get(key) or covers.get("default")
    slots: list[dict[str, Any]] = []
    for required in policy.required_covers:
        chosen = by_ratio.get(required) or fallback_any
        is_fallback = bool(chosen and not by_ratio.get(required))
        if not chosen and required == "landscape_4_3":
            chosen = by_ratio.get("landscape_16_9")
            is_fallback = bool(chosen)
        elif not chosen and required == "landscape_16_9":
            chosen = by_ratio.get("landscape_4_3")
            is_fallback = bool(chosen)
        elif not chosen and required == "square_1_1":
            chosen = by_ratio.get("landscape_4_3") or by_ratio.get("portrait_3_4") or by_ratio.get("landscape_16_9")
            is_fallback = bool(chosen)
        slots.append(
            {
                "slot": required,
                "path": chosen,
                "ready": bool(chosen),
                "fallback": is_fallback,
            }
        )
    return {
        "platform": key,
        "label": policy.label,
        "slots": slots,
        "note": policy.notes,
    }


def auto_publish_closed_message(policy: PlatformPolicy) -> str:
    """Shown everywhere a closed platform is refused: app, CLI, MCP and queued jobs."""
    return f"{policy.label}暂不支持自动投稿，没有发布"


def resolve_schedule_strategy(
    platform: str,
    requested: str | None = None,
    *,
    content_type: str | None = None,
) -> Literal["platform", "local"]:
    """Decide whether a scheduled job uploads immediately to the platform or waits locally."""
    if requested == "local":
        return "local"
    policy = get_platform_policy(platform)
    if not policy.supports_platform_schedule_for(content_type):
        return "local"
    return "platform"


def resolve_cover_for_platform(
    platform: str,
    cover_map: dict[str, str] | None,
    explicit_cover_path: str | None = None,
) -> dict[str, Any]:
    """Single source of truth for picking a platform's actual cover path.

    Shared by preflight validation, confirmation preview, and JobScheduler dispatch.
    """
    if explicit_cover_path and str(explicit_cover_path).strip():
        return {
            "path": str(explicit_cover_path).strip(),
            "slot": "custom",
            "slot_label": COVER_SLOT_LABELS["custom"],
            "fallback": False,
            "ready": True,
        }

    key = platform.strip().lower()
    covers = {k: str(v).strip() for k, v in (cover_map or {}).items() if str(v).strip()}
    if key in covers:
        return {
            "path": covers[key],
            "slot": "custom",
            "slot_label": COVER_SLOT_LABELS["custom"],
            "fallback": False,
            "ready": True,
        }
    plan = plan_covers_for_platform(key, covers)
    for slot in plan["slots"]:
        if slot["ready"] and slot["path"]:
            slot_key = str(slot["slot"])
            return {
                "path": str(slot["path"]),
                "slot": slot_key,
                "slot_label": COVER_SLOT_LABELS.get(slot_key, slot_key),
                "fallback": bool(slot["fallback"]),
                "ready": True,
            }

    # Deterministic fallback order when platform declares no required cover slots.
    fallback_candidates: list[tuple[str, str | None]] = [
        ("custom", covers.get(key)),
        ("default", covers.get("default")),
        ("square_1_1", covers.get("1:1") or covers.get("square_1_1")),
        ("landscape_16_9", covers.get("16:9") or covers.get("landscape_16_9")),
        ("landscape_4_3", covers.get("4:3") or covers.get("landscape_4_3")),
        ("portrait_3_4", covers.get("3:4") or covers.get("portrait_3_4")),
    ]
    for slot_key, candidate in fallback_candidates:
        if candidate:
            return {
                "path": candidate,
                "slot": slot_key,
                "slot_label": COVER_SLOT_LABELS.get(slot_key, "默认封面"),
                "fallback": slot_key not in ("custom", "default"),
                "ready": True,
            }

    first_required = plan["slots"][0]["slot"] if plan["slots"] else ""
    return {
        "path": None,
        "slot": first_required,
        "slot_label": COVER_SLOT_LABELS.get(first_required, "未设置封面"),
        "fallback": False,
        "ready": False,
    }


def resolve_cover_bundle_for_platform(
    platform: str,
    cover_map: dict[str, str] | None,
    explicit_cover_path: str | None = None,
) -> dict[str, Any]:
    """Single source of truth for the exact cover files sent to upstream_bridge.

    Shared by preflight validation, confirmation preview, JobScheduler, and tests.
    """
    key = platform.strip().lower()
    if explicit_cover_path and str(explicit_cover_path).strip():
        clean_path = str(explicit_cover_path).strip()
        return {
            "path": clean_path,
            "landscape_path": None,
            "portrait_path": None,
            "slot": "custom",
            "slot_label": "账号专属封面",
            "source": "account_override",
            "fallback": False,
            "fallback_reason": None,
            "ready": True,
            "effective_files": [
                {
                    "slot": "custom",
                    "slot_label": "账号专属封面",
                    "path": clean_path,
                    "fallback": False,
                }
            ],
        }

    covers = {k: str(v).strip() for k, v in (cover_map or {}).items() if str(v).strip()}
    if key in covers:
        clean_path = covers[key]
        return {
            "path": clean_path,
            "landscape_path": None,
            "portrait_path": None,
            "slot": "custom",
            "slot_label": "平台专属封面",
            "source": "platform_override",
            "fallback": False,
            "fallback_reason": None,
            "ready": True,
            "effective_files": [
                {
                    "slot": "custom",
                    "slot_label": "平台专属封面",
                    "path": clean_path,
                    "fallback": False,
                }
            ],
        }

    primary = resolve_cover_for_platform(key, covers)
    landscape_raw = (
        covers.get("landscape_4_3")
        or covers.get("4:3")
        or covers.get("landscape_16_9")
        or covers.get("16:9")
    )
    portrait_raw = covers.get("portrait_3_4") or covers.get("3:4")

    landscape_path: str | None = None
    portrait_path: str | None = None
    effective_files: list[dict[str, Any]] = []

    if key in {"douyin", "tencent"}:
        if landscape_raw:
            land_is_fallback = not bool(covers.get("landscape_4_3") or covers.get("4:3"))
            landscape_path = landscape_raw
            effective_files.append(
                {
                    "slot": "landscape_4_3",
                    "slot_label": "横版封面（4:3）" if not land_is_fallback else "横版封面（16:9 回退）",
                    "path": landscape_raw,
                    "fallback": land_is_fallback,
                }
            )
        if portrait_raw:
            portrait_path = portrait_raw
            effective_files.append(
                {
                    "slot": "portrait_3_4",
                    "slot_label": "竖版封面（3:4）",
                    "path": portrait_raw,
                    "fallback": False,
                }
            )
        if not effective_files and primary.get("path"):
            effective_files.append(
                {
                    "slot": str(primary.get("slot") or "default"),
                    "slot_label": str(primary.get("slot_label") or "默认封面"),
                    "path": str(primary["path"]),
                    "fallback": bool(primary.get("fallback")),
                }
            )
    elif key == "bilibili":
        chosen_bili = primary.get("path") or landscape_raw
        if chosen_bili:
            landscape_path = str(chosen_bili)
            effective_files.append(
                {
                    "slot": str(primary.get("slot") or "landscape_4_3"),
                    "slot_label": str(primary.get("slot_label") or "横版封面"),
                    "path": str(chosen_bili),
                    "fallback": bool(primary.get("fallback")),
                }
            )
    elif primary.get("path"):
        effective_files.append(
            {
                "slot": str(primary.get("slot") or "default"),
                "slot_label": str(primary.get("slot_label") or "默认封面"),
                "path": str(primary["path"]),
                "fallback": bool(primary.get("fallback")),
            }
        )

    fallback_reason = (
        f"未提供该平台推荐比例，将回退使用{primary.get('slot_label') or '备选封面'}"
        if primary.get("fallback") and primary.get("path")
        else None
    )
    return {
        "path": primary.get("path"),
        "landscape_path": landscape_path,
        "portrait_path": portrait_path,
        "slot": str(primary.get("slot") or ""),
        "slot_label": str(primary.get("slot_label") or "未设置封面"),
        "source": "cover_map" if primary.get("path") else "none",
        "fallback": bool(primary.get("fallback")),
        "fallback_reason": fallback_reason,
        "ready": bool(primary.get("ready")),
        "effective_files": effective_files,
    }


def resolve_tags_for_platform(
    platform: str,
    tags: list[str] | None,
    *,
    policy: str = "strict",
    content_type: str = "video",
) -> dict[str, Any]:
    """Normalize tags and optionally auto-fit them to platform count/length limits.

    - ``strict`` (default): deduplicate only; leave over-limit validation to callers.
    - ``auto_fit``: preserve priority order, skip tags exceeding ``tag_max_chars``,
      then keep up to ``tag_max_count`` (Threads defaults to 1 topic).
    """
    _ = content_type
    plat_policy = get_platform_policy(platform)
    eff_policy = "auto_fit" if str(policy or "").strip().lower() == "auto_fit" else "strict"

    seen: set[str] = set()
    clean: list[str] = []
    for raw in tags or []:
        if not isinstance(raw, str):
            continue
        item = raw.strip().lstrip("#").strip()
        if not item or item in seen:
            continue
        seen.add(item)
        clean.append(item)

    if eff_policy == "strict":
        return {
            "applied": clean,
            "skipped": [],
            "changed": False,
            "policy": "strict",
        }

    max_chars = plat_policy.tag_max_chars
    max_count = plat_policy.tag_max_count
    if max_count is None and plat_policy.key == "threads":
        max_count = 1

    applied: list[str] = []
    skipped: list[dict[str, str]] = []
    for tag in clean:
        if max_chars is not None and len(tag) > max_chars:
            skipped.append(
                {
                    "tag": tag,
                    "reason": "too_long",
                    "detail": f"超过 {max_chars} 字",
                }
            )
            continue
        if max_count is not None and len(applied) >= max_count:
            skipped.append(
                {
                    "tag": tag,
                    "reason": "over_limit",
                    "detail": f"超出上限 {max_count} 个",
                }
            )
            continue
        applied.append(tag)

    return {
        "applied": applied,
        "skipped": skipped,
        "changed": bool(skipped),
        "policy": "auto_fit",
    }


def validate_publish_payload(
    platform: str,
    *,
    content_type: str = "video",
    video_path: str = "",
    media_paths: list[str] | None = None,
    content_body: str = "",
    title: str = "",
    short_title: str | None = None,
    description: str = "",
    tags: list[str] | None = None,
    tag_overflow_policy: str = "strict",
    publish_mode: str = "automatic",
    save_draft: bool = False,
    ai_declaration: bool = False,
    channel_name: str | None = None,
    paid_promotion: bool = False,
    scheduled_at: str | None = None,
    schedule_strategy: str | None = None,
    cover_map: dict[str, str] | None = None,
    explicit_cover_path: str | None = None,
    dry_run: bool = False,
    check_file_exists: bool = False,
    now: datetime | None = None,
) -> dict[str, list[str]]:
    """Run pre-flight policy checks and return blocking errors and soft warnings."""
    policy = get_platform_policy(platform)
    errors: list[str] = []
    warnings: list[str] = []
    ct = (content_type or "video").strip().lower()
    ct_label = CONTENT_TYPE_LABELS.get(ct, ct)

    if not policy.engine_supported and not dry_run:
        errors.append(f"{policy.label} 暂未接入真实发布引擎，当前仅支持模拟投稿（dry_run）演练")

    if ct not in policy.supported_content_types:
        errors.append(f"{policy.label}暂不支持「{ct_label}」投稿")

    wants_draft = bool(save_draft or str(publish_mode or "").strip().lower() == "manual")
    if wants_draft and not policy.supports_draft_for(ct):
        errors.append(
            f"本软件还没接入 {policy.label} 的「{ct_label}」草稿功能，这次不会提交这个账号"
        )

    if ai_declaration and not policy.supports_ai_declaration_for(ct):
        if not dry_run:
            errors.append(
                f"{policy.label} 暂不支持自动传递「AI 生成内容声明」，为避免漏标已暂停该账号；请取消该项或在平台后台手动声明"
            )
        else:
            warnings.append(
                f"{policy.label} 暂不支持自动传递「AI 生成内容声明」，正式发布时将被拦截或需手动声明"
            )

    clean_channel = str(channel_name or "").strip()
    if clean_channel and not policy.supports_channel_name:
        if not dry_run:
            errors.append(
                f"{policy.label} 暂不支持通过参数指定品牌频道/主页「{clean_channel}」，已阻止以免投错频道"
            )
        else:
            warnings.append(
                f"{policy.label} 暂不支持自动切换品牌频道/主页「{clean_channel}」，正式发布时将被拦截"
            )

    if paid_promotion and not policy.supports_paid_promotion:
        if not dry_run:
            errors.append(
                f"{policy.label} 暂不支持自动开启「付费推广声明」，为避免违规已阻止提交"
            )
        else:
            warnings.append(
                f"{policy.label} 暂不支持自动开启「付费推广声明」，正式发布时将被拦截"
            )

    if not policy.auto_publish_enabled and not dry_run:
        errors.append(auto_publish_closed_message(policy))

    clean_title = normalize_platform_title(policy.key, title if isinstance(title, str) else "")
    clean_desc = str(description or "").strip() if isinstance(description, str) or description is None else str(description).strip()
    clean_body = str(content_body or "").strip() if isinstance(content_body, str) or content_body is None else str(content_body).strip()
    clean_video = str(video_path or "").strip() if isinstance(video_path, str) or video_path is None else str(video_path).strip()
    clean_media: list[str] = []
    if media_paths is not None and not isinstance(media_paths, (list, tuple)):
        errors.append("图片列表字段格式无效，应为路径列表")
    else:
        for m in media_paths or []:
            if not isinstance(m, str):
                errors.append("图片列表中包含非路径文本项，请检查参数格式")
                break
            if m.strip():
                clean_media.append(m.strip())
    clean_tags: list[str] = []
    if tags is not None and not isinstance(tags, (list, tuple)):
        errors.append("标签字段格式无效，应为字符串列表")
    else:
        for t in tags or []:
            if not isinstance(t, str):
                errors.append("标签列表中包含非文本项，请检查参数格式")
                break
            if t.strip():
                clean_tags.append(t.strip())

    if ct == "video" and not clean_video:
        errors.append("请先选择或拖入视频文件")
    elif ct == "video" and check_file_exists and not Path(clean_video).expanduser().is_file():
        errors.append("视频文件不存在或无法读取，请检查路径或重新选择")
    if ct == "audio" and not clean_video:
        errors.append("请先选择或拖入音频文件")
    elif ct == "audio" and check_file_exists and not Path(clean_video).expanduser().is_file():
        errors.append("音频文件不存在或无法读取，请检查路径或重新选择")
    if ct == "image_note" and not clean_media:
        errors.append("图文投稿至少需要添加 1 张图片")
    if ct == "image_note" and policy.key == "x" and len(clean_media) > 4:
        errors.append(f"X / Twitter 图文最多支持 4 张图片（当前 {len(clean_media)} 张）")
    elif ct == "image_note" and check_file_exists:
        missing_imgs = [m for m in clean_media if not Path(m).expanduser().is_file()]
        if missing_imgs:
            errors.append("部分图片文件不存在或无法读取，请重新选择")
    if ct == "article":
        if not clean_title:
            errors.append("文章投稿建议填写标题")
        if not clean_body:
            errors.append("文章正文不能为空")

    if check_file_exists and ct in {"video", "article", "audio"}:
        if explicit_cover_path and str(explicit_cover_path).strip():
            if not Path(str(explicit_cover_path).strip()).expanduser().is_file():
                errors.append("指定的专属封面文件不存在或无法读取")
        else:
            resolved_cover = resolve_cover_for_platform(policy.key, cover_map)
            resolved_path = resolved_cover.get("path")
            if resolved_path and not Path(str(resolved_path)).expanduser().is_file():
                slot_label = str(resolved_cover.get("slot_label") or "封面")
                errors.append(f"当前平台使用的{slot_label}文件不存在或无法读取，请重新选择")

    if policy.title_max_chars is not None and len(clean_title) > policy.title_max_chars:
        errors.append(
            f"{policy.label} 标题过长（{len(clean_title)}/{policy.title_max_chars} 字符）"
        )
    if policy.key == "tencent" and clean_title:
        if policy.title_min_chars is not None and len(clean_title) < policy.title_min_chars:
            errors.append(f"视频号短标题至少 {policy.title_min_chars} 个字符")
        if not TENCENT_SHORT_TITLE_ALLOWED.fullmatch(clean_title):
            errors.append("视频号短标题包含不支持的特殊符号")
    if policy.key == "tencent" and short_title is not None and short_title.strip():
        try:
            sanitize_tencent_short_title(short_title)
        except ValueError as exc:
            errors.append(str(exc))
    if policy.key == "dayu" and clean_title and policy.title_min_chars is not None:
        if len(clean_title) < policy.title_min_chars:
            errors.append(f"大鱼号标题至少需要 {policy.title_min_chars} 个字符")
    if policy.key == "baijiahao" and clean_title and policy.title_min_chars is not None:
        if len(clean_title) < policy.title_min_chars:
            errors.append(f"百家号标题至少需要 {policy.title_min_chars} 个字符（当前 {len(clean_title)} 个）")

    eff_tag_policy = (
        "auto_fit"
        if str(tag_overflow_policy or "").strip().lower() == "auto_fit"
        else "strict"
    )
    tag_resolution = resolve_tags_for_platform(
        policy.key,
        clean_tags,
        policy=eff_tag_policy,
        content_type=ct,
    )
    effective_tags = (
        tag_resolution["applied"] if eff_tag_policy == "auto_fit" else clean_tags
    )

    if policy.key == "x":
        if clean_desc and clean_title and clean_title in clean_desc:
            x_body = clean_desc
        elif clean_desc and clean_title:
            x_body = f"{clean_title}\n\n{clean_desc}"
        else:
            x_body = clean_desc or clean_title
        for tag in effective_tags:
            tok = f"#{tag.lstrip('#')}"
            if tok != "#" and tok.lower() not in x_body.lower():
                x_body = f"{x_body} {tok}".strip() if x_body else tok
        if len(x_body) > 280:
            errors.append(
                f"X / Twitter 合成正文（含标题、简介与话题标签）超过 280 字符上限（当前 {len(x_body)}/280 字符）"
            )

    if policy.description_max_chars is not None and len(clean_desc) > policy.description_max_chars:
        errors.append(
            f"{policy.label} 简介过长（{len(clean_desc)}/{policy.description_max_chars} 字符）"
        )
    if policy.disallow_bare_urls_in_desc and URL_PATTERN.search(clean_desc):
        warnings.append(f"{policy.label} 简介包含裸外链网址，可能影响审核或分发")

    if eff_tag_policy == "auto_fit":
        skipped_tags = tag_resolution["skipped"]
        if skipped_tags:
            preview = "、".join(item["tag"] for item in skipped_tags[:4])
            if len(skipped_tags) > 4:
                preview += f" 等 {len(skipped_tags)} 个"
            warnings.append(
                f"{policy.label} 已自动采用前 {len(effective_tags)} 个标签，跳过：{preview}"
            )
    else:
        if policy.tag_max_count is not None and len(clean_tags) > policy.tag_max_count:
            errors.append(
                f"{policy.label} 标签数量超过上限（{len(clean_tags)}/{policy.tag_max_count}）"
            )
        if policy.tag_max_chars is not None:
            for tag in clean_tags:
                if len(tag) > policy.tag_max_chars:
                    errors.append(
                        f"{policy.label} 单个标签「{tag}」超过 {policy.tag_max_chars} 字符"
                    )

    if policy.key == "dayu" and ct == "video" and not dry_run:
        has_cover = bool(
            (explicit_cover_path and str(explicit_cover_path).strip())
            or (resolve_cover_for_platform("dayu", cover_map).get("path"))
        )
        if not has_cover:
            errors.append("大鱼号正式发布视频必须提供封面图（--thumbnail 必填）")

    if policy.risk_level == "high":
        warnings.append(f"{policy.label} 属于高风控平台，建议人工确认后发布并控制发文频率")

    if ct == "video":
        if explicit_cover_path and str(explicit_cover_path).strip():
            pass
        else:
            cover_plan = plan_covers_for_platform(policy.key, cover_map)
            for slot in cover_plan["slots"]:
                slot_label = COVER_SLOT_LABELS.get(str(slot["slot"]), str(slot["slot"]))
                if not slot["ready"]:
                    warnings.append(f"{policy.label} 建议补充 {slot_label}")
                elif slot["fallback"]:
                    warnings.append(f"{policy.label} {slot_label} 将使用备选比例裁剪")
    elif ct == "article" and not (
        (explicit_cover_path and str(explicit_cover_path).strip())
        or (cover_map and any(str(v).strip() for v in cover_map.values()))
    ):
        warnings.append(f"{policy.label} 建议为文章补充一张封面图")

    if publish_mode == "scheduled" and (not isinstance(scheduled_at, str) or not scheduled_at.strip()):
        errors.append("定时发布必须设置有效的未来发布时间")
    elif scheduled_at is not None and not isinstance(scheduled_at, str):
        errors.append("定时发布时间格式无效，请使用 ISO-8601 字符串（含时区）")
    elif scheduled_at and scheduled_at.strip():
        current = now or datetime.now(timezone.utc)
        eff_strategy = resolve_schedule_strategy(policy.key, schedule_strategy, content_type=ct)
        try:
            parsed = datetime.fromisoformat(scheduled_at.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            lead = (parsed - current).total_seconds()
            if lead <= 0:
                errors.append("定时发布时间必须晚于当前时间")
            elif eff_strategy == "platform":
                if policy.schedule_min_lead_seconds and lead < policy.schedule_min_lead_seconds:
                    if policy.schedule_min_lead_seconds >= 3600 and policy.schedule_min_lead_seconds % 3600 == 0:
                        hours = policy.schedule_min_lead_seconds // 3600
                        errors.append(f"{policy.label} 定时发布至少需提前 {hours} 小时")
                    else:
                        mins = policy.schedule_min_lead_seconds // 60
                        errors.append(f"{policy.label} 定时发布至少需提前 {mins} 分钟")
                if policy.schedule_max_lead_seconds and lead > policy.schedule_max_lead_seconds:
                    days = policy.schedule_max_lead_seconds // 86400
                    errors.append(f"{policy.label} 定时发布仅支持未来 {days} 天内")
                if policy.schedule_minute_step:
                    bj_minute = parsed.astimezone(BEIJING).minute
                    if bj_minute % policy.schedule_minute_step != 0:
                        errors.append(
                            f"{policy.label} 定时发布分钟需为 {policy.schedule_minute_step} 的倍数"
                        )
                if policy.schedule_max_calendar_months:
                    bj_now = current.astimezone(BEIJING)
                    month_idx = bj_now.month - 1 + policy.schedule_max_calendar_months
                    year = bj_now.year + month_idx // 12
                    month = month_idx % 12 + 1
                    day = min(bj_now.day, calendar.monthrange(year, month)[1])
                    limit_dt = bj_now.replace(year=year, month=month, day=day)
                    if parsed.astimezone(BEIJING) > limit_dt:
                        errors.append(
                            f"{policy.label} 定时发布仅支持未来 {policy.schedule_max_calendar_months} 个月内"
                        )
        except ValueError:
            errors.append("定时发布时间格式无效，请使用 ISO-8601 格式（含时区）")

    return {"errors": errors, "warnings": warnings}


def normalize_proxy_url(raw: str | None) -> str | None:
    """Validate and normalize an optional per-account proxy URL."""
    text = str(raw or "").strip()
    if not text:
        return None
    if any(ch.isspace() or not ch.isprintable() for ch in text):
        raise ValueError("代理地址不能包含空白或控制字符")
    parsed = urlsplit(text)
    if parsed.path not in {"", "/"} or parsed.query or parsed.fragment or "\\" in text:
        raise ValueError("代理地址不能包含路径、查询参数或片段")
    if parsed.password == "***":
        raise ValueError("请填写完整代理密码，不能提交掩码 '***'")
    scheme = parsed.scheme.lower()
    if scheme not in ALLOWED_PROXY_SCHEMES:
        raise ValueError("代理协议仅支持 http://、https://、socks5:// 或 socks5h://")
    if not parsed.hostname:
        raise ValueError("代理地址缺少主机名或 IP")
    port = parsed.port
    if port is not None and not (1 <= port <= 65535):
        raise ValueError("代理端口号必须在 1~65535 之间")
    return text.rstrip("/")


def mask_proxy_url(proxy_url: str | None) -> str | None:
    """Hide credentials in a proxy URL before exposing to API responses or logs."""
    text = str(proxy_url or "").strip()
    if not text:
        return None
    try:
        parsed = urlsplit(normalize_proxy_url(text) or "")
    except ValueError:
        return "***"
    if not parsed.username and not parsed.password:
        return text
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    netloc = f"{host}:{parsed.port}" if parsed.port else host
    user = parsed.username or ""
    auth = f"{user}:***" if parsed.password is not None else user
    return urlunsplit((parsed.scheme, f"{auth}@{netloc}", "", "", ""))


def playwright_proxy_config(proxy_url: str | None) -> dict[str, str] | None:
    """Convert a proxy URL into Patchright/Playwright proxy dict format."""
    normalized = normalize_proxy_url(proxy_url)
    if not normalized:
        return None
    parsed = urlsplit(normalized)
    host = parsed.hostname or ""
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    server = f"{parsed.scheme.lower()}://{host}"
    if parsed.port:
        server = f"{server}:{parsed.port}"
    cfg: dict[str, str] = {"server": server}
    if parsed.username is not None:
        cfg["username"] = unquote(parsed.username)
    if parsed.password is not None:
        cfg["password"] = unquote(parsed.password)
    return cfg


def humanized_delay_ms(platform: str | None, kind: str = "body") -> int:
    """Return jittered typing/step delay in ms to avoid robotic input timing."""
    if os.environ.get("SAU_FAST_TYPING", "").strip().lower() in {"1", "true", "yes"}:
        return 0
    is_high_risk = (platform or "").lower() == "xiaohongshu"
    if kind == "topic":
        low, high = (48, 125) if is_high_risk else (24, 58)
    elif kind == "title":
        low, high = (42, 110) if is_high_risk else (14, 38)
    elif kind == "between_fields":
        low, high = (900, 2400) if is_high_risk else (220, 520)
    else:
        low, high = (36, 98) if is_high_risk else (10, 28)
    return random.randint(low, high)
