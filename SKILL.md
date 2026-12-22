---
name: sadou
description: Manage multi-platform creator accounts and submit anti-double-post video publishing batches through the local 撒豆自动投稿 (Sadou) daemon using sadou --json CLI or sadou-mcp stdio MCP server.
---

# 撒豆自动投稿 (Sadou) Agent Skill

撒豆自动投稿 (Sadou) provides a single-writer local Python daemon (`127.0.0.1`, Bearer Token in `~/.sadou/daemon.token`, port in `~/.sadou/daemon.json`; automatically falls back to legacy `~/.sau-desktop` if `~/.sadou` does not exist). Both the Desktop GUI, `sadou` CLI, and `sadou-mcp` (`stdio`) server share the exact same SQLite WAL ledger — **never touch `state.db` directly**.

## Safety Rules (Anti-Double-Post)

1. **`unknown` is never auto-retried.** If a job enters `unknown` (process crashed or disconnected after clicking publish), verify on the creator dashboard first, then explicitly call `resolve-unknown` with `success` or `failed`.
2. **Retry only `failed` jobs.** Use `sadou batches retry-failed <batch_id>` or `sau_retry_failed_batch` — it skips `success` and `unknown`.
3. **Prefer `--dry-run` first** when validating a new account or payload before real publishing.
4. **AI declaration is opt-in.** Only pass `--ai-declaration` / `"ai_declaration": true` when the video actually contains AI-generated content.

## CLI Quick Reference (`sadou --json`)

```bash
sadou --json health
sadou --json browsers
sadou --json groups list
sadou --json accounts list
sadou --json accounts create --platform douyin --name "主号"
sadou --json publish --video /path/to/video.mp4 --account acc_xxx --title "标题" --tags "ai,coding" --dry-run
sadou --json batches get bat_xxx
sadou --json jobs logs job_xxx
sadou --json batches retry-failed bat_xxx
sadou --json jobs resolve-unknown job_xxx --resolution failed --note "确认未发布"
```

## Automated Full-Flow Simulation

After changing backend control plane APIs, scheduler state transitions, CLI/MCP, or desktop UI views, run the reusable simulation harness (uses `scripts/sim_runner.py` for deterministic fault injection without hitting external social platforms):

```bash
# Full stack: live daemon + fault injection + CLI/MCP + headless Chrome UI walkthrough (all 8 views)
uv run --directory backend python ../scripts/simulate_e2e.py --mode all --artifacts-dir /tmp/sau-sim-report

# API / state machine / security / CLI / MCP layer only (structured JSON)
uv run --directory backend python ../scripts/simulate_e2e.py --mode api --json

# UI layer only (Vite + headless Chrome + console/page/HTTP error gate)
uv run --directory backend python ../scripts/simulate_e2e.py --mode ui --artifacts-dir /tmp/sau-sim-ui

# In-process CI guard (no loopback sockets required)
uv run --directory backend pytest tests/test_e2e_simulation.py -v
```

## MCP Configuration (`stdio` — Claude Code / Codex / Cursor / Antigravity)

安装包已内置独立 Python 运行时，普通用户**无需安装 `uv` 或系统 Python**。推荐直接在桌面端「设置 → 开发者」一键复制已填入安装包真实绝对路径的配置；若安装器已将 `sadou-mcp` 写入系统目录，也可直接使用：

```json
{
  "mcpServers": {
    "sadou": {
      "command": "sadou-mcp",
      "args": []
    }
  }
}
```

macOS 安装包内置路径示例：

```json
{
  "mcpServers": {
    "sadou": {
      "command": "/Applications/撒豆自动投稿.app/Contents/Resources/embedded-python/bin/python3",
      "args": ["-m", "sadou.mcp_server"]
    }
  }
}
```
