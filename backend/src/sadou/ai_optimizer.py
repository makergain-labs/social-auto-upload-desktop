"""OpenAI-compatible AI provider helpers & dual-engine publish content optimizer.

Supports DeepSeek by default (OpenAI chat/completions protocol) and any custom
OpenAI-compatible base_url / api_key / model. Always enforces PLATFORM_POLICIES
constraints as a hard post-validation guard and falls back cleanly to local
deterministic rules when no API key is configured or when a remote call fails.
"""

from __future__ import annotations

import json
import logging
import re
import time
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

import httpx

from sadou.logging_store import redact_secrets
from sadou.policies import (
    TENCENT_SHORT_TITLE_ALLOWED,
    get_platform_policy,
    normalize_platform_title,
    sanitize_tencent_short_title,
)

logger = logging.getLogger("sadou.ai_optimizer")

DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
DEFAULT_DEEPSEEK_MODEL = "deepseek-flash"


def _model_params(endpoint: str, model: str) -> dict[str, Any]:
    """Request fields that pick the model; DeepSeek needs two corrections."""
    if urlsplit(endpoint).hostname != "api.deepseek.com":
        return {"model": model}
    if model == "deepseek-chat":  # name retired by DeepSeek in 2026, still in saved settings
        model = DEFAULT_DEEPSEEK_MODEL
    # Thinking is on by default there: slow, and it eats the token limit.
    return {"model": model, "thinking": {"type": "disabled"}}

_URL_STRIP_RE = re.compile(r"https?://\S+|www\.\S+", re.IGNORECASE)
_DECORATIVE_PREFIX_RE = re.compile(r"^(?:[【\[][^】\]]{1,8}[】\]]\s*)+")
_TRAILING_TAG_RE = re.compile(r"(?:\s*#[^\s#]+)+\s*$")
_CLAUSE_SPLIT_RE = re.compile(r"([？！?!。；;｜|：:，,])")
_TRAILING_PUNCT_RE = re.compile(r"[，,、；;：:\s|｜/\\-]+$")
_NON_TENCENT_CHAR_RE = re.compile(r"[^℃\u4E00-\u9FA5A-Za-z0-9《》\"“”:：+?？%\s]+")
_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)

_CATEGORY_KEYWORDS: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
    (("财经", "商业", "赚钱", "美金", "美元", "变现", "融资", "营收", "利润", "经济", "股票", "投资", "金融", "创业", "一人公司", "月入", "增长"), ("财经商业", "商业", "财经")),
    (("ai", "大模型", "gpt", "deepseek", "llm", "agent", "人工智能", "智能体", "生成式"), ("AI影像", "人工智能", "软件应用", "计算机技术", "科技")),
    (("编程", "代码", "开发", "软件", "工具", "效率", "saas", "独立开发者", "app", "插件", "开源", "自动化"), ("软件应用", "计算机技术", "互联网", "科技")),
    (("手机", "电脑", "数码", "测评", "硬件", "相机", "芯片", "苹果", "华为"), ("数码", "科技")),
    (("职场", "工作", "面试", "晋升", "管理", "副业", "薪资", "成长", "老板"), ("职业职场", "职场")),
    (("科普", "科学", "物理", "生物", "宇宙", "原理"), ("科学科普", "科学")),
    (("历史", "人文", "文化", "读书", "哲学"), ("人文历史", "文化")),
    (("心理", "法律", "社会", "社科"), ("社科·法律·心理", "文化")),
    (("学习", "课程", "教程", "教学", "教育", "考试"), ("校园学习", "教育")),
    (("电影", "影视", "短剧", "解说", "影评"), ("影视杂谈", "影视")),
    (("游戏", "电竞", "steam", "黑神话"), ("单机游戏", "电子竞技", "游戏")),
    (("汽车", "新能源", "电车", "试驾"), ("新能源车", "汽车生活")),
    (("美食", "做饭", "探店", "吃播"), ("美食记录", "生活")),
    (("旅行", "旅游", "vlog", "出行"), ("出行", "生活")),
    (("日常", "生活", "家居", "房产"), ("家居房产", "日常", "生活")),
]


def mask_api_key(raw: str | None) -> str | None:
    """Return a safe masked preview of an API key (never exposing the full secret)."""
    s = str(raw or "").strip()
    if not s:
        return None
    if len(s) <= 8:
        return "****" + s[-2:] if len(s) >= 2 else "****"
    prefix = s[:3] if s.startswith("sk-") else s[:2]
    return f"{prefix}****{s[-4:]}"


def normalize_chat_completions_url(base_url: str | None) -> str:
    """Normalize an OpenAI-compatible base URL into a `/chat/completions` endpoint."""
    raw = str(base_url or "").strip() or DEFAULT_DEEPSEEK_BASE_URL
    parsed = urlsplit(raw)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("Base URL 必须以 http:// 或 https:// 开头且包含有效域名")
    path = parsed.path.rstrip("/")
    if path.endswith("/chat/completions"):
        final_path = path
    elif (
        path.endswith("/v1")
        or path.endswith("/v2")
        or path.endswith("/v3")
        or path.endswith("/v4")
        or path.endswith("/compatible-mode/v1")
    ):
        final_path = f"{path}/chat/completions"
    else:
        final_path = f"{path}/v1/chat/completions" if path else "/v1/chat/completions"
    return urlunsplit((parsed.scheme, parsed.netloc, final_path, "", ""))


def _dedupe_tags(tags: list[str] | None) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for raw in tags or []:
        t = str(raw or "").strip().lstrip("#").strip()
        if t and t.lower() not in seen:
            seen.add(t.lower())
            out.append(t)
    return out


def _clean_trailing_punct(text: str) -> str:
    return _TRAILING_PUNCT_RE.sub("", text.strip())


def _smart_trim_title(title: str, max_chars: int) -> str:
    clean = str(title or "").strip()
    if len(clean) <= max_chars:
        return clean
    # Step 1: Strip trailing #tags and decorative bracket prefixes
    candidate = _TRAILING_TAG_RE.sub("", clean).strip()
    if len(candidate) <= max_chars and len(candidate) >= 4:
        return _clean_trailing_punct(candidate)
    stripped = _DECORATIVE_PREFIX_RE.sub("", candidate).strip()
    if stripped and len(stripped) <= max_chars and len(stripped) >= 4:
        return _clean_trailing_punct(stripped)
    base = stripped or candidate

    # Step 2: Keep complete clauses separated by natural punctuation
    parts = _CLAUSE_SPLIT_RE.split(base)
    if len(parts) > 1:
        acc = ""
        for idx in range(0, len(parts), 2):
            seg = parts[idx]
            punct = parts[idx + 1] if idx + 1 < len(parts) else ""
            if not seg:
                continue
            with_punct = f"{acc}{seg}{punct}"
            without_punct = f"{acc}{seg}"
            if len(with_punct) <= max_chars:
                acc = with_punct
            elif len(without_punct) <= max_chars:
                acc = without_punct
                break
            else:
                break
        acc = _clean_trailing_punct(acc)
        if len(acc) >= min(6, max_chars):
            return acc

    # Step 3: Clean character slice without dangling punctuation
    trimmed = _clean_trailing_punct(base[:max_chars])
    return trimmed or base[:max_chars].strip()


def _smart_trim_text(text: str, max_chars: int) -> str:
    clean = str(text or "").strip()
    if max_chars <= 0:
        return ""
    if len(clean) <= max_chars:
        return clean
    window = clean[:max_chars]
    for sep in ("。", "！", "？", "!", "?", "\n", "；", ";", "，", ","):
        pos = window.rfind(sep)
        if pos >= max_chars * 0.55:
            return window[: pos + (1 if sep in "。！？!?" else 0)].strip()
    return _clean_trailing_punct(window)


def _clean_tencent_text(raw: str, *, min_chars: int = 6, max_chars: int = 16, fallback_desc: str = "") -> str:
    text = normalize_platform_title("tencent", raw)
    text = _TRAILING_TAG_RE.sub("", text).strip()
    text = _DECORATIVE_PREFIX_RE.sub("", text).strip()
    text = text.replace("，", " ").replace(",", " ").replace("、", " ")
    text = text.replace("！", " ").replace("!", " ").replace("。", " ")
    text = text.replace("｜", " ").replace("|", " ").replace("—", " ").replace("-", " ")
    text = _NON_TENCENT_CHAR_RE.sub("", text)
    text = re.sub(r"\s+", " ", text).strip()

    if len(text) > max_chars:
        # Prefer first complete clause within limit
        for sep in ("？", "?", "：", ":", " "):
            if sep in text:
                first = text.split(sep, 1)[0].strip()
                if min_chars <= len(first) <= max_chars:
                    text = first
                    break
        if len(text) > max_chars:
            text = text[:max_chars].strip()

    if len(text) < min_chars and fallback_desc:
        desc_clean = _NON_TENCENT_CHAR_RE.sub("", fallback_desc.replace("，", " ").replace(",", " "))
        desc_clean = re.sub(r"\s+", " ", desc_clean).strip()
        combined = f"{text} {desc_clean}".strip()
        if len(combined) >= min_chars:
            text = combined[:max_chars].strip()

    if not text:
        return ""
    if len(text) > max_chars:
        text = text[:max_chars].strip()
    # Strip trailing space if any
    text = text.strip()
    if len(text) >= min_chars and TENCENT_SHORT_TITLE_ALLOWED.fullmatch(text):
        try:
            res = sanitize_tencent_short_title(text)
            if res:
                return res
        except ValueError:
            pass
    return text


def _infer_category(categories: tuple[str, ...], title: str, description: str, tags: list[str]) -> str | None:
    if not categories:
        return None
    haystack = f"{title} {description} {' '.join(tags)}".lower()
    if not haystack.strip():
        return None
    best_cat: str | None = None
    best_score = 0
    for keywords, preferred_cats in _CATEGORY_KEYWORDS:
        score = sum(1 for kw in keywords if kw in haystack)
        if score <= 0:
            continue
        matched = next((c for c in preferred_cats if c in categories), None)
        if matched and score > best_score:
            best_score = score
            best_cat = matched
    return best_cat


def optimize_platform_rules(
    platform: str,
    *,
    content_type: str = "video",
    title: str = "",
    short_title: str = "",
    description: str = "",
    tags: list[str] | None = None,
    category: str = "",
) -> dict[str, Any]:
    """Deterministically normalize & trim fields to strictly satisfy PLATFORM_POLICIES."""
    key = platform.strip().lower()
    policy = get_platform_policy(key)
    changes: list[str] = []

    orig_title = str(title or "").strip()
    orig_short = str(short_title or "").strip()
    orig_desc = str(description or "").strip()
    orig_tags = _dedupe_tags(tags)
    orig_cat = str(category or "").strip()

    eff_title = normalize_platform_title(key, orig_title)
    eff_short = orig_short
    eff_desc = orig_desc
    eff_tags = list(orig_tags)
    eff_cat = orig_cat

    # 1. Title rules
    if key == "tencent":
        if eff_title:
            cleaned_t = _clean_tencent_text(
                eff_title,
                min_chars=policy.title_min_chars or 6,
                max_chars=policy.title_max_chars or 16,
                fallback_desc=eff_desc,
            )
            if cleaned_t and cleaned_t != eff_title:
                changes.append(f"视频号标题适配为 {len(cleaned_t)} 字合规文本")
                eff_title = cleaned_t
        if not eff_short and eff_title:
            gen_short = _clean_tencent_text(
                eff_title,
                min_chars=6,
                max_chars=16,
                fallback_desc=eff_desc,
            )
            if 6 <= len(gen_short) <= 16 and TENCENT_SHORT_TITLE_ALLOWED.fullmatch(gen_short):
                eff_short = gen_short
                changes.append(f"生成视频号短标题（{len(gen_short)} 字）")
        elif eff_short:
            cleaned_s = _clean_tencent_text(
                eff_short,
                min_chars=6,
                max_chars=16,
                fallback_desc=eff_title or eff_desc,
            )
            if cleaned_s != orig_short:
                eff_short = cleaned_s
                changes.append(f"清理视频号短标题至 {len(cleaned_s)} 字")
    else:
        if policy.title_max_chars is not None and len(eff_title) > policy.title_max_chars:
            trimmed = _smart_trim_title(eff_title, policy.title_max_chars)
            if trimmed != eff_title:
                changes.append(f"标题精简：{len(eff_title)} → {len(trimmed)} 字（上限 {policy.title_max_chars}）")
                eff_title = trimmed
        if policy.title_min_chars is not None and eff_title and len(eff_title) < policy.title_min_chars:
            snippet = _clean_trailing_punct(_URL_STRIP_RE.sub("", eff_desc).replace("\n", " "))
            if snippet:
                need = policy.title_min_chars - len(eff_title)
                padded = f"{eff_title} {snippet[: max(need + 2, 6)]}".strip()
                if policy.title_max_chars is not None:
                    padded = padded[: policy.title_max_chars].strip()
                if len(padded) >= policy.title_min_chars:
                    eff_title = padded
                    changes.append(f"补齐标题至 {len(padded)} 字（最低 {policy.title_min_chars}）")

    # 2. Description rules
    if policy.disallow_bare_urls_in_desc and _URL_STRIP_RE.search(eff_desc):
        cleaned_desc = re.sub(r"\s{2,}", " ", _URL_STRIP_RE.sub("", eff_desc)).strip()
        if cleaned_desc != eff_desc:
            eff_desc = cleaned_desc
            changes.append("移除简介中的裸外链网址")

    if policy.description_max_chars is not None and len(eff_desc) > policy.description_max_chars:
        trimmed_desc = _smart_trim_text(eff_desc, policy.description_max_chars)
        if trimmed_desc != eff_desc:
            changes.append(f"简介精简：{len(eff_desc)} → {len(trimmed_desc)} 字")
            eff_desc = trimmed_desc

    # 3. Tags rules
    if policy.tag_max_chars is not None:
        shortened_tags = [t[: policy.tag_max_chars] for t in eff_tags]
        if shortened_tags != eff_tags:
            eff_tags = _dedupe_tags(shortened_tags)
            changes.append(f"单标签截断至 {policy.tag_max_chars} 字内")

    if policy.tag_max_count is not None and len(eff_tags) > policy.tag_max_count:
        eff_tags = eff_tags[: policy.tag_max_count]
        changes.append(f"标签精简为前 {policy.tag_max_count} 个")

    # 4. X / Twitter combined 280-char limit
    if key == "x":
        def _calc_x_len(t_val: str, d_val: str, tags_val: list[str]) -> int:
            if d_val and t_val and t_val in d_val:
                body = d_val
            elif d_val and t_val:
                body = f"{t_val}\n\n{d_val}"
            else:
                body = d_val or t_val
            for tg in tags_val:
                tok = f"#{tg.lstrip('#')}"
                if tok != "#" and tok.lower() not in body.lower():
                    body = f"{body} {tok}".strip() if body else tok
            return len(body)

        while _calc_x_len(eff_title, eff_desc, eff_tags) > 280 and eff_tags:
            eff_tags.pop()
            changes.append("为满足 X 280 字符上限移除多余标签")
        x_len = _calc_x_len(eff_title, eff_desc, eff_tags)
        if x_len > 280 and eff_desc:
            overflow = x_len - 280
            eff_desc = _smart_trim_text(eff_desc, max(0, len(eff_desc) - overflow - 2))
            changes.append("精简 X 简介以控制在 280 字符内")
        x_len = _calc_x_len(eff_title, eff_desc, eff_tags)
        if x_len > 280 and eff_title:
            eff_title = _smart_trim_title(eff_title, max(10, len(eff_title) - (x_len - 280) - 2))
            changes.append("精简 X 标题以控制在 280 字符内")

    # 5. Category inference / validation for platforms with category lists
    if policy.categories:
        if eff_cat and eff_cat not in policy.categories:
            inferred = _infer_category(policy.categories, eff_cat, eff_desc, eff_tags)
            if inferred:
                eff_cat = inferred
                changes.append(f"分类校准为「{inferred}」")
        elif not eff_cat:
            inferred = _infer_category(policy.categories, eff_title, eff_desc, eff_tags)
            if inferred:
                eff_cat = inferred
                changes.append(f"推荐分区「{inferred}」")

    result: dict[str, Any] = {
        "title": eff_title if eff_title != orig_title else None,
        "short_title": (eff_short if key == "tencent" and eff_short and eff_short != orig_short else None),
        "description": eff_desc if eff_desc != orig_desc else None,
        "tags": eff_tags if eff_tags != orig_tags else None,
        "category": (eff_cat if policy.categories and eff_cat and eff_cat != orig_cat else None),
        "changes": changes,
        "reason": "规则引擎按平台限制自动精简合规" if changes else "当前内容已符合该平台规范",
    }
    return result


def test_openai_compatible_provider(
    *,
    base_url: str,
    api_key: str,
    model: str,
) -> dict[str, Any]:
    """Send a minimal chat/completions ping to verify base_url, api_key, and model."""
    clean_key = str(api_key or "").strip()
    if not clean_key:
        return {"ok": False, "message": "请先填写 API Key", "latency_ms": None, "model": model}
    clean_model = str(model or "").strip() or DEFAULT_DEEPSEEK_MODEL
    try:
        endpoint = normalize_chat_completions_url(base_url)
    except ValueError as exc:
        return {"ok": False, "message": str(exc), "latency_ms": None, "model": clean_model}

    started = time.perf_counter()
    try:
        with httpx.Client(timeout=15.0) as client:
            resp = client.post(
                endpoint,
                headers={
                    "Authorization": f"Bearer {clean_key}",
                    "Content-Type": "application/json",
                },
                json={
                    **_model_params(endpoint, clean_model),
                    "messages": [{"role": "user", "content": "hi"}],
                    "max_tokens": 4,
                    "temperature": 0,
                },
            )
        latency_ms = int((time.perf_counter() - started) * 1000)
        if resp.status_code >= 400:
            err_msg = ""
            try:
                body = resp.json()
                err_msg = str(body.get("error", {}).get("message") or body.get("message") or body)
            except Exception:
                err_msg = resp.text[:300]
            err_msg = redact_secrets(err_msg.replace(clean_key, "***"))
            return {
                "ok": False,
                "message": f"接口返回 HTTP {resp.status_code}：{err_msg[:200]}",
                "latency_ms": latency_ms,
                "model": clean_model,
            }
        data = resp.json()
        returned_model = str(data.get("model") or clean_model)
        return {
            "ok": True,
            "message": f"连接成功（{latency_ms} ms · 模型 {returned_model}）",
            "latency_ms": latency_ms,
            "model": returned_model,
        }
    except Exception as exc:
        latency_ms = int((time.perf_counter() - started) * 1000)
        safe_err = redact_secrets(str(exc).replace(clean_key, "***"))
        return {
            "ok": False,
            "message": f"连接失败：{safe_err[:240]}",
            "latency_ms": latency_ms,
            "model": clean_model,
        }


def _extract_json_object(raw_text: str) -> dict[str, Any]:
    text = str(raw_text or "").strip()
    if text.startswith("```"):
        text = _JSON_FENCE_RE.sub("", text).strip()
    start = text.find("{")
    end = text.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("模型未返回有效的 JSON 对象")
    parsed = json.loads(text[start : end + 1])
    if not isinstance(parsed, dict):
        raise ValueError("模型返回格式不是 JSON 对象")
    return parsed


def _build_optimization_prompt(
    *,
    content_type: str,
    title: str,
    short_title: str,
    description: str,
    tags: list[str],
    category: str,
    platforms: list[str],
    polish_common: bool,
) -> str:
    spec_lines: list[str] = []
    for plat_key in platforms:
        p = get_platform_policy(plat_key)
        parts: list[str] = [f"{p.label} ({p.key}):"]
        if p.title_min_chars is not None and p.title_max_chars is not None:
            parts.append(f"标题严格 {p.title_min_chars}~{p.title_max_chars} 字符")
        elif p.title_max_chars is not None:
            parts.append(f"标题严格 ≤ {p.title_max_chars} 字符")
        elif p.title_min_chars is not None:
            parts.append(f"标题至少 {p.title_min_chars} 字符")
        if p.key == "tencent":
            parts.append("短标题 short_title 严格 6~16 字符，禁止逗号/感叹号/特殊符号，仅允许中英文数字《》“”:：+?？%空格")
        if p.description_max_chars is not None:
            parts.append(f"简介 ≤ {p.description_max_chars} 字符")
        if p.disallow_bare_urls_in_desc:
            parts.append("简介禁止出现裸链接网址")
        if p.tag_max_count is not None:
            parts.append(f"标签 ≤ {p.tag_max_count} 个")
        if p.tag_max_chars is not None:
            parts.append(f"单标签 ≤ {p.tag_max_chars} 字符")
        if p.key == "x":
            parts.append("标题+简介+#标签 合成正文总长 ≤ 280 字符")
        if p.categories:
            parts.append(f"category 必须从以下列表选1个：{', '.join(p.categories)}")
        spec_lines.append("- " + "；".join(parts))

    content_desc = {
        "video": "视频",
        "image_note": "图文",
        "article": "文章",
        "audio": "音频",
    }.get(content_type, content_type)

    return (
        f"你是资深新媒体矩阵运营专家。请针对以下{content_desc}稿件，在不编造事实的前提下，"
        "保留核心数字、价值点与吸引力，按各平台字数和字段规范进行智能精简与优化。\n\n"
        f"【原始通用内容】\n"
        f"- 标题: {title or '（空）'}\n"
        f"- 视频号短标题: {short_title or '（空）'}\n"
        f"- 简介: {description[:600] or '（空）'}\n"
        f"- 标签: {', '.join(tags) if tags else '（空）'}\n"
        f"- 分类: {category or '（空）'}\n\n"
        f"【目标平台硬约束】\n"
        + ("\n".join(spec_lines) if spec_lines else "- 通用中文短视频/图文平台")
        + "\n\n"
        "【输出要求】\n"
        "仅输出一个合法 JSON 对象（不要输出任何解释文字或 Markdown 代码块）：\n"
        "{\n"
        + (
            '  "common": {"title": "优化后通用标题(更抓人但不标题党)", "description": "更清晰的通用简介", "tags": ["标签1", "标签2"], "reason": "一句话说明"},\n'
            if polish_common
            else '  "common": null,\n'
        )
        + '  "by_platform": {\n'
        '    "<platform_key>": {\n'
        '      "title": "符合该平台上限且语义完整的标题(无需改动可填null)",\n'
        '      "short_title": "仅 tencent 需要填 6~16 字短标题，其他平台填 null",\n'
        '      "description": "符合该平台限制的简介(无需改动可填null)",\n'
        '      "tags": ["精简后的标签列表(无需改动可填null)"],\n'
        '      "category": "仅 bilibili/zhihu/dayu 从允许列表中选填，其他平台填 null",\n'
        '      "reason": "简短说明优化点"\n'
        "    }\n"
        "  }\n"
        "}\n"
        "注意：必须准确计算中文字符数，宁可短 1~2 个字也绝不超出上限！"
    )


def optimize_publish_with_ai(
    *,
    base_url: str,
    api_key: str,
    model: str,
    content_type: str = "video",
    title: str = "",
    short_title: str = "",
    description: str = "",
    tags: list[str] | None = None,
    category: str = "",
    platforms: list[str] | None = None,
    polish_common: bool = True,
) -> dict[str, Any]:
    """Call OpenAI-compatible chat/completions and post-validate every field against policy."""
    clean_key = str(api_key or "").strip()
    if not clean_key:
        raise ValueError("未配置 API Key")
    clean_model = str(model or "").strip() or DEFAULT_DEEPSEEK_MODEL
    endpoint = normalize_chat_completions_url(base_url)

    uniq_platforms: list[str] = []
    seen_p: set[str] = set()
    for p in platforms or []:
        pk = str(p or "").strip().lower()
        if pk and pk not in seen_p:
            seen_p.add(pk)
            uniq_platforms.append(pk)

    orig_tags = _dedupe_tags(tags)
    prompt = _build_optimization_prompt(
        content_type=content_type,
        title=title.strip(),
        short_title=short_title.strip(),
        description=description.strip(),
        tags=orig_tags,
        category=category.strip(),
        platforms=uniq_platforms,
        polish_common=polish_common,
    )

    with httpx.Client(timeout=35.0) as client:
        resp = client.post(
            endpoint,
            headers={
                "Authorization": f"Bearer {clean_key}",
                "Content-Type": "application/json",
            },
            json={
                **_model_params(endpoint, clean_model),
                "messages": [
                    {
                        "role": "system",
                        "content": "你是一个严格遵守字符数限制和 JSON 格式输出的中文内容优化助手。",
                    },
                    {"role": "user", "content": prompt},
                ],
                "temperature": 0.4,
            },
        )
    if resp.status_code >= 400:
        err_msg = resp.text[:300]
        try:
            err_body = resp.json()
            err_msg = str(err_body.get("error", {}).get("message") or err_msg)
        except Exception:
            pass
        raise RuntimeError(f"HTTP {resp.status_code}: {redact_secrets(err_msg.replace(clean_key, '***'))[:180]}")

    payload = resp.json()
    choices = payload.get("choices") or []
    if not choices:
        raise ValueError("模型未返回任何候选内容")
    content = str(choices[0].get("message", {}).get("content") or "")
    parsed = _extract_json_object(content)

    # Parse optional common polish
    common_out: dict[str, Any] | None = None
    raw_common = parsed.get("common")
    if polish_common and isinstance(raw_common, dict):
        c_title = str(raw_common.get("title")).strip() if isinstance(raw_common.get("title"), str) and str(raw_common.get("title")).strip() else None
        c_desc = str(raw_common.get("description")).strip() if isinstance(raw_common.get("description"), str) and str(raw_common.get("description")).strip() else None
        c_tags_raw = raw_common.get("tags")
        c_tags = _dedupe_tags(c_tags_raw) if isinstance(c_tags_raw, list) else None
        c_changes: list[str] = []
        if c_title and c_title != title.strip():
            c_changes.append("润色通用标题")
        else:
            c_title = None
        if c_desc and c_desc != description.strip():
            c_changes.append("润色通用简介")
        else:
            c_desc = None
        if c_tags and c_tags != orig_tags:
            c_changes.append("优化通用标签")
        else:
            c_tags = None
        if c_changes:
            common_out = {
                "title": c_title,
                "short_title": None,
                "description": c_desc,
                "tags": c_tags,
                "category": None,
                "reason": str(raw_common.get("reason") or "AI 已优化通用表达"),
                "changes": c_changes,
            }

    # Parse & hard-validate each platform suggestion
    raw_by_platform = parsed.get("by_platform") if isinstance(parsed.get("by_platform"), dict) else {}
    by_platform_out: dict[str, dict[str, Any]] = {}
    for pk in uniq_platforms:
        ai_entry = raw_by_platform.get(pk) if isinstance(raw_by_platform.get(pk), dict) else {}
        cand_title = (
            str(ai_entry["title"]).strip()
            if isinstance(ai_entry.get("title"), str) and str(ai_entry["title"]).strip()
            else (common_out["title"] if common_out and common_out.get("title") else title.strip())
        )
        cand_short = (
            str(ai_entry["short_title"]).strip()
            if isinstance(ai_entry.get("short_title"), str) and str(ai_entry["short_title"]).strip()
            else short_title.strip()
        )
        cand_desc = (
            str(ai_entry["description"]).strip()
            if isinstance(ai_entry.get("description"), str) and str(ai_entry["description"]).strip()
            else (common_out["description"] if common_out and common_out.get("description") else description.strip())
        )
        cand_tags = (
            _dedupe_tags(ai_entry["tags"])
            if isinstance(ai_entry.get("tags"), list) and len(ai_entry["tags"]) > 0
            else (common_out["tags"] if common_out and common_out.get("tags") else orig_tags)
        )
        cand_cat = (
            str(ai_entry["category"]).strip()
            if isinstance(ai_entry.get("category"), str) and str(ai_entry["category"]).strip()
            else category.strip()
        )

        # Mandatory policy guard on AI output
        guarded = optimize_platform_rules(
            pk,
            content_type=content_type,
            title=cand_title,
            short_title=cand_short,
            description=cand_desc,
            tags=cand_tags,
            category=cand_cat,
        )
        final_title = guarded["title"] if guarded["title"] is not None else cand_title
        final_short = guarded["short_title"] if guarded["short_title"] is not None else cand_short
        final_desc = guarded["description"] if guarded["description"] is not None else cand_desc
        final_tags = guarded["tags"] if guarded["tags"] is not None else cand_tags
        final_cat = guarded["category"] if guarded["category"] is not None else cand_cat

        policy = get_platform_policy(pk)
        changes: list[str] = []
        if final_title and final_title != title.strip():
            changes.append(f"AI 适配标题（{len(final_title)} 字）")
        if pk == "tencent" and final_short and final_short != short_title.strip():
            changes.append(f"AI 生成短标题（{len(final_short)} 字）")
        if final_desc and final_desc != description.strip():
            changes.append("AI 优化简介")
        if final_tags and final_tags != orig_tags:
            changes.append(f"AI 精简标签（{len(final_tags)} 个）")
        if policy.categories and final_cat and final_cat != category.strip():
            changes.append(f"推荐分区「{final_cat}」")
        if guarded["changes"]:
            changes.extend(guarded["changes"])

        by_platform_out[pk] = {
            "title": final_title if final_title and final_title != title.strip() else None,
            "short_title": final_short if pk == "tencent" and final_short and final_short != short_title.strip() else None,
            "description": final_desc if final_desc and final_desc != description.strip() else None,
            "tags": final_tags if final_tags and final_tags != orig_tags else None,
            "category": final_cat if policy.categories and final_cat and final_cat != category.strip() else None,
            "reason": str(ai_entry.get("reason") or ("AI 已按平台规则优化" if changes else "当前已符合规范")),
            "changes": changes,
        }

    return {
        "common": common_out,
        "by_platform": by_platform_out,
        "model": str(payload.get("model") or clean_model),
    }
