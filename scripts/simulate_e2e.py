#!/usr/bin/env python3
"""Reusable full-flow automated simulation harness for 撒豆自动投稿 (Sadou).

Supports two complementary layers:
  - ``api``: Live loopback FastAPI daemon + ``sim_runner.py`` fault injection +
    security checks + media/spreadsheet intake + templates/drafts/versions +
    video/note/article dry-runs + anti-double-post state machine + SSE +
    notifications/logs/storage/updates + ``sadou`` CLI + ``sadou-mcp`` stdio +
    daemon crash recovery.
  - ``ui``: Real headless local Chrome (via ``patchright``) driving Vite dev
    server connected to a live daemon across all 8 desktop views, asserting zero
    console errors, zero page errors, and zero unexpected HTTP >= 400 responses.

Usage:
  uv run --directory backend python ../scripts/simulate_e2e.py --mode all
  uv run --directory backend python ../scripts/simulate_e2e.py --mode api --json
  uv run --directory backend python ../scripts/simulate_e2e.py --mode ui --artifacts-dir /tmp/sau-sim
"""

from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
SIM_RUNNER = REPO_ROOT / "scripts" / "sim_runner.py"
DESKTOP_DIR = REPO_ROOT / "desktop"
BEIJING = timezone(timedelta(hours=8))

# Make sure sadou is importable when invoked via system python or uv.
BACKEND_SRC = REPO_ROOT / "backend" / "src"
if str(BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(BACKEND_SRC))


@dataclass
class StepResult:
    name: str
    layer: str
    status: str  # "passed" | "failed" | "skipped"
    duration_ms: int
    detail: str = ""
    screenshot: str | None = None


@dataclass
class SimulationReport:
    mode: str
    started_at: str
    finished_at: str = ""
    steps: list[StepResult] = field(default_factory=list)
    console_errors: list[str] = field(default_factory=list)
    page_errors: list[str] = field(default_factory=list)
    http_errors: list[str] = field(default_factory=list)

    @property
    def passed_count(self) -> int:
        return sum(1 for s in self.steps if s.status == "passed")

    @property
    def failed_count(self) -> int:
        return sum(1 for s in self.steps if s.status == "failed")

    def to_dict(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "passed": self.passed_count,
            "failed": self.failed_count,
            "steps": [asdict(s) for s in self.steps],
            "console_errors": self.console_errors,
            "page_errors": self.page_errors,
            "http_errors": self.http_errors,
        }


# ---------------------------------------------------------------------------
# Fixture generation (cv2 + numpy + stdlib zipfile, zero external tools)
# ---------------------------------------------------------------------------


def _build_minimal_xlsx(rows: list[list[str]]) -> bytes:
    """Create a minimal standards-compliant XLSX workbook in memory."""

    def _col_letter(idx: int) -> str:
        res = ""
        n = idx + 1
        while n:
            n, rem = divmod(n - 1, 26)
            res = chr(65 + rem) + res
        return res

    def _xml_esc(val: str) -> str:
        return (
            val.replace("&", "&amp;")
            .replace("<", "&lt;")
            .replace(">", "&gt;")
            .replace('"', "&quot;")
        )

    sheet_rows: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells = []
        for c_idx, val in enumerate(row):
            ref = f"{_col_letter(c_idx)}{r_idx}"
            cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{_xml_esc(val)}</t></is></c>')
        sheet_rows.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f'<sheetData>{"".join(sheet_rows)}</sheetData>'
        "</worksheet>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        '<sheets><sheet name="Sheet1" sheetId="1" r:id="rId1"/></sheets>'
        "</workbook>"
    )
    wb_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        'Target="worksheets/sheet1.xml"/>'
        "</Relationships>"
    )
    root_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        "</Types>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", root_rels_xml)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels_xml)
        zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)
    return buf.getvalue()


def generate_fixtures(target_dir: Path) -> dict[str, Path]:
    """Generate valid MP4 video, PNG images (16:9, 3:4, 1:1), CSV, and XLSX fixtures."""
    import cv2
    import numpy as np

    target_dir.mkdir(parents=True, exist_ok=True)

    # 1. Valid 16:9 MP4 video (640x360, ~1s @ 10fps)
    video_path = target_dir / "demo.mp4"
    writer = cv2.VideoWriter(
        str(video_path),
        cv2.VideoWriter_fourcc(*"mp4v"),
        10.0,
        (640, 360),
    )
    assert writer.isOpened(), "Failed to open cv2 VideoWriter for demo.mp4"
    for idx in range(10):
        frame = np.zeros((360, 640, 3), dtype=np.uint8)
        frame[:, :] = (40 + idx * 18, 90, 180 - idx * 10)
        cv2.putText(
            frame,
            f"SADOU SIM FRAME {idx + 1}",
            (90, 190),
            cv2.FONT_HERSHEY_SIMPLEX,
            1.2,
            (255, 255, 255),
            2,
            cv2.LINE_AA,
        )
        writer.write(frame)
    writer.release()

    # 2. PNG images
    def _save_png(name: str, w: int, h: int, color: tuple[int, int, int], label: str) -> Path:
        img = np.zeros((h, w, 3), dtype=np.uint8)
        img[:, :] = color
        cv2.rectangle(img, (16, 16), (w - 16, h - 16), (255, 255, 255), 3)
        cv2.putText(img, label, (36, h // 2), cv2.FONT_HERSHEY_SIMPLEX, 0.9, (255, 255, 255), 2)
        out = target_dir / name
        assert cv2.imwrite(str(out), img), f"Failed to write {out}"
        return out

    cover_16_9 = _save_png("cover_16_9.png", 640, 360, (120, 70, 30), "COVER 16:9")
    cover_3_4 = _save_png("cover_3_4.png", 360, 480, (50, 110, 60), "COVER 3:4")
    note_img = _save_png("note_img.png", 400, 400, (70, 50, 130), "NOTE 1:1")
    evidence_png = _save_png("evidence.png", 480, 270, (30, 120, 90), "EVIDENCE OK")

    # 3. CSV & XLSX batch spreadsheets (matching BatchPublishView CSV_TEMPLATE schema)
    csv_path = target_dir / "batch.csv"
    rows = [
        ["video_path", "title", "description", "tags", "group_name", "scheduled_at", "cover_path"],
        [str(video_path), "批量模拟视频A", "来自 CSV 导入测试", "AI,效率", "UI测试分组", "", str(cover_16_9)],
        [str(video_path), "批量模拟视频B", "第二条测试视频", "开源,工具", "UI测试分组", "", str(cover_16_9)],
    ]
    buf = io.StringIO()
    import csv as _csv

    w = _csv.writer(buf)
    w.writerows(rows)
    csv_path.write_text(buf.getvalue(), encoding="utf-8")

    xlsx_path = target_dir / "batch.xlsx"
    xlsx_path.write_bytes(_build_minimal_xlsx(rows))

    return {
        "video": video_path,
        "cover_16_9": cover_16_9,
        "cover_3_4": cover_3_4,
        "note_img": note_img,
        "evidence": evidence_png,
        "csv": csv_path,
        "xlsx": xlsx_path,
    }


# ---------------------------------------------------------------------------
# Live daemon helper (runs real uvicorn with injected sim_runner)
# ---------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class LiveSimDaemon:
    """Runs a real loopback FastAPI/uvicorn daemon in a background thread."""

    def __init__(
        self,
        home_dir: Path,
        *,
        rules_path: Path,
        state_path: Path,
        dev_origins: tuple[str, ...] = (),
        port: int | None = None,
    ) -> None:
        self.home_dir = home_dir
        self.rules_path = rules_path
        self.state_path = state_path
        self.dev_origins = dev_origins
        self.port = port or _free_port()
        self.token = ""
        self._server: Any = None
        self._thread: threading.Thread | None = None
        self.base_url = f"http://127.0.0.1:{self.port}"

    def start(self) -> None:
        import uvicorn
        from sadou import __version__
        from sadou.app import create_app
        from sadou.config import DEFAULT_ALLOWED_ORIGINS, Settings, ensure_secure_dir
        from sadou.security import generate_token, write_daemon_info, write_daemon_token

        ensure_secure_dir(self.home_dir, mode=0o700)
        ensure_secure_dir(self.home_dir / "profiles", mode=0o700)

        self.token = generate_token()
        allowed_origins = DEFAULT_ALLOWED_ORIGINS + tuple(
            o for o in self.dev_origins if o and o not in DEFAULT_ALLOWED_ORIGINS
        )
        settings = Settings(
            home_dir=self.home_dir,
            host="127.0.0.1",
            port=self.port,
            allowed_origins=allowed_origins,
        )
        write_daemon_token(settings.token_path, self.token)
        write_daemon_info(
            settings.daemon_info_path,
            host="127.0.0.1",
            port=self.port,
            pid=os.getpid(),
            version=__version__,
        )

        runner_cmd = [
            sys.executable,
            str(SIM_RUNNER),
            "--rules",
            str(self.rules_path),
            "--state",
            str(self.state_path),
        ]
        app = create_app(
            settings,
            token=self.token,
            bound_port=self.port,
            enable_scheduler=True,
            runner_command=runner_cmd,
        )
        config = uvicorn.Config(app=app, host="127.0.0.1", port=self.port, log_level="warning")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()

        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            try:
                status, data = self.request("GET", "/health")
                if status == 200 and data.get("status") == "ok":
                    return
            except Exception:
                time.sleep(0.1)
        raise RuntimeError(f"LiveSimDaemon failed to start on {self.base_url}")

    def stop(self) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(timeout=8.0)

    def request(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        headers: dict[str, str] | None = None,
        include_auth: bool = True,
        raw_response: bool = False,
        timeout: float = 15.0,
    ) -> tuple[int, Any]:
        req_headers: dict[str, str] = {}
        if include_auth and self.token:
            req_headers["Authorization"] = f"Bearer {self.token}"
        data_bytes: bytes | None = None
        if body is not None:
            if isinstance(body, (bytes, bytearray)):
                data_bytes = bytes(body)
            else:
                data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
                req_headers["Content-Type"] = "application/json"
        if headers:
            req_headers.update(headers)
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data_bytes,
            headers=req_headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
                if raw_response:
                    return resp.status, raw
                return resp.status, json.loads(raw.decode("utf-8")) if raw else None
        except urllib.error.HTTPError as err:
            raw = err.read()
            if raw_response:
                return err.code, raw
            try:
                parsed = json.loads(raw.decode("utf-8")) if raw else None
            except ValueError:
                parsed = raw.decode("utf-8", errors="replace")
            return err.code, parsed

    def upload_multipart(
        self,
        path: str,
        fields: list[tuple[str, str, bytes, str]],
        timeout: float = 20.0,
    ) -> tuple[int, Any]:
        boundary = f"----SadouSimBoundary{int(time.time() * 1000)}"
        parts: list[bytes] = []
        for field_name, filename, content, content_type in fields:
            parts.append(f"--{boundary}\r\n".encode("utf-8"))
            parts.append(
                f'Content-Disposition: form-data; name="{field_name}"; filename="{filename}"\r\n'.encode(
                    "utf-8"
                )
            )
            parts.append(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
            parts.append(content)
            parts.append(b"\r\n")
        parts.append(f"--{boundary}--\r\n".encode("utf-8"))
        payload = b"".join(parts)
        return self.request(
            "POST",
            path,
            body=payload,
            headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
            timeout=timeout,
        )


def _wait_for_jobs(
    daemon: LiveSimDaemon,
    batch_id: str,
    target_statuses: set[str],
    *,
    timeout: float = 20.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last: dict[str, Any] = {}
    while time.monotonic() < deadline:
        status, batch = daemon.request("GET", f"/api/v1/batches/{batch_id}")
        assert status == 200, f"GET batch failed: {status} {batch}"
        last = batch
        if all(j["status"] in target_statuses for j in batch["jobs"]):
            return batch
        time.sleep(0.1)
    statuses = {j["platform"]: j["status"] for j in last.get("jobs", [])}
    raise AssertionError(f"Timed out waiting for batch {batch_id} ({target_statuses}); got {statuses}")


def _record_step(report: SimulationReport, layer: str, name: str, fn: Any) -> Any:
    t0 = time.monotonic()
    try:
        detail = fn()
        ms = int((time.monotonic() - t0) * 1000)
        report.steps.append(
            StepResult(name=name, layer=layer, status="passed", duration_ms=ms, detail=str(detail or ""))
        )
        return detail
    except Exception as exc:
        ms = int((time.monotonic() - t0) * 1000)
        report.steps.append(
            StepResult(name=name, layer=layer, status="failed", duration_ms=ms, detail=f"{type(exc).__name__}: {exc}")
        )
        raise


# ---------------------------------------------------------------------------
# Layer 1: Full API + Security + Fault Injection + CLI + MCP + Recovery
# ---------------------------------------------------------------------------


def run_api_simulation(report: SimulationReport, tmp_root: Path, fixtures: dict[str, Path]) -> None:
    home_dir = tmp_root / "api_home"
    rules_path = tmp_root / "api_rules.json"
    state_path = tmp_root / "api_state.json"

    rules = {
        "rules": [
            {"platform": "tencent", "title_contains": "PARTIAL_RETRY", "mode": "fail_once", "key": "tencent_partial"},
            {"platform": "toutiao", "title_contains": "CRASH_UNKNOWN", "mode": "crash_after_commit", "key": "toutiao_crash"},
            {"platform": "youtube", "title_contains": "WAIT_HUMAN", "mode": "waiting_human", "hold_seconds": 60, "key": "yt_wait"},
        ]
    }
    rules_path.write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")

    daemon = LiveSimDaemon(home_dir, rules_path=rules_path, state_path=state_path)
    daemon.start()

    sse_stop = threading.Event()
    sse_events: list[tuple[str, str]] = []

    def _listen_sse() -> None:
        req = urllib.request.Request(
            f"{daemon.base_url}/api/v1/events",
            headers={"Authorization": f"Bearer {daemon.token}"},
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                event_name = "message"
                while not sse_stop.is_set():
                    raw = resp.readline()
                    if not raw:
                        break
                    line = raw.decode("utf-8", errors="replace").strip()
                    if line.startswith("event:"):
                        event_name = line[6:].strip()
                    elif line.startswith("data:"):
                        sse_events.append((event_name, line[5:].strip()))
        except Exception:
            pass

    sse_thread = threading.Thread(target=_listen_sse, daemon=True)
    sse_thread.start()

    ctx: dict[str, Any] = {}
    try:
        def step_health_security() -> str:
            st, data = daemon.request("GET", "/health")
            assert st == 200 and data["status"] == "ok" and data["db_journal_mode"] == "wal", (st, data)
            if os.name != "nt":
                assert stat.S_IMODE((home_dir / "daemon.token").stat().st_mode) == 0o600
                assert stat.S_IMODE((home_dir / "daemon.json").stat().st_mode) == 0o600
                assert stat.S_IMODE((home_dir / "profiles").stat().st_mode) == 0o700
            st_noauth, _ = daemon.request("GET", "/health", include_auth=False)
            assert st_noauth == 401, f"Expected 401 without token, got {st_noauth}"
            st_origin, _ = daemon.request("GET", "/health", headers={"Origin": "https://evil.example"})
            assert st_origin == 403, f"Expected 403 on bad Origin, got {st_origin}"
            st_host, _ = daemon.request("GET", "/health", headers={"Host": "evil.example"})
            assert st_host == 403, f"Expected 403 on bad Host, got {st_host}"

            st_b, _ = daemon.request("GET", "/api/v1/system/browsers")
            assert st_b == 200
            st_m, manifest = daemon.request("GET", "/api/v1/system/manifest")
            assert st_m == 200 and len(manifest["platforms"]) == 23, f"Expected 23 platforms, got {len(manifest.get('platforms', {}))}"
            st_p, policies = daemon.request("GET", "/api/v1/system/policies")
            assert st_p == 200 and policies["xiaohongshu"]["auto_publish_enabled"] is False
            return "23 platforms, WAL, 0600/0700 perms, 401/403 security OK"

        _record_step(report, "api", "API-1 Health, perms & security baseline", step_health_security)

        def step_accounts_groups() -> str:
            st, g1 = daemon.request(
                "POST",
                "/api/v1/account-groups",
                body={"name": "国内主号", "default_tags": ["AI", "开源"], "default_ai_declaration": False},
            )
            assert st == 201, (st, g1)
            st, g2 = daemon.request(
                "POST",
                "/api/v1/account-groups",
                body={"name": "出海矩阵", "default_tags": ["tech"], "excluded_platforms": ["xiaohongshu"]},
            )
            assert st == 201, (st, g2)
            st, g1_u = daemon.request("PATCH", f"/api/v1/account-groups/{g1['id']}", body={"default_tags": ["AI", "编程"]})
            assert st == 200 and "编程" in g1_u["default_tags"]

            platforms = [
                "douyin", "bilibili", "tencent", "toutiao", "wechat",
                "zhihu", "youtube", "tiktok", "threads", "x", "xiaohongshu",
            ]
            accounts: dict[str, dict[str, Any]] = {}
            for p in platforms:
                st, acc = daemon.request(
                    "POST",
                    "/api/v1/accounts",
                    body={
                        "platform": p,
                        "display_name": f"Sim {p}",
                        "group_ids": [g1["id"]] if p in {"douyin", "bilibili", "tencent"} else [g2["id"]],
                    },
                )
                assert st == 201, (p, st, acc)
                accounts[p] = acc

            # M2M binding
            st, _ = daemon.request(
                "PUT",
                f"/api/v1/account-groups/{g1['id']}/members",
                body={"account_ids": [accounts["douyin"]["id"], accounts["bilibili"]["id"], accounts["tencent"]["id"], accounts["toutiao"]["id"]]},
            )
            assert st == 200
            st, dy_g = daemon.request(
                "PUT",
                f"/api/v1/accounts/{accounts['douyin']['id']}/groups",
                body={"group_ids": [g1["id"], g2["id"]]},
            )
            assert st == 200 and len(dy_g["group_ids"]) == 2

            # Proxy password masking
            st, patched = daemon.request(
                "PATCH",
                f"/api/v1/accounts/{accounts['douyin']['id']}",
                body={"proxy_url": "http://myuser:supersecret@127.0.0.1:7890", "notes": "主测试号"},
            )
            assert st == 200
            assert patched["has_proxy"] is True
            assert "supersecret" not in json.dumps(patched), f"Proxy password leaked: {patched}"

            # X credentials CRUD (verify_now=False to stay offline)
            x_id = accounts["x"]["id"]
            st, x_saved = daemon.request(
                "PUT",
                f"/api/v1/accounts/{x_id}/x-credentials",
                body={"oauth2_client_id": "sim_cid_123456", "oauth2_access_token": "sim_tok_abcdef", "verify_now": False},
            )
            assert st == 200 and x_saved["configured"] is True and x_saved["has_oauth2_access_token"] is True
            st, x_get = daemon.request("GET", f"/api/v1/accounts/{x_id}/x-credentials")
            assert st == 200 and "sim_tok_abcdef" not in json.dumps(x_get)
            st, x_del = daemon.request("DELETE", f"/api/v1/accounts/{x_id}/x-credentials")
            assert st == 200 and x_del["configured"] is False

            # clear-session & verify-identity
            st, _ = daemon.request("POST", f"/api/v1/accounts/{accounts['douyin']['id']}/clear-session")
            assert st == 200
            st, ident = daemon.request(
                "POST",
                f"/api/v1/accounts/{accounts['douyin']['id']}/verify-identity",
                body={"platform_nickname": "明哥模拟号", "platform_uid": "uid_dy_001", "source": "manual"},
            )
            assert st == 200 and ident["account"]["platform_uid"] == "uid_dy_001", ident

            ctx["groups"] = [g1, g2]
            ctx["accounts"] = accounts
            return f"{len(accounts)} accounts, 2 groups, M2M + proxy masking + X creds OK"

        _record_step(report, "api", "API-2 Groups, accounts, M2M, proxy masking & X creds", step_accounts_groups)

        def step_media_spreadsheet() -> str:
            st, v_in = daemon.request(
                "POST",
                "/api/v1/media/intake",
                body=fixtures["video"].read_bytes(),
                headers={"x-file-name": "demo.mp4", "Content-Type": "application/octet-stream"},
                timeout=20.0,
            )
            assert st == 200 and v_in.get("path"), (st, v_in)
            st, c_in = daemon.request(
                "POST",
                "/api/v1/media/intake",
                body=fixtures["cover_16_9"].read_bytes(),
                headers={"x-file-name": "cover_16_9.png", "Content-Type": "application/octet-stream"},
                timeout=20.0,
            )
            assert st == 200 and c_in.get("path"), (st, c_in)
            ingested_video = v_in["path"]
            ingested_cover = c_in["path"]
            ctx["ingested_video"] = ingested_video
            ctx["ingested_video_sha256"] = v_in["sha256"]
            ctx["ingested_cover"] = ingested_cover

            st, inspect_res = daemon.request("POST", "/api/v1/media/inspect", body={"path": ingested_video})
            assert st == 200 and inspect_res["sha256"] == v_in["sha256"], (st, inspect_res)
            st, exists_ok = daemon.request("POST", "/api/v1/media/exists", body={"path": ingested_video})
            assert st == 200 and exists_ok["exists"] is True, (st, exists_ok)
            st, exists_no = daemon.request("POST", "/api/v1/media/exists", body={"path": "/nonexistent/foo.mp4"})
            assert st == 200 and exists_no["exists"] is False, (st, exists_no)
            st, img_bytes = daemon.request(
                "GET",
                f"/api/v1/media/file?path={urllib.request.quote(ingested_cover)}",
                raw_response=True,
            )
            assert st == 200 and len(img_bytes) > 0, f"media/file failed: {st} len={len(img_bytes)}"

            cover_note = "thumb+cover extract skipped (no ffmpeg)"
            if shutil.which("ffmpeg"):
                st, thumb = daemon.request(
                    "GET",
                    f"/api/v1/media/thumbnail?path={urllib.request.quote(ingested_video)}&at=0.2",
                    raw_response=True,
                )
                assert st == 200 and len(thumb) > 0, f"media/thumbnail failed: {st} len={len(thumb)}"
                st, covers = daemon.request(
                    "POST",
                    "/api/v1/media/extract-covers",
                    body={"video_path": ingested_video, "at": 0.2, "ratios": ["16:9", "4:3", "3:4"]},
                )
                assert st == 200 and set(covers["covers"].keys()) == {"16:9", "4:3", "3:4"}, (st, covers)
                cover_note = "thumb + 3-ratio cover extract OK"

            st, csv_res = daemon.request(
                "POST",
                "/api/v1/batch/parse-spreadsheet",
                body=fixtures["csv"].read_bytes(),
                headers={"x-file-name": "batch.csv", "Content-Type": "application/octet-stream"},
            )
            assert st == 200 and csv_res["row_count"] == 2, (st, csv_res)

            st, xlsx_res = daemon.request(
                "POST",
                "/api/v1/batch/parse-spreadsheet",
                body=fixtures["xlsx"].read_bytes(),
                headers={"x-file-name": "batch.xlsx", "Content-Type": "application/octet-stream"},
            )
            assert st == 200 and xlsx_res["row_count"] == 2, (st, xlsx_res)
            return f"intake, inspect, exists, thumb, {cover_note}, CSV & XLSX OK"

        _record_step(report, "api", "API-3 Media intake, covers & spreadsheet parsing", step_media_spreadsheet)

        def step_templates_drafts() -> str:
            st, tpl = daemon.request(
                "POST",
                "/api/v1/templates",
                body={"name": "模拟模板", "content_type": "video", "tags": ["AI"], "category": "科技"},
            )
            assert st == 201, (st, tpl)
            st, tpl_p = daemon.request("PATCH", f"/api/v1/templates/{tpl['id']}", body={"category": "人工智能"})
            assert st == 200 and tpl_p["category"] == "人工智能"
            st, tpls = daemon.request("GET", "/api/v1/templates")
            assert st == 200 and any(t["id"] == tpl["id"] for t in tpls)
            st, _ = daemon.request("DELETE", f"/api/v1/templates/{tpl['id']}")
            assert st == 200

            st, d = daemon.request(
                "POST",
                "/api/v1/drafts",
                body={"title": "草稿V1", "content_type": "video", "data": {"title": "草稿V1", "tags": ["a"]}},
            )
            assert st == 201, (st, d)
            st, _ = daemon.request(
                "PUT",
                f"/api/v1/drafts/{d['id']}",
                body={"title": "草稿V2", "content_type": "video", "data": {"title": "草稿V2", "tags": ["b"]}},
            )
            assert st == 200
            st, _ = daemon.request(
                "PUT",
                f"/api/v1/drafts/{d['id']}",
                body={"title": "草稿V3", "content_type": "video", "data": {"title": "草稿V3", "tags": ["c"]}},
            )
            assert st == 200
            st, vers = daemon.request("GET", f"/api/v1/drafts/{d['id']}/versions")
            assert st == 200 and len(vers) >= 2, (st, vers)
            st, dup = daemon.request("POST", f"/api/v1/drafts/{d['id']}/duplicate")
            assert st == 201 and dup["id"] != d["id"]
            st, restored = daemon.request("POST", f"/api/v1/drafts/{d['id']}/versions/{vers[-1]['id']}/restore")
            assert st == 200 and restored["id"] == d["id"]
            st, _ = daemon.request("DELETE", f"/api/v1/drafts/{dup['id']}")
            assert st == 200
            return f"template CRUD + draft versions ({len(vers)}) + duplicate + restore OK"

        _record_step(report, "api", "API-4 Templates & local drafts version history", step_templates_drafts)

        def step_content_types_dry_run() -> str:
            accs = ctx["accounts"]
            vid = ctx["ingested_video"]
            vid_sha = ctx["ingested_video_sha256"]
            note_img = str(fixtures["note_img"])

            # Video dry-run across 5 platforms
            v_ids = [accs[p]["id"] for p in ("douyin", "bilibili", "toutiao", "tiktok", "x")]
            st, val = daemon.request(
                "POST",
                "/api/v1/batches/validate",
                body={"content_type": "video", "video_path": vid, "title": "视频演练测试", "account_ids": v_ids, "dry_run": True},
            )
            assert st == 200, (st, val)
            st, v_bat = daemon.request(
                "POST",
                "/api/v1/batches",
                body={
                    "title_hint": "视频演练测试",
                    "content_type": "video",
                    "video_path": vid,
                    "video_sha256": vid_sha,
                    "dry_run": True,
                    "jobs": [{"account_id": aid, "payload": {"title": "视频演练测试", "tags": ["AI"], "dry_run": True}} for aid in v_ids],
                },
            )
            assert st == 201, (st, v_bat)
            settled_v = _wait_for_jobs(daemon, v_bat["id"], {"success", "failed"})
            assert all(j["status"] == "success" and (j["work_id"] or "").startswith("dryrun_") for j in settled_v["jobs"]), settled_v
            st, jlogs = daemon.request("GET", f"/api/v1/jobs/{settled_v['jobs'][0]['id']}/logs")
            assert st == 200 and len(jlogs) > 0

            # Image-note: XHS blocked by default high-risk policy
            st_xhs_blk, xhs_err = daemon.request(
                "POST",
                "/api/v1/batches",
                body={
                    "title_hint": "小红书风控拦截测试",
                    "content_type": "image_note",
                    "media_paths": [note_img],
                    "dry_run": False,
                    "allow_high_risk_auto_publish": False,
                    "jobs": [{"account_id": accs["xiaohongshu"]["id"], "payload": {"title": "XHS test", "content_type": "image_note", "media_paths": [note_img]}}],
                },
            )
            assert st_xhs_blk in (400, 403, 409), f"Expected XHS block, got {st_xhs_blk}: {xhs_err}"

            # Image-note dry-run allowed
            n_ids = [accs["douyin"]["id"], accs["threads"]["id"]]
            st, n_bat = daemon.request(
                "POST",
                "/api/v1/batches",
                body={
                    "title_hint": "图文演练测试",
                    "content_type": "image_note",
                    "media_paths": [note_img],
                    "dry_run": True,
                    "jobs": [{"account_id": aid, "payload": {"title": "图文演练测试", "content_type": "image_note", "media_paths": [note_img], "dry_run": True}} for aid in n_ids],
                },
            )
            assert st == 201, (st, n_bat)
            settled_n = _wait_for_jobs(daemon, n_bat["id"], {"success", "failed"})
            assert all(j["status"] == "success" for j in settled_n["jobs"]), settled_n

            # Article dry-run
            a_ids = [accs["wechat"]["id"], accs["zhihu"]["id"], accs["toutiao"]["id"]]
            st, a_bat = daemon.request(
                "POST",
                "/api/v1/batches",
                body={
                    "title_hint": "文章演练测试",
                    "content_type": "article",
                    "content_body": "# 自动化测试文章\n\n这是正文内容，用于验证文章提交流程。",
                    "dry_run": True,
                    "jobs": [{"account_id": aid, "payload": {"title": "文章演练测试", "content_type": "article", "content_body": "# 正文", "dry_run": True}} for aid in a_ids],
                },
            )
            assert st == 201, (st, a_bat)
            settled_a = _wait_for_jobs(daemon, a_bat["id"], {"success", "failed"})
            assert all(j["status"] == "success" for j in settled_a["jobs"]), settled_a
            return "video (5p) + image_note (XHS blocked + 2p) + article (3p) dry-runs OK"

        _record_step(report, "api", "API-5 Video, image_note & article dry-runs + XHS guard", step_content_types_dry_run)

        def step_state_machine_faults() -> str:
            accs = ctx["accounts"]
            vid = ctx["ingested_video"]
            vid_sha = ctx["ingested_video_sha256"]

            # 1) Normal publish + idempotency 409
            payload_idem = {"title": "IDEM_TEST", "tags": ["sim"], "dry_run": False}
            st, b_ok = daemon.request(
                "POST",
                "/api/v1/batches",
                body={
                    "title_hint": "IDEM_TEST",
                    "content_type": "video",
                    "video_path": vid,
                    "video_sha256": vid_sha,
                    "jobs": [{"account_id": accs["douyin"]["id"], "payload": payload_idem}],
                },
            )
            assert st == 201, (st, b_ok)
            s_ok = _wait_for_jobs(daemon, b_ok["id"], {"success", "failed", "unknown"})
            assert s_ok["jobs"][0]["status"] == "success" and (s_ok["jobs"][0]["work_id"] or "").startswith("sim_douyin_")
            ctx["success_job_id"] = s_ok["jobs"][0]["id"]

            st_dup, dup_body = daemon.request(
                "POST",
                "/api/v1/batches",
                body={
                    "title_hint": "IDEM_TEST",
                    "content_type": "video",
                    "video_path": vid,
                    "video_sha256": vid_sha,
                    "jobs": [{"account_id": accs["douyin"]["id"], "payload": payload_idem}],
                },
            )
            assert st_dup == 409, f"Expected 409 DuplicateJobError, got {st_dup}: {dup_body}"

            # 2) Partial failure + single-platform retry
            st, b_part = daemon.request(
                "POST",
                "/api/v1/batches",
                body={
                    "title_hint": "PARTIAL_RETRY",
                    "content_type": "video",
                    "video_path": vid,
                    "video_sha256": vid_sha,
                    "jobs": [
                        {"account_id": accs["bilibili"]["id"], "payload": {"title": "PARTIAL_RETRY", "dry_run": False}},
                        {"account_id": accs["tencent"]["id"], "payload": {"title": "PARTIAL_RETRY", "dry_run": False}},
                    ],
                },
            )
            assert st == 201, (st, b_part)
            s_part = _wait_for_jobs(daemon, b_part["id"], {"success", "failed", "unknown"})
            by_plat = {j["platform"]: j for j in s_part["jobs"]}
            assert by_plat["bilibili"]["status"] == "success"
            assert by_plat["tencent"]["status"] == "failed"

            st, retry_res = daemon.request("POST", f"/api/v1/batches/{b_part['id']}/retry-failed")
            assert st == 200 and retry_res["retried_job_ids"] == [by_plat["tencent"]["id"]], retry_res
            s_part2 = _wait_for_jobs(daemon, b_part["id"], {"success", "failed", "unknown"})
            assert all(j["status"] == "success" for j in s_part2["jobs"]), s_part2

            # 3) Crash after commit -> unknown (never auto-retried) + evidence + resolve-unknown
            st, b_unk = daemon.request(
                "POST",
                "/api/v1/batches",
                body={
                    "title_hint": "CRASH_UNKNOWN",
                    "content_type": "video",
                    "video_path": vid,
                    "video_sha256": vid_sha,
                    "jobs": [{"account_id": accs["toutiao"]["id"], "payload": {"title": "CRASH_UNKNOWN", "dry_run": False}}],
                },
            )
            assert st == 201, (st, b_unk)
            s_unk = _wait_for_jobs(daemon, b_unk["id"], {"success", "failed", "unknown"})
            unk_job = s_unk["jobs"][0]
            assert unk_job["status"] == "unknown" and unk_job["clicked_publish"] is True, unk_job

            st, retry_unk = daemon.request("POST", f"/api/v1/batches/{b_unk['id']}/retry-failed")
            assert st == 200 and retry_unk["retried_job_ids"] == [], f"unknown must NOT retry: {retry_unk}"

            st, ev_in = daemon.request(
                "POST",
                "/api/v1/media/intake",
                body=fixtures["evidence"].read_bytes(),
                headers={"x-file-name": "evidence.png", "Content-Type": "application/octet-stream"},
            )
            assert st == 200 and ev_in.get("path"), (st, ev_in)
            ev_path = ev_in["path"]
            st, ev_upd = daemon.request(
                "POST",
                f"/api/v1/jobs/{unk_job['id']}/evidence",
                body={"verification_status": "confirmed", "note": "模拟核验截图", "evidence_path": ev_path, "evidence_label": "后台截图"},
            )
            assert st == 200, (st, ev_upd)
            st, ev_get = daemon.request("GET", f"/api/v1/jobs/{unk_job['id']}/evidence")
            assert st == 200 and isinstance(ev_get, list) and len(ev_get) >= 1, (st, ev_get)

            st, resolved = daemon.request(
                "POST",
                f"/api/v1/jobs/{unk_job['id']}/resolve-unknown",
                body={"resolution": "success", "work_url": "https://mp.toutiao.com/sim/1", "note": "已在后台确认"},
            )
            assert st == 200 and resolved["status"] == "success", resolved

            # 4) waiting_human + update safety gate + cancel
            st, b_wh = daemon.request(
                "POST",
                "/api/v1/batches",
                body={
                    "title_hint": "WAIT_HUMAN",
                    "content_type": "video",
                    "video_path": vid,
                    "video_sha256": vid_sha,
                    "jobs": [{"account_id": accs["youtube"]["id"], "payload": {"title": "WAIT_HUMAN", "dry_run": False}}],
                },
            )
            assert st == 201, (st, b_wh)
            s_wh = _wait_for_jobs(daemon, b_wh["id"], {"waiting_human"})
            wh_job_id = s_wh["jobs"][0]["id"]

            # Update install must be blocked (409 or 400 with no downloaded package, check active gate)
            st_upd, upd_body = daemon.request("POST", "/api/v1/updates/install", body={"defer_if_busy": False})
            assert st_upd in (409, 400), f"Unexpected update install status: {st_upd} {upd_body}"

            st, cancelled = daemon.request("POST", f"/api/v1/jobs/{wh_job_id}/cancel", body={"reason": "sim cancel"})
            assert st == 200 and cancelled["status"] == "cancelled", cancelled

            # 5) Scheduled job lifecycle: reschedule -> pause -> resume -> cancel
            future_iso = (datetime.now(BEIJING) + timedelta(hours=2)).isoformat()
            future_iso_2 = (datetime.now(BEIJING) + timedelta(hours=4)).isoformat()
            st, b_sch = daemon.request(
                "POST",
                "/api/v1/batches",
                body={
                    "title_hint": "SCHEDULE_TEST",
                    "content_type": "video",
                    "video_path": vid,
                    "video_sha256": vid_sha,
                    "scheduled_at": future_iso,
                    "jobs": [{"account_id": accs["douyin"]["id"], "payload": {"title": "SCHEDULE_TEST", "scheduled_at": future_iso, "publish_mode": "scheduled", "schedule_strategy": "local"}}],
                },
            )
            assert st == 201, (st, b_sch)
            sch_id = b_sch["jobs"][0]["id"]
            st, r1 = daemon.request("POST", f"/api/v1/jobs/{sch_id}/reschedule", body={"scheduled_at": future_iso_2, "publish_mode": "scheduled"})
            assert st == 200, (st, r1)
            st, r2 = daemon.request("POST", f"/api/v1/jobs/{sch_id}/pause", body={"reason": "模拟暂停"})
            assert st == 200 and r2["paused"] is True, r2
            st, r3 = daemon.request("POST", f"/api/v1/jobs/{sch_id}/resume")
            assert st == 200 and r3["paused"] is False, r3
            st, r4 = daemon.request("POST", f"/api/v1/jobs/{sch_id}/cancel", body={"reason": "模拟取消排期"})
            assert st == 200 and r4["status"] == "cancelled", r4

            # SSE received real-time events
            time.sleep(0.2)
            event_names = {e[0] for e in sse_events}
            assert "job_updated" in event_names or "job_progress" in event_names, f"No SSE job events received: {event_names}"
            return f"idempotency 409, retry-failed, unknown+evidence, waiting_human+cancel, schedule lifecycle, SSE ({len(sse_events)} events) OK"

        _record_step(report, "api", "API-6 Anti-double-post state machine & fault injection", step_state_machine_faults)

        def step_notifications_analytics_logs_updates() -> str:
            st, notif = daemon.request(
                "PUT",
                "/api/v1/notifications/settings",
                body={
                    "desktop_enabled": True,
                    "webhooks": [
                        {"name": "飞书群", "url": "https://open.feishu.cn/open-apis/bot/v2/hook/sim-token", "kind": "auto", "enabled": True},
                        {"name": "钉钉群", "url": "https://oapi.dingtalk.com/robot/send?access_token=sim", "kind": "auto", "enabled": False},
                    ],
                },
            )
            assert st == 200 and len(notif["webhooks"]) == 2
            kinds = {w["name"]: w["kind"] for w in notif["webhooks"]}
            assert kinds["飞书群"] == "feishu" and kinds["钉钉群"] == "dingtalk", kinds

            for rng in ("7d", "30d", "all"):
                st, ov = daemon.request("GET", f"/api/v1/analytics/overview?range={rng}")
                assert st == 200 and isinstance(ov, dict) and "trend" in ov, (rng, st, ov)

            st, diag = daemon.request("POST", f"/api/v1/jobs/{ctx['success_job_id']}/diagnostic-bundle")
            assert st == 200 and "job" in diag and "logs" in diag

            st, zip_bytes = daemon.request("GET", "/api/v1/logs/export", raw_response=True)
            assert st == 200
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
                names = zf.namelist()
                assert len(names) > 0
                for n in names:
                    text = zf.read(n).decode("utf-8", errors="ignore")
                    assert daemon.token not in text, f"Daemon token leaked in {n}!"
                    assert "supersecret" not in text, f"Proxy password leaked in {n}!"

            st, _ = daemon.request("POST", "/api/v1/logs/prune", body={"retention_days": 7})
            assert st == 200
            st, storage = daemon.request("GET", "/api/v1/system/storage")
            assert st == 200 and "db_size_bytes" in storage
            st, clean = daemon.request("POST", "/api/v1/system/storage/clean-media")
            assert st == 200

            st, u_state = daemon.request("GET", "/api/v1/updates/state")
            assert st == 200 and "settings" in u_state, (st, u_state)
            st, u_beta = daemon.request("PUT", "/api/v1/updates/settings", body={"channel": "beta"})
            assert st == 200 and u_beta["settings"]["channel"] == "beta", (st, u_beta)
            st, u_stable = daemon.request("PUT", "/api/v1/updates/settings", body={"channel": "stable"})
            assert st == 200 and u_stable["settings"]["channel"] == "stable", (st, u_stable)
            return "webhooks auto-detect, analytics, redacted log zip, storage, update channel OK"

        _record_step(report, "api", "API-7 Notifications, analytics, logs redaction, storage & updates", step_notifications_analytics_logs_updates)

        def step_cli_and_mcp() -> str:
            def _cli(*args: str) -> Any:
                proc = subprocess.run(
                    [sys.executable, "-m", "sadou.cli", "--home", str(home_dir), "--json", *args],
                    capture_output=True,
                    text=True,
                    check=False,
                    timeout=15,
                )
                assert proc.returncode == 0, f"CLI {args} failed: {proc.stderr or proc.stdout}"
                return json.loads(proc.stdout)

            h = _cli("health")
            assert h["status"] == "ok"
            accs = _cli("accounts", "list")
            assert len(accs) == len(ctx["accounts"])
            st_info = _cli("storage")
            assert "db_size_bytes" in st_info

            mcp_in = "\n".join(
                [
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
                    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                    json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "sau_health", "arguments": {}}}),
                    json.dumps({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "sau_list_accounts", "arguments": {}}}),
                ]
            ) + "\n"
            proc = subprocess.run(
                [sys.executable, "-m", "sadou.mcp_server", "--home", str(home_dir)],
                input=mcp_in,
                capture_output=True,
                text=True,
                check=False,
                timeout=15,
            )
            assert proc.returncode == 0, f"MCP failed: {proc.stderr}"
            resps = [json.loads(line) for line in proc.stdout.strip().splitlines()]
            assert len(resps) == 4
            tools = resps[1]["result"]["tools"]
            assert len(tools) >= 8
            mcp_accs = json.loads(resps[3]["result"]["content"][0]["text"])
            assert len(mcp_accs) == len(accs)
            return f"CLI + MCP ({len(tools)} tools) ledger parity OK"

        _record_step(report, "api", "API-8 CLI (sadou) & MCP (sadou-mcp) parity", step_cli_and_mcp)
    finally:
        sse_stop.set()
        daemon.stop()

    # Step 9: Daemon crash recovery (orphaned running job -> unknown)
    def step_crash_recovery() -> str:
        from sadou.db import Database
        from sadou.app import create_app
        from sadou.config import Settings
        from fastapi.testclient import TestClient

        db = Database(home_dir / "state.db")
        db.init_schema()
        now = datetime.now(timezone.utc).isoformat()
        with db.transaction() as conn:
            conn.execute(
                """
                INSERT INTO publish_batches (id, title_hint, content_type, video_path, video_sha256, cover_map_json, ai_declaration, created_at)
                VALUES ('bat_crash_rec', 'CRASH_REC', 'video', '', '', '{}', 0, ?)
                """,
                (now,),
            )
            conn.execute(
                """
                INSERT INTO publish_jobs (id, batch_id, account_id, platform, payload_json, status, idempotency_key, clicked_publish, created_at, updated_at)
                VALUES ('job_crash_rec', 'bat_crash_rec', ?, 'douyin', '{}', 'running', 'idem_crash_rec_sim', 1, ?, ?)
                """,
                (ctx["accounts"]["douyin"]["id"], now, now),
            )
        db.close()

        settings = Settings(home_dir=home_dir, port=17865)
        app = create_app(settings, token="rec_tok", enable_scheduler=False)
        with TestClient(app, base_url="http://127.0.0.1:17865") as client:
            r = client.get("/health", headers={"Authorization": "Bearer rec_tok"})
            assert r.status_code == 200
            summary = r.json()["recovery_summary"]
            assert summary.get("recovered_to_unknown", 0) >= 1 or sum(summary.values()) >= 1, summary
            jr = client.get("/api/v1/jobs/job_crash_rec", headers={"Authorization": "Bearer rec_tok"})
            assert jr.status_code == 200 and jr.json()["status"] == "unknown", jr.json()
        return f"Orphaned running job recovered to unknown ({summary})"

    _record_step(report, "api", "API-9 Daemon crash recovery (running -> unknown)", step_crash_recovery)


# ---------------------------------------------------------------------------
# Layer 2: Real headless Chrome UI walkthrough across all 8 views
# ---------------------------------------------------------------------------


def _wait_for_http(url: str, timeout: float = 25.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.2)
    raise RuntimeError(f"Timed out waiting for {url}")


def _find_chrome() -> str | None:
    from sadou.browser import detect_preferred_browser

    preferred = detect_preferred_browser()
    return preferred.executable_path if preferred else None


def run_ui_simulation(
    report: SimulationReport,
    tmp_root: Path,
    fixtures: dict[str, Path],
    artifacts_dir: Path | None,
) -> None:
    from patchright.sync_api import sync_playwright

    chrome_exe = _find_chrome()
    if not chrome_exe:
        raise RuntimeError("No local Chrome/Edge/Brave detected for UI simulation")

    home_dir = tmp_root / "ui_home"
    rules_path = tmp_root / "ui_rules.json"
    state_path = tmp_root / "ui_state.json"
    vite_port = _free_port()
    vite_origin = f"http://127.0.0.1:{vite_port}"

    rules = {
        "rules": [
            {"platform": "bilibili", "title_contains": "UI_RETRY_JOB", "mode": "fail_once", "key": "ui_bili_retry"},
            {"platform": "douyin", "title_contains": "UI_UNKNOWN_JOB", "mode": "crash_after_commit", "once": True, "key": "ui_dy_unknown"},
        ]
    }
    rules_path.write_text(json.dumps(rules, ensure_ascii=False, indent=2), encoding="utf-8")

    daemon = LiveSimDaemon(home_dir, rules_path=rules_path, state_path=state_path, dev_origins=(vite_origin,))
    daemon.start()

    vite_env = os.environ.copy()
    vite_env["VITE_DAEMON_URL"] = daemon.base_url
    vite_env["VITE_DAEMON_TOKEN"] = daemon.token
    vite_proc = subprocess.Popen(
        [shutil.which("npm") or "npm", "run", "dev", "--", "--host", "127.0.0.1", "--port", str(vite_port), "--strictPort"],
        cwd=str(DESKTOP_DIR),
        env=vite_env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    if artifacts_dir is not None:
        artifacts_dir.mkdir(parents=True, exist_ok=True)

    try:
        _wait_for_http(vite_origin, timeout=30.0)

        with sync_playwright() as p:
            browser = p.chromium.launch(
                executable_path=chrome_exe,
                headless=True,
                args=["--disable-gpu", "--no-sandbox"],
            )
            context = browser.new_context(viewport={"width": 1440, "height": 900})
            page = context.new_page()
            page.set_default_timeout(12000)

            def on_console(msg: Any) -> None:
                if msg.type == "error":
                    text = msg.text
                    if text.startswith("Failed to load resource"):
                        return  # on_response checks these, with the URL
                    report.console_errors.append(text)

            def on_pageerror(err: Any) -> None:
                report.page_errors.append(str(err))

            def on_response(resp: Any) -> None:
                # Normal on a first run: a setting that was never saved, a thumbnail without ffmpeg.
                expected_404 = resp.status == 404 and (
                    "/api/v1/kv/" in resp.url or "/api/v1/media/thumbnail" in resp.url
                )
                if resp.status >= 400 and not expected_404:
                    report.http_errors.append(f"{resp.status} {resp.request.method} {resp.url}")

            page.on("console", on_console)
            page.on("pageerror", on_pageerror)
            page.on("response", on_response)

            def shot(tag: str) -> str | None:
                if artifacts_dir is None:
                    return None
                out = artifacts_dir / f"{tag}.png"
                try:
                    page.screenshot(path=str(out), full_page=False)
                    return str(out)
                except Exception:
                    return None

            def ui_step(name: str, tag: str, fn: Any) -> None:
                t0 = time.monotonic()
                try:
                    detail = fn()
                    s = shot(tag)
                    report.steps.append(
                        StepResult(
                            name=name,
                            layer="ui",
                            status="passed",
                            duration_ms=int((time.monotonic() - t0) * 1000),
                            detail=str(detail or ""),
                            screenshot=s,
                        )
                    )
                except Exception as exc:
                    fail_dir = artifacts_dir or (tmp_root / "ui_failures")
                    fail_dir.mkdir(parents=True, exist_ok=True)
                    err_shot = fail_dir / f"FAIL_{tag}.png"
                    try:
                        page.screenshot(path=str(err_shot), full_page=True)
                    except Exception:
                        pass
                    report.steps.append(
                        StepResult(
                            name=name,
                            layer="ui",
                            status="failed",
                            duration_ms=int((time.monotonic() - t0) * 1000),
                            detail=f"{type(exc).__name__}: {exc}",
                            screenshot=str(err_shot) if err_shot.exists() else None,
                        )
                    )
                    raise

            try:
                # UI-1: First launch, disclaimer, dashboard & SSE online
                def _ui1() -> str:
                    page.goto(vite_origin, wait_until="domcontentloaded")
                    dlg = page.get_by_role("dialog")
                    dlg.wait_for(state="visible", timeout=10000)
                    # Accept disclaimer button
                    accept_btn = dlg.get_by_role("button", name="我已了解并开始使用")
                    if accept_btn.count() == 0:
                        accept_btn = dlg.locator("button").last
                    accept_btn.click()
                    dlg.wait_for(state="hidden", timeout=5000)
                    page.locator('aside[data-connected="true"]').wait_for(state="visible", timeout=10000)
                    assert page.get_by_text("连接本机服务失败").count() == 0
                    return "Disclaimer accepted, dashboard rendered, SSE online"

                ui_step("UI-1 First launch, disclaimer & dashboard SSE", "01_dashboard", _ui1)

                # UI-2: AccountsView - create group + create Douyin & Bilibili accounts + search
                def _ui2() -> str:
                    page.get_by_role("button", name="账号与分组").click()
                    page.get_by_role("button", name="发布分组", exact=False).first.click()
                    page.get_by_role("button", name="新建分组").first.click()
                    g_dlg = page.get_by_role("dialog")
                    g_dlg.wait_for(state="visible", timeout=5000)
                    g_dlg.get_by_placeholder("例如：主号矩阵 / 出海同步").fill("UI测试分组")
                    g_dlg.get_by_role("button", name="创建分组").click()
                    g_dlg.wait_for(state="hidden", timeout=5000)
                    page.get_by_text("UI测试分组").first.wait_for(state="visible", timeout=5000)

                    # Switch back to 我的账号 tab and add Douyin + Bilibili accounts
                    page.get_by_role("button", name="我的账号", exact=False).first.click()

                    # Add Douyin account
                    page.get_by_role("button", name="添加账号").first.click()
                    a_dlg = page.get_by_role("dialog")
                    a_dlg.wait_for(state="visible", timeout=5000)
                    a_dlg.get_by_placeholder("主号", exact=False).fill("UI抖音主号")
                    a_dlg.get_by_role("button", name="仅先添加").click()
                    a_dlg.wait_for(state="hidden", timeout=5000)

                    # Add Bilibili account
                    page.get_by_role("button", name="添加账号").first.click()
                    a_dlg = page.get_by_role("dialog")
                    a_dlg.wait_for(state="visible", timeout=5000)
                    a_dlg.get_by_role("button", name="B 站").first.click()
                    a_dlg.get_by_placeholder("主号", exact=False).fill("UIB站主号")
                    a_dlg.get_by_role("button", name="仅先添加").click()
                    a_dlg.wait_for(state="hidden", timeout=5000)

                    page.get_by_text("UI抖音主号", exact=True).first.wait_for(state="visible", timeout=5000)
                    page.get_by_text("UIB站主号", exact=True).first.wait_for(state="visible", timeout=5000)

                    search = page.get_by_placeholder("搜索账号名", exact=False)
                    search.fill("B站")
                    page.wait_for_timeout(200)
                    assert page.get_by_text("UIB站主号", exact=True).first.is_visible()
                    search.fill("")
                    return "Group + Douyin + Bilibili accounts created & search filtered"

                ui_step("UI-2 Accounts & groups management", "02_accounts", _ui2)

                # UI-3: PublishComposer - toggle modes, save draft, upload video, dry-run submit
                def _ui3() -> str:
                    page.get_by_role("button", name="新建投稿").click()
                    page.wait_for_timeout(300)

                    # Switch content type tabs to ensure no errors on image_note / article / back to video
                    for ct_label in ("图文", "文章", "视频"):
                        btn = page.get_by_role("button", name=ct_label, exact=True)
                        if btn.count() > 0:
                            btn.first.click()
                            page.wait_for_timeout(150)

                    # Upload video via hidden file input
                    file_inputs = page.locator('input[type="file"]')
                    assert file_inputs.count() > 0, "No file input found in PublishComposer"
                    file_inputs.first.set_input_files(str(fixtures["video"]))
                    page.wait_for_timeout(1000)

                    # Fill title
                    title_input = page.locator('input[placeholder*="标题"]').first
                    title_input.fill("UI端到端演练视频")

                    # Select Douyin account
                    page.get_by_role("button", name="选择账号", exact=True).click()
                    picker = page.get_by_role("dialog")
                    picker.get_by_text("UI抖音主号").first.click()
                    picker.get_by_role("button", name="选好了", exact=True).click()
                    page.wait_for_timeout(200)

                    # Save local draft first
                    save_draft_btn = page.get_by_role("button", name="存为草稿")
                    save_draft_btn.first.click()
                    page.wait_for_timeout(400)

                    # Ensure Dry-Run execution mode selected
                    page.get_by_role("button", name="先演练", exact=True).click()
                    page.wait_for_timeout(150)

                    # Open submit confirm dialog via the form submit button
                    page.locator('button[type="submit"]').last.click()
                    confirm_dlg = page.get_by_role("dialog")
                    confirm_dlg.wait_for(state="visible", timeout=10000)
                    confirm_btn = confirm_dlg.locator("button").last
                    confirm_btn.click()
                    page.wait_for_timeout(500)

                    # Should redirect to LogsView and show dry-run success via SSE
                    page.get_by_text("UI端到端演练视频").first.wait_for(state="visible", timeout=10000)
                    page.get_by_text("演练完成").first.wait_for(state="visible", timeout=15000)
                    page.keyboard.press("Escape")  # close the task details drawer
                    page.wait_for_timeout(400)
                    return "Content tabs, video intake, draft save, dry-run submit & SSE success OK"

                ui_step("UI-3 PublishComposer full dry-run flow", "03_publish_done", _ui3)

                # UI-4: BatchPublishView - CSV import (both invalid error inside modal + valid import)
                def _ui4() -> str:
                    page.get_by_role("button", name="批量投稿").click()
                    page.wait_for_timeout(300)
                    csv_btn = page.get_by_role("button", name="导入表格", exact=False)
                    if csv_btn.count() == 0:
                        csv_btn = page.get_by_role("button", name="用表格导入", exact=False)
                    csv_btn.first.click()
                    dlg = page.get_by_role("dialog")
                    dlg.wait_for(state="visible", timeout=5000)

                    # Verify invalid CSV error renders visibly INSIDE the dialog (regression guard)
                    dlg.locator("textarea").fill("bad_col,title\nx,y\n")
                    dlg.get_by_role("button", name="校验并导入").click()
                    dlg.get_by_role("alert").wait_for(state="visible", timeout=3000)

                    # Now upload valid CSV matching CSV_TEMPLATE and confirm dialog closes & rows render
                    dlg.locator('input[type="file"]').first.set_input_files(str(fixtures["csv"]))
                    page.wait_for_timeout(400)
                    dlg.get_by_role("button", name="校验并导入").click()
                    dlg.wait_for(state="hidden", timeout=8000)
                    page.get_by_text("批量模拟视频A").first.wait_for(state="visible", timeout=5000)
                    return "BatchPublishView modal error visibility + valid CSV import OK"

                ui_step("UI-4 BatchPublishView CSV import", "04_batch", _ui4)

                # UI-5: DraftsView
                def _ui5() -> str:
                    page.get_by_role("button", name="草稿箱").click()
                    page.wait_for_timeout(400)
                    st, drafts = daemon.request("GET", "/api/v1/drafts")
                    assert st == 200 and len(drafts) >= 1, (st, drafts)
                    page.get_by_text("UI端到端演练视频").first.wait_for(state="visible", timeout=5000)
                    return f"DraftsView rendered with saved draft ({len(drafts)} draft(s) in DB)"

                ui_step("UI-5 DraftsView render", "05_drafts", _ui5)

                # UI-6: CalendarView (seed a scheduled batch first)
                def _ui6() -> str:
                    st, accs = daemon.request("GET", "/api/v1/accounts")
                    assert st == 200 and len(accs) >= 1
                    st, v_in = daemon.request(
                        "POST",
                        "/api/v1/media/intake",
                        body=fixtures["video"].read_bytes(),
                        headers={"x-file-name": "demo.mp4", "Content-Type": "application/octet-stream"},
                    )
                    assert st == 200
                    future_iso = (datetime.now(BEIJING) + timedelta(hours=3)).isoformat()
                    st, _ = daemon.request(
                        "POST",
                        "/api/v1/batches",
                        body={
                            "title_hint": "UI日历排期项",
                            "content_type": "video",
                            "video_path": v_in["path"],
                            "video_sha256": v_in["sha256"],
                            "scheduled_at": future_iso,
                            "jobs": [
                                {
                                    "account_id": accs[0]["id"],
                                    "payload": {"title": "UI日历排期项", "scheduled_at": future_iso, "publish_mode": "scheduled", "schedule_strategy": "local"},
                                }
                            ],
                        },
                    )
                    assert st == 201
                    page.get_by_role("button", name="任务中心").click()
                    page.wait_for_timeout(300)
                    page.locator("main").get_by_role("button", name="日历", exact=True).click()
                    page.wait_for_timeout(500)
                    page.get_by_role("button", name="下个月").click()
                    page.wait_for_timeout(200)
                    page.get_by_role("button", name="上个月").click()
                    page.wait_for_timeout(200)
                    return "CalendarView rendered with scheduled item & month navigation"

                ui_step("UI-6 CalendarView with scheduled item", "06_calendar", _ui6)

                # UI-7: LogsView - resolve unknown & retry failed via UI
                def _ui7() -> str:
                    st, accs = daemon.request("GET", "/api/v1/accounts")
                    by_plat = {a["platform"]: a for a in accs}
                    st, v_in = daemon.request(
                        "POST",
                        "/api/v1/media/intake",
                        body=fixtures["video"].read_bytes(),
                        headers={"x-file-name": "demo.mp4", "Content-Type": "application/octet-stream"},
                    )
                    assert st == 200
                    # Trigger fail_once on bilibili
                    st, b_fail = daemon.request(
                        "POST",
                        "/api/v1/batches",
                        body={
                            "title_hint": "UI_RETRY_JOB",
                            "content_type": "video",
                            "video_path": v_in["path"],
                            "video_sha256": v_in["sha256"],
                            "jobs": [{"account_id": by_plat["bilibili"]["id"], "payload": {"title": "UI_RETRY_JOB", "dry_run": False}}],
                        },
                    )
                    assert st == 201
                    _wait_for_jobs(daemon, b_fail["id"], {"failed"})

                    # Trigger crash_after_commit -> unknown on douyin
                    st, b_unk = daemon.request(
                        "POST",
                        "/api/v1/batches",
                        body={
                            "title_hint": "UI_UNKNOWN_JOB",
                            "content_type": "video",
                            "video_path": v_in["path"],
                            "video_sha256": v_in["sha256"],
                            "jobs": [{"account_id": by_plat["douyin"]["id"], "payload": {"title": "UI_UNKNOWN_JOB", "dry_run": False}}],
                        },
                    )
                    assert st == 201
                    _wait_for_jobs(daemon, b_unk["id"], {"unknown"})

                    page.get_by_role("button", name="任务中心").click()
                    page.wait_for_timeout(300)
                    page.locator("main").get_by_role("button", name="列表", exact=True).click()
                    page.wait_for_timeout(600)

                    # The user checked the platform, the post is not there: post it again
                    page.get_by_text("UI_UNKNOWN_JOB").first.click()
                    page.wait_for_timeout(300)
                    page.get_by_text("不确定", exact=True).first.wait_for(state="visible", timeout=5000)
                    page.get_by_role("button", name="没有，重新发", exact=True).click()
                    page.wait_for_timeout(300)
                    # Nothing is posted again before the second confirmation.
                    st, before = daemon.request("GET", f"/api/v1/batches/{b_unk['id']}")
                    assert before["jobs"][0]["status"] == "unknown"
                    page.get_by_role("button", name="确认没有，重新发", exact=True).click()
                    _wait_for_jobs(daemon, b_unk["id"], {"success"}, timeout=15.0)
                    page.keyboard.press("Escape")  # close the task details drawer
                    page.wait_for_timeout(400)

                    # Select failed batch & retry via UI
                    page.get_by_text("UI_RETRY_JOB").first.click()
                    page.wait_for_timeout(300)
                    retry_btn = page.get_by_role("button", name="重新发", exact=True).first
                    retry_btn.click()
                    _wait_for_jobs(daemon, b_fail["id"], {"success"}, timeout=15.0)
                    page.keyboard.press("Escape")
                    page.wait_for_timeout(400)
                    return "LogsView confirm-unknown & retry-failed executed cleanly via UI"

                ui_step("UI-7 LogsView confirm unknown & retry failed", "07_logs", _ui7)

                # UI-8: SettingsView tabs + theme + sidebar collapse
                def _ui8() -> str:
                    page.get_by_role("button", name="设置").click()
                    page.wait_for_timeout(300)
                    main_area = page.locator("main")
                    for tab in ("常规", "AI 接入", "平台状态", "运行日志", "关于与更新"):
                        t_btn = main_area.get_by_role("button", name=tab, exact=False)
                        t_btn.first.click()
                        page.wait_for_timeout(150)

                    # Switch to dark and back
                    main_area.get_by_role("button", name="常规").first.click()
                    is_dark = "() => document.documentElement.classList.contains('dark')"
                    main_area.get_by_role("button", name="深色", exact=True).click()
                    page.wait_for_function(is_dark, timeout=3000)
                    main_area.get_by_role("button", name="浅色", exact=True).click()
                    page.wait_for_function(f"() => !({is_dark})()", timeout=3000)

                    # Collapse and expand sidebar
                    page.get_by_role("button", name="收起侧边栏").click()
                    page.wait_for_timeout(150)
                    page.get_by_role("button", name="展开侧边栏").click()
                    page.wait_for_timeout(150)
                    return "All 5 Settings tabs, dark/light toggle & sidebar collapse OK"

                ui_step("UI-8 Settings tabs, theme & sidebar", "08_settings", _ui8)
            finally:
                browser.close()
    finally:
        vite_proc.terminate()
        try:
            vite_proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            vite_proc.kill()
        daemon.stop()

    # Check browser runtime error hygiene
    def _hygiene() -> str:
        assert not report.console_errors, f"Console errors: {report.console_errors}"
        assert not report.page_errors, f"Page errors: {report.page_errors}"
        assert not report.http_errors, f"HTTP >=400 errors: {report.http_errors}"
        return "0 console errors, 0 page errors, 0 unexpected HTTP errors"

    _record_step(report, "ui", "UI-9 Zero console/page/HTTP errors gate", _hygiene)


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Full-flow automated simulation for 撒豆自动投稿 (Sadou)")
    parser.add_argument("--mode", choices=("all", "api", "ui"), default="all")
    parser.add_argument("--json", action="store_true", dest="as_json", help="Emit JSON report")
    parser.add_argument("--artifacts-dir", type=Path, default=None, help="Save UI screenshots & report here")
    args = parser.parse_args(argv)

    report = SimulationReport(
        mode=args.mode,
        started_at=datetime.now(timezone.utc).isoformat(),
    )

    with tempfile.TemporaryDirectory(prefix="sau-sim-", ignore_cleanup_errors=True) as tmp:
        tmp_root = Path(tmp)
        fixtures = generate_fixtures(tmp_root / "fixtures")

        try:
            if args.mode in ("all", "api"):
                run_api_simulation(report, tmp_root, fixtures)
            if args.mode in ("all", "ui"):
                run_ui_simulation(report, tmp_root, fixtures, args.artifacts_dir)
        except Exception as exc:
            if report.failed_count == 0:
                report.steps.append(
                    StepResult(
                        name="Harness setup/execution",
                        layer=args.mode,
                        status="failed",
                        duration_ms=0,
                        detail=f"{type(exc).__name__}: {exc}",
                    )
                )

    report.finished_at = datetime.now(timezone.utc).isoformat()

    if args.artifacts_dir is not None:
        args.artifacts_dir.mkdir(parents=True, exist_ok=True)
        (args.artifacts_dir / "report.json").write_text(
            json.dumps(report.to_dict(), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    if args.as_json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(f"\n=== 撒豆自动投稿 Simulation Report (mode={report.mode}) ===")
        for s in report.steps:
            icon = "✅" if s.status == "passed" else "❌" if s.status == "failed" else "⏭️"
            line = f"{icon} [{s.layer}] {s.name} ({s.duration_ms}ms)"
            if s.detail:
                line += f" — {s.detail}"
            print(line)
            if s.screenshot:
                print(f"    📸 {s.screenshot}")
        print(f"Total: {report.passed_count} passed, {report.failed_count} failed\n")

    return 0 if report.failed_count == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
