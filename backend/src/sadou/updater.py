"""CodexBar-inspired auto-update manager for 撒豆自动投稿 (Sadou).

Uses a single GitHub Releases source (no multi-source failover/mirrors), supports
Stable/Beta channels, pure-Python RFC 8032 Ed25519 signature verification + SHA-256
integrity checks, and enforces an anti-double-post safety gate so updates never
kill active ``running`` or ``waiting_human`` publish jobs.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import platform as py_platform
import re
import shlex
import shutil
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sadou import __version__
from sadou.config import ensure_secure_dir

logger = logging.getLogger("sadou.updater")

if TYPE_CHECKING:
    from sadou.events import EventBus
    from sadou.service import ControlPlaneService

DEFAULT_UPDATE_REPO = "makergain-labs/social-auto-upload-desktop"
# Ed25519 public key matching GitHub Actions secret UPDATE_SIGNING_PRIVATE_KEY.
# When non-empty (or overridden via SADOU_UPDATE_PUBLIC_KEY / SAU_UPDATE_PUBLIC_KEY), signature verification is enforced.
DEFAULT_UPDATE_PUBLIC_KEY = "R5S2imHyP672IskvdLhj1U5Sg5rdvrBQb6RsnbxLOmk="

INITIAL_CHECK_DELAY_SECONDS = 15.0
AUTO_CHECK_INTERVAL_SECONDS = 4 * 60 * 60  # 4 hours
DOWNLOAD_CHUNK_SIZE = 65536
PROGRESS_BROADCAST_INTERVAL = 0.2


class UpdateBusyError(RuntimeError):
    """Raised when an update install is attempted while publish jobs are active."""

    def __init__(self, job_ids: list[str], message: str | None = None) -> None:
        self.job_ids = list(job_ids)
        super().__init__(
            message
            or f"当前有 {len(self.job_ids)} 个进行中的投稿任务，为防止产生未知状态，请等待任务完成后再安装更新。"
        )


# ---------------------------------------------------------------------------
# Pure-Python RFC 8032 Ed25519 (zero external dependencies)
# ---------------------------------------------------------------------------

_ED_Q = 2**255 - 19
_ED_L = 2**252 + 27742317777372353535851937790883648493
_ED_D = -121665 * pow(121666, _ED_Q - 2, _ED_Q) % _ED_Q
_ED_I = pow(2, (_ED_Q - 1) // 4, _ED_Q)


def _ed_xrecover(y: int) -> int:
    xx = (y * y - 1) * pow(_ED_D * y * y + 1, _ED_Q - 2, _ED_Q) % _ED_Q
    x = pow(xx, (_ED_Q + 3) // 8, _ED_Q)
    if (x * x - xx) % _ED_Q != 0:
        x = (x * _ED_I) % _ED_Q
    if x % 2 != 0:
        x = _ED_Q - x
    return x


_ED_BY = 4 * pow(5, _ED_Q - 2, _ED_Q) % _ED_Q
_ED_BX = _ed_xrecover(_ED_BY)
_ED_B = (_ED_BX % _ED_Q, _ED_BY % _ED_Q, 1, (_ED_BX * _ED_BY) % _ED_Q)
_ED_NEUTRAL = (0, 1, 1, 0)


def _ed_add(
    p: tuple[int, int, int, int], q: tuple[int, int, int, int]
) -> tuple[int, int, int, int]:
    x1, y1, z1, t1 = p
    x2, y2, z2, t2 = q
    a = (y1 - x1) * (y2 - x2) % _ED_Q
    b = (y1 + x1) * (y2 + x2) % _ED_Q
    c = t1 * 2 * _ED_D * t2 % _ED_Q
    d = z1 * 2 * z2 % _ED_Q
    e = b - a
    f = d - c
    g = d + c
    h = b + a
    return (e * f % _ED_Q, g * h % _ED_Q, f * g % _ED_Q, e * h % _ED_Q)


def _ed_scalarmult(p: tuple[int, int, int, int], s: int) -> tuple[int, int, int, int]:
    result = _ED_NEUTRAL
    addend = p
    while s > 0:
        if s & 1:
            result = _ed_add(result, addend)
        addend = _ed_add(addend, addend)
        s >>= 1
    return result


def _ed_encodepoint(p: tuple[int, int, int, int]) -> bytes:
    x, y, z, _t = p
    zi = pow(z, _ED_Q - 2, _ED_Q)
    x = x * zi % _ED_Q
    y = y * zi % _ED_Q
    bits = y | ((x & 1) << 255)
    return bits.to_bytes(32, "little")


def _ed_decodepoint(raw: bytes) -> tuple[int, int, int, int] | None:
    if len(raw) != 32:
        return None
    bits = int.from_bytes(raw, "little")
    y = bits & ((1 << 255) - 1)
    if y >= _ED_Q:
        return None
    x_sign = bits >> 255
    u = (y * y - 1) % _ED_Q
    v = (_ED_D * y * y + 1) % _ED_Q
    x = u * pow(v, 3, _ED_Q) * pow(u * pow(v, 7, _ED_Q), (_ED_Q - 5) // 8, _ED_Q) % _ED_Q
    check = v * x * x % _ED_Q
    if check == u:
        pass
    elif check == (-u % _ED_Q):
        x = (x * _ED_I) % _ED_Q
    else:
        return None
    if x == 0 and x_sign == 1:
        return None
    if (x & 1) != x_sign:
        x = _ED_Q - x
    return (x, y, 1, (x * y) % _ED_Q)


def _ed_clamp(seed_hash_first_32: bytes) -> int:
    a = bytearray(seed_hash_first_32)
    a[0] &= 248
    a[31] &= 127
    a[31] |= 64
    return int.from_bytes(a, "little")


def _ed_public_from_seed(seed: bytes) -> bytes:
    if len(seed) != 32:
        raise ValueError("Ed25519 seed must be 32 bytes")
    h = hashlib.sha512(seed).digest()
    a = _ed_clamp(h[:32])
    return _ed_encodepoint(_ed_scalarmult(_ED_B, a))


def generate_ed25519_keypair() -> tuple[str, str]:
    """Generate a Base64-encoded ``(private_seed_b64, public_key_b64)`` Ed25519 keypair."""
    seed = os.urandom(32)
    pub = _ed_public_from_seed(seed)
    return base64.b64encode(seed).decode("ascii"), base64.b64encode(pub).decode("ascii")


def sign_ed25519(private_key_b64: str, message: bytes) -> str:
    """Sign ``message`` with a Base64-encoded 32-byte Ed25519 private seed."""
    seed = base64.b64decode(private_key_b64.strip())
    if len(seed) == 64:
        seed = seed[:32]
    if len(seed) != 32:
        raise ValueError("Ed25519 private key must decode to 32-byte seed")
    h = hashlib.sha512(seed).digest()
    a = _ed_clamp(h[:32])
    prefix = h[32:]
    pub = _ed_encodepoint(_ed_scalarmult(_ED_B, a))
    r = int.from_bytes(hashlib.sha512(prefix + message).digest(), "little") % _ED_L
    r_enc = _ed_encodepoint(_ed_scalarmult(_ED_B, r))
    k = int.from_bytes(hashlib.sha512(r_enc + pub + message).digest(), "little") % _ED_L
    s = (r + k * a) % _ED_L
    sig = r_enc + s.to_bytes(32, "little")
    return base64.b64encode(sig).decode("ascii")


def verify_ed25519_signature(public_key_b64: str, message: bytes, signature_b64: str) -> bool:
    """Verify a Base64-encoded RFC 8032 Ed25519 signature."""
    try:
        pub_bytes = base64.b64decode(public_key_b64.strip(), validate=True)
        sig_bytes = base64.b64decode(signature_b64.strip(), validate=True)
    except (ValueError, TypeError):
        return False
    if len(pub_bytes) != 32 or len(sig_bytes) != 64:
        return False
    r_bytes = sig_bytes[:32]
    s = int.from_bytes(sig_bytes[32:], "little")
    if s >= _ED_L:
        return False
    pub_pt = _ed_decodepoint(pub_bytes)
    r_pt = _ed_decodepoint(r_bytes)
    if pub_pt is None or r_pt is None:
        return False
    k = int.from_bytes(hashlib.sha512(r_bytes + pub_bytes + message).digest(), "little") % _ED_L
    lhs = _ed_scalarmult(_ED_B, s)
    rhs = _ed_add(r_pt, _ed_scalarmult(pub_pt, k))
    return _ed_encodepoint(lhs) == _ed_encodepoint(rhs)


def canonical_signature_payload(version: str, filename: str, sha256_hex: str) -> bytes:
    """Canonical payload signed by release tooling and verified by the desktop client."""
    clean_ver = version.strip().lstrip("vV")
    return f"{clean_ver}:{filename.strip()}:{sha256_hex.strip().lower()}".encode("utf-8")


# ---------------------------------------------------------------------------
# SemVer 2.0 parsing & comparison
# ---------------------------------------------------------------------------

_SEMVER_RE = re.compile(
    r"^[vV]?(?P<major>\d+)\.(?P<minor>\d+)\.(?P<patch>\d+)"
    r"(?:\.(?P<rev>\d+))?"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?"
    r"(?:\+[0-9A-Za-z.-]+)?$"
)


def parse_semver(raw: str) -> tuple[tuple[int, int, int, int], tuple[tuple[int, int | str], ...], bool]:
    """Parse SemVer (or legacy 4-part ``YYYY.M.D.N``) into a comparable tuple.

    Returns ``((major, minor, patch, rev), prerelease_tokens, is_prerelease)``.
    """
    text = (raw or "").strip()
    match = _SEMVER_RE.match(text)
    if not match:
        raise ValueError(f"Invalid version string: {raw!r}")
    core = (
        int(match.group("major")),
        int(match.group("minor")),
        int(match.group("patch")),
        int(match.group("rev") or 0),
    )
    pre_raw = match.group("pre")
    if not pre_raw:
        return core, (), False
    tokens: list[tuple[int, int | str]] = []
    for part in pre_raw.split("."):
        if part.isdigit():
            tokens.append((0, int(part)))
        else:
            tokens.append((1, part.lower()))
    return core, tuple(tokens), True


def is_prerelease(raw: str) -> bool:
    """Return True if ``raw`` carries a SemVer prerelease suffix (e.g. ``-beta.1``)."""
    try:
        _core, _pre, pre_flag = parse_semver(raw)
        return pre_flag
    except ValueError:
        return "-" in (raw or "")


def compare_versions(a: str, b: str) -> int:
    """Compare two versions using SemVer 2.0 precedence rules. Returns -1, 0, or 1."""
    core_a, pre_a, is_pre_a = parse_semver(a)
    core_b, pre_b, is_pre_b = parse_semver(b)
    if core_a != core_b:
        return -1 if core_a < core_b else 1
    if not is_pre_a and not is_pre_b:
        return 0
    if is_pre_a and not is_pre_b:
        return -1
    if not is_pre_a and is_pre_b:
        return 1
    for tok_a, tok_b in zip(pre_a, pre_b):
        if tok_a != tok_b:
            return -1 if tok_a < tok_b else 1
    if len(pre_a) != len(pre_b):
        return -1 if len(pre_a) < len(pre_b) else 1
    return 0


# ---------------------------------------------------------------------------
# Build metadata & platform detection
# ---------------------------------------------------------------------------


def detect_host_platform() -> str:
    if sys.platform == "darwin":
        return "macos"
    if sys.platform.startswith("win"):
        return "windows"
    return "linux"


def detect_host_arch() -> str:
    machine = py_platform.machine().lower()
    if machine in ("arm64", "aarch64"):
        return "arm64"
    return "x86_64"


@dataclass(frozen=True)
class BuildInfo:
    version: str
    build_number: int
    built_at: str
    channel_hint: str
    platform: str
    arch: str
    is_dev_build: bool


def _candidate_build_meta_paths() -> list[Path]:
    paths: list[Path] = []
    env_path = os.environ.get("SADOU_BUILD_META_PATH") or os.environ.get("SAU_BUILD_META_PATH")
    if env_path:
        paths.append(Path(env_path))
    paths.append(Path.cwd() / "build-meta.json")
    # Repo root in dev checkout
    try:
        paths.append(Path(__file__).resolve().parents[3] / "build-meta.json")
    except IndexError:
        pass
    # Embedded Python root inside macOS .app or Windows install dir
    exe_path = Path(sys.executable).resolve()
    for parent in exe_path.parents[:4]:
        candidate = parent / "build-meta.json"
        if candidate not in paths:
            paths.append(candidate)
    return paths


def load_build_info() -> BuildInfo:
    host_platform = detect_host_platform()
    host_arch = detect_host_arch()
    for path in _candidate_build_meta_paths():
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                version = str(data.get("version") or __version__).strip().lstrip("vV")
                build_number = int(data.get("build_number") or 0)
                built_at = str(data.get("built_at") or "").strip()
                channel_hint = str(data.get("channel") or "").strip().lower()
                if channel_hint not in ("stable", "beta"):
                    channel_hint = "beta" if is_prerelease(version) else "stable"
                return BuildInfo(
                    version=version,
                    build_number=build_number,
                    built_at=built_at,
                    channel_hint=channel_hint,
                    platform=host_platform,
                    arch=host_arch,
                    is_dev_build=False,
                )
            except (OSError, ValueError, TypeError):
                continue
    return BuildInfo(
        version=__version__,
        build_number=0,
        built_at="",
        channel_hint="beta" if is_prerelease(__version__) else "stable",
        platform=host_platform,
        arch=host_arch,
        is_dev_build=True,
    )


def _detect_writable_macos_app_bundle() -> Path | None:
    """If running inside a user-writable ``.app`` bundle on macOS, return its path."""
    if sys.platform != "darwin":
        return None
    exe = Path(sys.executable).resolve()
    for parent in exe.parents:
        if parent.suffix == ".app" and (parent / "Contents" / "MacOS").is_dir():
            if os.access(parent.parent, os.W_OK) and os.access(parent, os.W_OK):
                return parent
            return None
    return None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _compute_file_sha256(path: Path) -> str:
    hasher = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(DOWNLOAD_CHUNK_SIZE), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def _parse_sha256sums(text: str) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.strip().split()
        if len(parts) >= 2 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            name = parts[-1].lstrip("*")
            mapping[name] = parts[0].lower()
    return mapping


def _safe_filename(name: str) -> str:
    base = Path(name).name.strip()
    if not base or base in (".", "..") or "/" in base or "\\" in base:
        raise ValueError(f"Unsafe update artifact filename: {name!r}")
    return base


# ---------------------------------------------------------------------------
# GitHub Releases selection & manifest parsing (single source)
# ---------------------------------------------------------------------------


def select_release_for_channel(
    releases: list[dict[str, Any]],
    channel: str,
) -> dict[str, Any] | None:
    """Pick the highest SemVer GitHub Release matching ``channel``.

    - ``stable``: skips drafts, prereleases, and SemVer prerelease tags.
    - ``beta``: skips drafts, considers both stable and prerelease tags.
    """
    best: tuple[str, dict[str, Any]] | None = None
    for rel in releases:
        if not isinstance(rel, dict) or rel.get("draft"):
            continue
        tag = str(rel.get("tag_name") or rel.get("version") or "").strip()
        if not tag:
            continue
        version = tag.lstrip("vV")
        try:
            parse_semver(version)
        except ValueError:
            continue
        rel_is_pre = bool(rel.get("prerelease")) or is_prerelease(version)
        if channel == "stable" and rel_is_pre:
            continue
        if best is None or compare_versions(version, best[0]) > 0:
            best = (version, rel)
    return best[1] if best is not None else None


def _select_platform_asset_from_manifest(
    platforms_map: dict[str, Any],
    host_platform: str,
    host_arch: str,
    *,
    prefer_macos_zip: bool,
) -> tuple[str, dict[str, Any]] | None:
    if host_platform == "macos":
        order = (
            [f"macos-{host_arch}", "macos-universal"]
            if prefer_macos_zip
            else ["macos-universal", f"macos-{host_arch}"]
        )
    elif host_platform == "windows":
        order = ["windows-x64", "windows"]
    else:
        order = [f"linux-{host_arch}", "linux"]
    for key in order:
        item = platforms_map.get(key)
        if isinstance(item, dict) and item.get("url") and item.get("filename"):
            return key, item
    return None


def _fallback_asset_from_github_release(
    release: dict[str, Any],
    host_platform: str,
    host_arch: str,
    *,
    prefer_macos_zip: bool,
) -> tuple[str, dict[str, Any]] | None:
    assets = release.get("assets") or []
    by_name = {
        str(a.get("name")): a
        for a in assets
        if isinstance(a, dict) and a.get("name") and a.get("browser_download_url")
    }
    candidates: list[tuple[str, Callable[[str], bool]]]
    if host_platform == "macos":
        zip_pred = lambda n: n == f"mac-app-{host_arch}.zip"
        pkg_pred = lambda n: n.startswith("Sadou-mac-") and n.endswith(".pkg")
        candidates = (
            [(f"macos-{host_arch}", zip_pred), ("macos-universal", pkg_pred)]
            if prefer_macos_zip
            else [("macos-universal", pkg_pred), (f"macos-{host_arch}", zip_pred)]
        )
    elif host_platform == "windows":
        candidates = [("windows-x64", lambda n: n.startswith("Sadou-Setup-") and n.endswith(".exe"))]
    else:
        return None
    for key, pred in candidates:
        for name, asset in by_name.items():
            if pred(name):
                return key, {
                    "filename": name,
                    "url": str(asset["browser_download_url"]),
                    "size_bytes": int(asset.get("size") or 0),
                    "sha256": "",
                    "ed25519_signature": "",
                }
    return None


# ---------------------------------------------------------------------------
# GitHub Releases Atom feed parsing (zero REST API quota)
# ---------------------------------------------------------------------------

_ATOM_NS = "{http://www.w3.org/2005/Atom}"
_MAX_ATOM_FEED_BYTES = 2 * 1024 * 1024


def _atom_child_text(entry: ET.Element, name: str) -> str:
    el = entry.find(f"{_ATOM_NS}{name}")
    if el is None:
        el = entry.find(name)
    return (el.text or "").strip() if el is not None else ""


def parse_github_releases_atom(atom_xml: str) -> list[dict[str, str]]:
    """Parse GitHub ``releases.atom`` XML into lightweight release tag entries."""
    if len(atom_xml.encode("utf-8", errors="ignore")) > _MAX_ATOM_FEED_BYTES:
        raise ValueError("Atom feed too large")
    root = ET.fromstring(atom_xml)
    entries_el = root.findall(f"{_ATOM_NS}entry")
    if not entries_el:
        entries_el = root.findall("entry")
    results: list[dict[str, str]] = []
    for entry in entries_el:
        links = entry.findall(f"{_ATOM_NS}link") or entry.findall("link")
        html_url = ""
        first_href = ""
        for link in links:
            href = (link.attrib.get("href") or "").strip()
            if not href:
                continue
            if not first_href:
                first_href = href
            if (link.attrib.get("rel") or "").strip().lower() == "alternate":
                html_url = href
                break
        if not html_url:
            html_url = first_href

        tag_name = ""
        if "/releases/tag/" in html_url:
            raw_tag = html_url.split("/releases/tag/", 1)[1].split("?", 1)[0].split("#", 1)[0]
            tag_name = urllib.parse.unquote(raw_tag.rstrip("/")).strip()
        if not tag_name:
            entry_id = _atom_child_text(entry, "id")
            if "/" in entry_id:
                tag_name = urllib.parse.unquote(entry_id.rsplit("/", 1)[1]).strip()
        if not tag_name:
            continue

        results.append(
            {
                "tag_name": tag_name,
                "html_url": html_url,
                "published_at": _atom_child_text(entry, "updated"),
                "title": _atom_child_text(entry, "title"),
            }
        )
    return results


def select_atom_entry_for_channel(
    entries: list[dict[str, str]],
    channel: str,
) -> dict[str, str] | None:
    """Pick the highest SemVer Atom entry matching ``channel``."""
    best: tuple[str, dict[str, str]] | None = None
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        tag = str(entry.get("tag_name") or "").strip()
        if not tag:
            continue
        version = tag.lstrip("vV")
        try:
            parse_semver(version)
        except ValueError:
            continue
        if channel == "stable" and is_prerelease(version):
            continue
        if best is None or compare_versions(version, best[0]) > 0:
            best = (version, entry)
    return best[1] if best is not None else None


# ---------------------------------------------------------------------------
# Default HTTP transport helpers
# ---------------------------------------------------------------------------


def _default_fetch_json(url: str, *, user_agent: str, timeout: float = 15.0) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "Accept": "application/vnd.github+json, application/json",
            "User-Agent": user_agent,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _default_fetch_json_conditional(
    url: str,
    *,
    user_agent: str,
    etag: str | None = None,
    timeout: float = 15.0,
) -> tuple[Any, str | None, bool]:
    """Fetch JSON with optional ``If-None-Match`` ETag; returns ``(data, new_etag, not_modified)``."""
    headers = {
        "Accept": "application/vnd.github+json, application/json",
        "User-Agent": user_agent,
    }
    clean_etag = (etag or "").strip()
    if clean_etag:
        headers["If-None-Match"] = clean_etag
    req = urllib.request.Request(url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            resp_etag = resp.headers.get("ETag") if resp.headers is not None else None
            return json.loads(resp.read().decode("utf-8")), (resp_etag or clean_etag or None), False
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            return None, (clean_etag or None), True
        raise


def _extract_rate_limit_cooldown(exc: urllib.error.HTTPError) -> float | None:
    """Return backoff seconds when ``exc`` indicates GitHub/HTTP rate limiting."""
    headers = exc.headers
    remaining = str(headers.get("X-RateLimit-Remaining") or "").strip() if headers is not None else ""
    reason_low = str(exc.reason or "").lower()
    is_rate_limit = exc.code == 429 or (
        exc.code == 403 and (remaining == "0" or "rate limit" in reason_low)
    )
    if not is_rate_limit:
        return None
    cooldown = 3600.0
    if headers is not None:
        retry_after = str(headers.get("Retry-After") or "").strip()
        if retry_after:
            try:
                cooldown = float(retry_after)
            except ValueError:
                pass
        else:
            reset_raw = str(headers.get("X-RateLimit-Reset") or "").strip()
            if reset_raw:
                try:
                    cooldown = (float(reset_raw) - time.time()) + 5.0
                except ValueError:
                    pass
    return max(60.0, min(6 * 3600.0, cooldown))


def _default_fetch_text(url: str, *, user_agent: str, timeout: float = 15.0) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def _default_download_file(
    url: str,
    dest_tmp: Path,
    *,
    user_agent: str,
    on_progress: Callable[[int, int], None],
    timeout: float = 60.0,
) -> tuple[int, str]:
    req = urllib.request.Request(url, headers={"User-Agent": user_agent})
    hasher = hashlib.sha256()
    downloaded = 0
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        total = int(resp.headers.get("Content-Length") or 0)
        with dest_tmp.open("wb") as out:
            while True:
                chunk = resp.read(DOWNLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                out.write(chunk)
                hasher.update(chunk)
                downloaded += len(chunk)
                on_progress(downloaded, total)
    return downloaded, hasher.hexdigest()


# ---------------------------------------------------------------------------
# UpdateManager state machine & lifecycle
# ---------------------------------------------------------------------------


class UpdateManager:
    """Manages update checks, downloads, verification, and safe deferred installation."""

    def __init__(
        self,
        *,
        service: ControlPlaneService,
        event_bus: EventBus,
        updates_dir: Path,
        build_info: BuildInfo | None = None,
        github_repo: str | None = None,
        manifest_url: str | None = None,
        public_key_b64: str | None = None,
        fetch_json: Callable[[str], Any] | None = None,
        fetch_text: Callable[[str], str] | None = None,
        download_file: Callable[[str, Path, Callable[[int, int], None]], tuple[int, str]] | None = None,
        launch_installer: Callable[[Path, dict[str, Any]], dict[str, Any]] | None = None,
        initial_delay_seconds: float = INITIAL_CHECK_DELAY_SECONDS,
        check_interval_seconds: float = AUTO_CHECK_INTERVAL_SECONDS,
        app_bundle_detector: Callable[[], Path | None] | None = None,
    ) -> None:
        self.service = service
        self.event_bus = event_bus
        self.updates_dir = Path(updates_dir)
        self.build_info = build_info or load_build_info()
        self.github_repo = (
            github_repo
            if github_repo is not None
            else (
                os.environ.get("SADOU_UPDATE_REPO")
                or os.environ.get("SAU_UPDATE_REPO")
                or DEFAULT_UPDATE_REPO
            ).strip()
        )
        self.manifest_url = (
            manifest_url
            if manifest_url is not None
            else (
                os.environ.get("SADOU_UPDATE_MANIFEST_URL")
                or os.environ.get("SAU_UPDATE_MANIFEST_URL")
                or ""
            ).strip()
        )
        self.public_key_b64 = (
            public_key_b64
            if public_key_b64 is not None
            else (
                os.environ.get("SADOU_UPDATE_PUBLIC_KEY")
                or os.environ.get("SAU_UPDATE_PUBLIC_KEY")
                or DEFAULT_UPDATE_PUBLIC_KEY
            ).strip()
        )
        self._ua = f"SadouDesktop/{self.build_info.version}"
        self._default_fetch_json_fn: Callable[[str], Any] = lambda url: _default_fetch_json(
            url, user_agent=self._ua
        )
        self._default_fetch_text_fn: Callable[[str], str] = lambda url: _default_fetch_text(
            url, user_agent=self._ua
        )
        self._fetch_json = fetch_json or self._default_fetch_json_fn
        self._fetch_text = fetch_text or self._default_fetch_text_fn
        self._api_etag: str | None = None
        self._api_cached_releases: list[dict[str, Any]] | None = None
        self._rate_limit_until: float = 0.0
        self._last_logged_error_key: str | None = None
        self._download_file = download_file or (
            lambda url, tmp, cb: _default_download_file(
                url, tmp, user_agent=self._ua, on_progress=cb
            )
        )
        self._launch_installer = launch_installer or self._default_launch_installer
        self._app_bundle_detector = app_bundle_detector or _detect_writable_macos_app_bundle
        self.initial_delay_seconds = initial_delay_seconds
        self.check_interval_seconds = check_interval_seconds

        self._status: str = "idle"
        self._available_update: dict[str, Any] | None = None
        self._download_progress: dict[str, Any] = {
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "percent": 0.0,
            "file_path": None,
            "verified_sha256": False,
            "verified_signature": False,
        }
        self._deferred_install: bool = False
        self._last_error: str | None = None
        self._lock = asyncio.Lock()
        self._bg_task: asyncio.Task[None] | None = None
        self._download_task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()
        self._last_progress_emit = 0.0

    def get_state(self) -> dict[str, Any]:
        return {
            "build": asdict(self.build_info),
            "settings": self.service.get_update_settings(
                default_channel=self.build_info.channel_hint
            ),
            "status": self._status,
            "available_update": self._available_update,
            "download_progress": dict(self._download_progress),
            "active_blocking_jobs": self.service.list_active_blocking_job_ids(),
            "deferred_install": self._deferred_install,
            "last_error": self._last_error,
            "github_repo": self.github_repo,
        }

    def _emit_state(self) -> None:
        self.event_bus.publish("update_status", self.get_state())

    def start(self) -> None:
        if self._bg_task is not None and not self._bg_task.done():
            return
        self._stop_event.clear()
        self._bg_task = asyncio.create_task(self._background_loop(), name="sau-updater")

    async def stop(self) -> None:
        self._stop_event.set()
        for task in (self._bg_task, self._download_task):
            if task is not None and not task.done():
                task.cancel()
                try:
                    await task
                except asyncio.CancelledError:
                    pass
        self._bg_task = None
        self._download_task = None

    async def _background_loop(self) -> None:
        try:
            await asyncio.wait_for(self._stop_event.wait(), timeout=self.initial_delay_seconds)
            return
        except asyncio.TimeoutError:
            pass
        while not self._stop_event.is_set():
            try:
                settings = self.service.get_update_settings(
                    default_channel=self.build_info.channel_hint
                )
                if settings["auto_check"]:
                    await self.check_for_updates(manual=False)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._status = "error"
                self._last_error = str(exc)
                self._emit_state()
            try:
                sleep_seconds = self.check_interval_seconds
                rem_backoff = self._rate_limit_until - time.monotonic()
                if rem_backoff > sleep_seconds:
                    sleep_seconds = rem_backoff
                await asyncio.wait_for(self._stop_event.wait(), timeout=sleep_seconds)
                return
            except asyncio.TimeoutError:
                pass

    def on_channel_changed(self, _new_channel: str) -> None:
        """Reset transient update state when the user switches Stable/Beta channel."""
        self._available_update = None
        self._deferred_install = False
        self._last_error = None
        self._download_progress = {
            "downloaded_bytes": 0,
            "total_bytes": 0,
            "percent": 0.0,
            "file_path": None,
            "verified_sha256": False,
            "verified_signature": False,
        }
        self._status = "idle"
        self._emit_state()

    def _resolve_update_from_manifest_url(self, channel: str) -> dict[str, Any] | None:
        payload = self._fetch_json(self.manifest_url)
        if not isinstance(payload, dict):
            return None
        channels = payload.get("channels")
        entry: dict[str, Any] | None = None
        if isinstance(channels, dict):
            stable_entry = channels.get("stable")
            beta_entry = channels.get("beta")
            if channel == "stable":
                entry = stable_entry if isinstance(stable_entry, dict) else None
            else:
                candidates = [e for e in (stable_entry, beta_entry) if isinstance(e, dict) and e.get("version")]
                if candidates:
                    candidates.sort(key=lambda e: parse_semver(str(e["version"])), reverse=True)
                    entry = candidates[0]
        elif payload.get("version"):
            entry = payload
        if entry is None:
            return None
        return self._build_candidate_from_entry(entry, channel=channel)

    def _build_candidate_from_entry(
        self,
        entry: dict[str, Any],
        *,
        channel: str,
        release_url: str = "",
        published_at: str = "",
        fallback_notes: str = "",
    ) -> dict[str, Any] | None:
        version = str(entry.get("version") or "").strip().lstrip("vV")
        if not version:
            return None
        platforms_map = entry.get("platforms") or {}
        if not isinstance(platforms_map, dict):
            return None
        prefer_zip = self._app_bundle_detector() is not None
        selected = _select_platform_asset_from_manifest(
            platforms_map,
            self.build_info.platform,
            self.build_info.arch,
            prefer_macos_zip=prefer_zip,
        )
        if selected is None:
            return None
        platform_key, asset_raw = selected
        entry_channel = str(entry.get("channel") or ("beta" if is_prerelease(version) else "stable")).lower()
        return {
            "version": version,
            "build_number": int(entry.get("build_number") or 0),
            "built_at": str(entry.get("built_at") or ""),
            "channel": entry_channel if entry_channel in ("stable", "beta") else channel,
            "is_prerelease": bool(entry.get("is_prerelease", is_prerelease(version))),
            "published_at": str(entry.get("published_at") or published_at or ""),
            "notes": str(entry.get("notes") or fallback_notes or ""),
            "release_url": str(entry.get("release_url") or release_url or ""),
            "asset": {
                "platform_key": platform_key,
                "filename": _safe_filename(str(asset_raw["filename"])),
                "url": str(asset_raw["url"]),
                "size_bytes": int(asset_raw.get("size_bytes") or 0),
                "sha256": str(asset_raw.get("sha256") or "").strip().lower(),
                "ed25519_signature": str(asset_raw.get("ed25519_signature") or "").strip(),
            },
        }

    def _resolve_update_from_github_static(
        self, channel: str
    ) -> tuple[bool, dict[str, Any] | None]:
        """Resolve latest release via quota-free GitHub static URLs and ``releases.atom``.

        Returns ``(resolved, candidate)``. When ``resolved`` is ``True`` the static source
        gave a definitive answer (either a candidate or ``None`` meaning no matching release
        exists for ``channel``). When ``False`` the caller should fall back to ``api.github.com``.
        """
        base = f"https://github.com/{self.github_repo}"
        if channel == "stable":
            latest_manifest_url = f"{base}/releases/latest/download/release-manifest.json"
            try:
                manifest_data = self._fetch_json(latest_manifest_url)
                if isinstance(manifest_data, dict) and manifest_data.get("version"):
                    ver = str(manifest_data["version"]).strip().lstrip("vV")
                    if not manifest_data.get("is_prerelease") and not is_prerelease(ver):
                        return True, self._build_candidate_from_entry(
                            manifest_data,
                            channel="stable",
                            release_url=str(manifest_data.get("release_url") or f"{base}/releases/latest"),
                        )
            except urllib.error.HTTPError as exc:
                logger.debug("Static latest manifest unavailable (HTTP %s), checking releases.atom", exc.code)
            except Exception as exc:
                logger.debug("Static latest manifest fetch failed (%s), checking releases.atom", exc)

            try:
                atom_xml = self._fetch_text(f"{base}/releases.atom")
                entries = parse_github_releases_atom(atom_xml)
            except Exception as exc:
                logger.debug("GitHub releases.atom unavailable for stable (%s), falling back to API", exc)
                return False, None

            chosen_atom = select_atom_entry_for_channel(entries, "stable")
            if chosen_atom is None:
                return True, None
            tag = chosen_atom["tag_name"]
            manifest_url = (
                f"{base}/releases/download/{urllib.parse.quote(tag, safe='')}/release-manifest.json"
            )
            try:
                manifest_data = self._fetch_json(manifest_url)
                if isinstance(manifest_data, dict):
                    manifest_data.setdefault("version", tag.lstrip("vV"))
                    return True, self._build_candidate_from_entry(
                        manifest_data,
                        channel="stable",
                        release_url=chosen_atom["html_url"],
                        published_at=chosen_atom["published_at"],
                    )
            except Exception as exc:
                logger.debug("Static manifest for %s unavailable (%s), falling back to API", tag, exc)
            return False, None

        # beta channel: resolve highest SemVer (stable or prerelease) tag via releases.atom
        try:
            atom_xml = self._fetch_text(f"{base}/releases.atom")
            entries = parse_github_releases_atom(atom_xml)
        except Exception as exc:
            logger.debug("GitHub releases.atom unavailable for beta (%s), falling back to API", exc)
            return False, None

        if not entries:
            return True, None
        chosen_atom = select_atom_entry_for_channel(entries, "beta")
        if chosen_atom is None:
            return True, None
        tag = chosen_atom["tag_name"]
        manifest_url = (
            f"{base}/releases/download/{urllib.parse.quote(tag, safe='')}/release-manifest.json"
        )
        try:
            manifest_data = self._fetch_json(manifest_url)
            if isinstance(manifest_data, dict):
                manifest_data.setdefault("version", tag.lstrip("vV"))
                return True, self._build_candidate_from_entry(
                    manifest_data,
                    channel="beta",
                    release_url=chosen_atom["html_url"],
                    published_at=chosen_atom["published_at"],
                )
        except Exception as exc:
            logger.debug("Static manifest for %s unavailable (%s), falling back to API", tag, exc)
        return False, None

    def _resolve_update_from_github(self, channel: str) -> dict[str, Any] | None:
        can_use_static = (
            self._fetch_json is self._default_fetch_json_fn
            and self._fetch_text is self._default_fetch_text_fn
        ) or (self._fetch_text is not self._default_fetch_text_fn)
        if can_use_static:
            resolved, static_candidate = self._resolve_update_from_github_static(channel)
            if resolved:
                return static_candidate

        api_url = f"https://api.github.com/repos/{self.github_repo}/releases?per_page=20"
        if self._fetch_json is self._default_fetch_json_fn:
            data, new_etag, not_modified = _default_fetch_json_conditional(
                api_url,
                user_agent=self._ua,
                etag=self._api_etag,
            )
            if not_modified and self._api_cached_releases is not None:
                releases = self._api_cached_releases
            else:
                releases = data
                if isinstance(releases, list):
                    self._api_etag = new_etag
                    self._api_cached_releases = releases
        else:
            releases = self._fetch_json(api_url)
        if not isinstance(releases, list):
            raise RuntimeError("GitHub Releases API returned unexpected response")
        chosen = select_release_for_channel(releases, channel)
        if chosen is None:
            return None
        tag = str(chosen.get("tag_name") or "").strip()
        version = tag.lstrip("vV")
        release_url = str(chosen.get("html_url") or "")
        published_at = str(chosen.get("published_at") or "")
        notes = str(chosen.get("body") or "")
        assets = chosen.get("assets") or []

        manifest_asset = next(
            (a for a in assets if isinstance(a, dict) and a.get("name") == "release-manifest.json"),
            None,
        )
        if manifest_asset and manifest_asset.get("browser_download_url"):
            manifest_data = self._fetch_json(str(manifest_asset["browser_download_url"]))
            if isinstance(manifest_data, dict):
                manifest_data.setdefault("version", version)
                return self._build_candidate_from_entry(
                    manifest_data,
                    channel=channel,
                    release_url=release_url,
                    published_at=published_at,
                    fallback_notes=notes,
                )

        prefer_zip = self._app_bundle_detector() is not None
        fallback = _fallback_asset_from_github_release(
            chosen,
            self.build_info.platform,
            self.build_info.arch,
            prefer_macos_zip=prefer_zip,
        )
        if fallback is None:
            return None
        platform_key, asset_raw = fallback
        sums_asset = next(
            (a for a in assets if isinstance(a, dict) and a.get("name") == "SHA256SUMS.txt"),
            None,
        )
        sha256_hex = ""
        if sums_asset and sums_asset.get("browser_download_url"):
            try:
                sums_map = _parse_sha256sums(self._fetch_text(str(sums_asset["browser_download_url"])))
                sha256_hex = sums_map.get(asset_raw["filename"], "")
            except Exception:
                sha256_hex = ""
        return {
            "version": version,
            "build_number": 0,
            "built_at": "",
            "channel": "beta" if (bool(chosen.get("prerelease")) or is_prerelease(version)) else "stable",
            "is_prerelease": bool(chosen.get("prerelease")) or is_prerelease(version),
            "published_at": published_at,
            "notes": notes,
            "release_url": release_url,
            "asset": {
                "platform_key": platform_key,
                "filename": _safe_filename(str(asset_raw["filename"])),
                "url": str(asset_raw["url"]),
                "size_bytes": int(asset_raw.get("size_bytes") or 0),
                "sha256": sha256_hex,
                "ed25519_signature": "",
            },
        }

    async def check_for_updates(
        self,
        *,
        manual: bool = False,
        channel: str | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            if not manual and self._rate_limit_until > time.monotonic():
                return self.get_state()
            settings = self.service.get_update_settings()
            effective_channel = (channel or settings["channel"]).strip().lower()
            if effective_channel not in ("stable", "beta"):
                raise ValueError(f"Unsupported update channel: {effective_channel!r}")
            self._status = "checking"
            self._last_error = None
            self._emit_state()
            try:
                candidate = await asyncio.to_thread(
                    self._resolve_update_from_manifest_url
                    if self.manifest_url
                    else self._resolve_update_from_github,
                    effective_channel,
                )
            except urllib.error.HTTPError as exc:
                self._status = "error"
                cooldown = _extract_rate_limit_cooldown(exc)
                if cooldown is not None:
                    self._rate_limit_until = time.monotonic() + cooldown
                    self._last_error = f"检查更新触发 GitHub 频率限制（HTTP {exc.code}），已自动延后重试"
                else:
                    self._last_error = f"检查更新失败（HTTP {exc.code}）"
                logger.warning("Update check HTTP error: %s", exc)
                err_key = f"http:{exc.code}"
                if manual or err_key != self._last_logged_error_key:
                    self._last_logged_error_key = err_key
                    try:
                        self.service.append_system_log(
                            level="warning",
                            category="updater",
                            action="check_for_updates",
                            message=self._last_error,
                            detail=traceback.format_exc(),
                        )
                    except Exception:
                        pass
                self._emit_state()
                return self.get_state()
            except Exception as exc:
                self._status = "error"
                self._last_error = f"检查更新失败：{exc}"
                logger.warning("Update check failed: %s", exc)
                err_key = f"err:{type(exc).__name__}"
                if manual or err_key != self._last_logged_error_key:
                    self._last_logged_error_key = err_key
                    try:
                        self.service.append_system_log(
                            level="warning",
                            category="updater",
                            action="check_for_updates",
                            message=self._last_error,
                            detail=traceback.format_exc(),
                        )
                    except Exception:
                        pass
                self._emit_state()
                return self.get_state()

            self._rate_limit_until = 0.0
            self._last_logged_error_key = None
            self.service.update_update_settings(last_checked_at=_utc_now())

            if candidate is None or compare_versions(candidate["version"], self.build_info.version) <= 0:
                self._available_update = None
                self._deferred_install = False
                self._status = "up_to_date"
                self._emit_state()
                return self.get_state()

            if not manual and candidate["version"] == settings["skipped_version"]:
                self._available_update = candidate
                self._status = "up_to_date"
                self._emit_state()
                return self.get_state()

            # Preserve downloaded file if same version was already downloaded and verified.
            prev_ver = self._available_update["version"] if self._available_update else None
            cached_file_raw = self._download_progress.get("file_path")
            cached_exists = bool(cached_file_raw and Path(str(cached_file_raw)).is_file())
            self._available_update = candidate
            if prev_ver != candidate["version"] or not cached_exists:
                self._deferred_install = False
                self._download_progress = {
                    "downloaded_bytes": 0,
                    "total_bytes": int(candidate["asset"].get("size_bytes") or 0),
                    "percent": 0.0,
                    "file_path": None,
                    "verified_sha256": False,
                    "verified_signature": False,
                }
                self._status = "available"
            else:
                if self.service.list_active_blocking_job_ids():
                    self._status = "waiting_idle"
                    self._deferred_install = True
                else:
                    self._status = "downloaded"
                    self._deferred_install = False
            self._emit_state()
        return self.get_state()

    def start_background_download(self) -> dict[str, Any]:
        if self._download_task is None or self._download_task.done():
            self._download_task = asyncio.create_task(self.download_update(), name="sau-update-dl")
        return self.get_state()

    def _prune_old_updates(self, keep_version: str) -> None:
        if not self.updates_dir.is_dir():
            return
        for entry in self.updates_dir.iterdir():
            if entry.is_dir() and entry.name != keep_version:
                shutil.rmtree(entry, ignore_errors=True)

    def prune_installed_updates(self) -> int:
        """Delete already-installed (<= current version) update packages and temp swap helpers."""
        if not self.updates_dir.is_dir():
            return 0
        removed = 0
        for entry in list(self.updates_dir.iterdir()):
            try:
                if entry.is_dir() and entry.name.startswith(".extract-"):
                    shutil.rmtree(entry, ignore_errors=True)
                    removed += 1
                    continue
                if entry.is_file() and entry.name == "apply-macos-update.sh":
                    entry.unlink(missing_ok=True)
                    removed += 1
                    continue
                if entry.is_dir():
                    try:
                        if compare_versions(entry.name, self.build_info.version) <= 0:
                            shutil.rmtree(entry, ignore_errors=True)
                            removed += 1
                    except ValueError:
                        continue
            except OSError:
                continue
        return removed

    async def download_update(self) -> dict[str, Any]:
        async with self._lock:
            candidate = self._available_update
            if candidate is None:
                raise ValueError("当前没有可下载的更新版本")
            asset = candidate["asset"]
            version = str(candidate["version"])
            filename = _safe_filename(str(asset["filename"]))
            expected_sha = str(asset.get("sha256") or "").strip().lower()
            signature_b64 = str(asset.get("ed25519_signature") or "").strip()

            version_dir = ensure_secure_dir(self.updates_dir / version, mode=0o700)
            final_path = version_dir / filename
            tmp_path = version_dir / f".{filename}.{os.getpid()}.part"

            self._status = "downloading"
            self._last_error = None
            self._last_progress_emit = 0.0
            self._download_progress = {
                "downloaded_bytes": 0,
                "total_bytes": int(asset.get("size_bytes") or 0),
                "percent": 0.0,
                "file_path": None,
                "verified_sha256": False,
                "verified_signature": False,
            }
            self._emit_state()

            loop = asyncio.get_running_loop()

            def on_progress(downloaded: int, total: int) -> None:
                denom = total or int(asset.get("size_bytes") or 0)
                percent = round(min(100.0, (downloaded / denom) * 100.0), 1) if denom > 0 else 0.0
                self._download_progress["downloaded_bytes"] = downloaded
                self._download_progress["total_bytes"] = denom
                self._download_progress["percent"] = percent
                now_mono = time.monotonic()
                if now_mono - self._last_progress_emit >= PROGRESS_BROADCAST_INTERVAL:
                    self._last_progress_emit = now_mono
                    loop.call_soon_threadsafe(self._emit_state)

            try:
                downloaded_bytes, actual_sha = await asyncio.to_thread(
                    self._download_file, str(asset["url"]), tmp_path, on_progress
                )
                if not actual_sha:
                    actual_sha = _compute_file_sha256(tmp_path)
                actual_sha = actual_sha.lower()

                verified_sha = False
                if expected_sha:
                    if not re.fullmatch(r"[0-9a-f]{64}", expected_sha) or actual_sha != expected_sha:
                        raise RuntimeError(
                            f"更新包 SHA-256 校验失败（期望 {expected_sha[:12]}…，实际 {actual_sha[:12]}…）"
                        )
                    verified_sha = True

                verified_sig = False
                if self.public_key_b64:
                    if not signature_b64:
                        raise RuntimeError("更新包缺少 Ed25519 签名，已拒绝安装")
                    payload = canonical_signature_payload(version, filename, actual_sha)
                    if not verify_ed25519_signature(self.public_key_b64, payload, signature_b64):
                        raise RuntimeError("更新包 Ed25519 签名验证失败，可能已被篡改")
                    verified_sig = True

                if os.name != "nt":
                    os.chmod(tmp_path, 0o600)
                os.replace(tmp_path, final_path)
                self._prune_old_updates(version)

                self._download_progress = {
                    "downloaded_bytes": downloaded_bytes,
                    "total_bytes": max(downloaded_bytes, int(asset.get("size_bytes") or 0)),
                    "percent": 100.0,
                    "file_path": str(final_path),
                    "verified_sha256": verified_sha,
                    "verified_signature": verified_sig,
                }
                if self.service.list_active_blocking_job_ids():
                    self._status = "waiting_idle"
                    self._deferred_install = True
                else:
                    self._status = "downloaded"
                self._emit_state()
                return self.get_state()
            except Exception as exc:
                tmp_path.unlink(missing_ok=True)
                self._status = "error"
                self._last_error = f"下载或校验失败：{exc}"
                logger.error("Update download/verify failed: %s", exc)
                try:
                    self.service.append_system_log(
                        level="error",
                        category="updater",
                        action="download_update",
                        message=self._last_error,
                        detail=traceback.format_exc(),
                    )
                except Exception:
                    pass
                self._emit_state()
                return self.get_state()

    def _default_launch_installer(self, file_path: Path, candidate: dict[str, Any]) -> dict[str, Any]:
        """Launch platform-appropriate installer detached from this process."""
        if sys.platform.startswith("win"):
            creationflags = (
                getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | getattr(subprocess, "DETACHED_PROCESS", 0)
            )
            subprocess.Popen(
                [str(file_path), "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/RELAUNCH"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                creationflags=creationflags,
            )
            return {"launched": True, "mode": "inno_silent", "should_quit_app": True}

        if sys.platform == "darwin":
            writable_app = self._app_bundle_detector()
            if file_path.suffix == ".zip" and writable_app is not None:
                helper = self._write_macos_swap_helper(file_path, writable_app)
                subprocess.Popen(
                    ["/bin/sh", str(helper)],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    close_fds=True,
                    start_new_session=True,
                )
                return {"launched": True, "mode": "macos_app_swap", "should_quit_app": True}
            # Fallback to macOS Installer (.pkg)
            subprocess.Popen(
                ["/usr/bin/open", str(file_path)],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
                start_new_session=True,
            )
            return {"launched": True, "mode": "macos_pkg_open", "should_quit_app": False}

        raise RuntimeError(f"当前平台 {self.build_info.platform} 暂不支持自动启动安装器，请手动安装：{file_path}")

    def _write_macos_swap_helper(self, zip_path: Path, app_path: Path) -> Path:
        parent_dir = app_path.parent
        app_name = app_path.name
        extract_dir = self.updates_dir / f".extract-{os.getpid()}"
        new_app = parent_dir / f".{app_name}.new"
        backup_app = parent_dir / f".{app_name}.previous"
        helper_path = self.updates_dir / "apply-macos-update.sh"
        q = shlex.quote
        script = f"""#!/bin/sh
set -eu
ZIP_PATH={q(str(zip_path))}
TARGET_APP={q(str(app_path))}
APP_NAME={q(app_name)}
EXTRACT_DIR={q(str(extract_dir))}
NEW_APP={q(str(new_app))}
BACKUP_APP={q(str(backup_app))}

/bin/sleep 2
/bin/rm -rf "$EXTRACT_DIR" "$NEW_APP"
/bin/mkdir -p "$EXTRACT_DIR"
/usr/bin/ditto -x -k "$ZIP_PATH" "$EXTRACT_DIR"
SOURCE_APP="$EXTRACT_DIR/$APP_NAME"
[ -d "$SOURCE_APP" ] || exit 1

if /usr/bin/codesign -d "$SOURCE_APP" >/dev/null 2>&1; then
    /usr/bin/codesign --verify --deep --strict "$SOURCE_APP" || exit 1
fi

/bin/rm -rf "$BACKUP_APP"
/bin/mv "$SOURCE_APP" "$NEW_APP"
if [ -e "$TARGET_APP" ]; then
    /bin/mv "$TARGET_APP" "$BACKUP_APP"
fi
if /bin/mv "$NEW_APP" "$TARGET_APP"; then
    /bin/rm -rf "$BACKUP_APP" "$EXTRACT_DIR"
    /usr/bin/open -a "$TARGET_APP" || true
else
    [ ! -e "$BACKUP_APP" ] || /bin/mv "$BACKUP_APP" "$TARGET_APP"
    exit 1
fi
"""
        helper_path.write_text(script, encoding="utf-8")
        os.chmod(helper_path, 0o700)
        return helper_path

    async def install_update(self, *, defer_if_busy: bool = False) -> dict[str, Any]:
        async with self._lock:
            candidate = self._available_update
            raw_path = self._download_progress.get("file_path")
            if candidate is None or not raw_path:
                raise ValueError("尚未下载可安装的更新包")
            file_path = Path(str(raw_path))
            if not file_path.is_file():
                raise ValueError(f"更新包文件不存在：{file_path}")

            blocking = self.service.list_active_blocking_job_ids()
            if blocking:
                self._deferred_install = True
                self._status = "waiting_idle"
                self._emit_state()
                if defer_if_busy:
                    return {
                        "launched": False,
                        "deferred": True,
                        "blocking_job_ids": blocking,
                        "state": self.get_state(),
                    }
                raise UpdateBusyError(blocking)

            try:
                result = await asyncio.to_thread(self._launch_installer, file_path, candidate)
            except Exception as exc:
                logger.exception("Update install launch failed: %s", exc)
                try:
                    self.service.append_system_log(
                        level="error",
                        category="updater",
                        action="install_update",
                        message=f"启动更新安装器失败：{exc}",
                        detail=traceback.format_exc(),
                    )
                except Exception:
                    pass
                raise
            self._deferred_install = False
            self._status = "installing"
            self._emit_state()
            return {**result, "deferred": False, "state": self.get_state()}

    def notify_job_settled(self) -> None:
        """Called by JobScheduler when a job reaches a terminal state."""
        if not self._deferred_install:
            return
        if self.service.list_active_blocking_job_ids():
            return
        # Queue is now idle: surface ready state without auto-installing behind the user's back.
        self._status = "downloaded"
        self._emit_state()
