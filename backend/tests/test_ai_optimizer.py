"""Tests for OpenAI-compatible AI provider secret storage and dual-engine publish optimizer."""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sadou.ai_optimizer import (
    DEFAULT_DEEPSEEK_BASE_URL,
    mask_api_key,
    normalize_chat_completions_url,
    optimize_platform_rules,
)
from sadou.config import Settings
from sadou.db import Database
from sadou.policies import validate_publish_payload
from sadou.service import ControlPlaneService


def _make_service(tmp_path: Path) -> ControlPlaneService:
    settings = Settings(home_dir=tmp_path)
    db = Database(settings.db_path)
    db.init_schema()
    return ControlPlaneService(db, settings.profiles_dir)


def test_normalize_chat_completions_url() -> None:
    assert normalize_chat_completions_url("") == f"{DEFAULT_DEEPSEEK_BASE_URL}/chat/completions"
    assert (
        normalize_chat_completions_url("https://api.deepseek.com")
        == "https://api.deepseek.com/v1/chat/completions"
    )
    assert (
        normalize_chat_completions_url("https://api.deepseek.com/v1/")
        == "https://api.deepseek.com/v1/chat/completions"
    )
    assert (
        normalize_chat_completions_url("https://dashscope.aliyuncs.com/compatible-mode/v1")
        == "https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions"
    )
    assert (
        normalize_chat_completions_url("https://proxy.example.com/v1/chat/completions")
        == "https://proxy.example.com/v1/chat/completions"
    )
    with pytest.raises(ValueError):
        normalize_chat_completions_url("ftp://example.com/v1")
    with pytest.raises(ValueError):
        normalize_chat_completions_url("not-a-url")


def test_mask_api_key() -> None:
    assert mask_api_key("") is None
    assert mask_api_key(None) is None
    assert mask_api_key("sk-1234567890abcdef") == "sk-****cdef"
    assert mask_api_key("abcd1234") == "****34"


def test_ai_provider_secret_storage_and_lifecycle(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    created = svc.upsert_ai_provider(
        name="DeepSeek",
        kind="openai_compatible",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-chat",
        api_key="sk-secretkey9988",
        enabled=True,
    )
    pid = created["id"]
    assert created["has_api_key"] is True
    assert created["api_key_masked"] == "sk-****9988"
    assert "api_key" not in created
    assert "sk-secretkey9988" not in json.dumps(created)

    secrets_path = tmp_path / "ai_secrets.json"
    assert secrets_path.is_file()
    if os.name != "nt":
        mode = stat.S_IMODE(secrets_path.stat().st_mode)
        assert mode == 0o600

    # Updating name without sending api_key preserves saved secret
    updated = svc.upsert_ai_provider(
        provider_id=pid,
        name="DeepSeek V3",
        kind="openai_compatible",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-chat",
        enabled=True,
    )
    assert updated["has_api_key"] is True
    assert updated["api_key_masked"] == "sk-****9988"

    # Clearing api_key removes secret
    cleared = svc.upsert_ai_provider(
        provider_id=pid,
        name="DeepSeek V3",
        kind="openai_compatible",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-chat",
        clear_api_key=True,
        enabled=True,
    )
    assert cleared["has_api_key"] is False
    assert cleared["api_key_masked"] is None

    # Save again then delete provider removes secret too
    svc.upsert_ai_provider(
        provider_id=pid,
        name="DeepSeek V3",
        kind="openai_compatible",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-chat",
        api_key="sk-another1122",
        enabled=True,
    )
    svc.delete_ai_provider(pid)
    assert svc.list_ai_providers() == []
    assert json.loads(secrets_path.read_text(encoding="utf-8")) == {}


def test_rule_optimizer_satisfies_platform_policies() -> None:
    long_title = "【深度干货】独立开发者怎么靠一个小工具做到月入10万美金？拆解3个真实增长飞轮与避坑指南 #AI创业"
    long_tags = ["AI创业", "独立开发者", "商业拆解", "效率工具", "一人公司", "副业变现", "出海增长"]
    desc_with_url = "这期拆解 3 个真实案例，参考资料见 https://example.com/report 以及完整表格 www.demo.cn 欢迎收藏。"

    for plat in ("douyin", "tencent", "toutiao", "baijiahao", "bilibili", "youtube", "x"):
        opt = optimize_platform_rules(
            plat,
            content_type="video",
            title=long_title,
            description=desc_with_url,
            tags=long_tags,
            category="",
        )
        eff_title = opt["title"] if opt["title"] is not None else long_title
        eff_short = opt["short_title"]
        eff_desc = opt["description"] if opt["description"] is not None else desc_with_url
        eff_tags = opt["tags"] if opt["tags"] is not None else long_tags

        check = validate_publish_payload(
            plat,
            content_type="video",
            video_path="/tmp/fake.mp4",
            title=eff_title,
            short_title=eff_short,
            description=eff_desc,
            tags=eff_tags,
            dry_run=True,
            check_file_exists=False,
        )
        assert check["errors"] == [], f"{plat} failed validation: {check['errors']}"
        if plat == "youtube":
            assert "https://" not in eff_desc
            assert "www." not in eff_desc
        if plat == "bilibili":
            assert opt["category"] == "财经商业"


def test_ai_optimize_with_guard_and_fallback(tmp_path: Path) -> None:
    svc = _make_service(tmp_path)
    # Without provider configured, auto falls back to rule engine
    rule_res = svc.optimize_publish_content(
        content_type="video",
        scope="all",
        mode="auto",
        title="独立开发者怎么靠一个小工具做到月入10万美金？拆解3个真实增长飞轮",
        description="真实案例复盘",
        tags=["AI", "独立开发者", "商业", "工具", "增长", "创业"],
        platforms=["douyin", "tencent"],
    )
    assert rule_res["used_engine"] == "rule"
    assert rule_res["fallback_reason"] is not None
    assert "douyin" in rule_res["by_platform"]
    assert "tencent" in rule_res["by_platform"]

    # Configure DeepSeek provider
    svc.upsert_ai_provider(
        name="DeepSeek",
        kind="openai_compatible",
        base_url="https://api.deepseek.com/v1",
        model="deepseek-chat",
        api_key="sk-testmock1234",
        enabled=True,
    )

    # Mock LLM returning a slightly too-long tencent short_title & disallowed symbol
    mock_resp = MagicMock()
    mock_resp.status_code = 200
    mock_resp.json.return_value = {
        "model": "deepseek-chat",
        "choices": [
            {
                "message": {
                    "content": json.dumps(
                        {
                            "common": {
                                "title": "独立开发者如何靠细分工具月入10万美金？",
                                "description": "拆解 3 个海外一人公司真实增长案例。",
                                "tags": ["独立开发者", "AI工具", "一人公司"],
                                "reason": "压缩冗词，保留核心数字",
                            },
                            "by_platform": {
                                "tencent": {
                                    "title": "小工具月入10万美金，3个增长飞轮！",
                                    "short_title": "这个小工具居然月入10万美金，太牛了！",
                                    "reason": "适配视频号口吻",
                                },
                                "bilibili": {
                                    "title": "【商业拆解】独立开发者如何靠细分工具月入10万美金？",
                                    "category": "不存在的分区",
                                    "reason": "适配B站长标题",
                                },
                            },
                        },
                        ensure_ascii=False,
                    )
                }
            }
        ],
    }

    with patch("sadou.ai_optimizer.httpx.Client") as mock_client_cls:
        mock_client = mock_client_cls.return_value.__enter__.return_value
        mock_client.post.return_value = mock_resp
        ai_res = svc.optimize_publish_content(
            content_type="video",
            scope="all",
            mode="auto",
            title="原始超长标题" * 6,
            description="原始简介",
            tags=["AI", "工具"],
            platforms=["tencent", "bilibili"],
        )

    assert ai_res["used_engine"] == "ai"
    assert ai_res["model"] == "deepseek-chat"
    assert ai_res["common"] is not None
    # Hard guard trimmed tencent title & short_title and repaired bilibili category
    tc = ai_res["by_platform"]["tencent"]
    assert tc["title"] is not None and 6 <= len(tc["title"]) <= 16
    assert tc["short_title"] is not None and 6 <= len(tc["short_title"]) <= 16
    bl = ai_res["by_platform"]["bilibili"]
    assert bl["category"] != "不存在的分区"

    # When remote API raises, auto falls back to rule engine cleanly
    with patch("sadou.ai_optimizer.httpx.Client") as mock_client_cls:
        mock_client = mock_client_cls.return_value.__enter__.return_value
        mock_client.post.side_effect = RuntimeError("network down")
        fb_res = svc.optimize_publish_content(
            content_type="video",
            scope="all",
            mode="auto",
            title="独立开发者怎么靠一个小工具做到月入10万美金？拆解3个真实增长飞轮",
            description="真实案例复盘",
            tags=["AI", "独立开发者"],
            platforms=["douyin"],
        )
    assert fb_res["used_engine"] == "rule"
    assert "network down" in (fb_res["fallback_reason"] or "")


def test_deepseek_requests_replace_retired_model_and_turn_thinking_off() -> None:
    from sadou.ai_optimizer import _model_params

    deepseek = "https://api.deepseek.com/v1/chat/completions"
    off = {"type": "disabled"}
    assert _model_params(deepseek, "deepseek-chat") == {"model": "deepseek-flash", "thinking": off}
    assert _model_params(deepseek, "deepseek-v4-pro") == {"model": "deepseek-v4-pro", "thinking": off}
    # Other services keep exactly what the user typed.
    other = "https://proxy.example.com/v1/chat/completions"
    assert _model_params(other, "deepseek-chat") == {"model": "deepseek-chat"}
