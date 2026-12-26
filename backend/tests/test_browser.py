from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from sadou.browser import (
    BROWSER_INSTALL_LINKS,
    build_desktop_chrome_user_agent,
    detect_browsers,
    detect_preferred_browser,
    ensure_account_profile_dir,
)


def _make_fake_exe(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\necho 'Fake Browser 120.0'\n", encoding="utf-8")
    os.chmod(path, 0o755)
    return path


def test_browser_detection_priority_order(tmp_path: Path) -> None:
    custom = _make_fake_exe(tmp_path / "custom" / "my-chrome")
    chrome = _make_fake_exe(tmp_path / "chrome" / "Google Chrome")
    edge = _make_fake_exe(tmp_path / "edge" / "Microsoft Edge")
    brave = _make_fake_exe(tmp_path / "brave" / "Brave Browser")

    candidates = [
        ("chrome", "Google Chrome", [chrome]),
        ("edge", "Microsoft Edge", [edge]),
        ("brave", "Brave Browser", [brave]),
    ]

    detected = detect_browsers(custom_path=custom, candidates=candidates)
    assert [b.kind for b in detected] == ["custom", "chrome", "edge", "brave"]

    # Without custom path -> chrome > edge > brave
    detected_no_custom = detect_browsers(custom_path="", candidates=candidates)
    assert [b.kind for b in detected_no_custom] == ["chrome", "edge", "brave"]

    # Fallback when Chrome missing -> Edge -> Brave
    no_chrome = [
        ("chrome", "Google Chrome", [tmp_path / "missing-chrome"]),
        ("edge", "Microsoft Edge", [edge]),
        ("brave", "Brave Browser", [brave]),
    ]
    preferred = detect_preferred_browser(custom_path="", candidates=no_chrome)
    assert preferred is not None and preferred.kind == "edge"

    # Fallback when only Brave exists
    only_brave = [
        ("chrome", "Google Chrome", [tmp_path / "missing-chrome"]),
        ("edge", "Microsoft Edge", [tmp_path / "missing-edge"]),
        ("brave", "Brave Browser", [brave]),
    ]
    preferred = detect_preferred_browser(custom_path="", candidates=only_brave)
    assert preferred is not None and preferred.kind == "brave"

    # None when no browser exists
    none_found = [
        ("chrome", "Google Chrome", [tmp_path / "missing-chrome"]),
        ("edge", "Microsoft Edge", [tmp_path / "missing-edge"]),
        ("brave", "Brave Browser", [tmp_path / "missing-brave"]),
    ]
    assert detect_preferred_browser(custom_path="", candidates=none_found) is None
    assert {"chrome", "edge", "brave"}.issubset(BROWSER_INSTALL_LINKS.keys())


def test_ensure_account_profile_dir_enforces_0700(tmp_path: Path) -> None:
    profiles_root = tmp_path / "profiles"
    profiles_root.mkdir(mode=0o755)
    os.chmod(profiles_root, 0o755)

    profile = ensure_account_profile_dir(profiles_root, "acc_demo-01")
    assert profile == (profiles_root / "acc_demo-01").resolve()
    if os.name != "nt":
        assert stat.S_IMODE(profiles_root.stat().st_mode) == 0o700
        assert stat.S_IMODE(profile.stat().st_mode) == 0o700

        # Pre-existing looser permission is tightened back to 0700
        os.chmod(profile, 0o755)
        ensure_account_profile_dir(profiles_root, "acc_demo-01")
        assert stat.S_IMODE(profile.stat().st_mode) == 0o700


@pytest.mark.parametrize("bad_id", ["", "..", "../evil", "a/b", "a\\b", ".hidden", "has space"])
def test_ensure_account_profile_dir_rejects_traversal(tmp_path: Path, bad_id: str) -> None:
    with pytest.raises(ValueError):
        ensure_account_profile_dir(tmp_path / "profiles", bad_id)


def test_build_desktop_chrome_user_agent_extracts_version_and_os(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    if os.name == "nt":
        fake_chrome = tmp_path / "chrome.exe"
        fake_chrome.write_bytes(b"")
        monkeypatch.setattr(
            "sadou.browser._probe_browser_version",
            lambda _p: "Google Chrome 145.0.7500.12",
        )
    else:
        fake_chrome = tmp_path / "Google Chrome"
        fake_chrome.write_text("#!/bin/sh\necho 'Google Chrome 145.0.7500.12'\n", encoding="utf-8")
        os.chmod(fake_chrome, 0o755)

    ua_mac = build_desktop_chrome_user_agent(fake_chrome, platform_name="Darwin")
    assert "HeadlessChrome" not in ua_mac
    assert "Macintosh; Intel Mac OS X 10_15_7" in ua_mac
    assert "Chrome/145.0.0.0" in ua_mac

    ua_win = build_desktop_chrome_user_agent(None, platform_name="Windows")
    assert "HeadlessChrome" not in ua_win
    assert "Windows NT 10.0; Win64; x64" in ua_win
    assert "Chrome/136.0.0.0" in ua_win

    ua_linux = build_desktop_chrome_user_agent(None, platform_name="Linux")
    assert "HeadlessChrome" not in ua_linux
    assert "X11; Linux x86_64" in ua_linux
