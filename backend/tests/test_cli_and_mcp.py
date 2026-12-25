from __future__ import annotations

import ast
import json
import subprocess
import sys
from pathlib import Path

from sadou.client import DaemonClient
from sadou.mcp_server import handle_rpc_message

SRC_DIR = Path(__file__).resolve().parents[1] / "src" / "sadou"


def test_cli_mcp_client_never_import_sqlite_or_db() -> None:
    for filename in ("client.py", "cli.py", "mcp_server.py"):
        source = (SRC_DIR / filename).read_text(encoding="utf-8")
        tree = ast.parse(source, filename=filename)
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert "sqlite" not in alias.name
                    assert alias.name != "sadou.db"
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                assert "sqlite" not in mod
                assert mod != "sadou.db"


def test_mcp_rpc_protocol_initialize_and_tools_list(tmp_path: Path) -> None:
    client = DaemonClient(home_dir=tmp_path / "unused-home")
    init_resp = handle_rpc_message(client, {"jsonrpc": "2.0", "id": 1, "method": "initialize"})
    assert init_resp is not None
    assert init_resp["result"]["serverInfo"]["name"] == "sadou"

    notif_resp = handle_rpc_message(
        client, {"jsonrpc": "2.0", "method": "notifications/initialized"}
    )
    assert notif_resp is None

    list_resp = handle_rpc_message(client, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
    assert list_resp is not None
    tool_names = {t["name"] for t in list_resp["result"]["tools"]}
    assert {
        "sau_health",
        "sau_detect_browsers",
        "sau_create_account",
        "sau_publish_video",
        "sau_retry_failed_batch",
        "sau_resolve_unknown_job",
    }.issubset(tool_names)


def test_cli_help_and_mcp_stdio_subprocess_handshake(tmp_path: Path) -> None:
    help_proc = subprocess.run(
        [sys.executable, "-m", "sadou.cli", "--help"],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    assert "sadou" in help_proc.stdout
    assert "publish" in help_proc.stdout

    requests = "\n".join(
        [
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
            json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
        ]
    ) + "\n"
    mcp_proc = subprocess.run(
        [sys.executable, "-m", "sadou.mcp_server", "--home", str(tmp_path / "mcp")],
        input=requests,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    lines = [json.loads(line) for line in mcp_proc.stdout.strip().splitlines()]
    assert len(lines) == 2
    assert lines[0]["id"] == 1
    assert lines[1]["id"] == 2
    assert len(lines[1]["result"]["tools"]) >= 10


def test_build_cover_map_and_discover_covers_from_dir(tmp_path: Path) -> None:
    import pytest
    from sadou.client import DaemonClientError, build_cover_map, discover_covers_from_dir

    covers_dir = tmp_path / "covers"
    covers_dir.mkdir()
    c169 = covers_dir / "16x9.jpg"
    c43 = covers_dir / "cover_4-3.png"
    c34 = covers_dir / "3x4.jpg"
    c916 = covers_dir / "9x16.webp"
    c11 = covers_dir / "square_1_1.jpeg"
    ignored = covers_dir / "notes.txt"
    for p in (c169, c43, c34, c916, c11, ignored):
        p.write_bytes(b"data")
    override_169 = tmp_path / "override_wide.jpg"
    override_169.write_bytes(b"override")
    default_cover = tmp_path / "default.png"
    default_cover.write_bytes(b"default")

    discovered = discover_covers_from_dir(covers_dir)
    assert discovered == {
        "16:9": str(c169.resolve()),
        "1:1": str(c11.resolve()),
        "3:4": str(c34.resolve()),
        "4:3": str(c43.resolve()),
        "9:16": str(c916.resolve()),
    }

    merged = build_cover_map(
        cover=str(default_cover),
        cover_dir=covers_dir,
        cover_map={"landscape_16_9": str(override_169)},
        cover_ratios=[f"Douyin={c34}"],
    )
    assert merged["16:9"] == str(override_169.resolve())
    assert merged["default"] == str(default_cover.resolve())
    assert merged["douyin"] == str(c34.resolve())
    assert merged["4:3"] == str(c43.resolve())

    with pytest.raises(DaemonClientError):
        build_cover_map(cover_ratios=["bad_format_no_equals"])
    with pytest.raises(DaemonClientError):
        build_cover_map(cover_map={"16:9": str(tmp_path / "missing.jpg")})
    with pytest.raises(DaemonClientError):
        discover_covers_from_dir(tmp_path / "no_such_dir")


def test_cli_plan_and_publish_with_group_and_multiratio_covers(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    from sadou import cli

    video = tmp_path / "demo.mp4"
    video.write_bytes(b"video")
    covers_dir = tmp_path / "covers"
    covers_dir.mkdir()
    c169 = covers_dir / "16x9.jpg"
    c34 = covers_dir / "3x4.jpg"
    c43 = covers_dir / "4x3.jpg"
    for p in (c169, c34, c43):
        p.write_bytes(b"img")

    monkeypatch.setattr(
        DaemonClient,
        "list_groups",
        lambda _self: [
            {
                "id": "grp_1",
                "name": "明哥秀",
                "default_tags": ["搞笑", "短视频"],
                "excluded_platforms": ["x"],
                "account_ids": ["acc_dy", "acc_ks", "acc_x"],
            }
        ],
    )
    monkeypatch.setattr(
        DaemonClient,
        "list_accounts",
        lambda _self: [
            {"id": "acc_dy", "platform": "douyin"},
            {"id": "acc_ks", "platform": "kuaishou"},
            {"id": "acc_x", "platform": "x"},
        ],
    )

    recorded: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        DaemonClient,
        "validate_batch",
        lambda _self, body: (recorded.append(("plan", body)), {"ok": True})[1],
    )
    monkeypatch.setattr(
        DaemonClient,
        "create_batch",
        lambda _self, body: (recorded.append(("publish", body)), {"id": "bat_1"})[1],
    )

    cli.main(
        [
            "--json",
            "plan",
            "--video",
            str(video),
            "--group",
            "明哥秀",
            "--cover-dir",
            str(covers_dir),
            "--cover-ratio",
            f"douyin={c34}",
            "--title",
            "测试标题",
            "--ai-declaration",
        ]
    )
    cli.main(
        [
            "--json",
            "publish",
            "--video",
            str(video),
            "--group",
            "明哥秀",
            "--cover-dir",
            str(covers_dir),
            "--title",
            "测试标题",
            "--dry-run",
        ]
    )
    capsys.readouterr()

    assert recorded[0][0] == "plan"
    plan_body = recorded[0][1]
    assert plan_body["account_ids"] == ["acc_dy", "acc_ks"]
    assert plan_body["tags"] == ["搞笑", "短视频"]
    assert plan_body["ai_declaration"] is True
    assert plan_body["cover_map"] == {
        "16:9": str(c169.resolve()),
        "3:4": str(c34.resolve()),
        "4:3": str(c43.resolve()),
        "douyin": str(c34.resolve()),
    }

    assert recorded[1][0] == "publish"
    pub_body = recorded[1][1]
    assert [j["account_id"] for j in pub_body["jobs"]] == ["acc_dy", "acc_ks"]
    assert pub_body["ai_declaration"] is False  # never auto-enabled from group
    assert pub_body["cover_map"] == {
        "16:9": str(c169.resolve()),
        "3:4": str(c34.resolve()),
        "4:3": str(c43.resolve()),
    }


def test_mcp_plan_and_publish_accept_group_and_covers(tmp_path: Path, monkeypatch) -> None:
    video = tmp_path / "demo.mp4"
    video.write_bytes(b"video")
    covers_dir = tmp_path / "covers"
    covers_dir.mkdir()
    c169 = covers_dir / "16x9.jpg"
    c43 = covers_dir / "4x3.jpg"
    c169.write_bytes(b"169")
    c43.write_bytes(b"43")
    custom_tt = tmp_path / "tiktok.png"
    custom_tt.write_bytes(b"tt")

    client = DaemonClient(home_dir=tmp_path / "unused-home")
    monkeypatch.setattr(
        client,
        "list_groups",
        lambda: [
            {
                "id": "grp_mg",
                "name": "明哥秀",
                "default_tags": ["明哥秀"],
                "excluded_platforms": [],
                "account_ids": ["acc_1", "acc_2"],
            }
        ],
    )
    monkeypatch.setattr(
        client,
        "list_accounts",
        lambda: [
            {"id": "acc_1", "platform": "douyin"},
            {"id": "acc_2", "platform": "tiktok"},
        ],
    )
    captured: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        client,
        "validate_batch",
        lambda body: (captured.append(("plan", body)), {"ok": True})[1],
    )
    monkeypatch.setattr(
        client,
        "create_batch",
        lambda body: (captured.append(("publish", body)), {"id": "bat_mcp"})[1],
    )

    plan_resp = handle_rpc_message(
        client,
        {
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {
                "name": "sau_plan_publish",
                "arguments": {
                    "video_path": str(video),
                    "group": "明哥秀",
                    "cover_dir": str(covers_dir),
                    "cover_map": {"tiktok": str(custom_tt)},
                    "title": "MCP 测试",
                    "ai_declaration": True,
                },
            },
        },
    )
    assert plan_resp is not None and plan_resp["result"]["isError"] is False

    pub_resp = handle_rpc_message(
        client,
        {
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {
                "name": "sau_publish_video",
                "arguments": {
                    "video_path": str(video),
                    "group": "明哥秀",
                    "cover_dir": str(covers_dir),
                    "cover_map": {"tiktok": str(custom_tt)},
                    "title": "MCP 测试",
                    "dry_run": True,
                },
            },
        },
    )
    assert pub_resp is not None and pub_resp["result"]["isError"] is False

    assert captured[0][1]["account_ids"] == ["acc_1", "acc_2"]
    assert captured[0][1]["tags"] == ["明哥秀"]
    assert captured[0][1]["cover_map"] == {
        "16:9": str(c169.resolve()),
        "4:3": str(c43.resolve()),
        "tiktok": str(custom_tt.resolve()),
    }
    assert [j["account_id"] for j in captured[1][1]["jobs"]] == ["acc_1", "acc_2"]
    assert captured[1][1]["cover_map"] == captured[0][1]["cover_map"]
    assert captured[1][1]["ai_declaration"] is False
