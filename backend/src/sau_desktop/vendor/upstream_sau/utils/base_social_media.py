import os
import sys
from pathlib import Path
from typing import List

from conf import BASE_DIR

SOCIAL_MEDIA_DOUYIN = "douyin"
SOCIAL_MEDIA_TENCENT = "tencent"
SOCIAL_MEDIA_TIKTOK = "tiktok"
SOCIAL_MEDIA_BILIBILI = "bilibili"
SOCIAL_MEDIA_KUAISHOU = "kuaishou"


def get_supported_social_media() -> List[str]:
    return [SOCIAL_MEDIA_DOUYIN, SOCIAL_MEDIA_TENCENT, SOCIAL_MEDIA_TIKTOK, SOCIAL_MEDIA_KUAISHOU]


def get_cli_action() -> List[str]:
    return ["upload", "login", "watch"]


async def set_init_script(context):
    stealth_js_path = Path(__file__).resolve().with_name("stealth.min.js")
    raw_flag = os.environ.get("SAU_ENABLE_STEALTH_JS", "").strip().lower()
    if raw_flag in {"0", "false", "no"}:
        return context
    if raw_flag not in {"1", "true", "yes"}:
        raw_ctx = getattr(context, "_ctx", context)
        if "patchright" in type(raw_ctx).__module__.lower():
            return context
    await context.add_init_script(path=stealth_js_path)
    return context


def select_all_shortcut(platform_name: str | None = None) -> str:
    """Return the cross-platform select-all chord (Meta+KeyA on macOS, Control+KeyA elsewhere)."""
    plat = (platform_name or sys.platform).lower()
    return "Meta+KeyA" if plat == "darwin" else "Control+KeyA"
