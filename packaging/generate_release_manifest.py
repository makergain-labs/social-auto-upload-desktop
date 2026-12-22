#!/usr/bin/env python3
"""Generate signed ``release-manifest.json`` and ``SHA256SUMS.txt`` for GitHub Releases.

Also supports generating a fresh RFC 8032 Ed25519 signing keypair with
``--generate-keypair`` (zero external dependencies).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
BACKEND_SRC = REPO_ROOT / "backend" / "src"
if str(BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(BACKEND_SRC))

from sadou.updater import (  # noqa: E402
    DEFAULT_UPDATE_REPO,
    canonical_signature_payload,
    generate_ed25519_keypair,
    is_prerelease,
    sign_ed25519,
)


def compute_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def classify_artifact(filename: str) -> str | None:
    if filename.startswith("Sadou-mac-") and filename.endswith(".pkg"):
        return "macos-universal"
    if filename == "mac-app-arm64.zip":
        return "macos-arm64"
    if filename == "mac-app-x86_64.zip":
        return "macos-x86_64"
    if filename.startswith("Sadou-Setup-") and filename.endswith(".exe"):
        return "windows-x64"
    return None


def build_release_manifest(
    *,
    version: str,
    build_number: int,
    built_at: str,
    repo: str,
    tag: str,
    artifacts_dir: Path,
    notes: str = "",
    private_key_b64: str = "",
) -> tuple[dict[str, Any], list[str]]:
    clean_version = version.strip().lstrip("vV")
    clean_tag = tag.strip() or f"v{clean_version}"
    pre = is_prerelease(clean_version)
    channel = "beta" if pre else "stable"

    platforms: dict[str, dict[str, Any]] = {}
    checksum_lines: list[str] = []

    for candidate in sorted(artifacts_dir.iterdir()):
        if not candidate.is_file():
            continue
        name = candidate.name
        if name in ("release-manifest.json", "SHA256SUMS.txt", "latest-mac.json", "latest-win.json"):
            continue
        if name.endswith((".pkg", ".zip", ".exe", ".dmg")):
            digest = compute_sha256(candidate)
            checksum_lines.append(f"{digest}  {name}")
            platform_key = classify_artifact(name)
            if platform_key is None:
                continue
            signature = ""
            if private_key_b64.strip():
                payload = canonical_signature_payload(clean_version, name, digest)
                signature = sign_ed25519(private_key_b64, payload)
            platforms[platform_key] = {
                "filename": name,
                "url": f"https://github.com/{repo}/releases/download/{clean_tag}/{name}",
                "size_bytes": candidate.stat().st_size,
                "sha256": digest,
                "ed25519_signature": signature,
            }

    manifest: dict[str, Any] = {
        "schema_version": 1,
        "version": clean_version,
        "tag": clean_tag,
        "channel": channel,
        "is_prerelease": pre,
        "build_number": int(build_number),
        "built_at": built_at or datetime.now(timezone.utc).isoformat(),
        "published_at": datetime.now(timezone.utc).isoformat(),
        "release_url": f"https://github.com/{repo}/releases/tag/{clean_tag}",
        "notes": notes,
        "platforms": platforms,
    }
    return manifest, checksum_lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--generate-keypair",
        action="store_true",
        help="Generate a Base64 Ed25519 signing keypair and exit",
    )
    parser.add_argument("--version", default="")
    parser.add_argument("--build-number", type=int, default=0)
    parser.add_argument("--built-at", default="")
    parser.add_argument("--repo", default=DEFAULT_UPDATE_REPO)
    parser.add_argument("--tag", default="")
    parser.add_argument("--notes-file", type=Path, default=None)
    parser.add_argument("--artifacts-dir", type=Path, default=None)
    parser.add_argument("--output", type=Path, default=Path("release-manifest.json"))
    parser.add_argument("--checksums-output", type=Path, default=None)
    parser.add_argument(
        "--require-signature",
        action="store_true",
        help="Fail if UPDATE_SIGNING_PRIVATE_KEY is missing or any platform artifact lacks a signature",
    )
    args = parser.parse_args(argv)

    if args.generate_keypair:
        priv, pub = generate_ed25519_keypair()
        print("UPDATE_SIGNING_PRIVATE_KEY (keep secret in GitHub Actions Secrets):")
        print(priv)
        print()
        print("SADOU_UPDATE_PUBLIC_KEY / SAU_UPDATE_PUBLIC_KEY / DEFAULT_UPDATE_PUBLIC_KEY (embed in app):")
        print(pub)
        return 0

    if not args.version or args.artifacts_dir is None:
        parser.error("--version and --artifacts-dir are required unless --generate-keypair is used")
    if not args.artifacts_dir.is_dir():
        raise SystemExit(f"[ERROR] Artifacts directory not found: {args.artifacts_dir}")

    notes = ""
    if args.notes_file is not None and args.notes_file.is_file():
        notes = args.notes_file.read_text(encoding="utf-8")

    private_key_b64 = os.environ.get("UPDATE_SIGNING_PRIVATE_KEY", "").strip()
    if args.require_signature and not private_key_b64:
        raise SystemExit(
            "[ERROR] UPDATE_SIGNING_PRIVATE_KEY is required when --require-signature is set"
        )
    manifest, checksum_lines = build_release_manifest(
        version=args.version,
        build_number=args.build_number,
        built_at=args.built_at,
        repo=args.repo,
        tag=args.tag or f"v{args.version.lstrip('vV')}",
        artifacts_dir=args.artifacts_dir,
        notes=notes,
        private_key_b64=private_key_b64,
    )
    if args.require_signature:
        missing_sigs = [
            key
            for key, entry in (manifest.get("platforms") or {}).items()
            if not str(entry.get("ed25519_signature") or "").strip()
        ]
        if missing_sigs:
            raise SystemExit(
                f"[ERROR] Missing Ed25519 signatures for platform artifacts: {', '.join(missing_sigs)}"
            )

    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    if args.checksums_output is not None:
        args.checksums_output.parent.mkdir(parents=True, exist_ok=True)
        args.checksums_output.write_text(
            "\n".join(checksum_lines) + ("\n" if checksum_lines else ""),
            encoding="utf-8",
        )
    signed_flag = "signed" if private_key_b64 else "unsigned (SHA-256 only)"
    print(
        f"[OK] Generated {args.output} ({manifest['version']}, {manifest['channel']}, "
        f"{len(manifest['platforms'])} platforms, {signed_flag})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
