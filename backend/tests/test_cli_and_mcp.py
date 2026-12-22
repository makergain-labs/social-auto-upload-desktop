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
