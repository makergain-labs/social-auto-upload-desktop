"""Platform publishing policies, cover slot planning, schedule checks, and proxy safety.

Synthesizes battle-tested rules from Awesome-short-video-maker, vc-publish (YiXiaoEr),
and dreammis/social-auto-upload PRs (#315, #323, #326, #327).
"""

from __future__ import annotations

import calendar
import os
import random
import re
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote, urlsplit, urlunsplit

BEIJING = timezone(timedelta(hours=8))
ALLOWED_PROXY_SCHEMES = frozenset({"http", "https", "socks5", "socks5h"})
URL_PATTERN = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
TENCENT_SHORT_TITLE_ALLOWED = re.compile(r'^[℃\u4E00-\u9FA5A-Za-z0-9《》"“”:：+?？%\s]+$')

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
    risk_level: str = "normal"  # "normal" | "high"
    min_interval_seconds: int = 30 * 60
    max_per_24h: int = 6
    notes: str = ""

    def to_dict(self) -> dict[str, Any]:
        payload = asdict(self)
        payload["required_covers"] = list(self.required_covers)
        payload["supported_content_types"] = list(self.supported_content_types)
        payload["categories"] = list(self.categories)
        return payload


PLATFORM_POLICIES: dict[str, PlatformPolicy] = {
    "douyin": PlatformPolicy(
        key="douyin",
        label="抖音",
        title_max_chars=30,
        description_max_chars=1000,
        tag_max_count=5,
        required_covers=("portrait_3_4", "landscape_4_3"),
        supported_content_types=("video", "image_note"),
        schedule_min_lead_seconds=7200,
        schedule_max_lead_seconds=14 * 86400,
        notes="默认关闭旧版脚本注入，避免上传卡在「文件解析中 0%」。",
    ),
    "bilibili": PlatformPolicy(
        key="bilibili",
        label="B 站",
        title_max_chars=80,
        description_max_chars=2000,
        tag_max_count=10,
        tag_max_chars=20,
        required_covers=("landscape_4_3", "landscape_16_9"),
        supported_content_types=("video", "article"),
        categories=("科技", "知识", "数码", "软件应用", "生活", "娱乐", "影视", "游戏"),
        schedule_min_lead_seconds=300,
        schedule_max_lead_seconds=15 * 86400,
        schedule_minute_step=5,
        notes="定时需按 5 分钟步进；建议同时提供 4:3 与 16:9 封面画布。",
    ),
    "tencent": PlatformPolicy(
        key="tencent",
        label="视频号",
        title_min_chars=6,
        title_max_chars=16,
        description_max_chars=1000,
        required_covers=("portrait_3_4",),
        supported_content_types=("video", "image_note"),
        schedule_max_calendar_months=1,
        notes="短标题自动将「」转为引号并清除零宽字符；定时上限为 1 个自然月。",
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
        schedule_min_lead_seconds=3600,
        schedule_max_lead_seconds=14 * 86400,
        auto_publish_enabled=False,
        risk_level="high",
        min_interval_seconds=3 * 3600,
        max_per_24h=2,
        notes="该平台风控极严，默认禁止自动发布以保护主号；仅支持试跑演练或显式解锁后提交。",
    ),
    "kuaishou": PlatformPolicy(
        key="kuaishou",
        label="快手",
        title_max_chars=None,
        description_max_chars=500,
        required_covers=("portrait_3_4",),
        supported_content_types=("video", "image_note"),
        schedule_max_lead_seconds=14 * 86400,
        notes="描述长度建议计入标题与 #话题；定时发布提交前将自动回读核验时间。",
    ),
    "baijiahao": PlatformPolicy(
        key="baijiahao",
        label="百家号",
        title_max_chars=None,
        description_max_chars=None,
        tag_max_count=10,
        required_covers=("portrait_3_4",),
        supported_content_types=("video", "article", "image_note"),
        schedule_min_lead_seconds=3600,
        schedule_max_lead_seconds=7 * 86400,
        notes="创作声明可选：" + " / ".join(BAIJIAHAO_CREATION_STATEMENTS),
    ),
    "tiktok": PlatformPolicy(
        key="tiktok",
        label="TikTok",
        title_max_chars=150,
        description_max_chars=2200,
        required_covers=("portrait_3_4",),
        supported_content_types=("video", "image_note"),
        notes="扫码登录采用状态轮询自动保存，避免进程阻塞。",
    ),
    "youtube": PlatformPolicy(
        key="youtube",
        label="YouTube",
        title_max_chars=100,
        description_max_chars=5000,
        required_covers=("landscape_16_9",),
        supported_content_types=("video",),
        schedule_min_lead_seconds=900,
        schedule_max_lead_seconds=365 * 86400,
        disallow_bare_urls_in_desc=True,
        notes="简介尽量避免裸外链网址；登录使用有界面浏览器并自动透传账号代理。",
    ),
    "toutiao": PlatformPolicy(
        key="toutiao",
        label="今日头条",
        title_max_chars=None,
        description_max_chars=400,
        tag_max_count=10,
        tag_max_chars=12,
        required_covers=("landscape_16_9",),
        supported_content_types=("video", "article", "image_note"),
        schedule_min_lead_seconds=7200,
        schedule_max_lead_seconds=7 * 86400,
        notes="建议提供 16:9 横版封面；定时需提前 2 小时且在 7 天内。",
    ),
    "wechat": PlatformPolicy(
        key="wechat",
        label="微信公众号",
        title_max_chars=64,
        description_max_chars=1000,
        required_covers=("landscape_16_9",),
        supported_content_types=("article", "image_note", "video"),
        notes="支持图文、文章与视频消息草稿准备，建议提供横版封面。",
    ),
    "weibo": PlatformPolicy(
        key="weibo",
        label="微博",
        title_max_chars=80,
        description_max_chars=2000,
        required_covers=("landscape_16_9",),
        supported_content_types=("video", "image_note", "article"),
        supports_delete=True,
        notes="支持横版视频、图文与文章投稿及话题标签。",
    ),
    "dayu": PlatformPolicy(
        key="dayu",
        label="大鱼号",
        title_min_chars=5,
        title_max_chars=60,
        description_max_chars=1000,
        required_covers=("landscape_16_9",),
        supported_content_types=("video", "article"),
        categories=("科技", "互联网", "数码", "财经", "职场", "教育", "文化", "生活", "影视", "游戏"),
        schedule_min_lead_seconds=3600,
        schedule_max_lead_seconds=7 * 86400,
        notes="标题 5~60 字；支持视频与 Markdown/HTML 文章发布及来源声明。",
    ),
    "zhihu": PlatformPolicy(
        key="zhihu",
        label="知乎",
        title_max_chars=100,
        description_max_chars=1000,
        required_covers=("landscape_16_9",),
        supported_content_types=("video", "article"),
        supports_delete=True,
        categories=("科技", "互联网", "人工智能", "数码", "商业", "职场", "教育", "生活", "文化", "科学"),
        notes="支持文章保留原位插图及视频原创/领域分类声明。",
    ),
    "alipay": PlatformPolicy(
        key="alipay",
        label="支付宝生活号",
        title_max_chars=50,
        description_max_chars=1000,
        required_covers=("portrait_3_4",),
        supported_content_types=("video", "image_note"),
        notes="支持竖版视频与图文动态发布。",
    ),
    "hupu": PlatformPolicy(
        key="hupu",
        label="虎扑",
        title_max_chars=60,
        description_max_chars=2000,
        required_covers=("landscape_16_9",),
        supported_content_types=("video", "image_note", "article"),
        notes="支持视频、图文与长帖投稿。",
    ),
    "xueqiu": PlatformPolicy(
        key="xueqiu",
        label="雪球",
        title_max_chars=80,
        description_max_chars=5000,
        required_covers=("landscape_16_9",),
        supported_content_types=("article", "image_note"),
        notes="支持专栏文章与图文动态发布。",
    ),
    "facebook": PlatformPolicy(
        key="facebook",
        label="Facebook 个人",
        title_max_chars=None,
        description_max_chars=63206,
        supported_content_types=("video", "image_note"),
        supports_delete=True,
        notes="支持个人主页视频与多图发布及线上删除。",
    ),
    "facebook-page": PlatformPolicy(
        key="facebook-page",
        label="Facebook 专页",
        title_max_chars=None,
        description_max_chars=63206,
        supported_content_types=("video", "image_note"),
        supports_delete=True,
        schedule_min_lead_seconds=1200,
        schedule_max_lead_seconds=75 * 86400,
        notes="支持专页视频与图文定时发布（提前 20 分钟至 75 天内）及线上删除。",
    ),
    "instagram": PlatformPolicy(
        key="instagram",
        label="Instagram",
        title_max_chars=None,
        description_max_chars=2200,
        required_covers=("landscape_16_9",),
        supported_content_types=("video", "image_note"),
        schedule_min_lead_seconds=1200,
        schedule_max_lead_seconds=75 * 86400,
        notes="Reels 可选横版封面；定时需提前 20 分钟且在 75 天内。",
    ),
    "x": PlatformPolicy(
        key="x",
        label="X / Twitter",
        title_max_chars=None,
        description_max_chars=280,
        supported_content_types=("video", "image_note"),
        supports_delete=True,
        schedule_min_lead_seconds=600,
        schedule_max_lead_seconds=540 * 86400,
        notes="普通账号单条正文上限 280 字符；定时需提前 10 分钟。",
    ),
    "threads": PlatformPolicy(
        key="threads",
        label="Threads",
        title_max_chars=None,
        description_max_chars=500,
        supported_content_types=("video", "image_note"),
        supports_delete=True,
        schedule_min_lead_seconds=900,
        schedule_max_lead_seconds=75 * 86400,
        notes="单条正文上限 500 字符；定时需提前 15 分钟且在 75 天内。",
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


def validate_publish_payload(
    platform: str,
    *,
    content_type: str = "video",
    media_paths: list[str] | None = None,
    content_body: str = "",
    title: str = "",
    short_title: str | None = None,
    description: str = "",
    tags: list[str] | None = None,
    scheduled_at: str | None = None,
    cover_map: dict[str, str] | None = None,
    allow_high_risk: bool = False,
    dry_run: bool = False,
    now: datetime | None = None,
) -> dict[str, list[str]]:
    """Run pre-flight policy checks and return blocking errors and soft warnings."""
    policy = get_platform_policy(platform)
    errors: list[str] = []
    warnings: list[str] = []
    ct = (content_type or "video").strip().lower()
    ct_label = CONTENT_TYPE_LABELS.get(ct, ct)

    if ct not in policy.supported_content_types:
        errors.append(f"{policy.label}暂不支持「{ct_label}」投稿")

    if not policy.auto_publish_enabled and not dry_run and not allow_high_risk:
        errors.append(
            f"{policy.label}默认禁止自动发布以保护主号防风控；请改用试跑模式或显式勾选解锁后再提交"
        )

    clean_title = normalize_platform_title(policy.key, title)
    clean_desc = str(description or "").strip()
    clean_body = str(content_body or "").strip()
    clean_media = [m for m in (media_paths or []) if str(m).strip()]
    clean_tags = [t.strip() for t in (tags or []) if t.strip()]

    if ct == "image_note" and not clean_media:
        errors.append("图文投稿至少需要添加 1 张图片")
    if ct == "article":
        if not clean_title:
            errors.append("文章投稿建议填写标题")
        if not clean_body:
            errors.append("文章正文不能为空")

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

    if policy.description_max_chars is not None and len(clean_desc) > policy.description_max_chars:
        errors.append(
            f"{policy.label} 简介过长（{len(clean_desc)}/{policy.description_max_chars} 字符）"
        )
    if policy.disallow_bare_urls_in_desc and URL_PATTERN.search(clean_desc):
        warnings.append(f"{policy.label} 简介包含裸外链网址，可能影响审核或分发")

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

    if policy.risk_level == "high":
        warnings.append(f"{policy.label} 属于高风控平台，建议人工确认后发布并控制发文频率")

    if ct == "video":
        cover_plan = plan_covers_for_platform(policy.key, cover_map)
        for slot in cover_plan["slots"]:
            if not slot["ready"]:
                warnings.append(f"{policy.label} 建议补充封面槽位 {slot['slot']}")
            elif slot["fallback"]:
                warnings.append(f"{policy.label} 封面槽位 {slot['slot']} 将使用备选比例裁剪")
    elif ct == "article" and not (cover_map and any(str(v).strip() for v in cover_map.values())):
        warnings.append(f"{policy.label} 建议为文章补充一张封面图")

    if scheduled_at:
        current = now or datetime.now(timezone.utc)
        try:
            parsed = datetime.fromisoformat(scheduled_at.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            lead = (parsed - current).total_seconds()
            if lead <= 0:
                errors.append("定时发布时间必须晚于当前时间")
            else:
                if policy.schedule_min_lead_seconds and lead < policy.schedule_min_lead_seconds:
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
