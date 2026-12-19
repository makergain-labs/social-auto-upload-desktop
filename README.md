# SAU Desktop (`social-auto-upload-desktop`)

> **Unofficial Community Edition** — 基于 MIT 开源项目 [`dreammis/social-auto-upload`](https://github.com/dreammis/social-auto-upload) 构建的非官方开源桌面端、CLI 与 MCP Server。
>
> *An unofficial, zero-setup desktop app, CLI & MCP server built on top of `dreammis/social-auto-upload`.*

---

## 为什么做 SAU Desktop？

上游 `social-auto-upload` 是极优秀的多平台自动上传引擎（覆盖抖音、B 站、小红书、视频号、快手、百家号、TikTok、YouTube 等），现已全面转向 CLI-First，原 WebUI 降级为 Legacy。

**SAU Desktop** 的目标是把这套能力变成**创作者双击即用、AI Agent 原生直连**的开源桌面工作台：

- **下载即用（Zero-setup）**
  - 安装包内嵌裁剪后的独立 Python 运行时与锁定版依赖，**无需用户安装 Python / `uv` / `git` 或配代理镜像**；
  - 仅复用本机已安装的 Chrome（兼容 Edge / Brave，不打包 300 MB 浏览器），为每个账号分配独立本地 `0700` Profile 目录隔离；
  - 提供 **Universal macOS（Intel `x86_64` + Apple Silicon `arm64`，macOS 11.0+）** 单一通用 `.pkg` / `.dmg` 与 **Windows x64（Inno Setup 6）** `.exe` 打包流水线。
- **Tauri v2 极薄壳（<200 行 Rust）+ 全 Python 业务底座 + MakerGain shadcn/ui**
  - 桌面壳（**Tauri v2**）仅负责窗口、系统托盘、Python Daemon 托管与 Keychain 轻量桥接（Rust 源码严格 **<200 行**）；
  - 前端采用与 **MakerGain.com 同风格的 Neutral OKLCH shadcn/ui + Geist 字体 + Framer Motion 动效**，支持浅色/深色主题与 SSE 实时看板；
  - 全部业务控制面（FastAPI + SQLite WAL + 防重投状态机 + 调度器 + `sau-desk` CLI + `stdio` MCP Server）均使用 **Python** 实现；
  - 每次上传在独立短命 `sau_runner.py` 子进程中执行（输出结构化 JSON Lines 事件），单个任务崩溃/卡死互不拖垮主服务。
- **UI + CLI + MCP + Skill 100% 状态同源**
  - 支持 Claude Code / Codex / Antigravity / Cursor 通过 `stdio` MCP 或 `sau-desk --json` CLI 发起投稿；
  - Agent 干活时，桌面看板实时跳动进度、流式日志、回执链接与人工接力提示。
- **防重投安全状态机 & Cookie 零上云**
  - 登录态与浏览器 Profile 严格保存在本机 `0700` 目录，绝不上传任何第三方服务器；
  - 显式区分 `waiting_human`（扫码/滑块人工接力）与 `unknown`（点击发布后断连/超时，**永不自动盲目重投**），支持单平台失败一键补投。

---

## 路线图（Roadmap）

| 阶段 | 状态 | 核心范围 |
| --- | --- | --- |
| **v0.1 Stage 1：纯 Python 控制面底座** | ✅ 已完成 | FastAPI + SQLite WAL 单写者 + 防重投状态机 + `0600` Token / `Host` / `Origin` 鉴权 + Chrome/Edge/Brave 探测与 `0700` Profile |
| **v0.1 Stage 2：Python 执行器与调度器** | ✅ 已完成 | `sau_runner.py` JSONL 协议、`EngineAdapter`、`JobScheduler`（同平台串行 / `commit_point` 防重投）、SSE 实时事件流、脱敏诊断包、`engine-manifest.json` |
| **v0.1 Stage 3：Tauri v2 极薄壳 + shadcn/ui** | ✅ 已完成 | <200 行 Rust 壳（托盘/Daemon 托管/Keychain IPC）+ MakerGain 风格 shadcn/ui React 19 前端（Framer Motion 动效、浅深色、看板/投稿/账号/日志抽屉） |
| **v0.1 Stage 4：Agent 一等公民接口** | ✅ 已完成 | `sau-desk --json` CLI + `sau-mcp` (`stdio`) MCP Server（Daemon 未开则自启、绝不直写 SQLite）+ [`SKILL.md`](SKILL.md) |
| **v0.1 Stage 5：全架构 macOS & Windows 打包** | ✅ 已完成 | 裁剪嵌入式 Python 脚本 + Universal macOS（`arm64` + `x86_64`，macOS 11.0+，防 PackageKit Relocation 双 ZIP 通用 PKG + 递归 `codesign` + `notarytool`）+ Windows x64（Inno Setup 6）+ GitHub Actions CI/CD |
| **v0.2 效率与智能** | 计划中 | 托盘后台定时排期日历、BYOK AI 改写标题/标签/封面体检 |
| **v0.3+ 生态扩展** | 计划中 | `NativeApiAdapter`（B 站 / YouTube 官方 API）、数据复盘与通知 |

---

## 本地数据、日志位置与保留策略

所有运行态数据均保存在本机 `~/.sau-desktop/`（可通过环境变量 `SAU_DESKTOP_HOME` 覆盖）：

| 路径 | 权限 | 内容与保留策略 |
| --- | --- | --- |
| `~/.sau-desktop/state.db`（及 `-wal` / `-shm`） | `0600`/`0700` 目录 | SQLite WAL 唯一台账（账号、分组、批次、任务状态、回执、通知配置） |
| `~/.sau-desktop/profiles/<account_id>/` | `0700` | 各账号隔离浏览器 Profile 与 `storage_state.json`（Cookie 零上云） |
| `~/.sau-desktop/logs/daemon-YYYY-MM-DD.log` | `0700` 目录 / `0600` 文件 | 每日滚动运行日志，**启动时与每 6 小时自动清理 7 天前日志**（含 `job_logs` 表中 7 天前记录；投稿任务台账本身永久保留） |
| `~/.sau-desktop/daemon.token` & `daemon.json` | `0600` | 本地随机 32 字节 Bearer Token 与动态端口 |

支持在桌面端「Agent 与设置 → 本地数据与日志中心」或通过 CLI 一键导出脱敏日志包（自动剔除 Token、Cookie、代理密码与本机用户路径）：

```bash
uv run --directory backend sau-desk --json storage
uv run --directory backend sau-desk --json logs export --output ./sau-logs.zip
uv run --directory backend sau-desk --json logs prune --days 7
```

---

## 快速开发与验证

```bash
# 1. 后端测试与端到端冒烟
uv sync --directory backend
uv run --directory backend pytest -v
uv run --directory backend python ../packaging/smoke_test_bundle.py

# 2. 启动桌面前端 (MakerGain shadcn/ui)
npm install --prefix desktop
npm run --prefix desktop build

# 3. CLI / MCP 接入（详情见 SKILL.md）
uv run --directory backend sau-desk --json health
uv run --directory backend sau-mcp

# 4. 打包脚本
# macOS Universal (arm64 + x86_64, macOS 11.0+)
bash packaging/macos/build_native_app.sh --arch arm64 --version 0.1.0 --create-dmg
bash packaging/macos/build_native_app.sh --arch x86_64 --version 0.1.0 --create-dmg
bash packaging/macos/package-universal-release.sh --version 0.1.0 \
  --arm64-zip packaging/macos/dist/arm64/mac-app-arm64.zip \
  --intel-zip packaging/macos/dist/x86_64/mac-app-x86_64.zip

# Windows x64 (Inno Setup 6)
pwsh -ExecutionPolicy Bypass -File packaging/windows/build.ps1 -Version 0.1.0
```

详细架构设计与安全边界见 **[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)**。

---

## 开源与致谢

- 本项目代码采用 **[MIT License](LICENSE)** 开源。
- 感谢 [`dreammis/social-auto-upload`](https://github.com/dreammis/social-auto-upload)（MIT）及上游贡献者。
- 打包脚本结构参考自 `Awesome-short-video-maker` 的双架构通用 macOS PKG 与 Inno Setup Windows 发布流程。

*Built by [MakerGain Labs](https://github.com/makergain-labs).*
