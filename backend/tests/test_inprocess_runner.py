"""Unit tests for single-process vendored engine execution and direct event sink."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

from sadou.runner.engine_exec import _is_inprocess_engine_eligible, _run_vendored_engine_in_process
from sadou.upstream_bridge import VENDORED_SAU_CLI, VENDORED_SAU_DIR


def test_sau_events_direct_sink_bypasses_stdout(capsys: pytest.CaptureFixture[str]) -> None:
    if str(VENDORED_SAU_DIR) not in sys.path:
        sys.path.insert(0, str(VENDORED_SAU_DIR))
    from utils import sau_events

    captured: list[tuple[str, dict]] = []
    prev = sau_events.set_event_sink(lambda name, payload: captured.append((name, payload)))
    try:
        sau_events.emit_sau_event("commit_point", message="direct hook test")
    finally:
        sau_events.set_event_sink(prev)

    assert capsys.readouterr().out == ""
    assert captured == [("commit_point", {"event": "commit_point", "message": "direct hook test"})]


def test_inprocess_eligibility_guard(monkeypatch: pytest.MonkeyPatch) -> None:
    valid_cmd = [sys.executable, str(VENDORED_SAU_CLI), "douyin", "check"]
    monkeypatch.delenv("SAU_RUNNER_INPROCESS", raising=False)
    monkeypatch.delenv("SAU_UPSTREAM_BIN", raising=False)
    assert _is_inprocess_engine_eligible(valid_cmd) is False

    monkeypatch.setenv("SAU_RUNNER_INPROCESS", "1")
    assert _is_inprocess_engine_eligible(valid_cmd) is True

    monkeypatch.setenv("SAU_UPSTREAM_BIN", "/usr/local/bin/custom-sau")
    assert _is_inprocess_engine_eligible(valid_cmd) is False

    monkeypatch.delenv("SAU_UPSTREAM_BIN", raising=False)
    assert _is_inprocess_engine_eligible(["/usr/bin/echo", "hi"]) is False


def test_inprocess_vendored_engine_help_runs_without_second_subprocess(tmp_path: Path) -> None:
    lines: list[str] = []
    events: list[tuple[str, dict]] = []
    exit_code, timed_out = _run_vendored_engine_in_process(
        [sys.executable, str(VENDORED_SAU_CLI), "--help"],
        {"SAU_UPSTREAM_DATA_DIR": str(tmp_path / "engine-runtime"), "SAU_DESKTOP_EVENTS": "1"},
        handle_line=lines.append,
        handle_event_dict=lambda name, payload: events.append((name, payload)),
        timeout_seconds=15,
    )
    assert exit_code == 0
    assert timed_out is False
    assert any("usage:" in line.lower() for line in lines)


def test_inprocess_emit_writes_to_real_stdout_without_recursion(tmp_path: Path) -> None:
    """Regression: handle_line calling real _emit() must never recurse into redirected sys.stdout."""
    import io
    import json
    from sadou.protocol import make_log_event
    from sadou.runner import events as runner_events

    real_buf = io.StringIO()
    prev_stdout = sys.stdout
    sys.stdout = real_buf  # type: ignore[assignment]
    try:
        exit_code, timed_out = _run_vendored_engine_in_process(
            [sys.executable, str(VENDORED_SAU_CLI), "--help"],
            {"SAU_UPSTREAM_DATA_DIR": str(tmp_path / "engine-runtime"), "SAU_DESKTOP_EVENTS": "1"},
            handle_line=lambda line: runner_events._emit(make_log_event(line)) if line.strip() else None,
            handle_event_dict=lambda _n, _p: None,
            timeout_seconds=15,
        )
    finally:
        sys.stdout = prev_stdout

    assert exit_code == 0
    assert timed_out is False
    emitted_lines = [ln for ln in real_buf.getvalue().splitlines() if ln.strip()]
    assert len(emitted_lines) >= 2
    parsed = [json.loads(ln) for ln in emitted_lines]
    assert any("usage:" in str(p.get("message", "")).lower() for p in parsed)
