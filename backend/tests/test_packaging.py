from __future__ import annotations

import importlib.util
import json
import plistlib
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_engine_manifest_schema() -> None:
    manifest = json.loads((REPO_ROOT / "engine-manifest.json").read_text(encoding="utf-8"))
    assert manifest["schema_version"] == 1
    assert "adapter_version" in manifest
    assert "upstream_repo" in manifest
    expected = (
        "douyin",
        "tencent",
        "bilibili",
        "kuaishou",
        "baijiahao",
        "toutiao",
        "wechat",
        "weibo",
        "dayu",
        "zhihu",
        "alipay",
        "hupu",
        "xueqiu",
        "xiaohongshu",
        "youtube",
        "tiktok",
        "instagram",
        "facebook",
        "facebook-page",
        "x",
        "threads",
    )
    assert len(manifest["platforms"]) == 21
    for platform in expected:
        assert platform in manifest["platforms"]
        assert "display_name" in manifest["platforms"][platform]
        assert manifest["platforms"][platform]["region"] in ("domestic", "overseas")


def test_trim_python_tree_removes_bloat_and_keeps_core(tmp_path: Path) -> None:
    mod = _load_module("build_embedded_python", REPO_ROOT / "packaging" / "build_embedded_python.py")
    root = tmp_path / "python"
    (root / "lib" / "python3.11" / "test").mkdir(parents=True)
    (root / "lib" / "python3.11" / "test" / "big.py").write_text("x" * 1000)
    (root / "lib" / "python3.11" / "tkinter").mkdir(parents=True)
    (root / "lib" / "python3.11" / "tkinter" / "tk.py").write_text("tk")
    (root / "lib" / "python3.11" / "idlelib").mkdir(parents=True)
    (root / "lib" / "python3.11" / "ensurepip").mkdir(parents=True)
    (root / "lib" / "python3.11" / "__pycache__").mkdir(parents=True)
    (root / "lib" / "python3.11" / "os.py").write_text("core = True")
    (root / "lib" / "python3.11" / "os.pyc").write_bytes(b"pyc")
    (root / "lib" / "libpython.a").write_bytes(b"staticlib")

    stats = mod.trim_python_tree(root)
    assert stats["removed_dirs"] >= 5
    assert stats["removed_files"] >= 2
    assert (root / "lib" / "python3.11" / "os.py").is_file()
    assert not (root / "lib" / "python3.11" / "test").exists()
    assert not (root / "lib" / "python3.11" / "tkinter").exists()
    assert not (root / "lib" / "python3.11" / "idlelib").exists()
    assert not (root / "lib" / "python3.11" / "ensurepip").exists()
    assert not (root / "lib" / "python3.11" / "__pycache__").exists()
    assert not (root / "lib" / "python3.11" / "os.pyc").exists()
    assert not (root / "lib" / "libpython.a").exists()


def test_entitlements_plist_parses_cleanly() -> None:
    plist_path = REPO_ROOT / "packaging" / "macos" / "entitlements.plist"
    data = plistlib.loads(plist_path.read_bytes())
    assert data["com.apple.security.network.client"] is True
    assert data["com.apple.security.network.server"] is True
    assert data["com.apple.security.cs.allow-unsigned-executable-memory"] is True


def test_verify_pkg_signature_validation_rules() -> None:
    mod = _load_module(
        "verify_pkg_signature", REPO_ROOT / "packaging" / "macos" / "verify_pkg_signature.py"
    )
    good = """
    Package "SAU-Desktop-mac-0.1.0.pkg":
       Status: signed by a developer certificate issued by Apple for distribution
       Signed with a trusted timestamp on: 2026-12-20 00:00:00 +0000
       Certificate Chain:
        1. Developer ID Installer: MakerGain Labs (TEAMID)
    """
    assert mod.validate_signature_output(good) == []

    bad = "Status: untrusted\n"
    errors = mod.validate_signature_output(bad)
    assert len(errors) == 3


def test_audit_native_app_blocks_leaked_secrets(tmp_path: Path) -> None:
    mod = _load_module("audit_native_app", REPO_ROOT / "packaging" / "macos" / "audit_native_app.py")
    app = tmp_path / "SAU Desktop.app"
    (app / "Contents" / "Resources").mkdir(parents=True)
    assert mod.audit(app, expected_arch=None) == 0

    (app / "Contents" / "Resources" / "daemon.token").write_text("secret")
    with pytest.raises(ValueError, match="daemon.token"):
        mod.audit(app, expected_arch=None)


def test_tauri_rust_shell_stays_under_200_lines() -> None:
    src_dir = REPO_ROOT / "desktop" / "src-tauri" / "src"
    rs_files = sorted(src_dir.glob("*.rs"))
    assert rs_files
    total_lines = sum(len(f.read_text(encoding="utf-8").splitlines()) for f in rs_files)
    assert total_lines < 200, f"Tauri thin shell exceeded 200 Rust lines: {total_lines}"
