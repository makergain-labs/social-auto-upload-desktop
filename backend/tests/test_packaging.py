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
    Package "Sadou-mac-0.1.0.pkg":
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
    app = tmp_path / "撒豆自动投稿.app"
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


def test_trim_python_tree_preserves_patchright_driver(tmp_path: Path) -> None:
    mod = _load_module("build_embedded_python", REPO_ROOT / "packaging" / "build_embedded_python.py")
    root = tmp_path / "python"
    driver_test_file = (
        root
        / "lib"
        / "python3.11"
        / "site-packages"
        / "patchright"
        / "driver"
        / "package"
        / "node_modules"
        / "pkg"
        / "test"
        / "index.js"
    )
    driver_test_file.parent.mkdir(parents=True)
    driver_test_file.write_text("module.exports = {};")
    driver_node = root / "lib" / "python3.11" / "site-packages" / "patchright" / "driver" / "node"
    driver_node.write_bytes(b"node-stub")
    driver_pyc = root / "lib" / "python3.11" / "site-packages" / "patchright" / "driver" / "x.pyc"
    driver_pyc.write_bytes(b"pyc-keep")

    stdlib_test = root / "lib" / "python3.11" / "test" / "big.py"
    stdlib_test.parent.mkdir(parents=True)
    stdlib_test.write_text("x" * 100)
    stdlib_cache = root / "lib" / "python3.11" / "__pycache__"
    stdlib_cache.mkdir(parents=True)

    mod.trim_python_tree(root)
    assert driver_test_file.is_file()
    assert driver_node.is_file()
    assert driver_pyc.is_file()
    assert not stdlib_test.exists()
    assert not stdlib_cache.exists()


def test_build_embedded_python_installs_engine_extra_and_copies_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import tarfile

    mod = _load_module("build_embedded_python", REPO_ROOT / "packaging" / "build_embedded_python.py")
    archive = tmp_path / "fake-python.tar.gz"
    with tarfile.open(archive, "w:gz") as tf:
        data = b"#!/bin/sh\n"
        info = tarfile.TarInfo(name="python/bin/python3")
        info.size = len(data)
        info.mode = 0o755
        tf.addfile(info, io.BytesIO(data))

    backend_dir = tmp_path / "repo" / "backend"
    backend_dir.mkdir(parents=True)
    manifest_src = tmp_path / "repo" / "engine-manifest.json"
    manifest_src.write_text(json.dumps({"schema_version": 1, "platforms": {}}), encoding="utf-8")

    calls: list[tuple[list[str], dict[str, str] | None]] = []

    def fake_run(cmd, check=False, env=None, **kwargs):
        calls.append((list(cmd), env))
        return None

    monkeypatch.setattr(mod.subprocess, "run", fake_run)

    out_with_engine = tmp_path / "out-engine"
    mod.build_embedded_python(
        target="macos-arm64",
        output_dir=out_with_engine,
        backend_dir=backend_dir,
        archive_path=archive,
        install_backend=True,
        include_engine=True,
    )
    assert len(calls) == 1
    cmd, env = calls[0]
    assert cmd[1:] == ["-m", "pip", "install", "--no-compile", f"{backend_dir}[engine]"]
    assert env is not None and env["PYTHONNOUSERSITE"] == "1"
    copied_manifest = out_with_engine / "engine-manifest.json"
    assert copied_manifest.is_file()
    assert json.loads(copied_manifest.read_text(encoding="utf-8"))["schema_version"] == 1

    calls.clear()
    out_no_engine = tmp_path / "out-no-engine"
    mod.build_embedded_python(
        target="macos-arm64",
        output_dir=out_no_engine,
        backend_dir=backend_dir,
        archive_path=archive,
        install_backend=True,
        include_engine=False,
    )
    assert len(calls) == 1
    assert calls[0][0][1:] == ["-m", "pip", "install", "--no-compile", str(backend_dir)]


def test_tauri_shell_resolves_bundled_python_and_waits_for_readiness() -> None:
    lib_rs = (REPO_ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert '"resources"' in lib_rs and '"embedded-python"' in lib_rs
    assert "PYTHONNOUSERSITE" in lib_rs
    assert "PYTHONDONTWRITEBYTECODE" in lib_rs
    assert "default_window_icon" in lib_rs
    assert "TrayIconBuilder" in lib_rs
    assert '#[cfg(target_os = "macos")]' in lib_rs
    assert "RunEvent::Reopen" in lib_rs
    assert "spawn_blocking" in lib_rs
    assert "try_wait" in lib_rs
    assert "remove_file(sau_home().join(\"daemon.json\"))" in lib_rs
