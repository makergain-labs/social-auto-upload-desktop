#!/usr/bin/env python3
"""Validate the layout and symlink safety of a ditto macOS .app ZIP archive."""

from __future__ import annotations

import argparse
import posixpath
import stat
import unicodedata
import zipfile
from pathlib import Path, PurePosixPath

DEFAULT_APP_NAME = "撒豆自动投稿.app"


def _decode_zip_entry_name(entry: zipfile.ZipInfo) -> str:
    """Decode macOS ditto UTF-8 entry names written without ZIP UTF-8 flag bit 11."""
    name = entry.filename
    if not (entry.flag_bits & 0x800):
        try:
            name = name.encode("cp437").decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return unicodedata.normalize("NFC", name)


def validate(path: Path, expected_app_name: str = DEFAULT_APP_NAME) -> None:
    """Validate that a ZIP archive contains only safe entries for expected_app_name."""
    with zipfile.ZipFile(path) as archive:
        names: set[str] = set()
        symlinks: set[str] = set()
        for entry in archive.infolist():
            raw_name = _decode_zip_entry_name(entry)
            if raw_name.startswith("/") or "\\" in raw_name:
                raise ValueError(f"ZIP entry uses unsafe path: {raw_name}")
            name = raw_name.rstrip("/")
            parts = PurePosixPath(name).parts
            if (
                not name
                or not parts
                or parts[0] not in {expected_app_name, "__MACOSX"}
                or ".." in parts
                or name in names
            ):
                raise ValueError(f"ZIP entry violates app archive layout: {raw_name}")
            names.add(name)
            if stat.S_ISLNK(entry.external_attr >> 16):
                target = archive.read(entry).decode("utf-8")
                if not target or "\\" in target or target.startswith("/"):
                    raise ValueError(f"ZIP symlink target is unsafe: {name} -> {target}")
                resolved = posixpath.normpath(posixpath.join(posixpath.dirname(name), target))
                if resolved != expected_app_name and not resolved.startswith(
                    f"{expected_app_name}/"
                ):
                    raise ValueError(
                        f"ZIP symlink escapes app bundle: {name} -> {target} ({resolved})"
                    )
                symlinks.add(name)
        for name in names:
            if any(str(parent) in symlinks for parent in PurePosixPath(name).parents):
                raise ValueError(f"ZIP entry traverses symlink directory: {name}")
        info_plist = f"{expected_app_name}/Contents/Info.plist"
        if info_plist not in names:
            raise ValueError(f"ZIP archive missing {info_plist}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--app-name", default=DEFAULT_APP_NAME)
    args = parser.parse_args()
    try:
        validate(args.archive, expected_app_name=args.app_name)
    except (OSError, ValueError, UnicodeDecodeError, zipfile.BadZipFile) as exc:
        print(f"[ERROR] Archive validation failed: {exc}")
        return 1
    print(f"[OK] Archive validated: {args.archive}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
