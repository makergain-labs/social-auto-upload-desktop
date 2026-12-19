# SAU Desktop (`social-auto-upload-desktop`)

> **Unofficial Community Edition** — 基于 MIT 开源项目 [`dreammis/social-auto-upload`](https://github.com/dreammis/social-auto-upload) 构建的非官方开源桌面端、CLI 与 MCP Server。
>
> *An unofficial, zero-setup desktop app, CLI & MCP server built on top of `dreammis/social-auto-upload`.*

---

## 为什么做 SAU Desktop？

上游 `social-auto-upload` 是极优秀的多平台自动上传引擎（覆盖抖音、B 站、小红书、视频号、快手、百家号、TikTok、YouTube 等），现已全面转向 CLI-First，原 WebUI 降级为 Legacy。

**SAU Desktop** 的目标是把这套能力变成**创作者双击即用、AI Agent 原生直连**的开源桌面工作台：

- **下载即用（Zero-setup `.dmg`）**
  - 安装包内嵌裁剪后的独立 Python 运行时与锁定版 `social-auto-upload` / `patchright` 依赖，**无需用户安装 Python / `uv` / `git` 或配代理镜像**；
  - 仅复用本机已安装的 Chrome（不打包 300 MB 浏览器），为每个账号分配独立本地 Profile 目录隔离，不触碰日常浏览器；
  - macOS 发布版提供免费 **Apple 公证签名 `.dmg`**，双击拖入 Applications 即可运行。
- **Tauri 极薄壳（<200 行 Rust）+ 全 Python 业务底座**
  - 桌面壳（**Tauri v2**）仅负责窗口、系统托盘与 Python Daemon 启停托管，极大降低开源维护与社区贡献门槛；
  - 全部业务控制面（FastAPI + SQLite 台账 + 防重投状态机 + `sau-desk` CLI + `stdio` MCP Server + 上游 `social-auto-upload` 集成）均使用 **Python** 实现，常驻内存约 **65 MB**、安装包约 **55–85 MB**；
  - 每次实际上传仍在独立短命 `sau_runner.py` 子进程中执行（输出结构化 JSON Lines 事件），单个任务卡死/崩溃互不拖垮，发完即退释放内存。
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
| **v0.1 MVP（macOS）** | 🚧 规划初始化 | 全 Python 控制面 + 内嵌精简 Python + 复用本机 Chrome 独立 Profile；Tauri v2 极薄壳（<200 行 Rust）；账号分组与扫码登录；实时投稿看板与单平台补投；`sau-desk` CLI + `stdio` MCP + `SKILL.md`；Apple 公证签名 `.dmg` |
| **v0.2 效率与智能** | 计划中 | 托盘后台定时排期日历与防风控抖动延时；BYOK AI 智能化（按平台限长改写标题/标签、敏感词预检、320px 封面体检、高点击大字封面生成）；Windows 安装包 |
| **v0.3+ 生态扩展** | 计划中 | 可插拔 `EngineAdapter`（逐步为 B 站 / YouTube 等支持官方/纯 HTTP API 的平台引入零浏览器原生适配器）；官方开放数据复盘；飞书 / 企微 / Telegram 通知 |

详细技术方案、状态机、JSONL 执行器协议与五阶段开发指南见 **[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)**。

---

## 开源与致谢

- 本项目代码采用 **[MIT License](LICENSE)** 开源，本地核心功能（多平台发布、账号分组、扫码、看板、定时队列、CLI/MCP/Agent、BYOK AI、Apple 公证 `.dmg`）永久免费，不设账号数或条数限制。
- 感谢 [`dreammis/social-auto-upload`](https://github.com/dreammis/social-auto-upload)（MIT）及上游贡献者提供的多平台浏览器自动化适配器与社区经验。
- 免责声明：本工具仅用于创作者管理自有账号的效率辅助，使用前请自行遵守各平台服务条款与当地法规。

*Built by [MakerGain Labs](https://github.com/makergain-labs).*
