from __future__ import annotations

import importlib
import os
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from sadou.app import create_app
from sadou.browser import (
    detect_playwright_headless_shell,
    resolve_headless_browser_executable,
    windows_no_window_flags,
)
from sadou.config import Settings
from sadou.protocol import RunnerRequest
from sadou.sau_runner import _terminate_child_proc
from sadou.upstream_bridge import VENDORED_SAU_DIR, build_upstream_command


def _make_exec_file(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\necho ok\n", encoding="utf-8")
    os.chmod(path, 0o755)
    return path


def test_detect_playwright_headless_shell_platforms_and_revision_order(tmp_path: Path) -> None:
    mac_root = tmp_path / "mac"
    _make_exec_file(
        mac_root / "chromium_headless_shell-1100" / "chrome-headless-shell-mac-arm64" / "chrome-headless-shell"
    )
    newest_mac_arm = _make_exec_file(
        mac_root / "chromium_headless_shell-1248" / "chrome-headless-shell-mac-arm64" / "chrome-headless-shell"
    )
    _make_exec_file(
        mac_root / "chromium_headless_shell-1248" / "chrome-headless-shell-mac-x64" / "chrome-headless-shell"
    )
    assert (
        detect_playwright_headless_shell(
            platform_name="darwin", arch_name="arm64", cache_roots=[mac_root]
        )
        == newest_mac_arm
    )

    found_x64 = detect_playwright_headless_shell(
        platform_name="darwin", arch_name="x86_64", cache_roots=[mac_root]
    )
    assert found_x64 is not None and "mac-x64" in str(found_x64)

    win_root = tmp_path / "win"
    _make_exec_file(
        win_root / "chromium_headless_shell-999" / "chrome-headless-shell-win64" / "chrome-headless-shell.exe"
    )
    newest_win = (
        win_root / "chromium_headless_shell-1250" / "chrome-headless-shell-win64" / "chrome-headless-shell.exe"
    )
    newest_win.parent.mkdir(parents=True, exist_ok=True)
    newest_win.write_bytes(b"MZ")
    assert (
        detect_playwright_headless_shell(
            platform_name="windows", arch_name="amd64", cache_roots=[win_root]
        )
        == newest_win
    )

    linux_root = tmp_path / "linux"
    newest_linux = _make_exec_file(
        linux_root / "chromium_headless_shell-1200" / "chrome-headless-shell-linux64" / "chrome-headless-shell"
    )
    assert (
        detect_playwright_headless_shell(
            platform_name="linux", arch_name="x86_64", cache_roots=[linux_root]
        )
        == newest_linux
    )


def test_resolve_headless_browser_executable_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fallback = _make_exec_file(tmp_path / "full-chrome")
    custom = _make_exec_file(tmp_path / "custom-headless")
    root = tmp_path / "pw"
    shell = _make_exec_file(
        root / "chromium_headless_shell-1248" / "chrome-headless-shell-mac-arm64" / "chrome-headless-shell"
    )

    monkeypatch.delenv("SAU_HEADLESS_CHROME_PATH", raising=False)
    monkeypatch.delenv("SAU_USE_HEADLESS_SHELL", raising=False)

    with monkeypatch.context() as mp:
        mp.setattr("platform.machine", lambda: "arm64")
        # macOS auto-prefers installed chrome-headless-shell to avoid Dock icon bouncing
        assert (
            resolve_headless_browser_executable(
                str(fallback), platform_name="darwin", cache_roots=[root]
            )
            == str(shell)
        )

        # Opt-out on macOS via SAU_USE_HEADLESS_SHELL=0 keeps fallback untouched
        mp.setenv("SAU_USE_HEADLESS_SHELL", "0")
        assert (
            resolve_headless_browser_executable(
                str(fallback), platform_name="darwin", cache_roots=[root]
            )
            == str(fallback)
        )

        # Linux/Windows keep fallback untouched by default
        mp.delenv("SAU_USE_HEADLESS_SHELL", raising=False)
        assert (
            resolve_headless_browser_executable(
                str(fallback), platform_name="linux", cache_roots=[root]
            )
            == str(fallback)
        )
        assert (
            resolve_headless_browser_executable(
                str(fallback), platform_name="windows", cache_roots=[root]
            )
            == str(fallback)
        )

        # Opt-in headless shell
        mp.setenv("SAU_USE_HEADLESS_SHELL", "1")
        assert (
            resolve_headless_browser_executable(
                str(fallback), platform_name="darwin", cache_roots=[root]
            )
            == str(shell)
        )

        # Explicit custom path overrides SAU_USE_HEADLESS_SHELL
        mp.setenv("SAU_HEADLESS_CHROME_PATH", str(custom))
        assert (
            resolve_headless_browser_executable(
                str(fallback), platform_name="darwin", cache_roots=[root]
            )
            == str(custom)
        )


def test_windows_no_window_flags(monkeypatch: pytest.MonkeyPatch) -> None:
    with monkeypatch.context() as mp:
        mp.setattr("sadou.browser.os.name", "posix")
        assert windows_no_window_flags() == 0
        assert windows_no_window_flags(0x200) == 0x200

    with monkeypatch.context() as mp:
        mp.setattr("sadou.browser.os.name", "nt")
        mp.setattr("sadou.browser.subprocess.CREATE_NO_WINDOW", 0x08000000, raising=False)
        assert windows_no_window_flags() == 0x08000000
        assert windows_no_window_flags(0x200) == (0x200 | 0x08000000)


def test_upstream_bridge_sets_and_clears_headless_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    full_chrome = _make_exec_file(tmp_path / "full-chrome")
    headless_shell = _make_exec_file(tmp_path / "headless-shell")
    profile_dir = tmp_path / "profiles" / "acc1"
    profile_dir.mkdir(parents=True)
    video_path = tmp_path / "v.mp4"
    video_path.write_bytes(b"mp4")

    monkeypatch.setenv("SAU_HEADLESS_CHROME_EXECUTABLE", str(tmp_path / "stale"))
    monkeypatch.delenv("SAU_HEADLESS_CHROME_PATH", raising=False)
    monkeypatch.setenv("SAU_USE_HEADLESS_SHELL", "0")

    req_default = RunnerRequest(
        action="publish_video",
        platform="douyin",
        account_id="acc1",
        profile_dir=str(profile_dir),
        chrome_executable=str(full_chrome),
        video_path=str(video_path),
        title="t",
    )
    _cmd, env_default = build_upstream_command(
        req_default, work_dir=tmp_path / "w1", sau_bin=["sau"]
    )
    assert "SAU_HEADLESS_CHROME_EXECUTABLE" not in env_default

    req_override = req_default.model_copy(
        update={"headless_chrome_executable": str(headless_shell)}
    )
    _cmd, env_override = build_upstream_command(
        req_override, work_dir=tmp_path / "w2", sau_bin=["sau"]
    )
    assert env_override["SAU_HEADLESS_CHROME_EXECUTABLE"] == str(headless_shell)


def test_browser_hook_uses_headless_override_only_when_headless(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    full_chrome = _make_exec_file(tmp_path / "full-chrome")
    headless_shell = _make_exec_file(tmp_path / "headless-shell")

    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine-runtime"))
    monkeypatch.setenv("SAU_CHROME_EXECUTABLE", str(full_chrome))
    monkeypatch.setenv("SAU_HEADLESS_CHROME_EXECUTABLE", str(headless_shell))
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    if "conf" in sys.modules:
        importlib.reload(sys.modules["conf"])
    from utils import browser_hook

    bt = SimpleNamespace(name="chromium")
    kw_headless = browser_hook._apply_chromium_launch_override(
        bt,
        {"headless": True, "executable_path": str(full_chrome), "channel": "chrome"},
    )
    assert kw_headless["executable_path"] == str(headless_shell)
    assert "channel" not in kw_headless

    kw_headed = browser_hook._apply_chromium_launch_override(
        bt,
        {"headless": False, "channel": "chrome"},
    )
    assert kw_headed["executable_path"] == str(full_chrome)
    assert "channel" not in kw_headed


def test_browser_hook_merge_persistent_kwargs_injects_desktop_ua(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine-runtime"))
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    if "conf" in sys.modules:
        importlib.reload(sys.modules["conf"])
    from utils import browser_hook

    merged_headless, _seed = browser_hook._merge_persistent_kwargs({"headless": True}, {})
    assert "user_agent" in merged_headless
    assert "HeadlessChrome" not in merged_headless["user_agent"]
    assert "Chrome/" in merged_headless["user_agent"]

    merged_custom, _seed = browser_hook._merge_persistent_kwargs(
        {"headless": True},
        {"user_agent": "CustomAgent/1.0"},
    )
    assert merged_custom["user_agent"] == "CustomAgent/1.0"

    merged_headed, _seed = browser_hook._merge_persistent_kwargs({"headless": False}, {})
    assert "user_agent" not in merged_headed


@pytest.mark.skipif(os.name == "nt", reason="POSIX non-PGID-leader termination test")
def test_terminate_child_proc_kills_non_pgid_leader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        start_new_session=False,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        assert os.getpgid(proc.pid) != proc.pid
        signaled: list[tuple[int, int]] = []
        orig_kill = os.kill

        def _spy_kill(pid: int, sig: int) -> None:
            signaled.append((pid, sig))
            orig_kill(pid, sig)

        monkeypatch.setattr(
            "sadou.sau_runner._collect_posix_descendant_pids",
            lambda _pid: [99999999],
        )
        monkeypatch.setattr("sadou.sau_runner.os.kill", _spy_kill)

        _terminate_child_proc(proc)
        assert proc.poll() is not None
        assert (proc.pid, 15) in signaled or (proc.pid, 9) in signaled
        assert any(pid == 99999999 for pid, _sig in signaled)
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=3)


def test_create_app_honors_sau_max_concurrency(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi.testclient import TestClient

    settings = Settings(home_dir=tmp_path / "home1")
    monkeypatch.setenv("SAU_MAX_CONCURRENCY", "1")
    app = create_app(settings=settings, token="tok", enable_scheduler=False)
    with TestClient(app):
        assert app.state.scheduler.max_concurrency == 1

    settings2 = Settings(home_dir=tmp_path / "home2")
    monkeypatch.setenv("SAU_MAX_CONCURRENCY", "invalid")
    app2 = create_app(settings=settings2, token="tok", enable_scheduler=False)
    with TestClient(app2):
        assert app2.state.scheduler.max_concurrency == 2

    settings3 = Settings(home_dir=tmp_path / "home3")
    monkeypatch.setenv("SAU_MAX_CONCURRENCY", "99")
    app3 = create_app(settings=settings3, token="tok", enable_scheduler=False)
    with TestClient(app3):
        assert app3.state.scheduler.max_concurrency == 8


def test_file_picker_windows_uses_hidden_no_window_flags(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sadou import file_picker

    captured: dict[str, object] = {}

    def _fake_run(args, **kwargs):
        captured["args"] = list(args)
        captured["kwargs"] = dict(kwargs)
        return SimpleNamespace(returncode=0, stdout="")

    with monkeypatch.context() as mp:
        mp.setattr("sadou.file_picker.os.name", "nt")
        mp.setattr("sadou.browser.os.name", "nt")
        mp.setattr("sadou.browser.subprocess.CREATE_NO_WINDOW", 0x08000000, raising=False)
        mp.setattr("sadou.file_picker.subprocess.run", _fake_run)
        res = file_picker._pick_windows(
            multiple=False, directory=False, title="选择素材", extensions=["mp4"]
        )
    assert res == {"supported": True, "cancelled": True, "paths": [], "root_dir": None}
    assert "-WindowStyle" in captured["args"]
    idx = captured["args"].index("-WindowStyle")
    assert captured["args"][idx + 1] == "Hidden"
    assert captured["kwargs"]["creationflags"] == 0x08000000


def test_biliup_run_command_sets_no_window_only_when_non_interactive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    from uploader.bilibili_uploader import runtime as bili_runtime

    fake_bin = tmp_path / "biliup.exe"
    fake_bin.write_bytes(b"MZ")
    calls: list[dict[str, object]] = []

    def _fake_run(cmd, **kwargs):
        calls.append(dict(kwargs))
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with monkeypatch.context() as mp:
        mp.setattr(bili_runtime, "ensure_biliup_binary", lambda force_check=False: fake_bin)
        mp.setattr(bili_runtime.os, "name", "nt")
        mp.setattr(bili_runtime.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
        mp.setattr(bili_runtime.subprocess, "run", _fake_run)
        bili_runtime.run_biliup_command(["--version"], interactive=False)
        bili_runtime.run_biliup_command(["login"], interactive=True)

    assert len(calls) == 2
    assert calls[0]["creationflags"] == 0x08000000
    assert "creationflags" not in calls[1]


def test_article_render_passes_no_window_kwargs_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import pathlib

    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    from utils import article_render

    with monkeypatch.context() as mp:
        mp.setattr(article_render.os, "name", "posix")
        assert article_render._windows_no_window_kwargs() == {}

    md_file = tmp_path / "post.md"
    md_file.write_text("# Hello\n\nworld\n", encoding="utf-8")
    fake_renderer_dir = tmp_path / "renderer"
    (fake_renderer_dir / "node_modules" / "baoyu-md").mkdir(parents=True)

    run_calls: list[dict[str, object]] = []
    check_output_calls: list[dict[str, object]] = []

    def _fake_run(cmd, **kwargs):
        run_calls.append({"cmd": list(cmd), "kwargs": dict(kwargs)})
        return SimpleNamespace(returncode=0, stdout='{"html":"<p>ok</p>","metadata":{}}', stderr="")

    def _fake_check_output(cmd, **kwargs):
        check_output_calls.append({"cmd": list(cmd), "kwargs": dict(kwargs)})
        return "v22.0.0\n"

    real_is_nt = os.name == "nt"
    with monkeypatch.context() as mp:
        mp.setattr(article_render.os, "name", "nt")
        mp.setattr(article_render.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
        if not real_is_nt:
            mp.setattr(article_render, "Path", pathlib.PosixPath)
        mp.setattr(article_render, "ARTICLE_RENDERER_DIR", fake_renderer_dir)
        mp.setattr(article_render, "_find_node_binary", lambda: "node.exe")
        mp.setattr(article_render.shutil, "which", lambda _name: "npm.cmd")
        mp.setattr(article_render.subprocess, "run", _fake_run)
        mp.setattr(article_render.subprocess, "check_output", _fake_check_output)

        assert article_render._windows_no_window_kwargs() == {"creationflags": 0x08000000}
        doc = article_render.load_article(md_file, theme="default")
        assert "ok" in doc.content_html
        article_render.setup_article_renderer()

    assert run_calls[0]["kwargs"]["creationflags"] == 0x08000000
    assert check_output_calls[0]["kwargs"]["creationflags"] == 0x08000000
    assert run_calls[1]["kwargs"]["creationflags"] == 0x08000000


def test_app_media_thumbnail_and_probe_pass_no_window_flags_on_windows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import pathlib
    from fastapi.testclient import TestClient

    video_path = tmp_path / "clip.mp4"
    video_path.write_bytes(b"fake-mp4")

    settings = Settings(home_dir=tmp_path / "home_win_media", port=17865)
    app = create_app(settings=settings, token="tok", bound_port=17865, enable_scheduler=False)

    calls: list[dict[str, object]] = []
    real_is_nt = os.name == "nt"
    real_path_cls = pathlib.WindowsPath if real_is_nt else pathlib.PosixPath

    def _fake_run(cmd, **kwargs):
        calls.append({"cmd": list(cmd), "kwargs": dict(kwargs)})
        exe = str(cmd[0]).lower()
        if "ffprobe" in exe:
            return SimpleNamespace(
                returncode=0,
                stdout=json.dumps({"streams": [{"width": 1920, "height": 1080}], "format": {"duration": "12.5"}}),
                stderr="",
            )
        if "ffmpeg" in exe:
            out_file = real_path_cls(cmd[-1])
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_bytes(b"\xff\xd8\xff\xe0jpg")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        headers = {"Authorization": "Bearer tok"}
        with monkeypatch.context() as mp:
            mp.setattr("sadou.app.os.name", "nt")
            mp.setattr("sadou.browser.os.name", "nt")
            mp.setattr("sadou.browser.subprocess.CREATE_NO_WINDOW", 0x08000000, raising=False)
            if not real_is_nt:
                mp.setattr("sadou.app.Path", pathlib.PosixPath)
                mp.setattr("sadou.config.Path", pathlib.PosixPath)
            mp.setattr("sadou.app.shutil.which", lambda name: f"C:\\tools\\{name}.exe" if name in {"ffmpeg", "ffprobe"} else None)
            mp.setattr("sadou.app.subprocess.run", _fake_run)

            inspect_resp = client.post(
                "/api/v1/media/inspect",
                json={"path": str(video_path)},
                headers=headers,
            )
            assert inspect_resp.status_code == 200

            thumb_resp = client.get(
                "/api/v1/media/thumbnail",
                params={"path": str(video_path), "at": 0.5, "width": 320},
                headers=headers,
            )
            assert thumb_resp.status_code == 200

            cover_resp = client.post(
                "/api/v1/media/extract-covers",
                json={"video_path": str(video_path), "at": 0.5, "ratios": ["16:9"]},
                headers=headers,
            )
            assert cover_resp.status_code == 200

    ffprobe_calls = [c for c in calls if "ffprobe" in str(c["cmd"][0]).lower()]
    ffmpeg_calls = [c for c in calls if "ffmpeg" in str(c["cmd"][0]).lower()]
    assert len(ffprobe_calls) == 1
    assert len(ffmpeg_calls) == 2
    for call in ffprobe_calls + ffmpeg_calls:
        assert call["kwargs"]["creationflags"] == 0x08000000


def test_browser_hook_isolates_headless_shell_profile_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    full_chrome = _make_exec_file(tmp_path / "full-chrome")
    headless_shell = _make_exec_file(tmp_path / "headless-shell")
    base_profile = tmp_path / "browser_profile"

    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine-runtime"))
    monkeypatch.setenv("SAU_CHROME_EXECUTABLE", str(full_chrome))
    monkeypatch.setenv("SAU_HEADLESS_CHROME_EXECUTABLE", str(headless_shell))
    monkeypatch.setenv("SAU_BROWSER_USER_DATA_DIR", str(base_profile))
    monkeypatch.delenv("SAU_DISABLE_PERSISTENT_PROFILE", raising=False)
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    if "conf" in sys.modules:
        importlib.reload(sys.modules["conf"])
    from utils import browser_hook

    # Headless shell MUST use sibling _headless dir so Google Chrome's v11 Cookies DB is untouched
    assert (
        browser_hook._resolve_effective_user_data_dir(
            {"headless": True, "executable_path": str(headless_shell)}
        )
        == f"{base_profile}_headless"
    )
    # Full Chrome (headed or headless) stays on base_profile
    assert (
        browser_hook._resolve_effective_user_data_dir(
            {"headless": False, "executable_path": str(full_chrome)}
        )
        == str(base_profile)
    )
    assert (
        browser_hook._resolve_effective_user_data_dir(
            {"headless": True, "executable_path": str(full_chrome)}
        )
        == str(base_profile)
    )


def test_seed_profile_cookies_never_uses_headless_shell_and_detects_v10(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asyncio
    import json
    import sqlite3
    from sadou.browser_sessions import ManualBrowserSessionManager, _profile_has_v10_cookies

    bp = tmp_path / "browser_profile"
    db_path = bp / "Default" / "Cookies"
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    conn.execute("CREATE TABLE cookies (name TEXT, encrypted_value BLOB)")
    conn.execute("INSERT INTO cookies (name, encrypted_value) VALUES (?, ?)", ("P00001", b"v10secret"))
    conn.commit()
    conn.close()

    with monkeypatch.context() as mp:
        mp.setattr("sadou.browser_sessions.sys.platform", "darwin")
        assert _profile_has_v10_cookies(bp) is True

    conn = sqlite3.connect(str(db_path))
    conn.execute("UPDATE cookies SET encrypted_value = ?", (b"v11secret",))
    conn.commit()
    conn.close()
    with monkeypatch.context() as mp:
        mp.setattr("sadou.browser_sessions.sys.platform", "darwin")
        assert _profile_has_v10_cookies(bp) is False

    # Capture RunnerRequest sent by ManualBrowserSessionManager._seed_profile_cookies
    captured_payloads: list[dict] = []

    class _FakeProc:
        returncode = 0

        async def communicate(self, payload: bytes):
            captured_payloads.append(json.loads(payload.decode("utf-8")))
            return b"", b""

    async def _fake_exec(*_args, **_kwargs):
        return _FakeProc()

    monkeypatch.setattr("sadou.browser_sessions.asyncio.create_subprocess_exec", _fake_exec)
    mgr = ManualBrowserSessionManager(service=None, account_locks=None, event_bus=None)  # type: ignore[arg-type]
    ok = asyncio.run(
        mgr._seed_profile_cookies(
            platform="tiktok",
            profile_dir=str(tmp_path),
            chrome_executable="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            proxy_url=None,
        )
    )
    assert ok is True
    assert len(captured_payloads) == 1
    assert captured_payloads[0]["headless_chrome_executable"] is None
    assert captured_payloads[0]["chrome_executable"].endswith("Google Chrome")
