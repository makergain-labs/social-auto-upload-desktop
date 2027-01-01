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

5. **The user clicks publish.** By default (`commit_mode: "manual"`) the app opens a browser window, fills everything in and waits (`waiting_human`). Tell the user to check it and click publish there. Only pass `--auto-publish` / `"commit_mode": "auto"` when the user asked for it: some platforms forbid automatic publishing and may limit the account. Automatic posts run in a Chrome window kept behind the user's other windows; it comes to the front only when the platform asks for a check, so tell the user to finish the check there.
6. **Ask before going over the suggested frequency.** If a submit is refused because of posting frequency, ask the user first, then repeat with `--confirm-over-limit` / `"confirm_over_limit": true`.
7. **A video that breaks a platform's length or size limit is refused.** `--confirm-over-limit` does not override this. Use another video or drop those accounts. Only Dayu and Zhihu limits are checked so far.

## CLI Quick Reference (`sadou --json`)

```bash
sadou --json health
sadou --json browsers
sadou --json groups list
sadou --json accounts list
sadou --json accounts create --platform douyin --name "主号"

# 先用 plan 校验分组账号和多比例封面（不创建任务）
sadou --json plan --video /path/to/video.mp4 --group "明哥秀" --cover-dir /path/to/covers --title "标题" --desc "简介" --tags "搞笑,短视频" --ai-declaration

# 正式提交（也支持重复传 --cover-ratio KEY=PATH 覆盖单个比例或平台封面，如 16:9=/a.jpg 或 douyin=/b.jpg）
sadou --json publish --video /path/to/video.mp4 --group "明哥秀" --cover-dir /path/to/covers --title "标题" --desc "简介" --tags "搞笑,短视频" --ai-declaration
sadou --json publish --video /path/to/video.mp4 --account acc_xxx --cover-ratio 16:9=/a.jpg --cover-ratio 3:4=/b.jpg --title "标题" --dry-run

# 默认只填好内容，由用户在打开的窗口里点发布。用户明确要求软件自己点时才加 --auto-publish
sadou --json publish --video /path/to/video.mp4 --account acc_xxx --title "标题" --auto-publish
# B 站转载：写明出处
sadou --json publish --video /path/to/video.mp4 --account acc_bili --title "标题" --repost-source "原作者主页或链接"

sadou --json batches get bat_xxx
sadou --json jobs logs job_xxx
sadou --json batches retry-failed bat_xxx
sadou --json jobs resolve-unknown job_xxx --resolution failed --note "确认未发布"
```

## MCP Publish Quick Reference (`sau_plan_publish` / `sau_publish_video`)

`sau_plan_publish` 与 `sau_publish_video` 均支持直接传 `group`（分组名或 ID，自动遵守 `excluded_platforms` 与 `default_tags`，但不会自动开启 `ai_declaration`）以及 `cover_dir`（自动识别目录内 `16x9` / `4x3` / `3x4` / `1x1` / `9x16` 命名封面）或 `cover_map`（显式指定多比例/平台封面，优先级高于 `cover_dir`）：

```json
{
  "video_path": "/path/to/video.mp4",
  "group": "明哥秀",
  "cover_dir": "/path/to/covers",
  "title": "标题",
  "description": "简介",
  "tags": ["搞笑", "短视频"],
  "ai_declaration": true
}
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
      "command": "/Applications/Sadou.app/Contents/Resources/embedded-python/bin/python3",
      "args": ["-m", "sadou.mcp_server"]
    }
  }
}
```
