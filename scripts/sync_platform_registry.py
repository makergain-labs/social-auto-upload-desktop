#!/usr/bin/env python3
"""Check or sync platform registry artifacts from sadou.platforms.registry.

Usage:
    uv run --directory backend python ../scripts/sync_platform_registry.py --check
    uv run --directory backend python ../scripts/sync_platform_registry.py --write
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
BACKEND_SRC = REPO_ROOT / "backend" / "src"
if str(BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(BACKEND_SRC))

from sadou.platforms import export_manifest_platforms, export_telemetry_platforms  # noqa: E402

MANIFEST_PATH = REPO_ROOT / "engine-manifest.json"
WORKER_PATH = REPO_ROOT / "telemetry-worker" / "src" / "worker.js"
_PLATFORMS_BLOCK_RE = re.compile(r"export const PLATFORMS = \[\n.*?\n\];", re.DOTALL)


def format_worker_platforms_block(items: list[dict[str, object]]) -> str:
    lines = ["export const PLATFORMS = ["]
    for item in items:
        high = "true" if item["high_risk"] else "false"
        lines.append(
            f'  {{ key: "{item["key"]}", display_name: "{item["display_name"]}", '
            f'region: "{item["region"]}", high_risk: {high} }},'
        )
    lines.append("];")
    return "\n".join(lines)


def parse_worker_platforms(text: str) -> list[dict[str, object]]:
    m = _PLATFORMS_BLOCK_RE.search(text)
    if not m:
        raise ValueError("Could not locate `export const PLATFORMS = [...]` in telemetry-worker/src/worker.js")
    items: list[dict[str, object]] = []
    entry_re = re.compile(
        r'key:\s*"([^"]+)",\s*display_name:\s*"([^"]+)",\s*region:\s*"([^"]+)",\s*high_risk:\s*(true|false)'
    )
    for em in entry_re.finditer(m.group(0)):
        items.append(
            {
                "key": em.group(1),
                "display_name": em.group(2),
                "region": em.group(3),
                "high_risk": em.group(4) == "true",
            }
        )
    return items


def check_sync() -> list[str]:
    errors: list[str] = []
    expected_manifest = export_manifest_platforms()
    actual_manifest_doc = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    actual_manifest = actual_manifest_doc.get("platforms", {})
    if actual_manifest != expected_manifest:
        exp_keys = set(expected_manifest)
        act_keys = set(actual_manifest)
        if exp_keys != act_keys:
            errors.append(
                f"engine-manifest.json key mismatch: missing={sorted(exp_keys - act_keys)}, "
                f"extra={sorted(act_keys - exp_keys)}"
            )
        else:
            for k in sorted(exp_keys):
                if actual_manifest[k] != expected_manifest[k]:
                    errors.append(
                        f"engine-manifest.json mismatch for {k!r}: "
                        f"actual={actual_manifest[k]} expected={expected_manifest[k]}"
                    )

    expected_worker = export_telemetry_platforms()
    worker_text = WORKER_PATH.read_text(encoding="utf-8")
    actual_worker = parse_worker_platforms(worker_text)
    if actual_worker != expected_worker:
        errors.append(
            "telemetry-worker/src/worker.js PLATFORMS array does not match sadou.platforms.registry"
        )
    return errors


def write_sync() -> None:
    manifest_doc = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    manifest_doc["platforms"] = export_manifest_platforms()
    MANIFEST_PATH.write_text(
        json.dumps(manifest_doc, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    worker_text = WORKER_PATH.read_text(encoding="utf-8")
    replacement = format_worker_platforms_block(export_telemetry_platforms())
    new_worker_text, count = _PLATFORMS_BLOCK_RE.subn(replacement, worker_text, count=1)
    if count != 1:
        raise RuntimeError("Failed to replace PLATFORMS block in telemetry-worker/src/worker.js")
    WORKER_PATH.write_text(new_worker_text, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync/check platform registry artifacts.")
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--check", action="store_true")
    group.add_argument("--write", action="store_true")
    args = parser.parse_args()

    if args.write:
        write_sync()
        print("Synced engine-manifest.json and telemetry-worker/src/worker.js.")
        return 0

    errors = check_sync()
    if errors:
        for err in errors:
            print(f"[DRIFT] {err}", file=sys.stderr)
        return 1
    print(f"[OK] Platform registry in sync ({len(export_manifest_platforms())} platforms).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
