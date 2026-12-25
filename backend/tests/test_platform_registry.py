"""Contract tests guaranteeing sadou.platforms.registry is the single source of truth."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

from sadou.adapters.sau_adapter import SauAdapter
from sadou.browser import NON_BROWSER_PROFILE_PLATFORMS
from sadou.embedded_sync import UNSUPPORTED_SYNC_PLATFORMS, allowed_domains_for_platform
from sadou.platforms import (
    PLATFORM_REGISTRY,
    all_platform_keys,
    native_api_platforms,
    non_browser_profile_platforms,
    platform_cookie_domains_map,
    platform_embedded_sync_domains,
    unsafe_timeout_api_platforms,
    unsupported_embedded_sync_platforms,
)
from sadou.policies import PLATFORM_POLICIES
from sadou.scheduler import _UNSAFE_TIMEOUT_API_PLATFORMS
from sadou.services.identity import _PLATFORM_COOKIE_DOMAINS
from sadou.upstream_bridge import ENGINE_SUPPORTED_PLATFORMS, VENDORED_SAU_DIR

REPO_ROOT = Path(__file__).resolve().parents[2]


def test_registry_matches_all_backend_consumers() -> None:
    keys = all_platform_keys()
    assert len(keys) == 23
    assert set(PLATFORM_REGISTRY.keys()) == keys
    assert set(PLATFORM_POLICIES.keys()) == keys
    assert ENGINE_SUPPORTED_PLATFORMS == keys
    assert SauAdapter.supported_platforms == keys
    assert NON_BROWSER_PROFILE_PLATFORMS == non_browser_profile_platforms()
    assert UNSUPPORTED_SYNC_PLATFORMS == unsupported_embedded_sync_platforms()
    assert _UNSAFE_TIMEOUT_API_PLATFORMS == unsafe_timeout_api_platforms()
    assert _PLATFORM_COOKIE_DOMAINS == platform_cookie_domains_map()
    assert native_api_platforms() == frozenset({"x", "youtube", "threads", "bilibili"})
    for key in ("youtube", "douyin", "toutiao"):
        assert allowed_domains_for_platform(key) == platform_embedded_sync_domains(key)


def test_registry_matches_vendored_sau_cli_and_external_artifacts(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setenv("SAU_UPSTREAM_DATA_DIR", str(tmp_path / "engine-runtime"))
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    import sau_cli

    assert set(sau_cli.PLATFORMS.keys()) - {"article"} == all_platform_keys()

    sync_script = REPO_ROOT / "scripts" / "sync_platform_registry.py"
    spec = importlib.util.spec_from_file_location("sync_platform_registry", sync_script)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.check_sync() == []

    manifest = json.loads((REPO_ROOT / "engine-manifest.json").read_text(encoding="utf-8"))
    assert set(manifest["platforms"].keys()) == all_platform_keys()
