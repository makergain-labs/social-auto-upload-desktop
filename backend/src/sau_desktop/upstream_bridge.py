"""Bridge translating SAU Desktop RunnerRequest into upstream `sau` CLI commands."""

from __future__ import annotations

import importlib.util
import os
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sau_desktop.policies import sanitize_tencent_short_title
from sau_desktop.protocol import RunnerRequest
from sau_desktop.runner_helpers import should_declare_repost

BEIJING = timezone(timedelta(hours=8))
_URL_RE = re.compile(r"https?://[^\s'\"<>)\]]+")

_ACTION_TO_SUBCMD: dict[str, str] = {
    "publish_video": "upload-video",
    "publish_note": "upload-note",
    "publish_article": "upload-article",
    "verify_work": "verify",
    "publish_draft": "publish-draft",
    "delete_work": "delete",
}


def resolve_upstream_sau_executable() -> list[str] | None:
    """Locate the upstream `sau` CLI executable or Python module if installed."""
    env_bin = os.environ.get("SAU_UPSTREAM_BIN", "").strip()
    if env_bin:
        candidate = Path(env_bin).expanduser()
        if candidate.is_file():
            if candidate.suffix.lower() == ".py":
                return [sys.executable, str(candidate)]
            return [str(candidate)]
        found = shutil.which(env_bin)
        if found:
            return [found]

    sibling = Path(sys.executable).parent / ("sau.exe" if os.name == "nt" else "sau")
    if sibling.is_file():
        return [str(sibling)]

    which_sau = shutil.which("sau")
    if which_sau:
        return [which_sau]

    if importlib.util.find_spec("social_auto_upload") is not None:
        return [sys.executable, "-m", "social_auto_upload"]
    return None


def stage_article_workspace(req: RunnerRequest, work_dir: Path) -> Path:
    """Write article content and copy referenced inline images into `./assets/`."""
    work_dir.mkdir(parents=True, exist_ok=True)
    body = req.content_body or ""
    looks_html = bool(re.match(r"^\s*(<!doctype|<html|<div|<p|<article)", body, re.IGNORECASE))
    ext = ".html" if looks_html else ".md"

    assets_dir = work_dir / "assets"
    for raw_asset in req.article_assets:
        src = Path(raw_asset).expanduser()
        if not src.is_file():
            continue
        assets_dir.mkdir(parents=True, exist_ok=True)
        dest_name = src.name
        dest = assets_dir / dest_name
        shutil.copy2(src, dest)
        body = body.replace(raw_asset, f"./assets/{dest_name}")
        body = body.replace(str(src.resolve()), f"./assets/{dest_name}")

    content_file = work_dir / f"article{ext}"
    content_file.write_text(body, encoding="utf-8")
    return content_file


def _format_beijing_schedule(raw_iso: str | None) -> str | None:
    if not raw_iso:
        return None
    try:
        dt = datetime.fromisoformat(raw_iso.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(BEIJING).strftime("%Y-%m-%d %H:%M")


def build_upstream_command(
    req: RunnerRequest,
    *,
    work_dir: Path,
    sau_bin: list[str],
) -> tuple[list[str], dict[str, str]]:
    """Build an argv command and isolated environment dict for the upstream `sau` CLI."""
    subcmd = _ACTION_TO_SUBCMD.get(req.action)
    if not subcmd:
        raise ValueError(f"Unsupported upstream action: {req.action}")

    platform = req.platform.strip().lower()
    account_name = req.account_id.strip() or f"acc_{platform}"
    cmd: list[str] = [*sau_bin, platform, subcmd, "--account", account_name]

    if req.action == "publish_video":
        if not req.video_path:
            raise ValueError("video_path is required for publish_video")
        cmd.extend(["--file", req.video_path])
        if req.title:
            cmd.extend(["--title", req.title])
        if req.description:
            cmd.extend(["--desc", req.description])
        if req.tags:
            cmd.extend(["--tags", ",".join(t.strip() for t in req.tags if t.strip())])
        if req.cover_path:
            flag = "--thumbnail" if platform in {"dayu", "youtube"} else "--cover"
            cmd.extend([flag, req.cover_path])

    elif req.action == "publish_note":
        if not req.media_paths:
            raise ValueError("media_paths is required for publish_note")
        cmd.append("--images")
        cmd.extend(req.media_paths)
        if req.title:
            cmd.extend(["--title", req.title])
        note_body = req.description or req.content_body
        if note_body:
            cmd.extend(["--note", note_body])
        if req.tags:
            cmd.extend(["--tags", ",".join(t.strip() for t in req.tags if t.strip())])

    elif req.action == "publish_article":
        content_file = stage_article_workspace(req, work_dir)
        cmd.extend(["--content-file", str(content_file)])
        if req.title:
            cmd.extend(["--title", req.title])
        if req.article_theme:
            cmd.extend(["--theme", req.article_theme])
        if req.digest:
            cmd.extend(["--digest", req.digest])
        elif req.description:
            cmd.extend(["--digest", req.description])
        if req.author:
            cmd.extend(["--author", req.author])
        if req.cover_path:
            cmd.extend(["--cover", req.cover_path])
        if req.cover_index is not None and req.cover_index >= 1:
            cmd.extend(["--cover-indices", str(req.cover_index)])
        if req.tags:
            cmd.extend(["--tags", ",".join(t.strip() for t in req.tags if t.strip())])

    elif req.action in {"verify_work", "publish_draft", "delete_work"}:
        if req.work_url:
            cmd.extend(["--url", req.work_url])
        if req.work_id:
            cmd.extend(["--work-id", req.work_id])
        if req.action == "delete_work" and req.permanent:
            cmd.append("--permanent")

    # Shared publishing flags
    if req.action in {"publish_video", "publish_note", "publish_article"}:
        sched = _format_beijing_schedule(req.scheduled_at) if req.publish_mode == "scheduled" else None
        if sched:
            cmd.extend(["--schedule", sched])
        if req.category:
            cmd.extend(["--category", req.category])
        if req.originality:
            cmd.extend(["--originality", req.originality])
        if req.creation_statement:
            cmd.extend(["--source", req.creation_statement])
        elif should_declare_repost(req.repost_source):
            cmd.extend(["--source", f"转载:{req.repost_source}"])
        if platform == "tencent" and req.short_title:
            clean_st = sanitize_tencent_short_title(req.short_title)
            if clean_st:
                cmd.extend(["--short-title", clean_st])
        if platform == "youtube":
            if req.channel_name:
                cmd.extend(["--channel-name", req.channel_name])
            if req.paid_promotion:
                cmd.append("--paid-promotion")
        if req.ai_declaration:
            cmd.append("--ai-declaration")
        if req.save_draft or req.publish_mode == "manual":
            cmd.append("--draft")

    env = dict(os.environ)
    env["PYTHONUNBUFFERED"] = "1"
    env["SAU_PROFILE_DIR"] = req.profile_dir
    env["SAU_STORAGE_STATE"] = str(Path(req.profile_dir) / "storage_state.json")
    if req.chrome_executable:
        env["SAU_CHROME_EXECUTABLE"] = req.chrome_executable
    if req.proxy_url:
        env["HTTP_PROXY"] = req.proxy_url
        env["HTTPS_PROXY"] = req.proxy_url
        env["http_proxy"] = req.proxy_url
        env["https_proxy"] = req.proxy_url

    return cmd, env


def extract_work_url(lines: list[str]) -> str | None:
    """Return the last plausible non-local http(s) receipt URL from CLI output."""
    for line in reversed(lines):
        match = _URL_RE.search(line)
        if match:
            candidate = match.group(0).rstrip(".,;)")
            if "127.0.0.1" not in candidate and "localhost" not in candidate:
                return candidate
    return None
