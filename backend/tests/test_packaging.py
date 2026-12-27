from __future__ import annotations

import importlib.util
import json
import plistlib
import struct
import zlib
from pathlib import Path
from xml.etree import ElementTree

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
        "iqiyi",
        "xiaoyuzhou",
    )
    assert len(manifest["platforms"]) == 23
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
    app = tmp_path / "Sadou.app"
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
    # Install, then compile once so the app does not have to on every start.
    assert len(calls) == 2
    assert calls[1][0][1:3] == ["-m", "compileall"] and calls[1][0][-1] == str(out_with_engine)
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
    assert len(calls) == 2
    assert calls[0][0][1:] == ["-m", "pip", "install", "--no-compile", str(backend_dir)]


def test_tauri_shell_resolves_bundled_python_and_waits_for_readiness() -> None:
    lib_rs = (REPO_ROOT / "desktop" / "src-tauri" / "src" / "lib.rs").read_text(encoding="utf-8")
    assert '"resources"' in lib_rs and '"embedded-python"' in lib_rs
    assert "PYTHONNOUSERSITE" in lib_rs
    assert "PYTHONDONTWRITEBYTECODE" in lib_rs
    assert 'include_image!("./icons/tray-icon.png")' in lib_rs
    assert (REPO_ROOT / "desktop" / "src-tauri" / "icons" / "tray-icon.png").is_file()
    # A second start shows the running window, and the single-instance plugin has to come first.
    assert lib_rs.index("tauri_plugin_single_instance::init") < lib_rs.index("tauri_plugin_autostart::init")
    assert 'icon_templated(tauri::include_image!("./icons/tray-icon-macos.png"))' in lib_rs
    assert (REPO_ROOT / "desktop" / "src-tauri" / "icons" / "tray-icon-macos.png").is_file()
    assert "TrayIconBuilder" in lib_rs
    assert '#[cfg(target_os = "macos")]' in lib_rs
    assert "RunEvent::Reopen" in lib_rs
    assert "spawn_blocking" in lib_rs
    assert "try_wait" in lib_rs
    assert "remove_file(sadou_home().join(\"daemon.json\"))" in lib_rs


def test_uninstaller_removes_the_autostart_entry() -> None:
    iss = (REPO_ROOT / "packaging" / "windows" / "installer.iss").read_text(encoding="utf-8-sig")
    for key in (r"CurrentVersion\Run", r"StartupApproved\Run"):
        line = next(line for line in iss.splitlines() if key in line)
        assert 'ValueName: "Sadou"' in line and "uninsdeletevalue" in line


def test_installer_registers_what_windows_notices_need() -> None:
    from sadou.notifier import WINDOWS_APP_ID, build_windows_toast_xml

    iss = (REPO_ROOT / "packaging" / "windows" / "installer.iss").read_text(encoding="utf-8-sig")
    assert rf"AppUserModelId\{WINDOWS_APP_ID}" in iss
    assert r'"Software\Classes\sadou\shell\open\command"' in iss
    build = (REPO_ROOT / "packaging" / "windows" / "build.ps1").read_text(encoding="utf-8")
    assert "notice-icon.png" in iss and "notice-icon.png" in build
    # Whatever is in a title, it stays text.
    xml = build_windows_toast_xml('A & B <c> "d"', "第一行\n\x00第二行", subtitle="")
    root = ElementTree.fromstring(xml)
    assert root.get("launch") == "sadou:open"
    assert [t.text for t in root.iter("text")] == ['A & B <c> "d"', "第一行第二行"]


def _decode_png_rgba(path: Path) -> tuple[int, int, list[tuple[int, int, int, int]]]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos = 8
    width = height = bit_depth = color_type = interlace = 0
    idat = bytearray()
    while pos < len(data):
        length = struct.unpack(">I", data[pos : pos + 4])[0]
        ctype = data[pos + 4 : pos + 8]
        chunk = data[pos + 8 : pos + 8 + length]
        pos += 12 + length
        if ctype == b"IHDR":
            width, height, bit_depth, color_type, _comp, _filt, interlace = struct.unpack(
                ">IIBBBBB", chunk
            )
        elif ctype == b"IDAT":
            idat.extend(chunk)
        elif ctype == b"IEND":
            break
    assert bit_depth == 8 and color_type == 6 and interlace == 0
    raw = zlib.decompress(bytes(idat))
    bpp = 4
    stride = width * bpp
    rows: list[bytearray] = []
    offset = 0
    for _ in range(height):
        ftype = raw[offset]
        offset += 1
        row = bytearray(raw[offset : offset + stride])
        offset += stride
        prev = rows[-1] if rows else bytearray(stride)
        if ftype == 1:  # Sub
            for i in range(bpp, stride):
                row[i] = (row[i] + row[i - bpp]) & 0xFF
        elif ftype == 2:  # Up
            for i in range(stride):
                row[i] = (row[i] + prev[i]) & 0xFF
        elif ftype == 3:  # Average
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                row[i] = (row[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:  # Paeth
            for i in range(stride):
                a = row[i - bpp] if i >= bpp else 0
                b = prev[i]
                c = prev[i - bpp] if i >= bpp else 0
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                pr = a if pa <= pb and pa <= pc else (b if pb <= pc else c)
                row[i] = (row[i] + pr) & 0xFF
        elif ftype != 0:
            raise AssertionError(f"Unsupported PNG filter type: {ftype}")
        rows.append(row)
    pixels = [
        (row[i], row[i + 1], row[i + 2], row[i + 3])
        for row in rows
        for i in range(0, stride, bpp)
    ]
    return width, height, pixels


def test_macos_tray_icon_is_monochrome_retina_template() -> None:
    icon_path = REPO_ROOT / "desktop" / "src-tauri" / "icons" / "tray-icon-macos.png"
    assert icon_path.is_file()
    width, height, pixels = _decode_png_rgba(icon_path)
    assert (width, height) == (44, 44)
    alphas = [a for _, _, _, a in pixels]
    assert 0 in alphas
    assert 255 in alphas
    for r, g, b, a in pixels:
        if a > 0:
            assert (r, g, b) == (0, 0, 0)
    xs = [idx % width for idx, (_, _, _, a) in enumerate(pixels) if a > 0]
    ys = [idx // width for idx, (_, _, _, a) in enumerate(pixels) if a > 0]
    min_x, max_x = min(xs), max(xs)
    min_y, max_y = min(ys), max(ys)
    assert min_x > 0 and max_x < width - 1
    assert min_y > 0 and max_y < height - 1
    assert (max_x - min_x + 1) >= 26
    assert (max_y - min_y + 1) >= 26


def test_tauri_build_script_tracks_icon_changes() -> None:
    build_rs = (REPO_ROOT / "desktop" / "src-tauri" / "build.rs").read_text(encoding="utf-8")
    assert 'watch_dir(Path::new("icons"))' in build_rs
    assert 'println!("cargo:rerun-if-changed={}", dir.display())' in build_rs
    assert 'println!("cargo:rerun-if-changed={}", path.display())' in build_rs
    assert "tauri_build::build()" in build_rs


def test_native_bundle_icons() -> None:
    root = REPO_ROOT / "desktop" / "src-tauri"
    config = json.loads((root / "tauri.conf.json").read_text(encoding="utf-8"))
    icons = config["bundle"]["icon"]
    assert {"icons/icon.icns", "icons/icon.ico", "icons/icon.png"} <= set(icons)
    for icon in icons:
        assert (root / icon).is_file(), icon
    mac = (root / "icons/icon.icns").read_bytes()
    assert struct.unpack(">4sI", mac[:8]) == (b"icns", len(mac))
    win = (root / "icons/icon.ico").read_bytes()
    reserved, kind, count = struct.unpack("<HHH", win[:6])
    assert (reserved, kind) == (0, 1)
    sizes = set()
    for i in range(count):
        w, h, _, _, _, _, length, offset = struct.unpack_from("<BBBBHHII", win, 6 + i * 16)
        assert w == h and length > 0 and offset + length <= len(win)
        sizes.add(w or 256)
    assert {16, 32, 48, 256} <= sizes


def test_trim_python_tree_removes_patchright_local_browsers(tmp_path: Path) -> None:
    mod = _load_module("build_embedded_python", REPO_ROOT / "packaging" / "build_embedded_python.py")
    root = tmp_path / "python"
    driver_dir = root / "lib" / "python3.11" / "site-packages" / "patchright" / "driver"
    driver_node = driver_dir / "node"
    driver_node.parent.mkdir(parents=True)
    driver_node.write_bytes(b"node-stub")
    driver_test = driver_dir / "package" / "node_modules" / "pkg" / "test" / "index.js"
    driver_test.parent.mkdir(parents=True)
    driver_test.write_text("module.exports = {};")
    local_browsers = driver_dir / "package" / ".local-browsers" / "chromium-1234"
    local_browsers.mkdir(parents=True)
    (local_browsers / "chrome").write_bytes(b"x" * 2048)

    stats = mod.trim_python_tree(root)
    assert stats["removed_dirs"] >= 1
    assert not (driver_dir / "package" / ".local-browsers").exists()
    assert driver_node.is_file()
    assert driver_test.is_file()


def test_validate_app_archive_layout_and_security(tmp_path: Path) -> None:
    import os
    import stat
    import zipfile

    mod = _load_module(
        "validate_app_archive", REPO_ROOT / "packaging" / "macos" / "validate_app_archive.py"
    )
    app = mod.DEFAULT_APP_NAME

    def make_zip(name: str, entries: list[tuple[str, bytes, bool]]) -> Path:
        zpath = tmp_path / name
        with zipfile.ZipFile(zpath, "w") as zf:
            for arcname, data, is_link in entries:
                info = zipfile.ZipInfo()
                info.filename = arcname
                if is_link:
                    info.external_attr = (stat.S_IFLNK | 0o777) << 16
                else:
                    info.external_attr = (stat.S_IFREG | 0o644) << 16
                zf.writestr(info, data)
        return zpath

    # Valid archive with __MACOSX and internal relative symlink
    good = make_zip(
        "good.zip",
        [
            (f"{app}/Contents/Info.plist", b"<plist/>", False),
            (f"{app}/Contents/Frameworks/Foo.framework/Current", b"Versions/A", True),
            (f"__MACOSX/{app}/._Contents", b"meta", False),
        ],
    )
    mod.validate(good)

    # Wrong root directory
    bad_root = make_zip("bad_root.zip", [("Other.app/Contents/Info.plist", b"", False)])
    with pytest.raises(ValueError, match="layout"):
        mod.validate(bad_root)

    # Path traversal (..)
    bad_dotdot = make_zip(
        "bad_dotdot.zip",
        [
            (f"{app}/Contents/Info.plist", b"", False),
            (f"{app}/../evil", b"", False),
        ],
    )
    with pytest.raises(ValueError, match="layout"):
        mod.validate(bad_dotdot)

    # Backslash path (macOS ZIP check; Python zipfile on Windows normalizes '\\' to '/' on read)
    if os.name != "nt":
        bad_backslash = make_zip(
            "bad_backslash.zip",
            [(f"{app}/Contents/Info.plist", b"", False)],
        )
        raw_zip = bad_backslash.read_bytes()
        assert b"/Contents/Info.plist" in raw_zip
        bad_backslash.write_bytes(raw_zip.replace(b"/Contents/Info.plist", b"\\Contents\\Info.plist"))
        with pytest.raises(ValueError, match="unsafe path"):
            mod.validate(bad_backslash)

    # Duplicate normalized entry
    bad_dup = make_zip(
        "bad_dup.zip",
        [
            (f"{app}/Contents/Info.plist", b"", False),
            (f"{app}/Contents/Info.plist/", b"", False),
        ],
    )
    with pytest.raises(ValueError, match="layout"):
        mod.validate(bad_dup)

    # Escaping relative symlink
    bad_escape = make_zip(
        "bad_escape.zip",
        [
            (f"{app}/Contents/Info.plist", b"", False),
            (f"{app}/Contents/bad", b"../../../etc/passwd", True),
        ],
    )
    with pytest.raises(ValueError, match="escapes"):
        mod.validate(bad_escape)

    # Absolute symlink
    bad_abs = make_zip(
        "bad_abs.zip",
        [
            (f"{app}/Contents/Info.plist", b"", False),
            (f"{app}/Contents/bad", b"/etc/passwd", True),
        ],
    )
    with pytest.raises(ValueError, match="unsafe"):
        mod.validate(bad_abs)

    # Entry traversing symlink directory
    bad_through_link = make_zip(
        "bad_through_link.zip",
        [
            (f"{app}/Contents/Info.plist", b"", False),
            (f"{app}/Contents/Link", b"Resources", True),
            (f"{app}/Contents/Link/evil", b"x", False),
        ],
    )
    with pytest.raises(ValueError, match="traverses symlink"):
        mod.validate(bad_through_link)

    # Missing Info.plist
    bad_missing = make_zip("bad_missing.zip", [(f"{app}/Contents/MacOS/sadou", b"bin", False)])
    with pytest.raises(ValueError, match="Info.plist"):
        mod.validate(bad_missing)

    # macOS ditto-style UTF-8 filename without ZIP UTF-8 flag bit 11 (0x800)
    ditto_zip = tmp_path / "ditto_utf8.zip"
    with zipfile.ZipFile(ditto_zip, "w") as zf:
        info = zipfile.ZipInfo(f"{app}/Contents/Info.plist")
        info.external_attr = (stat.S_IFREG | 0o644) << 16
        zf.writestr(info, b"<plist/>")
    raw = bytearray(ditto_zip.read_bytes())
    # Clear flag bit 11 (0x0800) in local file header (offset 6) and central directory header (+8)
    lh_idx = raw.index(b"PK\x03\x04")
    lh_flags = struct.unpack_from("<H", raw, lh_idx + 6)[0]
    struct.pack_into("<H", raw, lh_idx + 6, lh_flags & ~0x800)
    cd_idx = raw.index(b"PK\x01\x02")
    cd_flags = struct.unpack_from("<H", raw, cd_idx + 8)[0]
    struct.pack_into("<H", raw, cd_idx + 8, cd_flags & ~0x800)
    ditto_zip.write_bytes(bytes(raw))
    mod.validate(ditto_zip)


def test_validate_app_archive_handles_ditto_utf8_without_flag_bit(tmp_path: Path) -> None:
    import stat
    import struct
    import subprocess as _sp
    import sys
    import zipfile

    mod = _load_module(
        "validate_app_archive", REPO_ROOT / "packaging" / "macos" / "validate_app_archive.py"
    )
    app = mod.DEFAULT_APP_NAME
    assert app == "Sadou.app"
    utf8_app = "撒豆测试.app"

    def clear_utf8_flag_bits(raw: bytes) -> bytes:
        buf = bytearray(raw)
        i = 0
        while True:
            pos = buf.find(b"PK\x03\x04", i)
            if pos == -1 or pos + 8 > len(buf):
                break
            flags = struct.unpack_from("<H", buf, pos + 6)[0]
            struct.pack_into("<H", buf, pos + 6, flags & ~0x0800)
            i = pos + 4
        i = 0
        while True:
            pos = buf.find(b"PK\x01\x02", i)
            if pos == -1 or pos + 10 > len(buf):
                break
            flags = struct.unpack_from("<H", buf, pos + 8)[0]
            struct.pack_into("<H", buf, pos + 8, flags & ~0x0800)
            i = pos + 4
        return bytes(buf)

    # Synthetic UTF-8 archive with bit 11 cleared (simulates macOS ditto output)
    zpath = tmp_path / "ditto_sim.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        plist_info = zipfile.ZipInfo(f"{utf8_app}/Contents/Info.plist")
        plist_info.external_attr = (stat.S_IFREG | 0o644) << 16
        zf.writestr(plist_info, b"<plist/>")
        link_info = zipfile.ZipInfo(f"{utf8_app}/Contents/Frameworks/Foo.framework/Current")
        link_info.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(link_info, b"Versions/A")
    zpath.write_bytes(clear_utf8_flag_bits(zpath.read_bytes()))

    with zipfile.ZipFile(zpath) as zf:
        assert any((info.flag_bits & 0x0800) == 0 and info.filename != mod._decode_zip_entry_name(info) for info in zf.infolist())
    mod.validate(zpath, expected_app_name=utf8_app)

    # Invalid UTF-8 bytes with bit 11 cleared must still fail validation
    bad_utf8 = tmp_path / "bad_utf8.zip"
    with zipfile.ZipFile(bad_utf8, "w") as zf:
        bad_info = zipfile.ZipInfo("x.app/Contents/Info.plist")
        bad_info.external_attr = (stat.S_IFREG | 0o644) << 16
        zf.writestr(bad_info, b"<plist/>")
    raw = bytearray(clear_utf8_flag_bits(bad_utf8.read_bytes()))
    raw = raw.replace(b"x.app", b"\xff\xfe.ap")
    bad_utf8.write_bytes(bytes(raw))
    with pytest.raises((ValueError, UnicodeDecodeError)):
        mod.validate(bad_utf8)

    # Real macOS ditto archive check (both UTF-8 non-ASCII and default Sadou.app)
    if sys.platform == "darwin":
        app_dir = tmp_path / utf8_app
        (app_dir / "Contents").mkdir(parents=True)
        (app_dir / "Contents" / "Info.plist").write_text("<plist/>", encoding="utf-8")
        ditto_zip = tmp_path / "real_ditto.zip"
        _sp.run(
            ["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(app_dir), str(ditto_zip)],
            check=True,
        )
        mod.validate(ditto_zip, expected_app_name=utf8_app)

        sadou_dir = tmp_path / app
        (sadou_dir / "Contents").mkdir(parents=True)
        (sadou_dir / "Contents" / "Info.plist").write_text("<plist/>", encoding="utf-8")
        sadou_zip = tmp_path / "sadou_ditto.zip"
        _sp.run(
            ["ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", str(sadou_dir), str(sadou_zip)],
            check=True,
        )
        mod.validate(sadou_zip)


def test_audit_app_identity_checks_version_plist_and_codesign(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess as _sp

    mod = _load_module("audit_native_app", REPO_ROOT / "packaging" / "macos" / "audit_native_app.py")
    app = tmp_path / "Sadou.app"
    (app / "Contents" / "Resources").mkdir(parents=True)
    version_file = app / "Contents" / "Resources" / "VERSION"
    plist_file = app / "Contents" / "Info.plist"

    def write_identity(
        *,
        ver_text: str = "0.2.0",
        short_ver: str = "0.2.0",
        bundle_id: str = "com.makergain.sadou",
        name: str = "Sadou",
        display_name: str = "Sadou",
    ) -> None:
        version_file.write_text(ver_text + "\n", encoding="utf-8")
        plist_file.write_bytes(
            plistlib.dumps(
                {
                    "CFBundleIdentifier": bundle_id,
                    "CFBundleName": name,
                    "CFBundleDisplayName": display_name,
                    "CFBundleShortVersionString": short_ver,
                }
            )
        )

    write_identity()
    mod.audit_app_identity(app, expected_version="0.2.0")
    mod.audit_app_identity(app, expected_version="v0.2.0")

    # Mismatched VERSION
    write_identity(ver_text="0.1.9")
    with pytest.raises(ValueError, match="VERSION mismatch"):
        mod.audit_app_identity(app, expected_version="0.2.0")

    # Mismatched bundle ID / display name / short version
    write_identity(bundle_id="com.example.wrong")
    with pytest.raises(ValueError, match="CFBundleIdentifier"):
        mod.audit_app_identity(app, expected_version="0.2.0")

    write_identity(display_name="Wrong Name")
    with pytest.raises(ValueError, match="CFBundleDisplayName"):
        mod.audit_app_identity(app, expected_version="0.2.0")

    write_identity(short_ver="0.1.0")
    with pytest.raises(ValueError, match="CFBundleShortVersionString"):
        mod.audit_app_identity(app, expected_version="0.2.0")

    # Missing Info.plist
    plist_file.unlink()
    with pytest.raises(ValueError, match="Missing Info.plist"):
        mod.audit_app_identity(app, expected_version="0.2.0")

    # codesign pass/fail
    write_identity()
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda *a, **kw: _sp.CompletedProcess(a[0], 0, "", ""),
    )
    mod.audit_app_identity(app, expected_version="0.2.0", verify_codesign=True)

    monkeypatch.setattr(
        mod.subprocess,
        "run",
        lambda *a, **kw: _sp.CompletedProcess(a[0], 1, "", "code object is not signed at all"),
    )
    with pytest.raises(ValueError, match="codesign verification failed"):
        mod.audit_app_identity(app, expected_version="0.2.0", verify_codesign=True)


def test_audit_patchright_driver_checks_minos_dylibs_and_local_browsers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess as _sp

    mod = _load_module("audit_native_app", REPO_ROOT / "packaging" / "macos" / "audit_native_app.py")
    root = tmp_path / "embedded-python"
    driver_dir = root / "lib" / "python3.11" / "site-packages" / "patchright" / "driver"
    driver_dir.mkdir(parents=True)
    node_bin = driver_dir / "node"
    node_bin.write_bytes(b"fake-macho-node")

    def fake_run_factory(
        *,
        archs: str = "arm64",
        otool_L: str = "/node:\n\t/usr/lib/libSystem.B.dylib (compatibility version 1.0.0)\n",
        otool_l: str = "      cmd LC_BUILD_VERSION\n platform 1\n    minos 13.5\n",
    ):
        def _run(cmd, **kw):
            if cmd[0] == "lipo":
                return _sp.CompletedProcess(cmd, 0, archs + "\n", "")
            if cmd[0] == "otool" and cmd[1] == "-L":
                return _sp.CompletedProcess(cmd, 0, otool_L, "")
            if cmd[0] == "otool" and cmd[1] == "-l":
                return _sp.CompletedProcess(cmd, 0, otool_l, "")
            raise AssertionError(f"Unexpected command: {cmd}")

        return _run

    # Default ceiling (14.0) accepts upstream Node 24 (minos 13.5) and 14.0
    monkeypatch.setattr(mod.subprocess, "run", fake_run_factory())
    info = mod.audit_patchright_driver(root, expected_arch="arm64")
    assert info["minos"] == "13.5"

    monkeypatch.setattr(
        mod.subprocess,
        "run",
        fake_run_factory(
            otool_l="      cmd LC_BUILD_VERSION\n platform 1\n    minos 14.0\n",
        ),
    )
    info = mod.audit_patchright_driver(root, expected_arch="arm64")
    assert info["minos"] == "14.0"

    # Legacy LC_VERSION_MIN_MACOSX 10.15 passes against default 14.0
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        fake_run_factory(
            archs="x86_64",
            otool_l="      cmd LC_VERSION_MIN_MACOSX\n  version 10.15\n      sdk 11.1\n",
        ),
    )
    info = mod.audit_patchright_driver(root, expected_arch="x86_64")
    assert info["minos"] == "10.15"

    # minos 15.0 is rejected against default 14.0
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        fake_run_factory(
            otool_l="      cmd LC_BUILD_VERSION\n platform 1\n    minos 15.0\n",
        ),
    )
    with pytest.raises(ValueError, match="requires macOS 15.0"):
        mod.audit_patchright_driver(root, expected_arch="arm64")

    # Node 24 minos 13.5 is rejected if an explicit 12.0 ceiling is requested
    monkeypatch.setattr(mod.subprocess, "run", fake_run_factory())
    with pytest.raises(ValueError, match="requires macOS 13.5"):
        mod.audit_patchright_driver(root, expected_arch="arm64", max_min_macos="12.0")

    # Homebrew external dylib is rejected
    monkeypatch.setattr(
        mod.subprocess,
        "run",
        fake_run_factory(
            otool_L="/node:\n\t/opt/homebrew/opt/openssl@3/lib/libcrypto.3.dylib (compatibility version 3.0.0)\n",
        ),
    )
    with pytest.raises(ValueError, match="non-system dylibs"):
        mod.audit_patchright_driver(root, expected_arch="arm64")

    # Wrong arch is rejected
    monkeypatch.setattr(mod.subprocess, "run", fake_run_factory(archs="x86_64"))
    with pytest.raises(ValueError, match="missing arch arm64"):
        mod.audit_patchright_driver(root, expected_arch="arm64")

    # Bundled .local-browsers is rejected
    (driver_dir / "package" / ".local-browsers").mkdir(parents=True)
    monkeypatch.setattr(mod.subprocess, "run", fake_run_factory())
    with pytest.raises(ValueError, match="local-browsers"):
        mod.audit_patchright_driver(root, expected_arch="arm64")


def test_packaging_scripts_adapted_to_sadou_and_clean() -> None:
    packaging_dir = REPO_ROOT / "packaging"
    candidates = [
        p
        for p in packaging_dir.rglob("*")
        if p.is_file()
        and (
            p.suffix in (".sh", ".py", ".ps1", ".iss")
            or p.parent == packaging_dir / "macos" / "pkg-scripts"
        )
    ]
    assert candidates
    for path in candidates:
        text = path.read_text(encoding="utf-8")
        assert "awesome-short-video-maker" not in text.lower(), (
            f"Stale template reference found in {path.relative_to(REPO_ROOT)}"
        )

    for rel in ("packaging/macos/build_native_app.sh", "packaging/macos/package-universal-release.sh"):
        content = (REPO_ROOT / rel).read_text(encoding="utf-8")
        assert "com.makergain.sadou" in content
        assert 'APP_NAME="Sadou"' in content
        assert "撒豆自动投稿" not in content

    build_native = (REPO_ROOT / "packaging/macos/build_native_app.sh").read_text(encoding="utf-8")
    assert "import sadou, sadou.daemon, sadou.cli, sadou.mcp_server" in build_native
    assert "SADOU_DRIVER_MAX_MIN_MACOS" in build_native

    preinstall = (REPO_ROOT / "packaging/macos/pkg-scripts/universal-preinstall").read_text(
        encoding="utf-8"
    )
    assert 'APP_BUNDLE="/Applications/Sadou.app"' in preinstall
    assert "撒豆自动投稿" not in preinstall

    postinstall = (REPO_ROOT / "packaging/macos/pkg-scripts/universal-postinstall").read_text(
        encoding="utf-8"
    )
    assert 'APP_NAME="Sadou"' in postinstall
    assert "撒豆自动投稿" not in postinstall
    assert "sadou.cli" in postinstall
    assert "sadou.mcp_server" in postinstall
    assert "/usr/local/bin/sadou" in postinstall
    assert "SADOU_SKIP_CODESIGN_VERIFY" in postinstall

    win_build = (REPO_ROOT / "packaging/windows/build.ps1").read_text(encoding="utf-8")
    assert "sadou.exe" in win_build
    assert "Sadou-Setup-$CleanVer.exe" in win_build
    assert '"/DAppVersion=$CleanVer"' in win_build
    assert "sadou.cli" in win_build
    assert "sadou.mcp_server" in win_build
    assert "import sadou, sadou.daemon, sadou.cli, sadou.mcp_server" in win_build
    assert "撒豆自动投稿" not in win_build
    assert "ChineseSimplified.isl" not in win_build

    win_iss = (REPO_ROOT / "packaging/windows/installer.iss").read_text(encoding="utf-8-sig")
    assert '#define MyAppName      "Sadou"' in win_iss
    assert "sadou.exe" in win_iss
    assert "Sadou-Setup-" in win_iss
    assert r"SetupIconFile=..\..\desktop\src-tauri\icons\icon.ico" in win_iss
    assert "compiler:Default.isl" in win_iss
    assert "{cm:UninstallProgram,{#MyAppName}}" in win_iss
    assert "{cm:LaunchProgram,{#MyAppName}}" in win_iss
    assert "撒豆自动投稿" not in win_iss
    # The product name stays English, the wizard itself follows the Windows language.
    assert r"languages\ChineseSimplified.isl" in win_iss
    for name in ("installer.iss", "languages/ChineseSimplified.isl"):
        # Without a BOM the compiler may read the Chinese text in the wrong encoding.
        assert (REPO_ROOT / "packaging/windows" / name).read_bytes().startswith(b"\xef\xbb\xbf")

    tauri_conf = json.loads((REPO_ROOT / "desktop/src-tauri/tauri.conf.json").read_text(encoding="utf-8"))
    assert tauri_conf["productName"] == "Sadou"


def test_sadou_runtime_imports_declared_in_pyproject() -> None:
    import tomllib

    pyproject = tomllib.loads((REPO_ROOT / "backend" / "pyproject.toml").read_text(encoding="utf-8"))
    core_deps = {
        dep.split(">=")[0].split("<")[0].split("==")[0].split("[")[0].strip().lower()
        for dep in pyproject["project"]["dependencies"]
    }
    for required in ("fastapi", "uvicorn", "pydantic", "httpx"):
        assert required in core_deps, f"Missing core runtime dependency {required!r} in pyproject.toml"


def test_universal_pkg_packageinfo_audit_allows_empty_relocate_tags(tmp_path: Path) -> None:
    import subprocess
    import sys

    script = (REPO_ROOT / "packaging" / "macos" / "package-universal-release.sh").read_text(
        encoding="utf-8"
    )
    marker = 'python3 - "$PKG_AUDIT_ROOT/PackageInfo" <<\'PY\'\n'
    start = script.index(marker) + len(marker)
    end = script.index("\nPY\n", start)
    snippet = script[start:end]

    cases = [
        (
            "valid_empty_containers",
            """<pkg-info overwrite-permissions="true" relocatable="false" identifier="com.makergain.sadou.universal" version="0.1.0-alpha.1">
  <payload numberOfFiles="13" installKBytes="3"/>
  <bundle-version/>
  <upgrade-bundle/>
  <update-bundle/>
  <atomic-update-bundle/>
  <strict-identifier/>
  <relocate/>
</pkg-info>""",
            True,
        ),
        (
            "relocatable_true",
            """<pkg-info relocatable="true" identifier="com.makergain.sadou.universal">
  <relocate/>
</pkg-info>""",
            False,
        ),
        (
            "relocate_with_bundle",
            """<pkg-info relocatable="false" identifier="com.makergain.sadou.universal">
  <relocate><bundle id="com.makergain.sadou"/></relocate>
</pkg-info>""",
            False,
        ),
        (
            "direct_bundle",
            """<pkg-info relocatable="false" identifier="com.makergain.sadou.universal">
  <bundle id="com.makergain.sadou"/>
</pkg-info>""",
            False,
        ),
    ]

    for name, xml_content, should_pass in cases:
        xml_path = tmp_path / f"{name}.xml"
        xml_path.write_text(xml_content, encoding="utf-8")
        proc = subprocess.run(
            [sys.executable, "-c", snippet, str(xml_path)],
            capture_output=True,
            text=True,
        )
        if should_pass:
            assert proc.returncode == 0, f"{name} unexpectedly failed: {proc.stderr}"
        else:
            assert proc.returncode != 0, f"{name} unexpectedly passed"
