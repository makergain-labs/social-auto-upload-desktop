"""Externalized selector registry for platform uploaders.

Loads defaults from ``selector_registry.json`` next to ``upstream_sau`` and
optionally merges validated overrides from ``SAU_SELECTOR_REGISTRY_PATH`` so
non-critical DOM selector updates can take effect on the next job without
editing uploader state machines.

Merge semantics: overriding a key replaces that key's full selector list.
Protected keys (publish buttons, confirm post buttons, success indicators) are
strictly blocked from override so a bad file can never turn a failure into a
false success.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

_DEFAULT_REGISTRY_PATH = Path(__file__).resolve().parent.parent / "selector_registry.json"
MAX_OVERRIDE_BYTES = 256 * 1024
MAX_SELECTOR_LEN = 512
PROTECTED_SELECTOR_KEYS: frozenset[str] = frozenset(
    {
        "publish_buttons",
        "confirm_post_buttons",
        "success_indicators",
    }
)
_META_KEYS: frozenset[str] = frozenset({"schema_version", "$schema", "description"})
_UNSAFE_SELECTOR_RE = re.compile(
    r"(javascript:|<script|\bfunction\s*\(|=>)",
    flags=re.IGNORECASE,
)

_CACHE_KEY: tuple[str, float | None] | None = None
_CACHE_DATA: dict[str, dict[str, list[str]]] = {}


def _load_json_dict_checked(
    path: Path,
    *,
    enforce_limits: bool = False,
) -> tuple[dict[str, Any] | None, list[str]]:
    errors: list[str] = []
    try:
        if enforce_limits and path.is_symlink():
            return None, ["覆盖文件不允许为符号链接"]
        if not path.is_file():
            return None, []
        if enforce_limits:
            size = path.stat().st_size
            if size > MAX_OVERRIDE_BYTES:
                return None, [f"覆盖文件超过体积上限（{size}/{MAX_OVERRIDE_BYTES} bytes）"]
        data = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None, ["覆盖文件顶层必须为 JSON 对象"]
        return data, errors
    except (OSError, json.JSONDecodeError, ValueError) as exc:
        return None, [f"覆盖文件解析失败：{exc}"]


def _normalize_selector_list(
    raw_value: Any,
    *,
    platform: str,
    key: str,
    warnings: list[str],
    from_override: bool,
) -> list[str]:
    if isinstance(raw_value, (list, tuple)):
        candidates = [str(item) for item in raw_value]
    elif isinstance(raw_value, str):
        candidates = [raw_value]
    else:
        if from_override:
            warnings.append(f"{platform}.{key}: 选择器值必须为字符串或字符串数组，已忽略")
        return []
    cleaned: list[str] = []
    for item in candidates:
        text = item.strip()
        if not text:
            continue
        if from_override and len(text) > MAX_SELECTOR_LEN:
            warnings.append(f"{platform}.{key}: 选择器超过长度上限（{MAX_SELECTOR_LEN}），已忽略")
            continue
        if from_override and _UNSAFE_SELECTOR_RE.search(text):
            warnings.append(f"{platform}.{key}: 已拦截不安全选择器片段")
            continue
        cleaned.append(text)
    return cleaned


def _merge_registry_with_report(
    base: dict[str, Any],
    override: dict[str, Any] | None,
) -> tuple[dict[str, dict[str, list[str]]], list[str], list[str]]:
    merged: dict[str, dict[str, list[str]]] = {}
    warnings: list[str] = []
    overridden_keys: list[str] = []

    for platform, entries in base.items():
        if platform in _META_KEYS or not isinstance(entries, dict):
            continue
        p_key = str(platform).strip().lower()
        target = merged.setdefault(p_key, {})
        for key, value in entries.items():
            clean_key = str(key).strip()
            cleaned = _normalize_selector_list(
                value,
                platform=p_key,
                key=clean_key,
                warnings=warnings,
                from_override=False,
            )
            if cleaned:
                target[clean_key] = cleaned

    if override:
        for platform, entries in override.items():
            if platform in _META_KEYS:
                continue
            if not isinstance(entries, dict):
                warnings.append(f"{platform}: 平台配置必须为对象，已忽略")
                continue
            p_key = str(platform).strip().lower()
            if p_key not in merged:
                warnings.append(f"未知平台覆盖项: {p_key}")
            target = merged.setdefault(p_key, {})
            for key, value in entries.items():
                clean_key = str(key).strip()
                if clean_key in _META_KEYS:
                    continue
                if clean_key in PROTECTED_SELECTOR_KEYS:
                    warnings.append(f"{p_key}.{clean_key}: 受保护选择器禁止覆盖，已忽略")
                    continue
                if clean_key not in target:
                    warnings.append(f"未知选择器键覆盖项: {p_key}.{clean_key}")
                cleaned = _normalize_selector_list(
                    value,
                    platform=p_key,
                    key=clean_key,
                    warnings=warnings,
                    from_override=True,
                )
                if cleaned:
                    # Explicit full-list replacement semantics.
                    target[clean_key] = cleaned
                    overridden_keys.append(f"{p_key}.{clean_key}")

    return merged, warnings, overridden_keys


def inspect_selector_registry(override_path: Path | None = None) -> dict[str, Any]:
    """Inspect active selector registry and optional override status without raising."""
    base_data, base_errors = _load_json_dict_checked(_DEFAULT_REGISTRY_PATH, enforce_limits=False)
    base = base_data or {}

    if override_path is None:
        raw_env = os.environ.get("SAU_SELECTOR_REGISTRY_PATH", "").strip()
        target_override = Path(raw_env).expanduser() if raw_env else None
    else:
        target_override = Path(override_path).expanduser()

    override_status = "none"
    override_data: dict[str, Any] | None = None
    override_errors: list[str] = []
    if target_override is not None:
        exists_or_link = target_override.exists() or target_override.is_symlink()
        if exists_or_link:
            override_data, override_errors = _load_json_dict_checked(
                target_override, enforce_limits=True
            )
            if override_errors or override_data is None:
                override_status = "invalid"
                override_data = None
            else:
                override_status = "active"

    merged, warnings, overridden_keys = _merge_registry_with_report(base, override_data)
    platforms_summary = {
        plat: {
            "key_count": len(entries),
            "keys": sorted(entries.keys()),
        }
        for plat, entries in sorted(merged.items())
    }
    return {
        "schema_version": int(base.get("schema_version") or 1)
        if isinstance(base.get("schema_version"), int)
        else 1,
        "override_path": str(target_override) if target_override is not None else None,
        "override_status": override_status,
        "overridden_keys": sorted(overridden_keys),
        "protected_keys": sorted(PROTECTED_SELECTOR_KEYS),
        "effective_timing": "next_job",
        "merge_semantics": "replace_list",
        "platforms": platforms_summary,
        "warnings": warnings,
        "errors": [*base_errors, *override_errors],
    }


def load_selector_registry() -> dict[str, dict[str, list[str]]]:
    """Return cached selector registry merged with optional SAU_SELECTOR_REGISTRY_PATH."""
    global _CACHE_KEY, _CACHE_DATA
    override_raw = os.environ.get("SAU_SELECTOR_REGISTRY_PATH", "").strip()
    override_mtime: float | None = None
    override_path = Path(override_raw).expanduser() if override_raw else None
    if override_path is not None and not override_path.is_symlink() and override_path.is_file():
        try:
            override_mtime = override_path.stat().st_mtime
        except OSError:
            override_mtime = None

    cache_key = (str(override_path) if override_path else "", override_mtime)
    if _CACHE_KEY == cache_key and _CACHE_DATA:
        return _CACHE_DATA

    base_data, _ = _load_json_dict_checked(_DEFAULT_REGISTRY_PATH, enforce_limits=False)
    override_data: dict[str, Any] | None = None
    if override_path is not None and (override_path.exists() or override_path.is_symlink()):
        loaded, errs = _load_json_dict_checked(override_path, enforce_limits=True)
        if not errs and loaded is not None:
            override_data = loaded
    merged, _warnings, _overridden = _merge_registry_with_report(base_data or {}, override_data)
    _CACHE_DATA = merged
    _CACHE_KEY = cache_key
    return _CACHE_DATA


def reload_selector_registry() -> dict[str, dict[str, list[str]]]:
    """Clear cache and reload selector registry immediately."""
    global _CACHE_KEY, _CACHE_DATA
    _CACHE_KEY = None
    _CACHE_DATA = {}
    return load_selector_registry()


def get_selectors(platform: str, key: str, fallback: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Return selector tuple for ``(platform, key)`` with explicit fallback."""
    registry = load_selector_registry()
    entries = registry.get((platform or "").strip().lower(), {})
    values = entries.get((key or "").strip())
    if values:
        return tuple(values)
    return tuple(fallback)
