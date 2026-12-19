#!/usr/bin/env python3
"""Audit macOS .app bundle Mach-O architecture and secret hygiene.

Adapted from Awesome-short-video-maker's battle-tested release audit.
"""

from __future__ import annotations

import argparse
import os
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
    args = parser.parse_args()
    try:
        count = audit(args.app, args.arch)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        print(f"[ERROR] App audit failed:\n{exc}")
        return 1
    if args.arch:
        print(f"[OK] {args.arch} architecture audit passed: {count} Mach-O files verified")
    else:
        print("[OK] Bundle secret hygiene audit passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
