"""Bridge translating Sadou RunnerRequest into vendored upstream `sau` CLI commands."""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sadou.browser import NON_BROWSER_PROFILE_PLATFORMS, resolve_headless_browser_executable
from sadou.platforms import (
    all_platform_keys,
    full_chrome_headless_platforms,
    login_runtime_flag_platforms,
    runtime_flag_platforms,
)
from sadou.policies import get_platform_policy, sanitize_tencent_short_title
from sadou.protocol import RunnerRequest
from sadou.runner_helpers import should_declare_repost

BEIJING = timezone(timedelta(hours=8))
_URL_RE = re.compile(r"https?://[^\s'\"<>)\]]+")
SAU_EVENT_PREFIX = "@@SAU_EVENT@@ "

VENDORED_SAU_DIR = Path(__file__).resolve().parent / "vendor" / "upstream_sau"
VENDORED_SAU_CLI = VENDORED_SAU_DIR / "sau_cli.py"

ENGINE_SUPPORTED_PLATFORMS: frozenset[str] = all_platform_keys()

ENGINE_REQUIRED_MODULES: tuple[str, ...] = (
    "patchright",
    "loguru",
    "cv2",
    "qrcode",
    "requests",
    "segno",
    "tinycss2",
)

# Platforms whose upstream argparse registers --headed / --headless via add_runtime_flags.
_PLATFORMS_WITH_RUNTIME_FLAGS: frozenset[str] = runtime_flag_platforms()

# Platforms whose upstream login action accepts --headed / --headless.
_LOGIN_WITH_RUNTIME_FLAGS: frozenset[str] = login_runtime_flag_platforms()

# Bilibili online leaf category tids (parent IDs are rejected by Bilibili precheck/submit).
BILIBILI_DEFAULT_TID = 21  # 生活 -> 日常

BILIBILI_LEAF_TIDS: frozenset[int] = frozenset(
    {
        # 生活 (160)
        138, 254, 250, 251, 239, 161, 162, 21,
        # 游戏 (4)
        17, 65, 172, 171, 173, 136, 121, 19,
        # 娱乐 (5)
        241, 262, 263, 242, 264, 137, 71,
        # 知识 (36)
        201, 124, 228, 207, 208, 209, 229, 122,
        # 影视 (181)
        182, 183, 260, 259, 184, 85, 256, 261,
        # 音乐 (3)
        28, 29, 31, 59, 243, 30, 193, 266, 265, 267, 244, 130,
        # 动画 (1)
        24, 25, 47, 257, 210, 86, 253, 27,
        # 时尚 (155)
        157, 252, 158, 159,
        # 美食 (211)
        76, 212, 213, 214, 215,
        # 汽车 (223)
        258, 227, 247, 245, 246, 240, 248, 176,
        # 运动 (234)
        235, 249, 164, 236, 237, 238,
        # 科技 (188)
        95, 230, 231, 232, 233,
        # 动物圈 (217)
        218, 219, 222, 221, 220, 75,
        # 舞蹈 (129)
        20, 154, 255, 198, 199, 200, 156,
        # 国创 (167)
        153, 168, 169, 170, 195,
        # 鬼畜 (119)
        22, 26, 126, 216, 127,
        # 纪录片 (177)
        37, 178, 179, 180,
        # 番剧 (13)
        51, 152, 32, 33,
        # 电视剧 (11)
        185,
        # 电影 (23)
        147,
    }
)

BILIBILI_PARENT_TO_DEFAULT_LEAF_TID: dict[int, int] = {
    188: 95,
    36: 201,
    160: 21,
    5: 241,
    181: 261,
    4: 17,
    3: 130,
    1: 27,
    155: 159,
    211: 215,
    223: 176,
    234: 238,
    217: 75,
    129: 154,
    167: 168,
    119: 22,
    177: 178,
    13: 51,
    11: 185,
    23: 147,
}

# Exact Bilibili leaf VideoZoneTypes mapping plus broad/cross-platform aliases.
BILIBILI_CATEGORY_TID_MAP: dict[str, int] = {
    # 生活 (160)
    "搞笑": 138,
    "亲子": 254,
    "出行": 250,
    "三农": 251,
    "家居房产": 239,
    "手工": 161,
    "绘画": 162,
    "日常": 21,
    # 游戏 (4)
    "单机游戏": 17,
    "网络游戏": 65,
    "手机游戏": 172,
    "电子竞技": 171,
    "桌游棋牌": 173,
    "音游": 136,
    "GMV": 121,
    "Mugen": 19,
    # 娱乐 (5)
    "娱乐杂谈": 241,
    "CP安利": 262,
    "颜值安利": 263,
    "娱乐粉丝创作": 242,
    "娱乐资讯": 264,
    "明星综合": 137,
    "综艺": 71,
    # 知识 (36)
    "科学科普": 201,
    "社科·法律·心理": 124,
    "人文历史": 228,
    "财经商业": 207,
    "校园学习": 208,
    "职业职场": 209,
    "设计·创意": 229,
    "野生技能协会": 122,
    # 影视 (181)
    "影视杂谈": 182,
    "影视剪辑": 183,
    "影视整活": 260,
    "AI影像": 259,
    "预告·资讯": 184,
    "小剧场": 85,
    "短片": 256,
    "影视综合": 261,
    # 音乐 (3)
    "原创音乐": 28,
    "音乐现场": 29,
    "翻唱": 31,
    "演奏": 59,
    "乐评盘点": 243,
    "VOCALOID·UTAU": 30,
    "MV": 193,
    "音乐粉丝饭拍": 266,
    "AI音乐": 265,
    "电台": 267,
    "音乐教学": 244,
    "音乐综合": 130,
    # 动画 (1)
    "MAD·AMV": 24,
    "MMD·3D": 25,
    "同人·手书": 47,
    "配音": 257,
    "模玩·周边": 210,
    "特摄": 86,
    "动漫杂谈": 253,
    "综合": 27,
    # 时尚 (155)
    "美妆护肤": 157,
    "仿妆cos": 252,
    "穿搭": 158,
    "时尚潮流": 159,
    # 美食 (211)
    "美食制作": 76,
    "美食侦探": 212,
    "美食测评": 213,
    "田园美食": 214,
    "美食记录": 215,
    # 汽车 (223)
    "汽车知识科普": 258,
    "购车攻略": 227,
    "新能源车": 247,
    "赛车": 245,
    "改装玩车": 246,
    "摩托车": 240,
    "房车": 248,
    "汽车生活": 176,
    # 运动 (234)
    "篮球": 235,
    "足球": 249,
    "健身": 164,
    "竞技体育": 236,
    "运动文化": 237,
    "运动综合": 238,
    # 科技 (188)
    "数码": 95,
    "软件应用": 230,
    "计算机技术": 231,
    "科工机械": 232,
    "极客DIY": 233,
    # 动物圈 (217)
    "喵星人": 218,
    "汪星人": 219,
    "小宠异宠": 222,
    "野生动物": 221,
    "动物二创": 220,
    "动物综合": 75,
    # 舞蹈 (129)
    "宅舞": 20,
    "舞蹈综合": 154,
    "颜值·网红舞": 255,
    "街舞": 198,
    "明星舞蹈": 199,
    "国风舞蹈": 200,
    "舞蹈教程": 156,
    # 国创 (167)
    "国产动画": 153,
    "国产原创相关": 168,
    "布袋戏": 169,
    "资讯": 170,
    "国创资讯": 170,
    "动态漫·广播剧": 195,
    # 鬼畜 (119)
    "鬼畜调教": 22,
    "音MAD": 26,
    "人力VOCALOID": 126,
    "鬼畜剧场": 216,
    "教程演示": 127,
    # 纪录片 (177)
    "人文·历史": 37,
    "科学·探索·自然": 178,
    "军事": 179,
    "社会·美食·旅行": 180,
    # 番剧 (13)
    "番剧资讯": 51,
    "官方延伸": 152,
    "完结动画": 32,
    "连载动画": 33,
    # 电视剧 (11)
    "国产剧": 185,
    # 电影 (23)
    "国产电影": 147,
    # Broad & cross-platform aliases -> valid leaf tids
    "科技": 95,
    "人工智能": 231,
    "互联网": 231,
    "科技互联网": 230,
    "知识": 201,
    "科学": 201,
    "财经": 207,
    "商业": 207,
    "经济与管理": 207,
    "职场": 209,
    "教育": 208,
    "文化": 228,
    "生活": 21,
    "娱乐": 241,
    "影视": 261,
    "游戏": 17,
    "音乐": 130,
    "动画": 27,
    "时尚": 159,
    "美食": 215,
    "汽车": 176,
    "运动": 238,
    "动物圈": 75,
    "舞蹈": 154,
    "国创": 168,
    "鬼畜": 22,
    "纪录片": 178,
    "番剧": 51,
    "电视剧": 185,
    "电影": 147,
}

DAYU_VALID_CATEGORIES: frozenset[str] = frozenset(
    {
        "其他", "社会", "国内", "国际", "体育", "科技", "娱乐", "军事", "财经", "汽车",
        "房产", "时尚", "健康", "两性情感", "游戏", "动漫", "旅游", "美食", "历史", "奇闻",
        "科学探索", "星座", "育儿", "教育", "美女", "搞笑", "演讲", "萌娃", "萌宠", "音乐",
        "语言类", "记录短片", "涨姿势", "劲爆体育", "幽默", "综艺", "电视剧", "电影", "纪录片",
        "少儿", "文化", "三农", "生活方式",
    }
)

DAYU_VALID_SOURCES: frozenset[str] = frozenset(
    {"无需标注", "AI生成", "虚构演绎", "营销信息", "转载", "个人观点", "不适宜未成年人"}
)

TENCENT_VALID_CATEGORIES: frozenset[str] = frozenset(
    {
        "生活", "萌娃", "音乐", "知识", "情感", "旅行风景", "时尚", "美食", "生活技巧",
        "舞蹈", "影视综艺", "运动", "搞笑", "明星名人", "新闻资讯", "游戏", "车", "二次元",
        "才艺", "萌宠", "机械", "动物", "育儿", "科技",
    }
)

_NON_RECEIPT_URL_MARKERS: tuple[str, ...] = (
    "/login",
    "/signin",
    "/passport",
    "/upload",
    "/create",
    "/compose",
    "/edit",
    "/write",
    "127.0.0.1",
    "localhost",
)


def is_vendored_engine_available() -> bool:
    return VENDORED_SAU_CLI.is_file()


def check_engine_dependencies() -> dict[str, Any]:
    missing = [mod for mod in ENGINE_REQUIRED_MODULES if importlib.util.find_spec(mod) is None]
    return {
        "ok": len(missing) == 0,
        "missing": missing,
        "vendored": is_vendored_engine_available(),
    }


def account_credential_path(platform: str, profile_dir: str | Path) -> Path:
    """Return the unified per-account credential file path inside the 0700 profile dir."""
    plat = platform.strip().lower()
    if plat == "bilibili":
        filename = "biliup_cookies.json"
    elif plat == "x":
        filename = "x_credentials.json"
    else:
        filename = "storage_state.json"
    return Path(profile_dir).expanduser() / filename


def resolve_upstream_sau_executable() -> list[str] | None:
    """Locate the upstream `sau` CLI executable: env override -> vendored -> PATH."""
    env_bin = os.environ.get("SAU_UPSTREAM_BIN", "").strip()
    if env_bin:
        candidate = Path(env_bin).expanduser()
        if candidate.is_file():
            if candidate.suffix.lower() == ".py":
                return [sys.executable, str(candidate)]
            return [str(candidate)]
        found = shutil.which(env_bin)
        if found:
            return [found]

    if is_vendored_engine_available():
        return [sys.executable, str(VENDORED_SAU_CLI)]

    sibling = Path(sys.executable).parent / ("sau.exe" if os.name == "nt" else "sau")
    if sibling.is_file():
        return [str(sibling)]

    which_sau = shutil.which("sau")
    if which_sau:
        return [which_sau]

    return None


def resolve_bilibili_tid(category: str | None) -> int:
    raw = str(category or "").strip()
    if not raw:
        return BILIBILI_DEFAULT_TID
    if raw.isdigit():
        val = int(raw)
        return BILIBILI_PARENT_TO_DEFAULT_LEAF_TID.get(val, val)
    if raw in BILIBILI_CATEGORY_TID_MAP:
        return BILIBILI_CATEGORY_TID_MAP[raw]
    if "/" in raw:
        tail = raw.rsplit("/", 1)[-1].strip()
        if tail in BILIBILI_CATEGORY_TID_MAP:
            return BILIBILI_CATEGORY_TID_MAP[tail]
    match = re.search(r"\((\d+)\)\s*$", raw)
    if match:
        val = int(match.group(1))
        return BILIBILI_PARENT_TO_DEFAULT_LEAF_TID.get(val, val)
    return BILIBILI_DEFAULT_TID


def _resolve_dayu_category(category: str | None) -> str:
    raw = str(category or "").strip()
    if raw in DAYU_VALID_CATEGORIES:
        return raw
    return "科技"


def _resolve_dayu_source(req: RunnerRequest) -> tuple[str, str]:
    raw = str(req.creation_statement or "").strip()
    if raw in DAYU_VALID_SOURCES:
        return raw, ""
    if "AI" in raw.upper() or req.ai_declaration:
        return "AI生成", ""
    if should_declare_repost(req.repost_source):
        src = str(req.repost_source).strip()
        if src.startswith(("http://", "https://")):
            return "转载", src
    return "无需标注", ""


ZHIHU_VALID_CATEGORIES: frozenset[str] = frozenset(
    {
        "人文", "体育竞技", "健康医学", "其他", "军事", "动漫", "娱乐", "宠物",
        "家居生活", "家用电器", "影视", "心理学", "情感", "故事", "教育", "数码",
        "旅行", "时尚穿搭", "母婴亲子", "汽车", "法律", "游戏电竞", "社会/时政",
        "社会学", "科学工程", "科技互联网", "经济与管理", "美妆个护", "美食",
        "职场", "艺术", "运动健身", "音乐",
    }
)

ZHIHU_CATEGORY_ALIASES: dict[str, str] = {
    "科技": "科技互联网",
    "互联网": "科技互联网",
    "人工智能": "科技互联网",
    "商业": "经济与管理",
    "科学": "科学工程",
    "生活": "家居生活",
    "文化": "人文",
    "游戏": "游戏电竞",
    "财经商业": "经济与管理",
    "软件应用": "科技互联网",
    "计算机技术": "科技互联网",
    "科工机械": "科学工程",
    "极客DIY": "数码",
    "科学科普": "科学工程",
    "社科·法律·心理": "社会学",
    "人文历史": "人文",
    "职业职场": "职场",
    "校园学习": "教育",
    "日常": "家居生活",
    "搞笑": "娱乐",
    "出行": "旅行",
    "家居房产": "家居生活",
    "娱乐杂谈": "娱乐",
    "影视杂谈": "影视",
    "AI影像": "科技互联网",
    "单机游戏": "游戏电竞",
    "电子竞技": "游戏电竞",
    "美食制作": "美食",
    "美食记录": "美食",
    "汽车生活": "汽车",
    "新能源车": "汽车",
    "健身": "运动健身",
    "穿搭": "时尚穿搭",
    "原创音乐": "音乐",
}

ZHIHU_VALID_VIDEO_MARKS: frozenset[str] = frozenset(
    {
        "内容无需标注", "含 AI 生成内容", "含虚构演绎内容",
        "内容含营销信息", "内容为转载", "个人观点仅供参考",
    }
)


def _resolve_zhihu_category(category: str | None) -> str:
    raw = str(category or "").strip()
    if not raw:
        return "其他"
    if raw in ZHIHU_VALID_CATEGORIES:
        return raw
    if raw in ZHIHU_CATEGORY_ALIASES:
        return ZHIHU_CATEGORY_ALIASES[raw]
    raise ValueError(f"不支持的知乎视频分类「{raw}」，请选择有效分类")


def _resolve_zhihu_video_mark(req: RunnerRequest) -> str:
    raw = str(req.creation_statement or "").strip()
    if raw:
        if raw in ZHIHU_VALID_VIDEO_MARKS:
            return raw
        if "AI" in raw.upper():
            return "含 AI 生成内容"
        raise ValueError(f"不支持的知乎视频标注「{raw}」，请选择有效标注")
    if req.ai_declaration:
        return "含 AI 生成内容"
    return "内容无需标注"


def _resolve_fbpage_lifecycle_params(req: RunnerRequest, action_label: str) -> tuple[str, str, str, bool]:
    saved: dict[str, Any] = {}
    if req.result_json_path and Path(req.result_json_path).is_file():
        try:
            raw_json = json.loads(Path(req.result_json_path).read_text(encoding="utf-8"))
            if isinstance(raw_json, dict):
                saved = raw_json
        except (OSError, ValueError):
            saved = {}
    raw_pid = str(saved.get("page_id") or "").strip()
    if not raw_pid:
        raw_pid = str(req.expected_platform_uid or "").strip().removeprefix("fbpage:").strip()
    if not raw_pid or not raw_pid.isdigit():
        raise ValueError(f"Facebook 专页{action_label}缺少有效的数字专页 ID（page_id），请先完成账号身份核验或保留结果文件")
    page_name = str(saved.get("page_name") or req.channel_name or "").strip()
    if not page_name:
        raise ValueError(f"Facebook 专页{action_label}缺少专页名称（page_name / channel_name）")
    expected_text = str(saved.get("expected_text") or req.description or req.title or "").strip()
    if not expected_text:
        raise ValueError(f"Facebook 专页{action_label}缺少原帖子正文/标题（expected_text）")
    is_scheduled = (
        str(saved.get("status") or "").strip().lower() == "scheduled"
        or bool(saved.get("schedule"))
        or req.publish_mode == "scheduled"
    )
    return raw_pid, page_name, expected_text, is_scheduled


def _resolve_tencent_category(category: str | None) -> str | None:
    raw = str(category or "").strip()
    if raw in TENCENT_VALID_CATEGORIES:
        return raw
    return None


def _resolve_originality(value: str | None, *, default: str, allowed: tuple[str, ...]) -> str:
    raw = str(value or "").strip().lower()
    if raw in allowed:
        return raw
    if raw in {"原创", "original"} and "original" in allowed:
        return "original"
    if raw in {"转载", "reprint", "repost"} and "reprint" in allowed:
        return "reprint"
    return default


def stage_article_workspace(req: RunnerRequest, work_dir: Path) -> Path:
    """Write article content and copy referenced inline images into `./assets/`."""
    work_dir.mkdir(parents=True, exist_ok=True)
    body = req.content_body or ""
    looks_html = bool(re.match(r"^\s*(<!doctype|<html|<div|<p|<article)", body, re.IGNORECASE))
    ext = ".html" if looks_html else ".md"

    assets_dir = work_dir / "assets"
    for raw_asset in req.article_assets:
        src = Path(raw_asset).expanduser()
        if not src.is_file():
            continue
        assets_dir.mkdir(parents=True, exist_ok=True)
        dest_name = src.name
        dest = assets_dir / dest_name
        shutil.copy2(src, dest)
        body = body.replace(raw_asset, f"./assets/{dest_name}")
        body = body.replace(str(src.resolve()), f"./assets/{dest_name}")

    content_file = work_dir / f"article{ext}"
    content_file.write_text(body, encoding="utf-8")
    return content_file


def _format_beijing_schedule(raw_iso: str | None) -> str | None:
    if not raw_iso:
        return None
    try:
        dt = datetime.fromisoformat(raw_iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M")


def _schedule_flag(req: RunnerRequest) -> list[str]:
    if req.publish_mode == "scheduled" and req.schedule_strategy != "local":
        sched = _format_beijing_schedule(req.scheduled_at)
        if not sched:
            raise ValueError(
                "定时发布（平台排期模式）缺少有效的 scheduled_at，已拒绝生成无定时参数的命令"
            )
        return ["--schedule", sched]
    return []


def _runtime_flag(headless: bool) -> str:
    return "--headless" if headless else "--headed"


def _tags_str(tags: list[str]) -> str:
    return ",".join(t.strip().lstrip("#") for t in tags if t.strip())


def _is_prepare_only(req: RunnerRequest) -> bool:
    return bool(req.save_draft or req.publish_mode == "manual")


def _build_env(
    req: RunnerRequest,
    *,
    platform: str,
    headless: bool,
    work_dir: Path | None = None,
) -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["NO_COLOR"] = "1"
    env["SAU_DESKTOP_EVENTS"] = "1"
    if is_vendored_engine_available():
        prev_pp = env.get("PYTHONPATH", "")
        env["PYTHONPATH"] = (
            f"{VENDORED_SAU_DIR}{os.pathsep}{prev_pp}" if prev_pp else str(VENDORED_SAU_DIR)
        )
    profile_path = Path(req.profile_dir).expanduser().resolve()
    data_dir = profile_path.parent.parent / "engine-runtime"
    env["SAU_UPSTREAM_DATA_DIR"] = str(data_dir)
    env["SAU_STORAGE_STATE"] = str(account_credential_path(platform, profile_path))
    yt_api_creds = profile_path / "youtube_api_credentials.json"
    if platform == "youtube" and yt_api_creds.is_file():
        env["SAU_YOUTUBE_API_CREDENTIALS"] = str(yt_api_creds)
    else:
        env.pop("SAU_YOUTUBE_API_CREDENTIALS", None)
    threads_api_creds = profile_path / "threads_api_credentials.json"
    if platform == "threads" and threads_api_creds.is_file():
        env["SAU_THREADS_API_CREDENTIALS"] = str(threads_api_creds)
    else:
        env.pop("SAU_THREADS_API_CREDENTIALS", None)
    if platform in NON_BROWSER_PROFILE_PLATFORMS:
        env.pop("SAU_BROWSER_USER_DATA_DIR", None)
        env.pop("SAU_BROWSER_CACHE_DIR", None)
    else:
        browser_profile_dir = profile_path / "browser_profile"
        try:
            browser_profile_dir.mkdir(parents=True, exist_ok=True)
            if os.name != "nt":
                os.chmod(browser_profile_dir, 0o700)
            from sadou.config import exclude_from_macos_backup

            exclude_from_macos_backup(browser_profile_dir)
        except OSError:
            pass
        env["SAU_BROWSER_USER_DATA_DIR"] = str(browser_profile_dir)
        if work_dir is not None:
            cache_dir = Path(work_dir).expanduser().resolve() / "_chrome_cache"
            try:
                cache_dir.mkdir(parents=True, exist_ok=True)
                if os.name != "nt":
                    os.chmod(cache_dir, 0o700)
            except OSError:
                pass
            env["SAU_BROWSER_CACHE_DIR"] = str(cache_dir)
    env["SAU_LOGIN_TIMEOUT_SECONDS"] = str(req.timeout_seconds)
    env["SAU_HEADLESS"] = "1" if headless else "0"
    is_publish = req.action in {"publish_video", "publish_note", "publish_article", "publish_audio"}
    env["SAU_COMMIT_MODE"] = "manual" if is_publish and req.commit_mode == "manual" else "auto"
    env["SAU_MANUAL_WAIT_SECONDS"] = str(req.manual_wait_seconds)
    env["SAU_QUIET_WINDOW"] = "1" if is_publish and req.quiet_window and not headless else "0"
    env["SAU_HUMAN_INPUT"] = "1" if is_publish and req.human_input else "0"
    if req.control_path:
        env["SAU_CONTROL_FILE"] = req.control_path
    else:
        env.pop("SAU_CONTROL_FILE", None)
    env["SAU_ENABLE_STEALTH_JS"] = "1" if req.enable_stealth_js else "0"
    wants_ai_decl = bool(
        req.ai_declaration
        or (req.creation_statement and "AI" in req.creation_statement.upper())
    )
    env["SAU_AI_DECLARATION"] = "1" if wants_ai_decl else "0"
    if req.creation_statement and req.creation_statement.strip():
        env["SAU_CREATION_STATEMENT"] = req.creation_statement.strip()
    else:
        env.pop("SAU_CREATION_STATEMENT", None)
    env["SAU_FAILURE_DIR"] = str(profile_path.parent.parent / "logs" / "failures")
    selector_override = profile_path.parent.parent / "selector_registry.json"
    if not selector_override.is_symlink() and selector_override.is_file():
        env["SAU_SELECTOR_REGISTRY_PATH"] = str(selector_override)
    else:
        env.pop("SAU_SELECTOR_REGISTRY_PATH", None)
    env["SAU_LOG_PLATFORM"] = platform
    env["SAU_LOG_ACTION"] = req.action
    env["SAU_LOG_JOB_ID"] = req.job_id or ""
    env["SAU_LOG_ACCOUNT_ID"] = req.account_id or ""
    if req.chrome_executable:
        env["SAU_CHROME_EXECUTABLE"] = req.chrome_executable
    if req.headless_chrome_executable:
        headless_exe = req.headless_chrome_executable
    elif platform in full_chrome_headless_platforms():
        headless_exe = None
    else:
        headless_exe = resolve_headless_browser_executable(req.chrome_executable)
    if headless_exe and headless_exe != req.chrome_executable:
        env["SAU_HEADLESS_CHROME_EXECUTABLE"] = headless_exe
    else:
        env.pop("SAU_HEADLESS_CHROME_EXECUTABLE", None)
    # Strip all inherited account/platform/conventional proxy env vars before applying this account's proxy.
    _CONVENTIONAL_PROXY_KEYS = {
        "SAU_PROXY_URL",
        "YT_PROXY",
        "HTTP_PROXY",
        "HTTPS_PROXY",
        "ALL_PROXY",
        "NO_PROXY",
        "http_proxy",
        "https_proxy",
        "all_proxy",
        "no_proxy",
    }
    for env_key in list(env.keys()):
        if env_key in _CONVENTIONAL_PROXY_KEYS or (
            env_key.startswith("SAU_") and env_key.endswith("_PROXY")
        ):
            env.pop(env_key, None)
    if req.proxy_url:
        env["SAU_PROXY_URL"] = req.proxy_url
        env["HTTP_PROXY"] = req.proxy_url
        env["HTTPS_PROXY"] = req.proxy_url
        env["http_proxy"] = req.proxy_url
        env["https_proxy"] = req.proxy_url
    if req.expected_platform_uid:
        env["SAU_EXPECTED_PLATFORM_UID"] = str(req.expected_platform_uid).strip()
    else:
        env.pop("SAU_EXPECTED_PLATFORM_UID", None)
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    return env


def build_upstream_command(
    req: RunnerRequest,
    *,
    work_dir: Path,
    sau_bin: list[str],
) -> tuple[list[str], dict[str, str]]:
    """Build an exact argv command and isolated environment dict matching upstream argparse."""
    platform = req.platform.strip().lower()
    if platform not in ENGINE_SUPPORTED_PLATFORMS:
        raise ValueError(f"平台「{platform}」暂未接入真实发布引擎，仅支持模拟演练（dry_run）")

    account_name = req.account_id.strip() or f"acc_{platform}"
    # WeChat article publishing may trigger interactive admin QR verification;
    # keep the window visible so the administrator can complete handoff.
    if req.action == "login_account" or (platform == "wechat" and req.action == "publish_article"):
        headless = False
    else:
        headless = bool(req.headless)
    env = _build_env(req, platform=platform, headless=headless, work_dir=work_dir)
    result_file = Path(req.result_json_path) if req.result_json_path else work_dir / "result.json"

    if req.action == "publish_draft":
        raise ValueError(
            "上游发布引擎暂不支持自动提交远端草稿箱作品，请前往对应平台创作者后台草稿箱完成最终发布"
        )

    if req.action == "login_account":
        cmd = [*sau_bin, platform, "login", "--account", account_name]
        if platform in _LOGIN_WITH_RUNTIME_FLAGS:
            cmd.append("--headed")
        if platform in {"facebook", "facebook-page", "instagram", "tiktok", "toutiao", "threads", "x", "iqiyi", "xiaoyuzhou"} and req.proxy_url:
            cmd.extend(["--proxy", req.proxy_url])
        return cmd, env

    if req.action == "check_account":
        cmd = [*sau_bin, platform, "check", "--account", account_name]
        if platform in {"facebook", "facebook-page", "instagram", "tiktok", "toutiao", "threads", "x", "iqiyi", "xiaoyuzhou", "youtube"} and req.proxy_url:
            cmd.extend(["--proxy", req.proxy_url])
        return cmd, env

    if req.action == "verify_work":
        if platform == "dayu":
            cmd = [*sau_bin, "dayu", "verify", "--account", account_name]
            if req.result_json_path and Path(req.result_json_path).is_file():
                cmd.extend(["--result", req.result_json_path])
            elif req.work_id:
                dayu_type = "article" if req.content_type == "article" else "video"
                cmd.extend(["--type", dayu_type, "--content-id", req.work_id])
            else:
                raise ValueError("大鱼号核验需要提供 work_id（content_id）或结果文件")
            return cmd, env
        if platform in {"zhihu", "xueqiu"}:
            if not (req.result_json_path and Path(req.result_json_path).is_file()):
                raise ValueError(f"{platform} 核验需要已保存的结果文件（result.json）")
            return [*sau_bin, platform, "verify", "--account", account_name, "--result", req.result_json_path], env
        if platform == "instagram":
            if not req.work_url:
                raise ValueError("Instagram 核验需要提供原作品链接（work_url）")
            cmd = [
                *sau_bin, "instagram", "verify", "--account", account_name,
                "--post-url", req.work_url,
                "--expected-text", req.description or req.title or " ",
                "--result", str(result_file),
            ]
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            return cmd, env
        if platform == "facebook":
            if not req.work_url:
                raise ValueError("Facebook 核验需要提供原作品链接（work_url）")
            owner_id = (req.expected_platform_uid or req.channel_name or "").strip()
            if not owner_id:
                raise ValueError("Facebook 核验缺少绑定平台 UID（owner_id），请先完成账号身份核验")
            expected_text = (req.description or req.title or "").strip()
            if not expected_text:
                raise ValueError("Facebook 核验缺少原帖子正文/标题（expected_text）")
            cmd = [
                *sau_bin, "facebook", "verify", "--account", account_name,
                "--post-url", req.work_url,
                "--owner-id", owner_id,
                "--expected-text", expected_text,
                "--result", str(result_file),
            ]
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            return cmd, env
        if platform == "facebook-page":
            if not req.work_id:
                raise ValueError("Facebook 专页核验需要提供 content_id（work_id）")
            page_id, page_name, expected_text, is_scheduled = _resolve_fbpage_lifecycle_params(req, "核验")
            cmd = [
                *sau_bin, "facebook-page", "verify", "--account", account_name,
                "--page-id", page_id,
                "--page", page_name,
                "--content-id", req.work_id,
                "--expected-text", expected_text,
                "--result", str(result_file),
            ]
            if is_scheduled:
                cmd.append("--scheduled")
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            return cmd, env
        if platform == "x":
            target = req.work_url or req.work_id
            if not target:
                raise ValueError("X 核验需要提供原帖子链接（work_url）或帖子 ID（work_id）")
            cmd = [
                *sau_bin, "x", "verify", "--account", account_name,
                "--post-url", target,
                "--expected-text", req.description or req.title or "",
                "--result", str(result_file),
            ]
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            return cmd, env
        raise ValueError(f"平台「{platform}」上游引擎暂不支持自动线上核验")

    if req.action == "delete_work":
        if platform == "facebook":
            if not req.work_url:
                raise ValueError("Facebook 删除需要提供原作品链接（work_url）")
            owner_id = (req.expected_platform_uid or req.channel_name or "").strip()
            if not owner_id:
                raise ValueError("Facebook 删除缺少绑定平台 UID（owner_id），请先完成账号身份核验")
            expected_text = (req.description or req.title or "").strip()
            if not expected_text:
                raise ValueError("Facebook 删除缺少原帖子正文/标题（expected_text）")
            cmd = [
                *sau_bin, "facebook", "delete", "--account", account_name,
                "--post-url", req.work_url,
                "--owner-id", owner_id,
                "--expected-text", expected_text,
                "--result", str(result_file),
            ]
            if req.permanent:
                cmd.append("--permanent")
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            return cmd, env
        if platform == "facebook-page":
            if not req.work_id:
                raise ValueError("Facebook 专页删除需要提供 content_id（work_id）")
            page_id, page_name, expected_text, is_scheduled = _resolve_fbpage_lifecycle_params(req, "删除")
            cmd = [
                *sau_bin, "facebook-page", "delete", "--account", account_name,
                "--page-id", page_id,
                "--page", page_name,
                "--content-id", req.work_id,
                "--expected-text", expected_text,
                "--result", str(result_file),
            ]
            if is_scheduled:
                cmd.append("--scheduled")
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            return cmd, env
        if platform == "instagram":
            if not req.work_url:
                raise ValueError("Instagram 删除需要提供原作品链接（work_url）")
            cmd = [
                *sau_bin, "instagram", "delete", "--account", account_name,
                "--post-url", req.work_url,
                "--expected-text", req.description or req.title or " ",
                "--result", str(result_file),
            ]
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            return cmd, env
        if platform == "x":
            target = req.work_url or req.work_id
            if not target:
                raise ValueError("X 删除需要提供原帖子链接（work_url）或帖子 ID（work_id）")
            cmd = [
                *sau_bin, "x", "delete", "--account", account_name,
                "--post-url", target,
                "--expected-text", req.description or req.title or "",
                "--result", str(result_file),
            ]
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            return cmd, env
        raise ValueError(f"平台「{platform}」上游引擎暂不支持线上删除作品")

    title = req.title.strip() or "未命名投稿"
    tags_csv = _tags_str(req.tags)
    sched_flags = _schedule_flag(req)
    policy = get_platform_policy(platform)
    action_to_ct = {
        "publish_video": "video",
        "publish_note": "image_note",
        "publish_article": "article",
        "publish_audio": "audio",
    }
    if req.action in action_to_ct:
        ct = action_to_ct[req.action]
        if _is_prepare_only(req) and not policy.supports_draft_for(ct):
            raise ValueError(
                f"平台「{platform}」暂不支持将「{ct}」保存至平台草稿箱，已拒绝生成公开发布指令"
            )
        if req.channel_name and str(req.channel_name).strip() and not policy.supports_channel_name:
            raise ValueError(
                f"平台「{platform}」暂不支持自动切换品牌频道/主页（{str(req.channel_name).strip()}），已阻止提交"
            )
        if req.paid_promotion and not policy.supports_paid_promotion:
            raise ValueError(
                f"平台「{platform}」暂不支持自动勾选付费推广声明，已阻止提交"
            )

    if req.action == "publish_video":
        if not req.video_path:
            raise ValueError("video_path is required for publish_video")
        cmd = [*sau_bin, platform, "upload-video", "--account", account_name, "--file", req.video_path, "--title", title]

        if platform == "bilibili":
            cmd.extend(["--desc", req.description.strip() or title, "--tid", str(resolve_bilibili_tid(req.category))])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            cover = req.cover_path or req.cover_landscape_path
            if cover:
                cmd.extend(["--thumbnail", cover])
            cmd.extend(sched_flags)
            return cmd, env

        if platform == "douyin":
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            cmd.extend(sched_flags)
            if req.cover_landscape_path or req.cover_portrait_path:
                if req.cover_landscape_path:
                    cmd.extend(["--thumbnail-landscape", req.cover_landscape_path])
                if req.cover_portrait_path:
                    cmd.extend(["--thumbnail-portrait", req.cover_portrait_path])
            elif req.cover_path:
                cmd.extend(["--thumbnail", req.cover_path])
            if req.creation_statement:
                cmd.extend(["--declaration", req.creation_statement])
            elif req.ai_declaration:
                cmd.extend(["--declaration", "内容由AI生成"])
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "tencent":
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            cmd.extend(sched_flags)
            if req.cover_landscape_path or req.cover_portrait_path:
                if req.cover_landscape_path:
                    cmd.extend(["--thumbnail-landscape", req.cover_landscape_path])
                if req.cover_portrait_path:
                    cmd.extend(["--thumbnail-portrait", req.cover_portrait_path])
            elif req.cover_path:
                cmd.extend(["--thumbnail", req.cover_path])
            if req.short_title:
                clean_st = sanitize_tencent_short_title(req.short_title)
                if clean_st:
                    cmd.extend(["--short-title", clean_st])
            t_cat = _resolve_tencent_category(req.category)
            if t_cat:
                cmd.extend(["--category", t_cat])
            if _is_prepare_only(req):
                cmd.append("--draft")
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "kuaishou":
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            cmd.extend(sched_flags)
            if req.cover_path:
                cmd.extend(["--thumbnail", req.cover_path])
            if req.ai_declaration or (req.creation_statement and "AI" in req.creation_statement.upper()):
                cmd.append("--ai-declaration")
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "xiaohongshu":
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            cmd.extend(sched_flags)
            if req.cover_path:
                cmd.extend(["--thumbnail", req.cover_path])
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "baijiahao":
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            cmd.extend(sched_flags)
            if req.cover_path:
                cmd.extend(["--thumbnail", req.cover_path])
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform in {"weibo", "alipay", "hupu"}:
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            if req.cover_path:
                cmd.extend(["--thumbnail", req.cover_path])
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "youtube":
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            if req.cover_path:
                cmd.extend(["--thumbnail", req.cover_path])
            cmd.extend(["--visibility", "public"])
            cmd.extend(sched_flags)
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            cmd.extend(["--result", str(result_file)])
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "dayu":
            if not req.cover_path:
                raise ValueError("大鱼号正式发布视频必须提供封面图（--thumbnail 必填）")
            source, source_url = _resolve_dayu_source(req)
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            cmd.extend(["--category", _resolve_dayu_category(req.category)])
            cmd.extend(["--source", source])
            if source == "转载" and source_url:
                cmd.extend(["--source-url", source_url])
            cmd.extend(["--thumbnail", req.cover_path])
            cmd.extend(sched_flags)
            if _is_prepare_only(req):
                cmd.append("--prepare-only")
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "zhihu":
            if req.description:
                cmd.extend(["--desc", req.description])
            orig = _resolve_originality(req.originality, default="original", allowed=("original", "reprint"))
            cmd.extend(["--originality", orig])
            z_cat = _resolve_zhihu_category(req.category)
            cmd.extend(["--category", z_cat])
            z_mark = _resolve_zhihu_video_mark(req)
            cmd.extend(["--video-mark", z_mark])
            cmd.extend(sched_flags)
            if _is_prepare_only(req):
                cmd.append("--prepare-only")
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "facebook":
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "facebook-page":
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            if req.channel_name:
                cmd.extend(["--page", req.channel_name])
            cmd.extend(sched_flags)
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            cmd.extend(["--result", str(result_file)])
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "instagram":
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            if req.cover_path:
                cmd.extend(["--thumbnail", req.cover_path])
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            cmd.extend(["--result", str(result_file)])
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "tiktok":
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            if req.cover_path or req.cover_portrait_path:
                cmd.extend(["--thumbnail", req.cover_path or req.cover_portrait_path])
            cmd.extend(sched_flags)
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            cmd.extend(["--result", str(result_file)])
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "toutiao":
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            cover = req.cover_path or req.cover_landscape_path
            if cover:
                cmd.extend(["--thumbnail", cover])
            cmd.extend(sched_flags)
            if _is_prepare_only(req):
                cmd.append("--prepare-only")
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            cmd.extend(["--result", str(result_file)])
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "threads":
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            cmd.extend(["--result", str(result_file)])
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "x":
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            cmd.extend(["--result", str(result_file)])
            return cmd, env

        if platform == "iqiyi":
            if req.description:
                cmd.extend(["--desc", req.description])
            if tags_csv:
                cmd.extend(["--tags", tags_csv])
            cover = req.cover_path or req.cover_landscape_path
            if cover:
                cmd.extend(["--thumbnail", cover])
            cmd.extend(sched_flags)
            if req.ai_declaration or (req.creation_statement and "AI" in req.creation_statement.upper()):
                cmd.append("--ai-declaration")
            if _is_prepare_only(req):
                cmd.append("--prepare-only")
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            cmd.extend(["--result", str(result_file)])
            cmd.append(_runtime_flag(headless))
            return cmd, env

        raise ValueError(f"平台「{platform}」不支持视频发布（upload-video）")

    if req.action == "publish_audio":
        audio_file = req.audio_path or req.video_path
        if not audio_file:
            raise ValueError("audio_path is required for publish_audio")
        if platform != "xiaoyuzhou":
            raise ValueError(f"平台「{platform}」暂不支持音频播客发布（upload-audio）")
        cmd = [*sau_bin, platform, "upload-audio", "--account", account_name, "--file", audio_file, "--title", title]
        desc = req.description or req.content_body
        if desc:
            cmd.extend(["--desc", desc])
        if tags_csv:
            cmd.extend(["--tags", tags_csv])
        if req.cover_path:
            cmd.extend(["--thumbnail", req.cover_path])
        if req.channel_name:
            cmd.extend(["--channel", req.channel_name])
        cmd.extend(sched_flags)
        if _is_prepare_only(req):
            cmd.append("--prepare-only")
        if req.proxy_url:
            cmd.extend(["--proxy", req.proxy_url])
        cmd.extend(["--result", str(result_file)])
        cmd.append(_runtime_flag(headless))
        return cmd, env

    if req.action == "publish_note":
        if not req.media_paths:
            raise ValueError("media_paths is required for publish_note")
        if platform not in {
            "douyin",
            "kuaishou",
            "xiaohongshu",
            "facebook",
            "facebook-page",
            "instagram",
            "tiktok",
            "toutiao",
            "threads",
            "x",
        }:
            raise ValueError(f"平台「{platform}」暂不支持图文笔记发布（upload-note）")
        cmd = [*sau_bin, platform, "upload-note", "--account", account_name, "--images", *req.media_paths, "--title", title]
        note_body = req.description or req.content_body
        if note_body:
            cmd.extend(["--note", note_body])
        if tags_csv:
            cmd.extend(["--tags", tags_csv])
        if platform in {"douyin", "kuaishou", "xiaohongshu", "facebook-page", "tiktok"}:
            cmd.extend(sched_flags)
        if platform == "kuaishou" and (
            req.ai_declaration or (req.creation_statement and "AI" in req.creation_statement.upper())
        ):
            cmd.append("--ai-declaration")
        if platform == "toutiao" and _is_prepare_only(req):
            cmd.append("--prepare-only")
        if platform == "facebook-page" and req.channel_name:
            cmd.extend(["--page", req.channel_name])
        if platform in {"facebook", "facebook-page", "instagram", "tiktok", "toutiao", "threads", "x"} and req.proxy_url:
            cmd.extend(["--proxy", req.proxy_url])
        if platform in {"facebook-page", "instagram", "tiktok", "toutiao", "threads", "x"}:
            cmd.extend(["--result", str(result_file)])
        if platform in _PLATFORMS_WITH_RUNTIME_FLAGS:
            cmd.append(_runtime_flag(headless))
        return cmd, env

    if req.action == "publish_article":
        if platform not in {"dayu", "zhihu", "wechat", "xueqiu", "toutiao"}:
            raise ValueError(f"平台「{platform}」暂不支持长文章发布（upload-article）")
        content_file = stage_article_workspace(req, work_dir)
        cmd = [*sau_bin, platform, "upload-article", "--account", account_name, "--title", title, "--content-file", str(content_file)]

        if platform == "dayu":
            if content_file.suffix.lower() in {".md", ".markdown"} and req.article_theme:
                cmd.extend(["--theme", req.article_theme])
            source, source_url = _resolve_dayu_source(req)
            cmd.extend(["--source", source])
            if source == "转载" and source_url:
                cmd.extend(["--source-url", source_url])
            if req.author:
                cmd.extend(["--author", req.author])
            if req.cover_index is not None and req.cover_index >= 1:
                cmd.extend(["--cover-indices", str(req.cover_index)])
            cmd.extend(sched_flags)
            if _is_prepare_only(req):
                cmd.append("--prepare-only")
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "zhihu":
            cmd.extend(sched_flags)
            if _is_prepare_only(req):
                cmd.append("--prepare-only")
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "wechat":
            digest = req.digest or req.description
            if digest:
                cmd.extend(["--digest", digest[:120]])
            if req.author:
                cmd.extend(["--author", req.author[:8]])
            if req.cover_path:
                cmd.extend(["--cover", req.cover_path])
            orig = _resolve_originality(req.originality, default="none", allowed=("none", "original"))
            cmd.extend(["--originality", orig])
            if _is_prepare_only(req):
                cmd.append("--prepare-only")
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "xueqiu":
            if req.cover_path:
                cmd.extend(["--cover", req.cover_path])
            decl = "本文包含AI生成内容" if req.ai_declaration else "不添加创作声明"
            if req.creation_statement in {"不添加创作声明", "本文包含AI生成内容"}:
                decl = req.creation_statement
            cmd.extend(["--declaration", decl])
            if _is_prepare_only(req):
                cmd.append("--prepare-only")
            cmd.append(_runtime_flag(headless))
            return cmd, env

        if platform == "toutiao":
            if content_file.suffix.lower() in {".md", ".markdown"} and req.article_theme:
                cmd.extend(["--theme", req.article_theme])
            if req.cover_path:
                cmd.extend(["--cover", req.cover_path])
            if _is_prepare_only(req):
                cmd.append("--prepare-only")
            if req.proxy_url:
                cmd.extend(["--proxy", req.proxy_url])
            cmd.extend(["--result", str(result_file)])
            cmd.append(_runtime_flag(headless))
            return cmd, env

    raise ValueError(f"Unsupported upstream action: {req.action}")


def parse_result_json(result_file: Path) -> tuple[str | None, str | None]:
    """Extract (work_id, work_url) from an upstream result.json file if present."""
    if not result_file.is_file():
        return None, None
    try:
        data = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None, None
    if not isinstance(data, dict):
        return None, None
    work_id = None
    for key in ("work_id", "content_id", "media_id", "id", "origin_id"):
        val = data.get(key)
        if val is not None and str(val).strip():
            work_id = str(val).strip()
            break
    work_url = None
    for key in ("work_url", "post_url", "url", "permalink"):
        val = data.get(key)
        if isinstance(val, str) and val.strip().startswith(("http://", "https://")):
            work_url = val.strip()
            break
    return work_id, work_url


def extract_work_url(lines: list[str]) -> str | None:
    """Return the last plausible published http(s) receipt URL, skipping editor/login pages."""
    for line in reversed(lines):
        match = _URL_RE.search(line)
        if not match:
            continue
        candidate = match.group(0).rstrip(".,;)")
        lower = candidate.lower()
        if any(marker in lower for marker in _NON_RECEIPT_URL_MARKERS):
            continue
        return candidate
    return None
