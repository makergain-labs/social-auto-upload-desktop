"""Tests for cross-platform browser profile cache separation, pruning, stratification, and storage stats."""

from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from sau_desktop.app import create_app
from sau_desktop.browser import (
    DEFAULT_CHROME_DISK_CACHE_SIZE_BYTES,
    EPHEMERAL_CHROME_CACHE_PREFIX,
    NON_BROWSER_PROFILE_PLATFORMS,
    acquire_profile_lock,
    build_lean_chrome_args,
    cleanup_ephemeral_chrome_cache_dir,
    create_ephemeral_chrome_cache_dir,
    estimate_browser_profile_cache_bytes,
    is_browser_profile_in_use,
    merge_chrome_args,
    prune_browser_profile_caches,
    prune_stale_ephemeral_chrome_caches,
)
from sau_desktop.config import Settings
from sau_desktop.db import Database
from sau_desktop.login_sessions import build_clean_native_chrome_args
from sau_desktop.protocol import RunnerRequest
from sau_desktop.service import ControlPlaneService
from sau_desktop.upstream_bridge import VENDORED_SAU_DIR, _build_env


def _seed_fake_browser_profile(bp: Path) -> None:
    """Create both regenerable cache/component dirs and macOS/Windows auth/identity files."""
    # Regenerable caches & components
    for rel in (
        "Default/Cache/Cache_Data/f_0001",
        "Default/Code Cache/js/abc",
        "Default/GPUCache/data_0",
        "Default/Service Worker/CacheStorage/bucket1/data",
        "Default/Service Worker/ScriptCache/index",
        "component_crx_cache/pkg1",
        "CertificateRevocation/11006/crl",
        "GraphiteDawnCache/data_0",
        "Crashpad/reports/dump.dmp",
    ):
        p = bp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"x" * 1024)
    (bp / "BrowserMetrics-spare.pma").write_bytes(b"m" * 2048)

    # Strictly preserved auth/identity files (macOS + Windows)
    for rel, content in (
        ("Local State", b'{"os_crypt":{"encrypted_key":"dpapi_secret"}}'),
        ("Last Version", b"134.0.0.0"),
        (".sau_cookie_migrated.json", b'{"status":"migrated"}'),
        ("Default/Cookies", b"sqlite-cookies"),
        ("Default/Network/Cookies", b"win-sqlite-cookies"),
        ("Default/Local Storage/leveldb/000001.ldb", b"ls"),
        ("Default/IndexedDB/https_example.com.indexeddb.leveldb/000001.ldb", b"idb"),
        ("Default/Preferences", b'{"profile":{}}'),
        ("Default/Service Worker/Database/CURRENT", b"MANIFEST-000001"),
    ):
        p = bp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(content)


def test_prune_browser_profile_caches_preserves_macos_and_windows_auth(tmp_path: Path) -> None:
    bp = tmp_path / "browser_profile"
    _seed_fake_browser_profile(bp)

    estimated = estimate_browser_profile_cache_bytes(bp)
    assert estimated == 9 * 1024 + 2048

    res = prune_browser_profile_caches(bp)
    assert res["skipped_locked"] == 0
    assert res["deleted_entries"] == 10
    assert res["freed_bytes"] == estimated
    assert estimate_browser_profile_cache_bytes(bp) == 0

    # All auth/identity files must remain untouched on both macOS and Windows.
    for rel in (
        "Local State",
        "Last Version",
        ".sau_cookie_migrated.json",
        "Default/Cookies",
        "Default/Network/Cookies",
        "Default/Local Storage/leveldb/000001.ldb",
        "Default/IndexedDB/https_example.com.indexeddb.leveldb/000001.ldb",
        "Default/Preferences",
        "Default/Service Worker/Database/CURRENT",
    ):
        assert (bp / rel).is_file(), f"Expected auth file to be preserved: {rel}"


def test_prune_skips_symlinks_and_never_escapes_profile_root(tmp_path: Path) -> None:
    outside = tmp_path / "outside_secret"
    outside.mkdir()
    secret_file = outside / "keep.txt"
    secret_file.write_text("do-not-delete", encoding="utf-8")

    bp = tmp_path / "browser_profile"
    (bp / "Default").mkdir(parents=True)
    # Symlink cache dir pointing outside
    try:
        os.symlink(outside, bp / "Default" / "Cache")
    except OSError:
        pytest.skip("symlinks not supported on this platform")

    res = prune_browser_profile_caches(bp)
    assert res["deleted_entries"] == 0
    assert secret_file.is_file()
    assert secret_file.read_text(encoding="utf-8") == "do-not-delete"


def test_is_browser_profile_in_use_cross_platform(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import os as _real_os

    class _FakeOS:
        def __init__(self, name: str) -> None:
            self.name = name

        def __getattr__(self, key: str) -> Any:
            return getattr(_real_os, key)

    bp = tmp_path / "browser_profile"
    bp.mkdir()

    # POSIX path delegates to SingletonLock
    monkeypatch.setattr("sau_desktop.browser.os", _FakeOS("posix"))
    monkeypatch.setattr("sau_desktop.browser.is_chromium_profile_locked", lambda _p: True)
    assert is_browser_profile_in_use(bp) is True
    monkeypatch.setattr("sau_desktop.browser.is_chromium_profile_locked", lambda _p: False)
    assert is_browser_profile_in_use(bp) is False

    # Windows path checks lockfile openability (fail-closed on PermissionError)
    monkeypatch.setattr("sau_desktop.browser.os", _FakeOS("nt"))
    assert is_browser_profile_in_use(bp) is False
    lockfile = bp / "lockfile"
    lockfile.write_bytes(b"")
    assert is_browser_profile_in_use(bp) is False

    orig_open = Path.open

    def _deny_lockfile(self: Path, *args: Any, **kwargs: Any) -> Any:
        if self == lockfile:
            raise PermissionError("sharing violation")
        return orig_open(self, *args, **kwargs)

    monkeypatch.setattr(Path, "open", _deny_lockfile)
    assert is_browser_profile_in_use(bp) is True


def test_lean_chrome_args_and_clean_native_zero_cdp(tmp_path: Path) -> None:
    cache_dir = tmp_path / "cache"
    lean = build_lean_chrome_args(cache_dir)
    assert f"--disk-cache-dir={cache_dir.resolve()}" in lean
    assert f"--disk-cache-size={DEFAULT_CHROME_DISK_CACHE_SIZE_BYTES}" in lean
    assert f"--media-cache-size={DEFAULT_CHROME_DISK_CACHE_SIZE_BYTES}" in lean
    assert "--disable-component-update" in lean

    merged = merge_chrome_args(["--disk-cache-size=1024", "--lang=zh-CN"], lean)
    assert "--disk-cache-size=1024" in merged
    assert sum(1 for a in merged if a.startswith("--disk-cache-size=")) == 1
    assert "--disable-component-update" in merged

    args = build_clean_native_chrome_args(
        "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
        tmp_path / "browser_profile",
        "https://studio.youtube.com/",
        cache_dir=cache_dir,
    )
    assert args[-1] == "https://studio.youtube.com/"
    assert "--use-mock-keychain" in args
    assert "--password-store=basic" in args
    assert f"--disk-cache-dir={cache_dir.resolve()}" in args
    assert "--disable-component-update" in args
    assert all("remote-debugging" not in a for a in args)
    assert all("enable-automation" not in a for a in args)


def test_build_env_stratifies_non_browser_platforms_and_sets_cache_dir(tmp_path: Path) -> None:
    home = tmp_path / "home"
    work_dir = tmp_path / "work"
    work_dir.mkdir(parents=True)

    for plat in sorted(NON_BROWSER_PROFILE_PLATFORMS):
        prof = home / "profiles" / f"prof_{plat}"
        prof.mkdir(parents=True)
        req = RunnerRequest(
            action="publish_video",
            job_id=f"j_{plat}",
            account_id=f"a_{plat}",
            platform=plat,
            profile_dir=str(prof),
            title="t",
        )
        env = _build_env(req, platform=plat, headless=True, work_dir=work_dir)
        assert "SAU_BROWSER_USER_DATA_DIR" not in env
        assert "SAU_BROWSER_CACHE_DIR" not in env
        assert not (prof / "browser_profile").exists()

    dy_prof = home / "profiles" / "prof_douyin"
    dy_prof.mkdir(parents=True)
    dy_req = RunnerRequest(
        action="publish_video",
        job_id="j_dy",
        account_id="a_dy",
        platform="douyin",
        profile_dir=str(dy_prof),
        title="t",
    )
    dy_env = _build_env(dy_req, platform="douyin", headless=True, work_dir=work_dir)
    assert dy_env["SAU_BROWSER_USER_DATA_DIR"] == str((dy_prof / "browser_profile").resolve())
    assert dy_env["SAU_BROWSER_CACHE_DIR"] == str((work_dir / "_chrome_cache").resolve())
    assert (work_dir / "_chrome_cache").is_dir()


def test_browser_hook_injects_lean_args_and_cleans_owned_temp_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if str(VENDORED_SAU_DIR) not in sys.path:
        monkeypatch.syspath_prepend(str(VENDORED_SAU_DIR))
    from utils import browser_hook as bh

    user_data = tmp_path / "browser_profile"
    user_data.mkdir()
    monkeypatch.setenv("SAU_BROWSER_USER_DATA_DIR", str(user_data))
    monkeypatch.delenv("SAU_BROWSER_CACHE_DIR", raising=False)

    captured: list[dict[str, Any]] = []

    class _FakeCtx:
        def __init__(self) -> None:
            self.pages = []

        async def close(self) -> None:
            pass

    class _FakeBT:
        name = "chromium"

        async def launch(self, *args: Any, **kwargs: Any) -> Any:
            raise AssertionError("should use persistent proxy")

        async def launch_persistent_context(self, _udir: str, **kwargs: Any) -> _FakeCtx:
            captured.append(dict(kwargs))
            return _FakeCtx()

    fake_mod = type("FakeMod", (), {"BrowserType": _FakeBT})
    orig_import = __import__

    def _patched_import(name: str, globals: Any = None, locals: Any = None, fromlist: Any = (), level: int = 0) -> Any:
        if name == "patchright.async_api":
            return fake_mod
        return orig_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr("builtins.__import__", _patched_import)
    bh._patch_browser_type_module("patchright.async_api", is_async=True)

    async def _exercise() -> Path:
        bt = _FakeBT()
        browser = await bt.launch(headless=True)
        ctx = await browser.new_context()
        assert len(captured) == 1
        args = captured[0].get("args") or []
        disk_flags = [a for a in args if a.startswith("--disk-cache-dir=")]
        assert len(disk_flags) == 1
        assert "--disable-component-update" in args
        assert any(a.startswith("--disk-cache-size=") for a in args)
        assert any(a.startswith("--media-cache-size=") for a in args)
        cache_path = Path(disk_flags[0].split("=", 1)[1])
        assert cache_path.is_dir()
        await ctx.close()
        await browser.close()
        return cache_path

    owned_cache_dir = asyncio.run(_exercise())
    assert not owned_cache_dir.exists()


def test_storage_summary_and_cleanup_prune_unlocked_and_skip_locked(tmp_path: Path) -> None:
    settings = Settings(home_dir=tmp_path / "sau")
    token = "tok_cache_opt"
    headers = {"Authorization": f"Bearer {token}", "Host": "127.0.0.1:17865"}
    app = create_app(settings, token=token, bound_port=17865, enable_scheduler=False)

    with TestClient(app, base_url="http://127.0.0.1:17865") as client:
        svc: ControlPlaneService = app.state.service
        acc_unlocked = svc.create_account("douyin", "Unlocked")
        acc_locked = svc.create_account("kuaishou", "Locked")

        bp_unlocked = Path(acc_unlocked["profile_dir"]) / "browser_profile"
        bp_locked = Path(acc_locked["profile_dir"]) / "browser_profile"
        _seed_fake_browser_profile(bp_unlocked)
        _seed_fake_browser_profile(bp_locked)

        expected_each = 9 * 1024 + 2048
        summary = client.get("/api/v1/system/storage", headers=headers).json()
        assert summary["profiles_cache_bytes"] == expected_each * 2
        assert summary["profiles_core_bytes"] == max(0, summary["profiles_size_bytes"] - expected_each * 2)

        with acquire_profile_lock(Path(acc_locked["profile_dir"])):
            cleaned = client.post("/api/v1/system/storage/clean-media", headers=headers).json()

        assert cleaned["cleaned_profile_caches"] == 1
        assert cleaned["freed_profile_cache_bytes"] == expected_each
        assert cleaned["skipped_locked_profiles"] == 1
        assert estimate_browser_profile_cache_bytes(bp_unlocked) == 0
        assert estimate_browser_profile_cache_bytes(bp_locked) == expected_each
        assert (bp_unlocked / "Default" / "Network" / "Cookies").is_file()
        assert (bp_unlocked / "Local State").is_file()

        # prune_expired_cache cleans the now-unlocked profile too
        prune_res = svc.prune_expired_cache(settings, retention_days=7)
        assert prune_res["cleaned_profile_caches"] == 1
        assert prune_res["freed_profile_cache_bytes"] == expected_each
        assert estimate_browser_profile_cache_bytes(bp_locked) == 0


def test_prune_stale_ephemeral_chrome_caches_only_deletes_old() -> None:
    fresh = create_ephemeral_chrome_cache_dir()
    stale = Path(tempfile.mkdtemp(prefix=EPHEMERAL_CHROME_CACHE_PREFIX))
    try:
        (fresh / "f.bin").write_bytes(b"a" * 100)
        (stale / "f.bin").write_bytes(b"b" * 500)
        old_ts = time.time() - 8 * 3600
        os.utime(stale, (old_ts, old_ts))

        res = prune_stale_ephemeral_chrome_caches(max_age_seconds=6 * 3600)
        assert res["cleaned_temp_caches"] >= 1
        assert res["freed_bytes"] >= 500
        assert fresh.is_dir()
        assert not stale.exists()
    finally:
        cleanup_ephemeral_chrome_cache_dir(fresh)
        cleanup_ephemeral_chrome_cache_dir(stale)
