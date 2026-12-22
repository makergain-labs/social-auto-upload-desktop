from __future__ import annotations

import importlib
import json
import os
import stat
import sys
from pathlib import Path

import pytest

from sau_desktop.policies import get_platform_policy, validate_publish_payload
from sau_desktop.protocol import RunnerRequest
from sau_desktop.sau_runner import _classify_upstream_error, execute_request
from sau_desktop.upstream_bridge import (
    ENGINE_SUPPORTED_PLATFORMS,
    VENDORED_SAU_DIR,
    account_credential_path,
    build_upstream_command,
    extract_work_url,
    resolve_bilibili_tid,
)


def _load_vendored_sau_cli(monkeypatch: pytest.MonkeyPatch, tmp_path: Path):
    data_dir = tmp_path / "engine-runtime"
    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(data_dir))
    monkeypatch.setenv("SAU_CHROME_EXECUTABLE", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    monkeypatch.setenv("SAU_PROXY_URL", "http://127.0.0.1:7890")
    monkeypatch.setenv("SAU_STORAGE_STATE", str(tmp_path / "prof" / "storage_state.json"))
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    for mod_name in list(sys.modules):
        if mod_name == "conf":
            importlib.reload(sys.modules[mod_name])
    if "conf" not in sys.modules:
        importlib.import_module("conf")
    import sau_cli

    return sau_cli, importlib.import_module("conf")


def test_vendored_conf_and_account_override_and_stealth_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sau_cli, conf_mod = _load_vendored_sau_cli(monkeypatch, tmp_path)
    assert conf_mod.BASE_DIR == (tmp_path / "engine-runtime").resolve()
    assert conf_mod.LOCAL_CHROME_PATH == "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    assert conf_mod.YT_PROXY == "http://127.0.0.1:7890"

    from sau_commands.arguments import resolve_account_file

    resolved = resolve_account_file("douyin", "ignored_name")
    assert resolved == tmp_path / "prof" / "storage_state.json"
    assert resolved.parent.is_dir()

    stealth_file = VENDORED_SAU_DIR / "utils" / "stealth.min.js"
    assert stealth_file.is_file()
    base_social = (VENDORED_SAU_DIR / "utils" / "base_social_media.py").read_text(encoding="utf-8")
    assert 'Path(__file__).resolve().with_name("stealth.min.js")' in base_social
    assert set(sau_cli.PLATFORMS.keys()) - {"article"} == set(ENGINE_SUPPORTED_PLATFORMS)


def test_all_21_platforms_commands_parse_with_real_upstream_argparse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sau_cli, _ = _load_vendored_sau_cli(monkeypatch, tmp_path)
    parser = sau_cli.build_parser()
    assert len(ENGINE_SUPPORTED_PLATFORMS) == 21

    profile = tmp_path / "prof"
    profile.mkdir()
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"mp4")
    img1 = tmp_path / "img1.png"
    img1.write_bytes(b"png")
    img2 = tmp_path / "img2.png"
    img2.write_bytes(b"png")
    cover_land = tmp_path / "cover_4_3.jpg"
    cover_land.write_bytes(b"jpg")
    cover_port = tmp_path / "cover_3_4.jpg"
    cover_port.write_bytes(b"jpg")
    result_file = tmp_path / "saved_result.json"
    result_file.write_text(json.dumps({"content_id": "12345"}), encoding="utf-8")

    future_iso = "2030-05-01T10:00:00+00:00"

    for platform in sorted(ENGINE_SUPPORTED_PLATFORMS):
        policy = get_platform_policy(platform)

        # login & check
        for action in ("login_account", "check_account"):
            req = RunnerRequest(
                action=action,  # type: ignore[arg-type]
                platform=platform,
                account_id="acc_test",
                profile_dir=str(profile),
                proxy_url="http://127.0.0.1:7890",
            )
            cmd, env = build_upstream_command(req, work_dir=tmp_path / "work", sau_bin=["sau"])
            parsed = parser.parse_args(cmd[1:])
            assert parsed.platform == platform
            assert env["SAU_STORAGE_STATE"] == str(account_credential_path(platform, profile.resolve()))

        if "video" in policy.supported_content_types:
            req_v = RunnerRequest(
                action="publish_video",
                content_type="video",
                platform=platform,
                account_id="acc_test",
                profile_dir=str(profile),
                video_path=str(video),
                cover_path=str(cover_land),
                cover_landscape_path=str(cover_land),
                cover_portrait_path=str(cover_port),
                title="合同测试标题足够长",
                short_title="短标题测试六字" if platform == "tencent" else None,
                description="合同测试简介",
                category="科技",
                tags=["科技", "测试"],
                ai_declaration=True,
                save_draft=policy.supports_draft,
                publish_mode="scheduled" if policy.supports_platform_schedule else "automatic",
                schedule_strategy="platform" if policy.supports_platform_schedule else "local",
                scheduled_at=future_iso if policy.supports_platform_schedule else None,
                proxy_url="http://127.0.0.1:7890",
            )
            cmd, _ = build_upstream_command(req_v, work_dir=tmp_path / "work", sau_bin=["sau"])
            parsed = parser.parse_args(cmd[1:])
            assert parsed.platform == platform
            assert parsed.action == "upload-video"
            if platform == "bilibili":
                assert parsed.tid == resolve_bilibili_tid("科技")
            if platform in {"douyin", "tencent"}:
                assert str(parsed.thumbnail_landscape) == str(cover_land)
                assert str(parsed.thumbnail_portrait) == str(cover_port)

        if "image_note" in policy.supported_content_types:
            sched_note_platforms = {"douyin", "kuaishou", "xiaohongshu", "facebook-page", "tiktok"}
            req_n = RunnerRequest(
                action="publish_note",
                content_type="image_note",
                platform=platform,
                account_id="acc_test",
                profile_dir=str(profile),
                media_paths=[str(img1), str(img2)],
                title="图文测试标题",
                description="图文正文内容",
                tags=["图文", "测试"],
                publish_mode="scheduled" if platform in sched_note_platforms else "automatic",
                schedule_strategy="platform" if platform in sched_note_platforms else "local",
                scheduled_at=future_iso if platform in sched_note_platforms else None,
                proxy_url="http://127.0.0.1:7890",
            )
            cmd, _ = build_upstream_command(req_n, work_dir=tmp_path / "work", sau_bin=["sau"])
            parsed = parser.parse_args(cmd[1:])
            assert parsed.platform == platform
            assert parsed.action == "upload-note"

        if "article" in policy.supported_content_types:
            req_a = RunnerRequest(
                action="publish_article",
                content_type="article",
                platform=platform,
                account_id="acc_test",
                profile_dir=str(profile),
                content_body="# 标题\n\n正文内容",
                article_theme="modern",
                title="文章测试标题足够长",
                author="作者名",
                digest="摘要内容",
                cover_path=str(cover_land),
                cover_index=1,
                ai_declaration=True,
                save_draft=policy.supports_draft,
            )
            cmd, _ = build_upstream_command(req_a, work_dir=tmp_path / f"work_{platform}", sau_bin=["sau"])
            parsed = parser.parse_args(cmd[1:])
            assert parsed.platform == platform
            assert parsed.action == "upload-article"

        if policy.supports_verify:
            req_ver = RunnerRequest(
                action="verify_work",
                platform=platform,
                account_id="acc_test",
                profile_dir=str(profile),
                work_id="12345",
                work_url="https://example.com/post/12345",
                description="核验正文",
                channel_name="owner123",
                expected_platform_uid="fbpage:123456" if platform == "facebook-page" else None,
                result_json_path=str(result_file),
            )
            cmd, _ = build_upstream_command(req_ver, work_dir=tmp_path / "work", sau_bin=["sau"])
            parsed = parser.parse_args(cmd[1:])
            assert parsed.platform == platform
            assert parsed.action == "verify"

        if policy.supports_delete:
            req_del = RunnerRequest(
                action="delete_work",
                platform=platform,
                account_id="acc_test",
                profile_dir=str(profile),
                work_id="12345",
                work_url="https://example.com/post/12345",
                description="删除正文",
                channel_name="owner123",
                expected_platform_uid="fbpage:123456" if platform == "facebook-page" else None,
                permanent=(platform == "facebook"),
            )
            cmd, _ = build_upstream_command(req_del, work_dir=tmp_path / "work", sau_bin=["sau"])
            parsed = parser.parse_args(cmd[1:])
            assert parsed.platform == platform
            assert parsed.action == "delete"


def test_preflight_failure_never_emits_commit_point(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    mock_sau = tmp_path / "fail_before_publish.py"
    mock_sau.write_text(
        "import sys\nprint('Douyin cookie is missing or expired', flush=True)\nsys.exit(1)\n",
        encoding="utf-8",
    )
    mock_sau.chmod(mock_sau.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("SAU_UPSTREAM_BIN", str(mock_sau))

    prof = tmp_path / "prof"
    prof.mkdir()
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"mp4")

    rc = execute_request(
        RunnerRequest(
            action="publish_video",
            content_type="video",
            platform="douyin",
            account_id="acc_dy",
            profile_dir=str(prof),
            chrome_executable="/usr/bin/true",
            video_path=str(video),
            title="未登录失败测试",
            dry_run=False,
        )
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert '"event": "commit_point"' not in out
    assert '"code": "auth_required"' in out


def test_structured_commit_point_event_forwarded_and_error_classified(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    mock_sau = tmp_path / "emit_commit_then_fail.py"
    mock_sau.write_text(
        "import sys\n"
        "print('@@SAU_EVENT@@ {\"event\":\"commit_point\",\"message\":\"点击发布\"}', flush=True)\n"
        "print('Timeout waiting for response', flush=True)\n"
        "sys.exit(1)\n",
        encoding="utf-8",
    )
    mock_sau.chmod(mock_sau.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("SAU_UPSTREAM_BIN", str(mock_sau))

    prof = tmp_path / "prof"
    prof.mkdir()
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"mp4")

    rc = execute_request(
        RunnerRequest(
            action="publish_video",
            content_type="video",
            platform="douyin",
            account_id="acc_dy",
            profile_dir=str(prof),
            chrome_executable="/usr/bin/true",
            video_path=str(video),
            title="提交后超时测试",
            dry_run=False,
        )
    )
    assert rc == 1
    out = capsys.readouterr().out
    assert '"event": "commit_point"' in out
    assert '"code": "network"' in out


def test_all_21_platforms_enabled_for_live_publish_and_manifest() -> None:
    manifest_path = Path(__file__).resolve().parents[2] / "engine-manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert len(ENGINE_SUPPORTED_PLATFORMS) == 21
    for platform in sorted(ENGINE_SUPPORTED_PLATFORMS):
        assert manifest["platforms"][platform]["supported_in_v01"] is True
        res_live = validate_publish_payload(
            platform,
            content_type="video",
            video_path="/tmp/v.mp4",
            title="测试标题",
            dry_run=False,
        )
        assert not any("暂未接入真实发布引擎" in e for e in res_live["errors"])


def test_extract_work_url_skips_editor_and_login_pages() -> None:
    lines = [
        "navigating https://creator.douyin.com/creator-micro/content/upload",
        "redirect https://creator.douyin.com/login",
        "published https://www.douyin.com/video/7400000000000000001",
    ]
    assert extract_work_url(lines) == "https://www.douyin.com/video/7400000000000000001"
    only_editor = ["opened https://member.bilibili.com/platform/upload/video/frame"]
    assert extract_work_url(only_editor) is None


def test_classify_upstream_error_categories() -> None:
    assert _classify_upstream_error(["ModuleNotFoundError: No module named 'loguru'"], 1)[0] == "engine_bug"
    assert _classify_upstream_error(["unrecognized arguments: --foo"], 2)[0] == "user_input"
    assert _classify_upstream_error(["检测到滑块验证码 captcha"], 1)[0] == "platform_risk"
    assert _classify_upstream_error(["Douyin cookie is missing or expired"], 1)[0] == "auth_required"
    assert _classify_upstream_error(["ProxyError: ERR_CONNECTION_RESET"], 1)[0] == "network"


def test_storage_summary_exposes_bundled_runtime_mcp_config_without_uv(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient

    from sau_desktop.app import create_app
    from sau_desktop.config import Settings
    from sau_desktop.security import generate_token

    settings = Settings(home_dir=tmp_path / "sau", port=17891)
    token = generate_token()
    app = create_app(settings, token=token, bound_port=17891)
    with TestClient(app, base_url="http://127.0.0.1:17891") as client:
        resp = client.get("/api/v1/system/storage", headers={"Authorization": f"Bearer {token}"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["python_executable"]
        mcp = data["mcp_config"]
        assert isinstance(mcp, dict)
        assert mcp["command"] and Path(mcp["command"]).is_absolute()
        assert Path(mcp["command"]).name != "uv"
        assert Path(mcp["command"]).is_file()


def test_markdown_article_renders_without_external_node(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _load_vendored_sau_cli(monkeypatch, tmp_path)
    from utils import article_render

    monkeypatch.setattr(article_render.shutil, "which", lambda _cmd: None)
    monkeypatch.setattr(article_render, "_find_node_binary", lambda: None)

    assets = tmp_path / "assets"
    assets.mkdir()
    img = assets / "pic.png"
    img.write_bytes(b"\x89PNG\r\n\x1a\n")
    md = tmp_path / "post.md"
    md.write_text(
        "---\ntitle: 无Node测试文章\n---\n\n"
        "# 主标题\n\n"
        "这是**粗体**和`行内代码`段落。\n\n"
        "- 条目一\n"
        "- 条目二\n\n"
        "![插图](./assets/pic.png)\n",
        encoding="utf-8",
    )

    doc = article_render.load_article(md, theme="modern")
    assert doc.source_format == "markdown"
    assert doc.metadata.get("title") == "无Node测试文章"
    assert "<strong>粗体</strong>" in doc.content_html
    assert "<code>行内代码</code>" in doc.content_html or "<code " in doc.content_html
    assert "<li>" in doc.content_html or "<li " in doc.content_html
    assert len(doc.images) == 1
    assert doc.images[0] == img.resolve()


def test_missing_engine_deps_message_does_not_require_uv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    from sau_desktop import sau_runner

    monkeypatch.setattr(
        sau_runner,
        "check_engine_dependencies",
        lambda: {"ok": False, "missing": ["patchright"], "vendored": True},
    )
    monkeypatch.setattr(sau_runner, "is_vendored_engine_available", lambda: True)
    monkeypatch.setattr(
        sau_runner,
        "resolve_upstream_sau_executable",
        lambda: [sys.executable, str(VENDORED_SAU_DIR / "sau_cli.py")],
    )
    ok, _ = sau_runner._ensure_engine_ready(
        RunnerRequest(
            action="publish_video",
            platform="douyin",
            profile_dir=str(tmp_path),
            video_path=str(tmp_path / "v.mp4"),
        )
    )
    assert ok is False
    out = capsys.readouterr().out
    assert "uv sync" not in out
    assert "完整安装包" in out


def test_browser_executable_override_strips_channel_and_injects_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_chrome = tmp_path / "chrome"
    fake_chrome.write_text("#!/bin/sh\n", encoding="utf-8")
    _load_vendored_sau_cli(monkeypatch, tmp_path)
    monkeypatch.setenv("SAU_CHROME_EXECUTABLE", str(fake_chrome))

    from utils import browser_hook

    monkeypatch.setattr(browser_hook, "_OVERRIDE_INSTALLED", False)

    class _FakeBrowserType:
        name = "chromium"
        captured: list[dict] = []

        async def launch(self, *args, **kwargs):
            self.captured.append(dict(kwargs))
            return "browser"

        async def launch_persistent_context(self, *args, **kwargs):
            self.captured.append(dict(kwargs))
            return "ctx"

    fake_mod = type("FakeMod", (), {"BrowserType": _FakeBrowserType})
    orig_import = __import__

    def _patched_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "patchright.async_api":
            return fake_mod
        return orig_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr("builtins.__import__", _patched_import)
    browser_hook._patch_browser_type_module("patchright.async_api", is_async=True)

    import asyncio

    bt = _FakeBrowserType()
    asyncio.run(bt.launch(headless=True, channel="chromium"))
    asyncio.run(bt.launch_persistent_context("/tmp/u", headless=False, channel="chrome"))
    assert len(bt.captured) == 2
    for call_kwargs in bt.captured:
        assert call_kwargs["executable_path"] == str(fake_chrome)
        assert "channel" not in call_kwargs


def test_douyin_and_xhs_build_launch_kwargs_honor_env_chrome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _load_vendored_sau_cli(monkeypatch, tmp_path)
    monkeypatch.setenv("SAU_CHROME_EXECUTABLE", "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")

    from uploader.douyin_uploader import main as dy_main
    from uploader.xiaohongshu_uploader import main as xhs_main

    dy_kwargs = dy_main._build_launch_kwargs(False, args=["--no-sandbox"])
    assert dy_kwargs["executable_path"] == "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    assert "channel" not in dy_kwargs
    assert dy_kwargs["args"] == ["--no-sandbox"]

    xhs_kwargs = xhs_main._build_launch_kwargs(True)
    assert xhs_kwargs["executable_path"] == "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    assert "channel" not in xhs_kwargs
    assert xhs_kwargs["headless"] is True


def test_browser_hook_enables_sandbox_and_strips_unsafe_args(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _load_vendored_sau_cli(monkeypatch, tmp_path)
    monkeypatch.delenv("SAU_CHROMIUM_SANDBOX", raising=False)
    monkeypatch.setattr("sys.platform", "darwin")

    from utils import browser_hook

    class _FakeBrowserType:
        name = "chromium"

    opts = browser_hook.get_browser_options()
    assert "--no-sandbox" not in opts["args"]
    assert "--disable-web-security" not in opts["args"]

    overridden = browser_hook._apply_chromium_launch_override(
        _FakeBrowserType(),
        {
            "headless": False,
            "args": [
                "--no-sandbox",
                "--disable-setuid-sandbox",
                "--disable-web-security",
                "--disable-blink-features=AutomationControlled",
            ],
        },
    )
    assert overridden["chromium_sandbox"] is True
    assert overridden["args"] == ["--disable-blink-features=AutomationControlled"]

    monkeypatch.setenv("SAU_CHROMIUM_SANDBOX", "0")
    opt_out = browser_hook._apply_chromium_launch_override(
        _FakeBrowserType(),
        {
            "headless": True,
            "args": ["--no-sandbox", "--disable-web-security"],
        },
    )
    assert "chromium_sandbox" not in opt_out
    assert opt_out["args"] == ["--no-sandbox"]


def test_classify_upstream_error_browser_executable_missing() -> None:
    code, msg = _classify_upstream_error(
        [
            "patchright._impl._errors.Error: BrowserType.launch: Executable doesn't exist at "
            "/Users/demo/Library/Caches/ms-playwright/chromium-1248/chrome-mac-arm64/Google Chrome for Testing"
        ],
        1,
    )
    assert code == "engine_bug"
    assert "启动本机浏览器失败" in msg
    assert "Chrome/Edge/Brave" in msg


