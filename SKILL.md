---
name: sau-desktop
description: Manage multi-platform creator accounts and submit anti-double-post video publishing batches through the local 撒豆自动投稿 (Sadou) daemon using sau-desk --json CLI or sau-mcp stdio MCP server.
---

# 撒豆自动投稿 (Sadou) Agent Skill

撒豆自动投稿 (Sadou) provides a single-writer local Python daemon (`127.0.0.1`, Bearer Token in `~/.sau-desktop/daemon.token`, port in `~/.sau-desktop/daemon.json`). Both the Desktop GUI, `sau-desk` CLI, and `sau-mcp` (`stdio`) server share the exact same SQLite WAL ledger — **never touch `state.db` directly**.

## Safety Rules (Anti-Double-Post)

1. **`unknown` is never auto-retried.** If a job enters `unknown` (process crashed or disconnected after clicking publish), verify on the creator dashboard first, then explicitly call `resolve-unknown` with `success` or `failed`.
2. **Retry only `failed` jobs.** Use `sau-desk batches retry-failed <batch_id>` or `sau_retry_failed_batch` — it skips `success` and `unknown`.
3. **Prefer `--dry-run` first** when validating a new account or payload before real publishing.
4. **AI declaration is opt-in.** Only pass `--ai-declaration` / `"ai_declaration": true` when the video actually contains AI-generated content.

## CLI Quick Reference (`sau-desk --json`)

```bash
sau-desk --json health
sau-desk --json browsers
sau-desk --json groups list
sau-desk --json accounts list
sau-desk --json accounts create --platform douyin --name "主号"
sau-desk --json publish --video /path/to/video.mp4 --account acc_xxx --title "标题" --tags "ai,coding" --dry-run
sau-desk --json batches get bat_xxx
sau-desk --json jobs logs job_xxx
sau-desk --json batches retry-failed bat_xxx
sau-desk --json jobs resolve-unknown job_xxx --resolution failed --note "确认未发布"
```

## MCP Configuration (`stdio` — Claude Code / Codex / Cursor / Antigravity)

```json
{
  "mcpServers": {
    "sau-desktop": {
      "command": "sau-mcp",
      "args": []
    }
  }
}
```

If using the repository dev environment before installing the desktop app:

```json
{
  "mcpServers": {
    "sau-desktop": {
      "command": "uv",
      "args": ["run", "--directory", "/path/to/social-auto-upload-desktop/backend", "sau-mcp"]
    }
  }
}
```
