#!/usr/bin/env python3
"""Audit macOS .app bundle Mach-O architecture, driver compatibility, identity, and secrets.

Adapted from Awesome-short-video-maker's battle-tested release audit.
"""

from __future__ import annotations

import argparse
import os
import plistlib
import re
import subprocess
from pathlib import Path

MACHO_MAGIC = {
    bytes.fromhex(value)
    for value in (
        "feedface",
        "cefaedfe",
        "feedfacf",
        "cffaedfe",
        "cafebabe",
        "bebafeca",
        "cafebabf",
        "bfbafeca",
    )
}

FORBIDDEN_FILENAMES = {
    "daemon.token",
    "daemon.json",
    "state.db",
    "state.db-wal",
    "state.db-shm",
    ".env",
    "private_key.pem",
}
FORBIDDEN_SUFFIXES = (".p12", ".cer", ".mobileprovision")
DEFAULT_BUNDLE_ID = "com.makergain.saudesktop"
DEFAULT_APP_NAME = "撒豆自动投稿"
VERSION_RE = re.compile(r"^\d+(?:\.\d+)*$")


def parse_version_tuple(version: str) -> tuple[int, ...]:
    """Parse a dotted numeric macOS version string into an integer tuple."""
    cleaned = version.strip()
    if not VERSION_RE.match(cleaned):
        raise ValueError(f"Invalid dotted version string: {version!r}")
    return tuple(int(part) for part in cleaned.split("."))


def parse_otool_min_macos(otool_l_output: str) -> str | None:
    """Extract minimum macOS version from `otool -l` output.

    Checks LC_BUILD_VERSION (`minos`) first, then falls back to legacy
    LC_VERSION_MIN_MACOSX (`version`).
    """
    in_build_version = False
    in_legacy_min = False
    legacy_version: str | None = None
    for line in otool_l_output.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[0] == "cmd":
            in_build_version = parts[1] == "LC_BUILD_VERSION"
            in_legacy_min = parts[1] == "LC_VERSION_MIN_MACOSX"
            continue
        if in_build_version and len(parts) >= 2 and parts[0] == "minos":
            return parts[1]
        if in_legacy_min and len(parts) >= 2 and parts[0] == "version" and legacy_version is None:
            legacy_version = parts[1]
    return legacy_version


def read_macho_min_macos(binary: Path) -> str | None:
    """Read the minimum macOS deployment version recorded in a Mach-O binary."""
    res = subprocess.run(
        ["otool", "-l", str(binary)],
        capture_output=True,
        text=True,
        check=True,
    )
    return parse_otool_min_macos(res.stdout)


def parse_external_dylibs(otool_L_output: str) -> list[str]:
    """Return non-system, non-relative dylib install names from `otool -L` output."""
    external: list[str] = []
    lines = otool_L_output.splitlines()
    for line in lines[1:]:
        stripped = line.strip()
        if not stripped:
            continue
        dylib = stripped.split()[0]
        if not dylib.startswith(("/usr/lib/", "/System/Library/", "@")):
            external.append(dylib)
    return external


def find_external_dylibs(binary: Path) -> list[str]:
    """Return non-system, non-relative dylibs linked by a Mach-O binary."""
    res = subprocess.run(
        ["otool", "-L", str(binary)],
        capture_output=True,
        text=True,
        check=True,
    )
    return parse_external_dylibs(res.stdout)


def find_patchright_driver_nodes(root: Path) -> list[Path]:
    """Locate bundled `patchright/driver/node` binaries under root."""
    nodes: list[Path] = []
    for current_root, _dirs, files in os.walk(root):
        cur = Path(current_root)
        if cur.name == "driver" and cur.parent.name == "patchright" and "node" in files:
            candidate = cur / "node"
            if not candidate.is_symlink():
                nodes.append(candidate)
    return sorted(nodes)


def _find_patchright_local_browsers(root: Path) -> list[Path]:
    found: list[Path] = []
    for current_root, dirs, _files in os.walk(root):
        cur = Path(current_root)
        if (
            cur.name == "package"
            and cur.parent.name == "driver"
            and cur.parent.parent.name == "patchright"
            and ".local-browsers" in dirs
        ):
            found.append(cur / ".local-browsers")
    return sorted(found)


def audit_patchright_driver(
    root: Path,
    *,
    expected_arch: str | None = None,
    max_min_macos: str = "14.0",
    require_driver: bool = False,
) -> dict[str, str]:
    """Verify bundled patchright driver node binary architecture, portability, and minos."""
    max_tuple = parse_version_tuple(max_min_macos)
    local_browsers = _find_patchright_local_browsers(root)
    if local_browsers:
        joined = ", ".join(str(p) for p in local_browsers)
        raise ValueError(f"Bundled patchright browser cache must be removed: {joined}")

    nodes = find_patchright_driver_nodes(root)
    if not nodes:
        if require_driver:
            raise ValueError(f"Missing patchright driver node binary under {root}")
        return {}

    last_info: dict[str, str] = {}
    errors: list[str] = []
    for node_bin in nodes:
        if expected_arch is not None:
            res = subprocess.run(
                ["lipo", "-archs", str(node_bin)],
                capture_output=True,
                text=True,
                check=False,
            )
            archs = res.stdout.split()
            if res.returncode != 0 or expected_arch not in archs:
                errors.append(
                    f"Patchright driver node missing arch {expected_arch}: "
                    f"{node_bin} (found: {res.stdout.strip()})"
                )
        try:
            ext_dylibs = find_external_dylibs(node_bin)
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append(f"Failed inspecting dylibs for {node_bin}: {exc}")
            ext_dylibs = []
        if ext_dylibs:
            errors.append(
                f"Patchright driver node links non-system dylibs ({', '.join(ext_dylibs)}): "
                f"{node_bin}"
            )
        try:
            minos = read_macho_min_macos(node_bin)
        except (OSError, subprocess.SubprocessError) as exc:
            errors.append(f"Failed reading min macOS version for {node_bin}: {exc}")
            continue
        if minos is None:
            errors.append(f"Could not determine min macOS version for {node_bin}")
            continue
        try:
            minos_tuple = parse_version_tuple(minos)
        except ValueError as exc:
            errors.append(f"Invalid min macOS version for {node_bin}: {exc}")
            continue
        if minos_tuple > max_tuple:
            errors.append(
                f"Patchright driver node requires macOS {minos}, exceeding max {max_min_macos}: "
                f"{node_bin}"
            )
        last_info = {"node": str(node_bin), "minos": minos}

    if errors:
        raise ValueError("\n".join(errors))
    return last_info


def audit_app_identity(
    app: Path,
    *,
    expected_version: str,
    expected_bundle_id: str = DEFAULT_BUNDLE_ID,
    expected_name: str = DEFAULT_APP_NAME,
    verify_codesign: bool = False,
) -> None:
    """Validate app VERSION file, Info.plist identity fields, and optional codesign status."""
    clean_version = expected_version.strip().lstrip("vV")
    errors: list[str] = []

    version_file = app / "Contents" / "Resources" / "VERSION"
    if not version_file.is_file():
        errors.append(f"Missing VERSION file: {version_file}")
    else:
        actual_version = version_file.read_text(encoding="utf-8").strip()
        if actual_version != clean_version:
            errors.append(
                f"VERSION mismatch: expected {clean_version}, found {actual_version}"
            )

    info_plist = app / "Contents" / "Info.plist"
    if not info_plist.is_file():
        errors.append(f"Missing Info.plist: {info_plist}")
    else:
        try:
            plist = plistlib.loads(info_plist.read_bytes())
        except (OSError, plistlib.InvalidFileException) as exc:
            errors.append(f"Failed parsing Info.plist: {exc}")
            plist = {}
        if isinstance(plist, dict) and plist:
            checks = (
                ("CFBundleIdentifier", expected_bundle_id),
                ("CFBundleName", expected_name),
                ("CFBundleDisplayName", expected_name),
                ("CFBundleShortVersionString", clean_version),
            )
            for key, expected_val in checks:
                actual_val = plist.get(key)
                if actual_val != expected_val:
                    errors.append(
                        f"Info.plist {key} mismatch: expected {expected_val!r}, "
                        f"found {actual_val!r}"
                    )

    if verify_codesign:
        res = subprocess.run(
            ["/usr/bin/codesign", "--verify", "--deep", "--strict", str(app)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            detail = (res.stderr or res.stdout).strip()
            errors.append(f"codesign verification failed for {app}: {detail}")

    if errors:
        raise ValueError("\n".join(errors))


def audit(app: Path, expected_arch: str | None = None) -> int:
    """Validate that no secrets leaked into the bundle and all Mach-O files support expected_arch."""
    macho_count = 0
    errors: list[str] = []

    for root, _dirs, files in os.walk(app):
        directory = Path(root)
        for name in files:
            candidate = directory / name
            if candidate.is_symlink():
                continue
            if name in FORBIDDEN_FILENAMES or name.endswith(FORBIDDEN_SUFFIXES):
                errors.append(f"Forbidden secret/state file bundled: {candidate}")
            if expected_arch is None:
                continue
            try:
                with candidate.open("rb") as stream:
                    magic = stream.read(4)
            except OSError as exc:
                errors.append(f"Failed reading {candidate}: {exc}")
                continue
            if magic not in MACHO_MAGIC:
                continue
            desc = subprocess.check_output(["file", "-b", str(candidate)], text=True)
            if "Mach-O" not in desc:
                continue
            macho_count += 1
            res = subprocess.run(
                ["lipo", "-archs", str(candidate)],
                capture_output=True,
                text=True,
                check=False,
            )
            archs = res.stdout.split()
            if res.returncode != 0 or expected_arch not in archs:
                errors.append(
                    f"Mach-O missing arch {expected_arch}: {candidate} (found: {res.stdout.strip()})"
                )

    if expected_arch is not None and macho_count == 0:
        errors.append(f"No Mach-O binaries found inside {app}")

    if errors:
        raise ValueError("\n".join(errors))
    return macho_count


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("app", type=Path)
    parser.add_argument("arch", nargs="?", choices=("x86_64", "arm64"))
    parser.add_argument("--expected-version", default=None)
    parser.add_argument("--expected-bundle-id", default=DEFAULT_BUNDLE_ID)
    parser.add_argument("--expected-name", default=DEFAULT_APP_NAME)
    parser.add_argument("--verify-codesign", action="store_true")
    parser.add_argument("--max-driver-macos", default="14.0")
    parser.add_argument("--check-driver", action="store_true")
    parser.add_argument("--driver-only", action="store_true")
    parser.add_argument("--require-driver", action="store_true")
    parser.add_argument("--skip-driver-macos-check", action="store_true")
    args = parser.parse_args()
    try:
        if not args.driver_only:
            count = audit(args.app, args.arch)
        else:
            count = 0
        if args.expected_version is not None:
            audit_app_identity(
                args.app,
                expected_version=args.expected_version,
                expected_bundle_id=args.expected_bundle_id,
                expected_name=args.expected_name,
                verify_codesign=args.verify_codesign,
            )
        should_check_driver = (
            args.driver_only
            or args.check_driver
            or (args.arch is not None and not args.skip_driver_macos_check)
        )
        driver_info: dict[str, str] = {}
        if should_check_driver and not args.skip_driver_macos_check:
            driver_info = audit_patchright_driver(
                args.app,
                expected_arch=args.arch,
                max_min_macos=args.max_driver_macos,
                require_driver=args.require_driver,
            )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"[ERROR] App audit failed:\n{exc}")
        return 1
    if not args.driver_only:
        if args.arch:
            print(f"[OK] {args.arch} architecture audit passed: {count} Mach-O files verified")
        else:
            print("[OK] Bundle secret hygiene audit passed")
    if args.expected_version is not None:
        cs_note = " + codesign" if args.verify_codesign else ""
        print(f"[OK] App identity audit passed ({args.expected_version}{cs_note})")
    if driver_info:
        print(
            f"[OK] Patchright driver audit passed "
            f"(minos={driver_info['minos']} <= {args.max_driver_macos})"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
