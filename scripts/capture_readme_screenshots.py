#!/usr/bin/env python3
"""Reproducible README screenshot generator for 撒豆自动投稿 (Sadou).

Launches an isolated local FastAPI daemon (scheduler disabled) + Vite dev server,
seeds realistic, completely fictional & sanitized creator demo data, renders crisp
synthetic video covers (16:9 and 3:4) and a short MP4 fixture, captures 5 core views
in both Light and Dark themes at 2x Retina DPR via headless Chrome (patchright),
wraps each capture in a refined macOS studio frame, and exports compressed WebP
assets to ``docs/assets/screenshots/``.

Privacy & determinism guarantees:
  - Uses a temporary ``SADOU_HOME``; never reads or touches ``~/.sadou``.
  - Runs with ``enable_scheduler=False``; never triggers real platform uploads.
  - Intercepts ``/api/v1/storage`` to replace local absolute paths with ``~/.sadou``.
  - Mocks ``/api/v1/platform-status*`` and ``/api/v1/updates/state`` for offline consistency.

Usage:
  uv run --directory backend python ../scripts/capture_readme_screenshots.py
  uv run --directory backend python ../scripts/capture_readme_screenshots.py --views hero-dashboard,composer --themes light
  uv run --directory backend python ../scripts/capture_readme_screenshots.py --out-dir /tmp/sadou-shots --keep-raw
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import html
import json
import os
import socket
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DESKTOP_DIR = REPO_ROOT / "desktop"
BACKEND_SRC = REPO_ROOT / "backend" / "src"
DEFAULT_OUT_DIR = REPO_ROOT / "docs" / "assets" / "screenshots"
BEIJING = timezone(timedelta(hours=8))

if str(BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(BACKEND_SRC))

ALL_VIEWS: tuple[str, ...] = (
    "hero-dashboard",
    "composer",
    "tasks",
    "accounts",
    "ai-connect",
)
ALL_THEMES: tuple[str, ...] = ("light", "dark")

VIEW_TARGET_WIDTH: dict[str, int] = {
    "hero-dashboard": 1800,
    "composer": 1440,
    "tasks": 1440,
    "accounts": 1440,
    "ai-connect": 1440,
}

ALL_PLATFORM_KEYS: tuple[str, ...] = (
    "douyin",
    "tencent",
    "bilibili",
    "kuaishou",
    "baijiahao",
    "toutiao",
    "wechat",
    "weibo",
    "dayu",
    "zhihu",
    "alipay",
    "hupu",
    "xueqiu",
    "xiaohongshu",
    "youtube",
    "tiktok",
    "instagram",
    "facebook",
    "facebook-page",
    "threads",
    "x",
)

PLATFORM_LABELS: dict[str, str] = {
    "douyin": "抖音",
    "tencent": "视频号",
    "bilibili": "B 站",
    "kuaishou": "快手",
    "baijiahao": "百家号",
    "toutiao": "今日头条",
    "wechat": "微信公众号",
    "weibo": "微博",
    "dayu": "大鱼号",
    "zhihu": "知乎",
    "alipay": "支付宝生活号",
    "hupu": "虎扑",
    "xueqiu": "雪球",
    "xiaohongshu": "小红书",
    "youtube": "YouTube",
    "tiktok": "TikTok",
    "instagram": "Instagram",
    "facebook": "Facebook 个人",
    "facebook-page": "Facebook 专页",
    "threads": "Threads",
    "x": "X / Twitter",
}


# ---------------------------------------------------------------------------
# Daemon & network helpers
# ---------------------------------------------------------------------------


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_http(url: str, timeout: float = 30.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=2) as resp:
                if resp.status == 200:
                    return
        except Exception:
            time.sleep(0.2)
    raise RuntimeError(f"Timed out waiting for {url}")


def _find_chrome() -> str:
    from sadou.browser import detect_preferred_browser

    preferred = detect_preferred_browser()
    if not preferred or not preferred.executable_path:
        raise RuntimeError("No local Chrome/Edge/Brave detected for screenshot capture")
    return preferred.executable_path


class DemoDaemon:
    """Runs an isolated loopback FastAPI daemon with the scheduler disabled."""

    def __init__(self, home_dir: Path, *, dev_origins: tuple[str, ...]) -> None:
        self.home_dir = home_dir
        self.dev_origins = dev_origins
        self.port = _free_port()
        self.token = ""
        self.base_url = f"http://127.0.0.1:{self.port}"
        self._server: Any = None
        self._thread: threading.Thread | None = None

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

        app = create_app(
            settings,
            token=self.token,
            bound_port=self.port,
            enable_scheduler=False,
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
        raise RuntimeError(f"DemoDaemon failed to start on {self.base_url}")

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
        timeout: float = 15.0,
    ) -> tuple[int, Any]:
        req_headers = {"Authorization": f"Bearer {self.token}"}
        if headers:
            req_headers.update(headers)
        data: bytes | None = None
        if isinstance(body, (bytes, bytearray)):
            data = bytes(body)
        elif body is not None:
            data = json.dumps(body, ensure_ascii=False).encode("utf-8")
            req_headers.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=data,
            headers=req_headers,
            method=method,
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace")
                try:
                    return resp.status, json.loads(raw)
                except json.JSONDecodeError:
                    return resp.status, raw
        except urllib.error.HTTPError as exc:
            raw = exc.read().decode("utf-8", errors="replace")
            try:
                return exc.code, json.loads(raw)
            except json.JSONDecodeError:
                return exc.code, raw


# ---------------------------------------------------------------------------
# Synthetic media & editorial cover generation
# ---------------------------------------------------------------------------


def _generate_demo_video(dest: Path) -> Path:
    """Create a clean 3-second gradient MP4 using cv2 + numpy (zero external tools)."""
    import cv2
    import numpy as np

    w, h, fps, frames = 1280, 720, 24, 72
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    writer = cv2.VideoWriter(str(dest), fourcc, fps, (w, h))
    if not writer.isOpened():
        raise RuntimeError(f"Failed to open VideoWriter for {dest}")
    yy, xx = np.mgrid[0:h, 0:w].astype(np.float32)
    nx = xx / w
    ny = yy / h
    try:
        for i in range(frames):
            t = i / max(1, frames - 1)
            r = np.clip(18 + 38 * nx + 24 * np.sin(t * np.pi), 0, 255)
            g = np.clip(28 + 90 * (1 - ny) * (0.6 + 0.4 * nx), 0, 255)
            b = np.clip(64 + 135 * (0.55 * nx + 0.45 * (1 - ny)), 0, 255)
            frame = np.stack([b, g, r], axis=-1).astype(np.uint8)
            cv2.circle(frame, (int(280 + 180 * t), int(260 + 60 * np.sin(t * 2))), 190, (210, 145, 70), -1)
            frame = cv2.GaussianBlur(frame, (0, 0), 55)
            cv2.putText(frame, "Sadou Creator Studio", (76, 360), cv2.FONT_HERSHEY_SIMPLEX, 1.55, (245, 248, 255), 3, cv2.LINE_AA)
            cv2.putText(frame, "Multi-Platform Workflow Demo  00:03", (80, 418), cv2.FONT_HERSHEY_SIMPLEX, 0.85, (186, 206, 236), 2, cv2.LINE_AA)
            writer.write(frame)
    finally:
        writer.release()
    return dest


def _cover_html(*, width: int, height: int, vertical: bool) -> str:
    pad = "72px 118px" if vertical else "56px 68px"
    title_size = "62px" if vertical else "66px"
    sub_size = "23px" if vertical else "24px"
    title_html = "一个人<br/>把一条内容<br/>发往 21 个平台" if vertical else "一个人如何把一条内容<br/>轻松同步到 21 个平台"
    card_block = (
        """
        <div class="stat-grid">
          <div class="stat"><div class="num">21</div><div class="lbl">主流平台</div></div>
          <div class="stat"><div class="num">3×</div><div class="lbl">形态支持</div></div>
          <div class="stat"><div class="num">100%</div><div class="lbl">本地隐私</div></div>
        </div>
        """
        if vertical
        else """
        <div class="visual-card">
          <div class="vc-head">
            <span class="dot g"></span>
            <span class="vc-title">分发工作流 · 实时演练</span>
          </div>
          <div class="vc-row"><span>B 站 · 16:9 封面</span><span class="ok">已就绪</span></div>
          <div class="vc-row"><span>抖音 / 视频号 · 3:4 封面</span><span class="ok">已就绪</span></div>
          <div class="vc-row"><span>YouTube · 英文标题</span><span class="ok">已排期</span></div>
          <div class="vc-row"><span>TikTok · 定时 20:00</span><span class="ok">待发送</span></div>
          <div class="vc-bar"><div class="vc-fill"></div></div>
        </div>
        """
    )
    layout_cls = "vertical" if vertical else "horizontal"
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{ width: {width}px; height: {height}px; overflow: hidden; background: #0b1020; }}
  .canvas {{
    position: relative;
    width: {width}px;
    height: {height}px;
    padding: {pad};
    display: flex;
    flex-direction: {"column" if vertical else "row"};
    justify-content: space-between;
    align-items: {"stretch" if vertical else "center"};
    font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    color: #f8fafc;
    background:
      radial-gradient(circle at 18% 18%, rgba(56, 189, 248, 0.34), transparent 44%),
      radial-gradient(circle at 86% 24%, rgba(16, 185, 129, 0.28), transparent 42%),
      radial-gradient(circle at 72% 88%, rgba(245, 158, 11, 0.22), transparent 45%),
      linear-gradient(145deg, #0b1120 0%, #0f172a 48%, #111827 100%);
  }}
  .grid-bg {{
    position: absolute;
    inset: 0;
    background-image:
      linear-gradient(rgba(255,255,255,0.04) 1px, transparent 1px),
      linear-gradient(90deg, rgba(255,255,255,0.04) 1px, transparent 1px);
    background-size: 48px 48px;
    mask-image: radial-gradient(circle at 50% 45%, black 35%, transparent 92%);
  }}
  .left {{
    position: relative;
    z-index: 2;
    max-width: {"100%" if vertical else "680px"};
    display: flex;
    flex-direction: column;
    gap: {"28px" if vertical else "22px"};
  }}
  .badge {{
    display: inline-flex;
    align-items: center;
    gap: 10px;
    align-self: flex-start;
    padding: 9px 18px;
    border-radius: 999px;
    background: rgba(255, 255, 255, 0.09);
    border: 1px solid rgba(255, 255, 255, 0.16);
    font-size: 19px;
    font-weight: 600;
    letter-spacing: 0.02em;
    color: #e2e8f0;
  }}
  .badge-dot {{
    width: 10px;
    height: 10px;
    border-radius: 999px;
    background: #10b981;
    box-shadow: 0 0 12px rgba(16, 185, 129, 0.8);
  }}
  h1 {{
    font-size: {title_size};
    font-weight: 800;
    line-height: 1.18;
    letter-spacing: -0.025em;
    text-shadow: 0 12px 32px rgba(0, 0, 0, 0.35);
  }}
  .sub {{
    font-size: {sub_size};
    line-height: 1.5;
    color: rgba(226, 232, 240, 0.78);
    font-weight: 400;
  }}
  .footer-mark {{
    display: flex;
    align-items: center;
    gap: 12px;
    margin-top: {"auto" if vertical else "10px"};
    font-size: 19px;
    font-weight: 600;
    color: rgba(226, 232, 240, 0.86);
  }}
  .pill {{
    padding: 4px 11px;
    border-radius: 6px;
    background: rgba(245, 158, 11, 0.22);
    border: 1px solid rgba(245, 158, 11, 0.45);
    color: #fcd34d;
    font-size: 15px;
    font-weight: 700;
  }}
  .visual-card {{
    position: relative;
    z-index: 2;
    width: 400px;
    padding: 26px;
    border-radius: 22px;
    background: rgba(15, 23, 42, 0.72);
    border: 1px solid rgba(255, 255, 255, 0.14);
    box-shadow: 0 28px 60px rgba(0, 0, 0, 0.45);
    backdrop-filter: blur(18px);
    display: flex;
    flex-direction: column;
    gap: 16px;
  }}
  .vc-head {{
    display: flex;
    align-items: center;
    gap: 10px;
    font-size: 17px;
    font-weight: 600;
    color: #e2e8f0;
    padding-bottom: 12px;
    border-bottom: 1px solid rgba(255,255,255,0.09);
  }}
  .dot.g {{ width: 10px; height: 10px; border-radius: 50%; background: #34d399; }}
  .vc-row {{
    display: flex;
    align-items: center;
    justify-content: space-between;
    font-size: 16px;
    color: #cbd5e1;
  }}
  .ok {{
    padding: 4px 10px;
    border-radius: 999px;
    background: rgba(16, 185, 129, 0.18);
    color: #6ee7b7;
    font-size: 14px;
    font-weight: 600;
  }}
  .vc-bar {{
    margin-top: 8px;
    height: 8px;
    border-radius: 999px;
    background: rgba(255,255,255,0.1);
    overflow: hidden;
  }}
  .vc-fill {{
    width: 84%;
    height: 100%;
    border-radius: 999px;
    background: linear-gradient(90deg, #38bdf8, #34d399, #fbbf24);
  }}
  .stat-grid {{
    position: relative;
    z-index: 2;
    display: grid;
    grid-template-columns: repeat(3, 1fr);
    gap: 18px;
    margin-top: 38px;
  }}
  .stat {{
    padding: 26px 18px;
    border-radius: 20px;
    background: rgba(15, 23, 42, 0.68);
    border: 1px solid rgba(255, 255, 255, 0.15);
    text-align: center;
  }}
  .num {{
    font-size: 46px;
    font-weight: 800;
    color: #ffffff;
    letter-spacing: -0.02em;
  }}
  .lbl {{
    margin-top: 6px;
    font-size: 17px;
    color: rgba(226, 232, 240, 0.72);
  }}
</style>
</head>
<body>
  <div class="canvas {layout_cls}">
    <div class="grid-bg"></div>
    <div class="left">
      <div class="badge"><span class="badge-dot"></span>独立创作者效率工作流</div>
      <h1>{title_html}</h1>
      <div class="sub">多账号隔离 · 自动封面比例识别 · 北京时间排期 · 防重投安全机制</div>
      {"" if vertical else '<div class="footer-mark"><span>林间效率局</span><span class="pill">EP 24</span></div>'}
    </div>
    {card_block}
    {'<div class="footer-mark"><span>林间效率局 · 实测分享</span><span class="pill">EP 24</span></div>' if vertical else ""}
  </div>
</body>
</html>"""


def _generate_covers(browser: Any, dest_dir: Path) -> tuple[Path, Path]:
    """Render editorial 16:9 and 3:4 PNG covers using headless Chrome."""
    cover_169 = dest_dir / "cover_16x9.png"
    cover_34 = dest_dir / "cover_3x4.png"

    ctx_w = browser.new_context(viewport={"width": 1280, "height": 720}, device_scale_factor=1)
    try:
        p = ctx_w.new_page()
        p.set_content(_cover_html(width=1280, height=720, vertical=False), wait_until="load")
        p.screenshot(path=str(cover_169), full_page=False)
    finally:
        ctx_w.close()

    ctx_v = browser.new_context(viewport={"width": 900, "height": 1200}, device_scale_factor=1)
    try:
        p = ctx_v.new_page()
        p.set_content(_cover_html(width=900, height=1200, vertical=True), wait_until="load")
        p.screenshot(path=str(cover_34), full_page=False)
    finally:
        ctx_v.close()

    return cover_169, cover_34


# ---------------------------------------------------------------------------
# Sanitized realistic demo database seeding
# ---------------------------------------------------------------------------


@dataclass
class SeededMedia:
    video_path: str
    video_sha256: str
    video_filename: str
    video_size_bytes: int
    cover_169_path: str
    cover_169_name: str
    cover_34_path: str
    cover_34_name: str


def _intake_media(daemon: DemoDaemon, file_path: Path, filename: str) -> dict[str, Any]:
    raw = file_path.read_bytes()
    st, data = daemon.request(
        "POST",
        "/api/v1/media/intake",
        body=raw,
        headers={
            "x-file-name": filename,
            "Content-Type": "application/octet-stream",
        },
    )
    if st != 200 or not isinstance(data, dict):
        raise RuntimeError(f"Failed to intake {filename}: status={st} body={data}")
    return data


def seed_demo_data(
    daemon: DemoDaemon,
    home_dir: Path,
    video_file: Path,
    cover_169_file: Path,
    cover_34_file: Path,
) -> dict[str, Any]:
    """Seed realistic, fully fictional demo accounts, history, schedules, and drafts."""
    from sadou.db import Database

    v_in = _intake_media(daemon, video_file, "sadou-ep24-demo.mp4")
    c169_in = _intake_media(daemon, cover_169_file, "cover-16x9.png")
    c34_in = _intake_media(daemon, cover_34_file, "cover-3x4.png")

    media = SeededMedia(
        video_path=v_in["path"],
        video_sha256=v_in["sha256"],
        video_filename="多平台自动投稿工作流-EP24.mp4",
        video_size_bytes=int(v_in.get("size_bytes") or video_file.stat().st_size),
        cover_169_path=c169_in["path"],
        cover_169_name="cover-16x9.png",
        cover_34_path=c34_in["path"],
        cover_34_name="cover-3x4.png",
    )

    now_bj = datetime.now(BEIJING).replace(microsecond=0)
    now_utc = now_bj.astimezone(timezone.utc)

    def _iso_utc(dt: datetime) -> str:
        return dt.astimezone(timezone.utc).isoformat()

    def _iso_bj(dt: datetime) -> str:
        return dt.astimezone(BEIJING).isoformat()

    db = Database(home_dir / "state.db")
    db.init_schema()
    try:
        with db.transaction() as conn:
            # 1. Groups (concise names so 4-column account card pills never truncate, even with X OAuth button)
            groups = [
                ("grp_cn_main", "中文主号", json.dumps(["效率工具", "独立开发", "创作日常"], ensure_ascii=False), 0),
                ("grp_global", "出海号", json.dumps(["indiehacker", "productivity", "workflow"], ensure_ascii=False), 0),
            ]
            for gid, name, tags_json, ai_decl in groups:
                conn.execute(
                    """
                    INSERT INTO account_groups (id, name, default_tags_json, default_ai_declaration, created_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (gid, name, tags_json, ai_decl, _iso_utc(now_bj - timedelta(days=45))),
                )

            # 2. Accounts (12 healthy demo accounts across 3 full rows in AccountsView)
            accounts_spec = [
                ("acc_douyin_01", "douyin", "林间效率局", "grp_cn_main", "林间效率局"),
                ("acc_tencent_01", "tencent", "林间视频号", "grp_cn_main", "林间效率局"),
                ("acc_bili_01", "bilibili", "像素工坊", "grp_cn_main", "像素工坊Lab"),
                ("acc_kuaishou_01", "kuaishou", "效率小课堂", "grp_cn_main", "效率小课堂"),
                ("acc_toutiao_01", "toutiao", "工具观察室", "grp_cn_main", "工具观察室"),
                ("acc_zhihu_01", "zhihu", "数字工作流", "grp_cn_main", "数字工作流"),
                ("acc_weibo_01", "weibo", "独立创作志", "grp_cn_main", "独立创作志"),
                ("acc_xhs_01", "xiaohongshu", "周末剪辑笔记", "grp_cn_main", "周末剪辑笔记"),
                ("acc_yt_01", "youtube", "PixelCraft Studio", "grp_global", "@pixelcraft"),
                ("acc_tt_01", "tiktok", "pixelcraft.tips", "grp_global", "@pixelcraft.tips"),
                ("acc_ig_01", "instagram", "pixelcraft.ig", "grp_global", "@pixelcraft.ig"),
                ("acc_x_01", "x", "PixelCraft Lab", "grp_global", "@pixelcraftlab"),
            ]
            for idx, (aid, platform, display_name, gid, nick) in enumerate(accounts_spec):
                profile_key = f"demo_{platform}_{idx + 1}"
                # Use relative-looking demo path in DB only; never real user profile paths
                profile_dir = str(home_dir / "profiles" / profile_key)
                (home_dir / "profiles" / profile_key).mkdir(parents=True, exist_ok=True)
                last_ok = _iso_utc(now_bj - timedelta(hours=2 + idx * 3))
                created = _iso_utc(now_bj - timedelta(days=40 - idx * 2))
                conn.execute(
                    """
                    INSERT INTO accounts (
                        id, platform, display_name, group_id, profile_dir, profile_key,
                        health_status, last_ok_at, last_checked_at, created_at,
                        platform_nickname, identity_verified_at, identity_source
                    )
                    VALUES (?, ?, ?, ?, ?, ?, 'ok', ?, ?, ?, ?, ?, 'session')
                    """,
                    (aid, platform, display_name, gid, profile_dir, profile_key, last_ok, last_ok, created, nick, last_ok),
                )
                conn.execute(
                    """
                    INSERT INTO account_group_members (group_id, account_id, created_at)
                    VALUES (?, ?, ?)
                    """,
                    (gid, aid, created),
                )

            cn_ids = ["acc_douyin_01", "acc_tencent_01", "acc_bili_01", "acc_xhs_01", "acc_toutiao_01"]
            global_ids = ["acc_yt_01", "acc_tt_01", "acc_x_01"]
            acc_platform = {a[0]: a[1] for a in accounts_spec}

            # 3. Historical formal publish batches (past 26 days, smooth & natural cadence)
            history_specs: list[tuple[int, str, str, list[str], list[str]]] = [
                (26, "效率工具盘点：4 个让我少加半小时班的小插件", "video", ["grp_cn_main"], cn_ids[:3]),
                (24, "为什么我决定用本地 SQLite 管理所有创作台账", "article", ["grp_cn_main"], ["acc_toutiao_01", "acc_bili_01"]),
                (22, "3 Local-First Tools I Use Every Morning", "video", ["grp_global"], global_ids),
                (20, "剪辑桌面整理指南：双屏创作者的极简布局", "image_note", ["grp_cn_main"], ["acc_douyin_01", "acc_xhs_01"]),
                (18, "从脚本到成片：一条中视频的标准拆解流程", "video", ["grp_cn_main", "grp_global"], cn_ids[:4] + ["acc_yt_01"]),
                (16, "用 Markdown 统一管理公众号与专栏稿件", "article", ["grp_cn_main"], ["acc_toutiao_01"]),
                (15, "How I Batch-Edit 5 Short Clips in 20 Minutes", "video", ["grp_global"], global_ids[:2]),
                (13, "色彩管理踩坑实录：手机看偏灰怎么办", "video", ["grp_cn_main"], cn_ids[:3]),
                (11, "2026 创作者常用封面构图模板合集", "image_note", ["grp_cn_main"], ["acc_douyin_01", "acc_xhs_01", "acc_toutiao_01"]),
                (10, "自动化排期心法：按受众作息错峰发布", "video", ["grp_cn_main", "grp_global"], cn_ids + global_ids[:2]),
                (8, "周末实拍 Vlog：咖啡馆里的产品复盘笔记", "video", ["grp_cn_main"], cn_ids[:3]),
                (7, "Building a Calm Creator Dashboard", "video", ["grp_global"], global_ids),
                (6, "音频降噪三步走：百元麦也能录出播客质感", "video", ["grp_cn_main"], cn_ids[:4]),
                (5, "多平台标题改写公式：同一主题适配不同社区", "image_note", ["grp_cn_main"], ["acc_douyin_01", "acc_xhs_01"]),
                (4, "Why Cookie-Local Automation Beats Cloud SaaS", "video", ["grp_global"], ["acc_yt_01", "acc_x_01"]),
                (3, "独立开发者一周复盘：功能收敛比堆砌更重要", "article", ["grp_cn_main"], ["acc_toutiao_01", "acc_bili_01"]),
                (2, "AI Agent + MCP：让终端直接帮我做发布前预检", "video", ["grp_cn_main", "grp_global"], cn_ids[:4] + global_ids[:2]),
                (1, "EP23 复盘：16:9 与 3:4 封面点击率实测对比", "video", ["grp_cn_main"], cn_ids[:3]),
            ]

            cover_map_json = json.dumps(
                {
                    "16:9": media.cover_169_path,
                    "3:4": media.cover_34_path,
                    "default": media.cover_169_path,
                },
                ensure_ascii=False,
            )

            job_counter = 0
            for idx, (days_ago, title, ctype, gids, acc_ids) in enumerate(history_specs):
                batch_id = f"bat_hist_{idx + 1:02d}"
                created_dt = (now_bj - timedelta(days=days_ago)).replace(
                    hour=10 + (idx * 3) % 10,
                    minute=(idx * 17) % 60,
                    second=0,
                )
                created_iso = _iso_utc(created_dt)
                conn.execute(
                    """
                    INSERT INTO publish_batches (
                        id, title_hint, content_type, video_path, video_sha256,
                        cover_map_json, media_paths_json, content_body, scheduled_at,
                        ai_declaration, group_ids_json, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, ?, '', NULL, 0, ?, ?)
                    """,
                    (
                        batch_id,
                        title,
                        ctype,
                        media.video_path if ctype == "video" else "",
                        media.video_sha256 if ctype == "video" else hashlib.sha256(title.encode()).hexdigest(),
                        cover_map_json,
                        json.dumps([media.cover_34_path, media.cover_169_path] if ctype == "image_note" else [], ensure_ascii=False),
                        json.dumps(gids, ensure_ascii=False),
                        created_iso,
                    ),
                )
                for aid in acc_ids:
                    job_counter += 1
                    plat = acc_platform[aid]
                    jid = f"job_hist_{job_counter:03d}"
                    payload = {
                        "title": title,
                        "dry_run": False,
                        "publish_mode": "immediate",
                        "tags": ["效率工具", "创作工作流"] if plat not in {"youtube", "tiktok", "x"} else ["workflow", "creator"],
                    }
                    conn.execute(
                        """
                        INSERT INTO publish_jobs (
                            id, batch_id, account_id, platform, payload_json, status,
                            idempotency_key, work_id, work_url, clicked_publish,
                            created_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, 'success', ?, ?, ?, 1, ?, ?)
                        """,
                        (
                            jid,
                            batch_id,
                            aid,
                            plat,
                            json.dumps(payload, ensure_ascii=False),
                            f"idem_{jid}",
                            f"work_{plat}_{idx + 1:02d}",
                            f"https://example.com/{plat}/works/{idx + 1:02d}",
                            created_iso,
                            _iso_utc(created_dt + timedelta(minutes=2)),
                        ),
                    )

            # 4. Recent multi-platform batch with 3 success + 1 waiting_human (for LogsView showcase)
            recent_dt = (now_bj - timedelta(hours=3)).replace(minute=18, second=0)
            recent_iso = _iso_utc(recent_dt)
            conn.execute(
                """
                INSERT INTO publish_batches (
                    id, title_hint, content_type, video_path, video_sha256,
                    cover_map_json, media_paths_json, content_body, scheduled_at,
                    ai_declaration, group_ids_json, created_at
                )
                VALUES (?, ?, 'video', ?, ?, ?, '[]', '', NULL, 0, ?, ?)
                """,
                (
                    "bat_today_live",
                    "EP24 先导片：一条视频怎么同时发国内与海外",
                    media.video_path,
                    media.video_sha256,
                    cover_map_json,
                    json.dumps(["grp_cn_main", "grp_global"], ensure_ascii=False),
                    recent_iso,
                ),
            )
            today_jobs = [
                ("job_today_01", "acc_bili_01", "bilibili", "success", None, None, "work_bili_ep24", "https://example.com/bilibili/ep24"),
                ("job_today_02", "acc_tencent_01", "tencent", "success", None, None, "work_wx_ep24", "https://example.com/tencent/ep24"),
                ("job_today_03", "acc_yt_01", "youtube", "success", None, None, "work_yt_ep24", "https://example.com/youtube/ep24"),
                (
                    "job_today_04",
                    "acc_douyin_01",
                    "douyin",
                    "waiting_human",
                    "auth_required",
                    "检测到平台弹出二次滑块验证，已暂停等待人工接力完成（完成后自动继续，不会重复提交）。",
                    None,
                    None,
                ),
            ]
            for jid, aid, plat, status, err_code, err_detail, wid, wurl in today_jobs:
                payload = {
                    "title": "EP24 先导片：一条视频怎么同时发国内与海外",
                    "dry_run": False,
                    "publish_mode": "immediate",
                    "tags": ["效率工具", "独立开发", "多平台"],
                }
                conn.execute(
                    """
                    INSERT INTO publish_jobs (
                        id, batch_id, account_id, platform, payload_json, status,
                        idempotency_key, work_id, work_url, error_code, error_detail,
                        clicked_publish, created_at, updated_at
                    )
                    VALUES (?, 'bat_today_live', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        jid,
                        aid,
                        plat,
                        json.dumps(payload, ensure_ascii=False),
                        status,
                        f"idem_{jid}",
                        wid,
                        wurl,
                        err_code,
                        err_detail,
                        1 if status == "success" else 0,
                        recent_iso,
                        _iso_utc(recent_dt + timedelta(minutes=3)),
                    ),
                )
            conn.execute(
                """
                INSERT INTO job_logs (job_id, ts, level, message)
                VALUES
                    ('job_today_04', ?, 'info', '已完成视频上传与 3:4 封面填充'),
                    ('job_today_04', ?, 'warning', '触发平台滑块验证，进入 waiting_human 等待人工确认')
                """,
                (_iso_utc(recent_dt + timedelta(seconds=42)), _iso_utc(recent_dt + timedelta(seconds=95))),
            )

            # 5. Upcoming scheduled batch (kept compact so DashboardView shows Schedule + KPIs + Trend above the fold)
            upcoming_specs = [
                (
                    "bat_sched_01",
                    "一个人如何把一条内容轻松同步到 21 个平台（完整版）",
                    "video",
                    (now_bj + timedelta(days=1)).replace(hour=19, minute=30, second=0),
                    ["grp_cn_main", "grp_global"],
                    ["acc_bili_01", "acc_yt_01"],
                ),
            ]
            for s_idx, (bid, title, ctype, sched_dt, gids, acc_ids) in enumerate(upcoming_specs):
                sched_iso = _iso_bj(sched_dt)
                created_iso = _iso_utc(now_bj - timedelta(hours=5 - s_idx))
                conn.execute(
                    """
                    INSERT INTO publish_batches (
                        id, title_hint, content_type, video_path, video_sha256,
                        cover_map_json, media_paths_json, content_body, scheduled_at,
                        ai_declaration, group_ids_json, created_at
                    )
                    VALUES (?, ?, ?, ?, ?, ?, '[]', '', ?, 0, ?, ?)
                    """,
                    (
                        bid,
                        title,
                        ctype,
                        media.video_path if ctype == "video" else "",
                        media.video_sha256 if ctype == "video" else hashlib.sha256(title.encode()).hexdigest(),
                        cover_map_json,
                        sched_iso,
                        json.dumps(gids, ensure_ascii=False),
                        created_iso,
                    ),
                )
                for a_idx, aid in enumerate(acc_ids):
                    plat = acc_platform[aid]
                    jid = f"job_sched_{s_idx + 1}_{a_idx + 1}"
                    payload = {
                        "title": title,
                        "dry_run": False,
                        "publish_mode": "scheduled",
                        "schedule_strategy": "local",
                        "scheduled_at": sched_iso,
                        "tags": ["效率工具", "工作流"] if plat not in {"youtube", "tiktok", "x"} else ["workflow", "creator"],
                    }
                    conn.execute(
                        """
                        INSERT INTO publish_jobs (
                            id, batch_id, account_id, platform, payload_json, status,
                            idempotency_key, clicked_publish, created_at, updated_at
                        )
                        VALUES (?, ?, ?, ?, ?, 'queued', ?, 0, ?, ?)
                        """,
                        (jid, bid, aid, plat, json.dumps(payload, ensure_ascii=False), f"idem_{jid}", created_iso, created_iso),
                    )

            # 6. Local drafts (including flagship composer draft)
            next_sched = (now_bj + timedelta(days=1)).replace(hour=20, minute=0, second=0)
            flagship_draft_data: dict[str, Any] = {
                "draftId": "draft_flagship_ep24",
                "contentType": "video",
                "videoPath": media.video_path,
                "videoSha": media.video_sha256,
                "videoFilename": media.video_filename,
                "videoSizeBytes": media.video_size_bytes,
                "covers": {
                    "16:9": {"path": media.cover_169_path, "name": media.cover_169_name},
                    "3:4": {"path": media.cover_34_path, "name": media.cover_34_name},
                },
                "noteImages": [],
                "articleBody": "",
                "articleTheme": "modern",
                "articleFileName": None,
                "articleAssets": [],
                "title": "单条内容同步 21 平台实测",
                "titleWasAutoFilled": False,
                "shortTitle": "一稿发 21 平台",
                "description": (
                    "本期聊聊我最近切回本地桌面工作流后的真实体验：\n"
                    "• 拖拽视频自动识别 16:9 与 3:4 封面比例\n"
                    "• 多账号独立浏览器空间，Cookie 始终只存本机\n"
                    "• 支持北京时间定时排期、失败一键补投与 AI Agent MCP 直连"
                ),
                "tags": "效率工具, 独立创作者, 多平台分发, 自动化工作流",
                "category": "科技",
                "originality": "original",
                "repostSource": "",
                "creationStatement": "",
                "articleAuthor": "",
                "coverIndex": "",
                "channelName": "",
                "paidPromotion": False,
                "aiDeclaration": False,
                "executionMode": "live",
                "deliveryMode": "scheduled",
                "publishAction": "scheduled",
                "scheduledAt": _iso_bj(next_sched),
                "selectedIds": [
                    "acc_douyin_01",
                    "acc_tencent_01",
                    "acc_bili_01",
                    "acc_yt_01",
                    "acc_tt_01",
                ],
                "selectedGroupIds": ["grp_cn_main"],
                "accountOverrides": {},
                "updatedAt": _iso_utc(now_utc - timedelta(minutes=12)),
            }

            drafts_spec = [
                ("draft_flagship_ep24", flagship_draft_data["title"], "video", flagship_draft_data, 12),
                (
                    "draft_note_desk",
                    "2026 极简桌面装备清单：顺手才是生产力",
                    "image_note",
                    {"contentType": "image_note", "title": "2026 极简桌面装备清单：顺手才是生产力", "tags": "桌面搭配, 效率工具"},
                    140,
                ),
                (
                    "draft_article_mcp",
                    "用 MCP 把内容分发工作流接进 Claude Code 与 Cursor",
                    "article",
                    {
                        "contentType": "article",
                        "title": "用 MCP 把内容分发工作流接进 Claude Code 与 Cursor",
                        "articleBody": "# 用 MCP 把内容分发工作流接进 Claude Code 与 Cursor\n\n让 AI 助手只通过标准接口查询账号、预检参数与补投失败项。",
                    },
                    360,
                ),
            ]
            for did, title, ctype, data_obj, mins_ago in drafts_spec:
                ts = _iso_utc(now_utc - timedelta(minutes=mins_ago))
                conn.execute(
                    """
                    INSERT INTO local_drafts (id, title, content_type, data_json, is_autosave, created_at, updated_at)
                    VALUES (?, ?, ?, ?, 0, ?, ?)
                    """,
                    (did, title, ctype, json.dumps(data_obj, ensure_ascii=False), ts, ts),
                )

            # 7. Publish template & disclaimer ack
            conn.execute(
                """
                INSERT INTO publish_templates (
                    id, name, content_type, group_ids_json, account_ids_json,
                    category, tags_json, description_suffix, originality,
                    creation_statement, default_publish_mode, default_schedule_time,
                    created_at, updated_at
                )
                VALUES (
                    'tpl_default_video', '晚间主号全同步', 'video', ?, ?,
                    '科技', ?, '—— 欢迎留言聊聊你的多平台发布工作流', 'original',
                    '', 'scheduled', '20:00', ?, ?
                )
                """,
                (
                    json.dumps(["grp_cn_main", "grp_global"]),
                    json.dumps(["acc_douyin_01", "acc_bili_01", "acc_tencent_01", "acc_yt_01"]),
                    json.dumps(["效率工具", "独立开发", "工作流"], ensure_ascii=False),
                    _iso_utc(now_utc - timedelta(days=10)),
                    _iso_utc(now_utc - timedelta(days=2)),
                ),
            )
            conn.execute(
                """
                INSERT OR REPLACE INTO app_kv (key, value_json, schema_version, updated_at)
                VALUES ('ui.disclaimer_ack', '{"acknowledged": true}', 1, ?)
                """,
                (_iso_utc(now_utc),),
            )
    finally:
        db.close()

    return {"flagship_draft": flagship_draft_data}


# ---------------------------------------------------------------------------
# Deterministic route sanitizers (zero leaked local paths, clean offline state)
# ---------------------------------------------------------------------------


def _build_mock_platform_status() -> dict[str, Any]:
    now_iso = datetime.now(timezone.utc).isoformat()
    platforms: dict[str, Any] = {}
    operational = 0
    high_risk = 0
    for key in ALL_PLATFORM_KEYS:
        is_risk = key == "xiaohongshu"
        if is_risk:
            high_risk += 1
        else:
            operational += 1
        platforms[key] = {
            "platform": key,
            "display_name": PLATFORM_LABELS.get(key, key),
            "status": "high_risk" if is_risk else "operational",
            "total_count": 48 if not is_risk else 12,
            "effective_samples": 45 if not is_risk else 11,
            "success_count": 44 if not is_risk else 10,
            "failed_count": 1,
            "unknown_count": 0,
            "auth_error_count": 2 if not is_risk else 1,
            "user_input_error_count": 1 if not is_risk else 0,
            "risk_error_count": 0 if not is_risk else 1,
            "success_rate": 0.96 if not is_risk else 0.83,
            "health_rate": 0.98 if not is_risk else 0.91,
            "last_seen_at": now_iso,
        }
    return {
        "enabled": True,
        "offline": False,
        "cached": True,
        "window": "24h",
        "selected_version": "all",
        "available_versions": ["0.1.0-alpha.1"],
        "latest_release": None,
        "client_version": "0.1.0-alpha.1",
        "fetched_at": now_iso,
        "status_page_url": "https://sadou-status.makergain.com",
        "summary": {
            "operational": operational,
            "degraded": 0,
            "outage": 0,
            "no_data": 0,
            "high_risk": high_risk,
            "total_samples": 960,
            "effective_samples": 910,
            "total_success": 892,
            "total_crashes_7d": 0,
        },
        "platforms": platforms,
        "versions": [],
        "recent_crashes": [],
        "error": None,
    }


def _install_route_mocks(page: Any) -> None:
    page.route(
        "**/api/v1/kv/publish.show_window",
        lambda route: route.fulfill(
            json={"key": "publish.show_window", "value": False, "schema_version": 1, "updated_at": ""},
            headers={"access-control-allow-origin": "*"},
        ),
    )

    def handle_storage(route: Any) -> None:
        resp = route.fetch()
        try:
            payload = resp.json()
        except Exception:
            route.fulfill(response=resp)
            return
        if isinstance(payload, dict):
            payload.update(
                {
                    "home_dir": "~/.sadou",
                    "db_path": "~/.sadou/state.db",
                    "profiles_dir": "~/.sadou/profiles",
                    "media_dir": "~/.sadou/media",
                    "logs_dir": "~/.sadou/logs",
                    "token_path": "~/.sadou/daemon.token",
                    "daemon_info_path": "~/.sadou/daemon.json",
                    "python_executable": "python3",
                    "bundled_cli_path": "sadou",
                    "bundled_mcp_path": "sadou-mcp",
                    "mcp_config": {"command": "sadou-mcp", "args": []},
                    "patchright_installed": True,
                    "upstream_sau_installed": True,
                    "engine_vendored": True,
                    "engine_deps_ok": True,
                    "engine_missing_deps": [],
                }
            )
        route.fulfill(
            status=resp.status,
            content_type="application/json",
            body=json.dumps(payload, ensure_ascii=False),
        )

    def handle_platform_status(route: Any) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(_build_mock_platform_status(), ensure_ascii=False),
        )

    def handle_updates_state(route: Any) -> None:
        now_iso = datetime.now(timezone.utc).isoformat()
        payload = {
            "build": {
                "version": "0.1.0-alpha.1",
                "channel": "alpha",
                "commit": "demo",
                "built_at": now_iso,
            },
            "settings": {
                "auto_check": False,
                "auto_download_install": False,
                "channel": "stable",
                "skipped_version": "",
                "last_checked_at": now_iso,
                "updated_at": now_iso,
            },
            "status": "up_to_date",
            "available_update": None,
            "download_progress": {"downloaded_bytes": 0, "total_bytes": 0, "percent": 0},
            "active_blocking_jobs": [],
            "deferred_install": False,
            "last_error": None,
            "github_repo": "makergain-labs/social-auto-upload-desktop",
        }
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(payload, ensure_ascii=False),
        )

    page.route("**/api/v1/system/storage", handle_storage)
    page.route("**/api/v1/system/storage?**", handle_storage)
    page.route("**/api/v1/storage", handle_storage)
    page.route("**/api/v1/platform-status**", handle_platform_status)
    page.route("**/api/v1/updates/state", handle_updates_state)


# ---------------------------------------------------------------------------
# Studio macOS window framing & WebP export (Chrome + OpenCV, zero PIL dep)
# ---------------------------------------------------------------------------


def _studio_frame_html(raw_png_path: Path, *, view: str, theme: str) -> str:
    b64 = base64.b64encode(raw_png_path.read_bytes()).decode("ascii")
    is_hero = view == "hero-dashboard"
    is_dark = theme == "dark"

    pad_y = 66 if is_hero else 34
    pad_x = 72 if is_hero else 38
    radius = 16 if is_hero else 14
    titlebar_h = 38

    if is_dark:
        if is_hero:
            backdrop = (
                "radial-gradient(circle at 14% 18%, rgba(56, 189, 248, 0.24), transparent 44%),"
                "radial-gradient(circle at 86% 16%, rgba(16, 185, 129, 0.18), transparent 40%),"
                "radial-gradient(circle at 74% 88%, rgba(245, 158, 11, 0.14), transparent 42%),"
                "linear-gradient(145deg, #0b1120 0%, #0f172a 52%, #111827 100%)"
            )
        else:
            backdrop = (
                "radial-gradient(circle at 18% 12%, rgba(99, 102, 241, 0.14), transparent 48%),"
                "linear-gradient(160deg, #0f172a 0%, #111827 100%)"
            )
        bar_bg = "#1c1c1e"
        bar_border = "rgba(255, 255, 255, 0.08)"
        bar_fg = "rgba(229, 229, 234, 0.72)"
        win_border = "rgba(255, 255, 255, 0.12)"
        win_shadow = "0 36px 90px -18px rgba(0, 0, 0, 0.72), 0 12px 28px -10px rgba(0, 0, 0, 0.55)"
        win_bg = "#09090b"
    else:
        if is_hero:
            backdrop = (
                "radial-gradient(circle at 14% 16%, rgba(186, 230, 253, 0.72), transparent 48%),"
                "radial-gradient(circle at 86% 18%, rgba(167, 243, 208, 0.58), transparent 46%),"
                "radial-gradient(circle at 74% 88%, rgba(254, 240, 138, 0.42), transparent 48%),"
                "linear-gradient(145deg, #f1f5f9 0%, #e9eff7 52%, #f4f4f6 100%)"
            )
        else:
            backdrop = (
                "radial-gradient(circle at 18% 10%, rgba(224, 231, 255, 0.55), transparent 50%),"
                "linear-gradient(160deg, #f1f5f9 0%, #e8edf4 100%)"
            )
        bar_bg = "#f4f4f5"
        bar_border = "rgba(15, 23, 42, 0.07)"
        bar_fg = "rgba(15, 23, 42, 0.58)"
        win_border = "rgba(15, 23, 42, 0.10)"
        win_shadow = "0 34px 80px -22px rgba(15, 23, 42, 0.28), 0 10px 24px -10px rgba(15, 23, 42, 0.12)"
        win_bg = "#ffffff"

    title_text = html.escape("撒豆自动投稿 · Sadou")
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<style>
  * {{ box-sizing: border-box; margin: 0; padding: 0; }}
  html, body {{
    background: transparent;
    display: inline-block;
    font-family: -apple-system, BlinkMacSystemFont, "SF Pro Text", "PingFang SC", sans-serif;
  }}
  #stage {{
    display: inline-block;
    padding: {pad_y}px {pad_x}px;
    background: {backdrop};
  }}
  .window {{
    width: 1440px;
    border-radius: {radius}px;
    overflow: hidden;
    background: {win_bg};
    border: 1px solid {win_border};
    box-shadow: {win_shadow};
  }}
  .titlebar {{
    position: relative;
    height: {titlebar_h}px;
    display: flex;
    align-items: center;
    padding: 0 16px;
    background: {bar_bg};
    border-bottom: 1px solid {bar_border};
  }}
  .lights {{
    display: flex;
    align-items: center;
    gap: 8px;
  }}
  .light {{
    width: 12px;
    height: 12px;
    border-radius: 999px;
    box-shadow: inset 0 0 0 0.5px rgba(0, 0, 0, 0.12);
  }}
  .light.red {{ background: #ff5f57; }}
  .light.yellow {{ background: #febc2e; }}
  .light.green {{ background: #28c840; }}
  .title {{
    position: absolute;
    left: 50%;
    transform: translateX(-50%);
    font-size: 12.5px;
    font-weight: 500;
    letter-spacing: 0.01em;
    color: {bar_fg};
    white-space: nowrap;
  }}
  .viewport {{
    width: 1440px;
    height: 900px;
    display: block;
    line-height: 0;
  }}
  .viewport img {{
    width: 1440px;
    height: 900px;
    display: block;
  }}
</style>
</head>
<body>
  <div id="stage">
    <div class="window">
      <div class="titlebar">
        <div class="lights">
          <span class="light red"></span>
          <span class="light yellow"></span>
          <span class="light green"></span>
        </div>
        <div class="title">{title_text}</div>
      </div>
      <div class="viewport">
        <img src="data:image/png;base64,{b64}" alt="" />
      </div>
    </div>
  </div>
</body>
</html>"""


def _frame_and_export_webp(
    browser: Any,
    raw_png: Path,
    out_webp: Path,
    *,
    view: str,
    theme: str,
    quality: int,
    tmp_dir: Path,
) -> tuple[int, int, int]:
    """Wrap a 2x raw screenshot in a macOS studio frame and export resized WebP."""
    import cv2

    framed_png = tmp_dir / f"framed_{view}_{theme}.png"
    ctx = browser.new_context(viewport={"width": 1700, "height": 1200}, device_scale_factor=2)
    try:
        p = ctx.new_page()
        p.set_content(_studio_frame_html(raw_png, view=view, theme=theme), wait_until="load")
        stage = p.locator("#stage")
        stage.wait_for(state="visible", timeout=5000)
        stage.screenshot(path=str(framed_png), animations="disabled")
    finally:
        ctx.close()

    img = cv2.imread(str(framed_png), cv2.IMREAD_COLOR)
    if img is None:
        raise RuntimeError(f"Failed to decode framed screenshot: {framed_png}")

    target_w = VIEW_TARGET_WIDTH.get(view, 1440)
    h, w = img.shape[:2]
    if w > target_w:
        new_h = int(round(h * (target_w / w)))
        img = cv2.resize(img, (target_w, new_h), interpolation=cv2.INTER_AREA)
        h, w = img.shape[:2]

    out_webp.parent.mkdir(parents=True, exist_ok=True)
    ok = cv2.imwrite(str(out_webp), img, [cv2.IMWRITE_WEBP_QUALITY, int(quality)])
    if not ok:
        raise RuntimeError(f"Failed to encode WebP: {out_webp}")
    size_bytes = out_webp.stat().st_size
    return w, h, size_bytes


# ---------------------------------------------------------------------------
# View capture routines
# ---------------------------------------------------------------------------


def _set_theme(page: Any, theme: str) -> None:
    # The app follows the system colours until the user picks one in Settings.
    page.emulate_media(color_scheme="dark" if theme == "dark" else "light")
    page.wait_for_function(
        f"() => document.documentElement.classList.contains('dark') === {'true' if theme == 'dark' else 'false'}",
        timeout=5000,
    )
    page.wait_for_timeout(450)


def _scroll_main_top(page: Any) -> None:
    page.evaluate(
        """() => {
            window.scrollTo(0, 0);
            const main = document.querySelector('main');
            if (main) main.scrollTop = 0;
            document.querySelectorAll('.overflow-y-auto').forEach(el => { el.scrollTop = 0; });
        }"""
    )


def _assert_no_local_paths(page: Any, view: str) -> None:
    """Fail loudly if any local user/system path leaks into rendered UI text."""
    body_text = str(page.evaluate("() => document.body.innerText || ''"))
    for forbidden in ("/Users/", "/home/", "/var/folders/", "/private/var/", "sadou-shots-"):
        if forbidden in body_text:
            raise RuntimeError(f"Privacy leak detected in view '{view}': found '{forbidden}' in rendered text")


def _navigate_to_view(page: Any, view: str) -> None:
    if view == "hero-dashboard":
        page.get_by_role("button", name="工作台").click()
        page.locator('aside[data-connected="true"]').wait_for(state="visible", timeout=10000)
        page.locator("main svg:visible").first.wait_for(state="visible", timeout=10000)
        page.wait_for_timeout(400)
        # Switch trend chart to 分发数 + 按分组 for richer dual-series curves
        dist_btn = page.locator("main").get_by_role("button", name="分发数", exact=True)
        if dist_btn.count() > 0:
            dist_btn.first.click()
            page.wait_for_timeout(200)
        group_btn = page.locator("main").get_by_role("button", name="按分组", exact=True)
        if group_btn.count() > 0:
            group_btn.first.click()
            page.wait_for_timeout(300)
        # Align <main> cleanly to the top of the 继续未完成草稿 card (no sliced card above, full trend chart below)
        page.evaluate(
            """() => {
                const main = document.querySelector('main');
                if (!main) return;
                const title = Array.from(main.querySelectorAll('h1, h2, h3, h4, div')).find(
                    el => el.tagName === 'H3' && (el.textContent || '').includes('继续未完成草稿')
                );
                const card = title ? title.closest('.rounded-xl') : null;
                if (card) {
                    const mainRect = main.getBoundingClientRect();
                    const elRect = card.getBoundingClientRect();
                    main.scrollTop = Math.max(0, main.scrollTop + (elRect.top - mainRect.top) - 20);
                }
            }"""
        )
        page.wait_for_timeout(500)
        return

    if view == "composer":
        # Open the flagship video draft through 草稿箱 so covers, video, metadata, and 5 accounts load reliably
        page.get_by_role("button", name="草稿箱").click()
        page.get_by_text("单条内容同步 21 平台实测").first.wait_for(state="visible", timeout=10000)
        page.wait_for_timeout(300)
        page.locator("main").get_by_role("button", name="继续编辑").first.click()
        page.locator("input[placeholder*='标题']").first.wait_for(state="visible", timeout=10000)
        page.get_by_text("已选 5", exact=False).first.wait_for(state="visible", timeout=10000)
        # Dismiss transient "已载入草稿" notice bar if present
        close_notice = page.locator("main button[aria-label='关闭提示']")
        if close_notice.count() > 0:
            close_notice.first.click()
        _scroll_main_top(page)
        page.wait_for_timeout(800)
        return

    if view == "tasks":
        page.get_by_role("button", name="任务中心").click()
        page.get_by_text("EP24 先导片").first.wait_for(state="visible", timeout=10000)
        list_tab = page.locator("main").get_by_role("button", name="列表", exact=True)
        if list_tab.count() > 0:
            list_tab.first.click()
        _scroll_main_top(page)
        page.wait_for_timeout(600)
        return

    if view == "accounts":
        page.get_by_role("button", name="账号与分组").click()
        page.get_by_text("林间效率局").first.wait_for(state="visible", timeout=10000)
        page.get_by_text("PixelCraft Studio").first.wait_for(state="visible", timeout=10000)
        _scroll_main_top(page)
        page.wait_for_timeout(600)
        return

    if view == "ai-connect":
        page.get_by_role("button", name="设置").click()
        page.locator("main h1", has_text="设置").wait_for(state="visible", timeout=10000)
        page.locator("main").get_by_role("button", name="AI 接入", exact=False).first.click()
        page.get_by_text("把撒豆自动投稿接进你的 AI 助手").first.wait_for(state="visible", timeout=10000)
        page.wait_for_timeout(400)
        # Scroll <main> directly to the MCP Agent Connect card so the prompt + JSON config take center stage
        page.evaluate(
            """() => {
                const main = document.querySelector('main');
                if (!main) return;
                const heading = Array.from(main.querySelectorAll('h3, h2, div')).find(
                    el => (el.textContent || '').trim() === '把撒豆自动投稿接进你的 AI 助手'
                );
                if (heading) {
                    const mainRect = main.getBoundingClientRect();
                    const elRect = heading.getBoundingClientRect();
                    main.scrollTop = Math.max(0, main.scrollTop + (elRect.top - mainRect.top) - 42);
                }
            }"""
        )
        page.wait_for_timeout(500)
        return

    raise ValueError(f"Unknown view: {view}")


# ---------------------------------------------------------------------------
# CLI entrypoint
# ---------------------------------------------------------------------------


def _parse_csv(raw: str, allowed: tuple[str, ...], *, allow_all: bool = False) -> list[str]:
    text = raw.strip().lower()
    if allow_all and text == "all":
        return list(allowed)
    items = [part.strip() for part in text.split(",") if part.strip()]
    if not items:
        raise SystemExit(f"Empty selection; expected subset of: {', '.join(allowed)}")
    unknown = [i for i in items if i not in allowed]
    if unknown:
        raise SystemExit(f"Unknown item(s): {', '.join(unknown)}; allowed: {', '.join(allowed)}")
    # Deduplicate preserving order
    return list(dict.fromkeys(items))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Capture polished Light/Dark README screenshots for 撒豆自动投稿 (Sadou)")
    parser.add_argument("--out-dir", type=Path, default=DEFAULT_OUT_DIR, help="Output directory for WebP screenshots")
    parser.add_argument("--views", type=str, default="all", help=f"Comma-separated views or 'all' ({', '.join(ALL_VIEWS)})")
    parser.add_argument("--themes", type=str, default="light,dark", help="Comma-separated themes (light,dark)")
    parser.add_argument("--webp-quality", type=int, default=88, help="WebP quality (1-100, default 88)")
    parser.add_argument("--keep-raw", action="store_true", help="Keep unframed 2x PNG captures under <out-dir>/raw")
    args = parser.parse_args(argv)

    views = _parse_csv(args.views, ALL_VIEWS, allow_all=True)
    themes = _parse_csv(args.themes, ALL_THEMES)
    out_dir: Path = args.out_dir.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    chrome_exe = _find_chrome()

    console_errors: list[str] = []
    page_errors: list[str] = []
    http_errors: list[str] = []
    exported: list[tuple[str, int, int, int]] = []

    from patchright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory(prefix="sadou-shots-", ignore_cleanup_errors=True) as tmp:
        tmp_root = Path(tmp)
        home_dir = tmp_root / "demo_home"
        media_src_dir = tmp_root / "media_src"
        framed_tmp_dir = tmp_root / "framed"
        raw_dir = (out_dir / "raw") if args.keep_raw else (tmp_root / "raw")
        media_src_dir.mkdir(parents=True, exist_ok=True)
        framed_tmp_dir.mkdir(parents=True, exist_ok=True)
        raw_dir.mkdir(parents=True, exist_ok=True)

        vite_port = _free_port()
        vite_origin = f"http://127.0.0.1:{vite_port}"

        daemon = DemoDaemon(home_dir, dev_origins=(vite_origin,))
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

        try:
            _wait_for_http(vite_origin, timeout=30.0)
            video_file = _generate_demo_video(media_src_dir / "demo_ep24.mp4")

            with sync_playwright() as p:
                browser = p.chromium.launch(
                    executable_path=chrome_exe,
                    headless=True,
                    args=[
                        "--disable-gpu",
                        "--no-sandbox",
                        # Mocked routes make newer Chrome refuse calls to the local daemon.
                        "--disable-features=LocalNetworkAccessChecks",
                    ],
                )
                try:
                    cover_169, cover_34 = _generate_covers(browser, media_src_dir)
                    seeded = seed_demo_data(daemon, home_dir, video_file, cover_169, cover_34)

                    context = browser.new_context(
                        viewport={"width": 1440, "height": 900},
                        device_scale_factor=2,
                        reduced_motion="reduce",
                    )
                    autosave_json = json.dumps(seeded["flagship_draft"], ensure_ascii=False)
                    context.add_init_script(
                        f"""
                        try {{
                            localStorage.setItem('sadou_disclaimer_ack_v1', '1');
                            localStorage.setItem('sau_telemetry_invite_dismissed_v1', '1');
                            localStorage.setItem('sau_ai_connect_guide_dismissed_v1', '1');
                            localStorage.setItem('sau.tasksViewMode', 'list');
                            localStorage.setItem('sadou_composer_autosave_v2', {json.dumps(autosave_json)});
                        }} catch (e) {{}}
                        """
                    )

                    page = context.new_page()
                    page.set_default_timeout(15000)

                    def on_console(msg: Any) -> None:
                        if msg.type == "error":
                            console_errors.append(msg.text)

                    def on_pageerror(err: Any) -> None:
                        page_errors.append(str(err))

                    def on_response(resp: Any) -> None:
                        if resp.status >= 400 and "favicon" not in resp.url:
                            http_errors.append(f"{resp.status} {resp.request.method} {resp.url}")

                    page.on("console", on_console)
                    page.on("pageerror", on_pageerror)
                    page.on("response", on_response)
                    _install_route_mocks(page)

                    page.goto(vite_origin, wait_until="domcontentloaded")
                    page.locator('aside[data-connected="true"]').wait_for(state="visible", timeout=15000)
                    page.wait_for_timeout(800)

                    # Dismiss any initial update dialog if somehow shown
                    if page.get_by_role("dialog").count() > 0:
                        close_btns = page.get_by_role("dialog").get_by_role("button", name="稍后再说")
                        if close_btns.count() > 0:
                            close_btns.first.click()
                            page.wait_for_timeout(200)

                    # 示例数据里有一条在等验证的任务，顶部提醒会挡住每个页面的主角
                    page.add_style_tag(content="[role=status].border-sky-300\\/70 { display: none !important; }")
                    for theme in themes:
                        _set_theme(page, theme)
                        for view in views:
                            _navigate_to_view(page, view)
                            _assert_no_local_paths(page, view)
                            raw_png = raw_dir / f"{view}-{theme}.png"
                            out_webp = out_dir / f"{view}-{theme}.webp"
                            page.screenshot(path=str(raw_png), full_page=False, animations="disabled")
                            w, h, size_bytes = _frame_and_export_webp(
                                browser,
                                raw_png,
                                out_webp,
                                view=view,
                                theme=theme,
                                quality=args.webp_quality,
                                tmp_dir=framed_tmp_dir,
                            )
                            exported.append((out_webp.name, w, h, size_bytes))
                            print(f"Captured {out_webp.name} ({w}x{h}, {size_bytes / 1024:.1f} KB)")

                    context.close()
                finally:
                    browser.close()
        finally:
            vite_proc.terminate()
            try:
                vite_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                vite_proc.kill()
            daemon.stop()

    print("\n=== README Screenshot Summary ===")
    total_kb = 0.0
    for name, w, h, size_bytes in exported:
        kb = size_bytes / 1024.0
        total_kb += kb
        print(f"  {name:<30s} {w:4d}x{h:<4d}  {kb:6.1f} KB")
    print(f"Total: {len(exported)} file(s), {total_kb:.1f} KB -> {out_dir}")

    if console_errors or page_errors or http_errors:
        print("\nErrors detected during capture:", file=sys.stderr)
        if console_errors:
            print(f"  console_errors: {console_errors}", file=sys.stderr)
        if page_errors:
            print(f"  page_errors: {page_errors}", file=sys.stderr)
        if http_errors:
            print(f"  http_errors: {http_errors}", file=sys.stderr)
        return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
