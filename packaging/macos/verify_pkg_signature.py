#!/usr/bin/env python3
"""Verify macOS PKG Developer ID Installer signature output.

Adapted from Awesome-short-video-maker's release verifier.
"""

from __future__ import annotations

import argparse
import subprocess
from pathlib import Path

TRUSTED_STATUS_LINES = {
    "Status: signed by a certificate trusted by Mac OS X",
    "Status: signed by a developer certificate issued by Apple for distribution",
}


def validate_signature_output(output: str) -> list[str]:
    """Return blocking signature errors; empty list means trusted."""
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    errors: list[str] = []

    if not any("Developer ID Installer" in line for line in lines):
        errors.append("PKG signature is not Developer ID Installer")

    status_lines = [line for line in lines if line.startswith("Status:")]
    if not any(line in TRUSTED_STATUS_LINES for line in status_lines):
        status = status_lines[0] if status_lines else "missing Status line"
        errors.append(f"PKG signature is not trusted by macOS: {status}")

    if not any(line.startswith("Signed with a trusted timestamp on:") for line in lines):
        errors.append("PKG signature is missing a trusted timestamp")

    return errors


def verify_package(package: Path) -> list[str]:
    result = subprocess.run(
        ["pkgutil", "--check-signature", str(package)],
        check=False,
        capture_output=True,
        text=True,
    )
    output = "\n".join(part for part in (result.stdout, result.stderr) if part).strip()
    if output:
        print(output)
    if result.returncode != 0:
        return [f"pkgutil --check-signature exited with {result.returncode}"]
    return validate_signature_output(output)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("package", type=Path)
    args = parser.parse_args()
    errors = verify_package(args.package)
    for err in errors:
        print(f"[ERROR] {err}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
