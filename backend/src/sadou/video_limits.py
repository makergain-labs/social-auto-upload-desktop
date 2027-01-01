"""提交前按平台限制检查视频的时长和大小。

限制写在 ``PlatformPolicy`` 里，只收录上传程序本来就会拒绝的数值。时长和画面方向用上传
程序同一个库（cv2）读取，结论才会一致。读取放在短命子进程里，坏文件不会拖垮主服务。
"""

from __future__ import annotations

import json
import math
import os
import subprocess
import sys
from functools import lru_cache
from pathlib import Path
from typing import Any, NamedTuple

from sadou.browser import windows_no_window_flags
from sadou.policies import PlatformPolicy

_PROBE_TIMEOUT_SECONDS = 10
_PROBE_SCRIPT = """
import json, sys
import cv2
video = cv2.VideoCapture(sys.argv[1])
print(json.dumps([
    video.get(cv2.CAP_PROP_FPS),
    video.get(cv2.CAP_PROP_FRAME_COUNT),
    video.get(cv2.CAP_PROP_FRAME_WIDTH),
    video.get(cv2.CAP_PROP_FRAME_HEIGHT),
]))
"""


class VideoFacts(NamedTuple):
    duration_sec: float
    portrait: bool


@lru_cache(maxsize=256)
def _probe(path: str, _size: int, _mtime_ns: int) -> VideoFacts:
    """Raises when the file cannot be read, so that failures are never cached."""
    win_kwargs: dict[str, Any] = (
        {"creationflags": windows_no_window_flags()} if os.name == "nt" else {}
    )
    proc = subprocess.run(
        # -P: never import cv2/json from the current directory.
        [sys.executable, "-P", "-c", _PROBE_SCRIPT, path],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=_PROBE_TIMEOUT_SECONDS,
        check=True,
        **win_kwargs,
    )
    fps, frames, width, height = (float(v) for v in json.loads(proc.stdout))
    if not all(math.isfinite(v) and v > 0 for v in (fps, frames, width, height)):
        raise ValueError("video metadata is not readable")
    return VideoFacts(duration_sec=frames / fps, portrait=height > width)


def probe_video(path: Path) -> VideoFacts | None:
    """Duration and orientation of a local video, or None when they cannot be read."""
    try:
        stat = path.stat()
        return _probe(str(path), stat.st_size, stat.st_mtime_ns)
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def _size_text(size: float, *, round_up: bool = False) -> str:
    for unit, factor in (("GB", 1024**3), ("MB", 1024**2)):
        if size >= factor:
            break
    else:
        unit, factor = "KB", 1024
    value = size / factor
    # 刚超一点也要显示得比上限大，否则会出现「最大 10 GB，这个约 10 GB」
    return f"{math.ceil(value * 100) / 100 if round_up else round(value, 2):g} {unit}"


def _duration_text(seconds: float) -> str:
    total = math.ceil(seconds)
    parts = ((total // 3600, "小时"), (total % 3600 // 60, "分钟"), (total % 60, "秒"))
    return " ".join(f"{n} {unit}" for n, unit in parts if n) or "0 秒"


def check_video_limits(policy: PlatformPolicy, video_path: str) -> tuple[list[str], list[str]]:
    """Return ``(problems, notes)``: limits this video breaks, and what could not be checked."""
    needs_facts = any(
        v is not None
        for v in (
            policy.video_min_seconds,
            policy.video_max_seconds,
            policy.video_portrait_max_seconds,
            policy.video_portrait_max_bytes,
        )
    )
    if not needs_facts and policy.video_min_bytes is None and policy.video_max_bytes is None:
        return [], []
    path = Path(str(video_path or "").strip()).expanduser()
    try:
        if not path.is_file():
            return [], []  # 文件缺失由原有检查负责提示
        size = path.stat().st_size
    except OSError:
        return [], []

    label = policy.label
    problems: list[str] = []
    notes: list[str] = []
    facts = probe_video(path.resolve()) if needs_facts else None
    if needs_facts and facts is None:
        notes.append(f"{label} 读不出这个视频的时长，没法提前检查，上传时可能被拒绝")

    portrait = facts is not None and facts.portrait
    kind = "竖屏视频" if portrait else "视频"

    if policy.video_min_bytes is not None and size < policy.video_min_bytes:
        problems.append(
            f"{label} 视频文件至少要 {_size_text(policy.video_min_bytes, round_up=True)}，"
            f"这个只有 {_size_text(size)}"
        )
    max_bytes = policy.video_max_bytes
    if portrait and policy.video_portrait_max_bytes is not None:
        max_bytes = policy.video_portrait_max_bytes
    if max_bytes is not None and size > max_bytes:
        problems.append(
            f"{label} {kind}文件最大 {_size_text(max_bytes)}，这个约 {_size_text(size, round_up=True)}"
        )

    if facts is not None:
        duration = facts.duration_sec
        if policy.video_min_seconds is not None and duration < policy.video_min_seconds:
            problems.append(
                f"{label} 视频至少要 {policy.video_min_seconds} 秒，"
                f"这个只有 {math.floor(duration * 10) / 10:g} 秒"
            )
        max_seconds = policy.video_max_seconds
        if portrait and policy.video_portrait_max_seconds is not None:
            max_seconds = policy.video_portrait_max_seconds
        if max_seconds is not None and duration > max_seconds:
            problems.append(
                f"{label} {kind}最长 {_duration_text(max_seconds)}，这个有 {_duration_text(duration)}"
            )
    return problems, notes
