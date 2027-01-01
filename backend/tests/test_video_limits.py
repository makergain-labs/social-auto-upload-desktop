from __future__ import annotations

import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sadou import video_limits
from sadou.client import DaemonClientError, ensure_within_limits
from sadou.db import Database
from sadou.policies import PLATFORM_POLICIES
from sadou.service import ControlPlaneService
from sadou.video_limits import VideoFacts, check_video_limits

GB = 1024**3
DAYU = PLATFORM_POLICIES["dayu"]
ZHIHU = PLATFORM_POLICIES["zhihu"]


@pytest.fixture(autouse=True)
def _own_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the tests away from the app's real data folder."""
    monkeypatch.setenv("SADOU_HOME", str(tmp_path / "home"))


def _sparse(path: Path, size: int) -> str:
    """An empty file stretched to ``size`` bytes."""
    with path.open("wb") as fh:
        fh.truncate(size)
    return str(path)


def _facts(monkeypatch: pytest.MonkeyPatch, facts: VideoFacts | None) -> None:
    monkeypatch.setattr(video_limits, "probe_video", lambda _path: facts)


@pytest.mark.parametrize(
    ("policy", "facts", "expected"),
    [
        (DAYU, VideoFacts(4.97, False), "至少要 5 秒，这个只有 4.9 秒"),
        (DAYU, VideoFacts(5.0, False), None),
        (DAYU, VideoFacts(1800.0, True), None),
        (DAYU, VideoFacts(1800.2, True), "竖屏视频最长 30 分钟，这个有 30 分钟 1 秒"),
        (DAYU, VideoFacts(7200.0, False), None),
        (ZHIHU, VideoFacts(14400.0, False), None),
        (ZHIHU, VideoFacts(14460.0, True), "视频最长 4 小时，这个有 4 小时 1 分钟"),
    ],
)
def test_duration_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, policy: Any, facts: VideoFacts, expected: str | None
) -> None:
    _facts(monkeypatch, facts)
    problems, notes = check_video_limits(policy, _sparse(tmp_path / "v.mp4", 200 * 1024))
    assert notes == []
    if expected is None:
        assert problems == []
    else:
        assert len(problems) == 1 and expected in problems[0]


@pytest.mark.parametrize(
    ("policy", "portrait", "size", "expected"),
    [
        (ZHIHU, False, 100 * 1024, "至少要"),
        (ZHIHU, False, 100 * 1024 + 1, None),
        (ZHIHU, False, 20 * GB, None),
        (ZHIHU, False, 20 * GB + 1, "最大 20 GB，这个约 20.01 GB"),
        (DAYU, False, 10 * GB, None),
        (DAYU, False, 10 * GB + 1, "视频文件最大 10 GB"),
        (DAYU, True, 5 * GB, None),
        (DAYU, True, 5 * GB + 1, "竖屏视频文件最大 5 GB"),
    ],
)
def test_size_limits(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    policy: Any,
    portrait: bool,
    size: int,
    expected: str | None,
) -> None:
    _facts(monkeypatch, VideoFacts(60.0, portrait))
    # Path.stat is replaced instead of creating files of many gigabytes.
    monkeypatch.setattr(Path, "is_file", lambda _self: True)
    monkeypatch.setattr(Path, "stat", lambda _self, **_kw: SimpleNamespace(st_size=size, st_mtime_ns=1))
    monkeypatch.setattr(Path, "resolve", lambda self, **_kw: self)
    problems, _notes = check_video_limits(policy, str(tmp_path / "v.mp4"))
    if expected is None:
        assert problems == []
    else:
        assert len(problems) == 1 and expected in problems[0]


def test_unreadable_video_is_a_note_and_other_platforms_are_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _facts(monkeypatch, None)
    video = _sparse(tmp_path / "v.mp4", 200 * 1024)
    problems, notes = check_video_limits(DAYU, video)
    assert problems == []
    assert len(notes) == 1 and "读不出" in notes[0]
    assert check_video_limits(PLATFORM_POLICIES["douyin"], video) == ([], [])
    assert check_video_limits(DAYU, str(tmp_path / "missing.mp4")) == ([], [])


def test_probe_caches_results_but_not_failures(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    video_limits._probe.cache_clear()
    path = Path(_sparse(tmp_path / "v.mp4", 10))
    replies: list[Any] = [
        subprocess.TimeoutExpired("python", 10),
        b"[NaN, 0, 0, 0]",
        json.dumps([25, 250, 1080, 1920]).encode(),
    ]
    calls: list[int] = []

    def _run(*_args: Any, **_kwargs: Any) -> Any:
        reply = replies[len(calls)]
        calls.append(1)
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(stdout=reply)

    monkeypatch.setattr(video_limits.subprocess, "run", _run)
    assert video_limits.probe_video(path) is None
    assert video_limits.probe_video(path) is None
    assert video_limits.probe_video(path) == VideoFacts(10.0, True)
    assert video_limits.probe_video(path) == VideoFacts(10.0, True)
    assert len(calls) == 3
    video_limits._probe.cache_clear()


def test_probe_reads_a_real_video(tmp_path: Path) -> None:
    cv2 = pytest.importorskip("cv2")
    np = pytest.importorskip("numpy")
    path = tmp_path / "竖屏 样片.mp4"
    plain = tmp_path / "plain.mp4"
    writer = cv2.VideoWriter(str(plain), cv2.VideoWriter_fourcc(*"mp4v"), 10.0, (120, 200))
    if not writer.isOpened():
        pytest.skip("this OpenCV build cannot write mp4")
    for _ in range(30):
        writer.write(np.zeros((200, 120, 3), dtype=np.uint8))
    writer.release()
    plain.rename(path)

    facts = video_limits.probe_video(path)
    assert facts is not None
    assert facts.portrait is True
    assert facts.duration_sec == pytest.approx(3.0, abs=0.2)
    problems, _notes = check_video_limits(DAYU, str(path))
    assert any("至少要 5 秒" in p for p in problems)


def test_zhihu_limits_match_the_uploader() -> None:
    constants = Path(video_limits.__file__).parent / "vendor/upstream_sau/uploader/zhihu_uploader/constants.py"
    spec = importlib.util.spec_from_file_location("zhihu_constants_for_test", constants)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert ZHIHU.video_min_bytes == mod.ZHIHU_VIDEO_MIN_BYTES + 1
    assert ZHIHU.video_max_bytes == mod.ZHIHU_VIDEO_MAX_BYTES
    assert ZHIHU.video_max_seconds == mod.ZHIHU_VIDEO_MAX_SECONDS


def test_preflight_blocks_live_warns_in_rehearsal_and_keeps_other_accounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _facts(monkeypatch, VideoFacts(2400.0, True))
    video = _sparse(tmp_path / "v.mp4", 200 * 1024)
    db = Database(tmp_path / "state.db")
    db.init_schema()
    svc = ControlPlaneService(db, tmp_path / "profiles")
    try:
        ids = [svc.create_account(p, p)["id"] for p in ("dayu", "douyin")]

        def _plan(**kwargs: Any) -> dict[str, dict[str, Any]]:
            res = svc.validate_batch_preflight(title="测试用的视频标题", video_path=video, account_ids=ids, **kwargs)
            return {a["platform"]: a for a in res["accounts"]}

        live = _plan()
        assert any("最长 30 分钟" in e for e in live["dayu"]["errors"])
        assert len(live["dayu"]["video_errors"]) == 1
        assert live["douyin"]["video_errors"] == []
        assert not any("最长" in e for e in live["douyin"]["errors"])

        rehearsal = _plan(dry_run=True)
        assert rehearsal["dayu"]["errors"] == []
        assert rehearsal["dayu"]["video_errors"] == []
        assert any("正式发布会被拦下" in w for w in rehearsal["dayu"]["warnings"])

        assert _plan(check_file_exists=False)["dayu"]["video_errors"] == []
    finally:
        db.close()


def test_cli_and_mcp_submit_is_refused_even_when_frequency_was_confirmed() -> None:
    class _Client:
        def validate_batch(self, _plan: dict[str, Any]) -> dict[str, Any]:
            return {"accounts": [{"display_name": "大鱼主号", "video_errors": ["大鱼号 竖屏视频最长 30 分钟"]}]}

    for confirmed in (False, True):
        with pytest.raises(DaemonClientError, match="大鱼主号"):
            ensure_within_limits(_Client(), {}, confirmed=confirmed)  # type: ignore[arg-type]
    ensure_within_limits(_Client(), {"dry_run": True}, confirmed=False)  # type: ignore[arg-type]
