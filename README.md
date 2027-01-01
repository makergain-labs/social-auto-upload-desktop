<div align="center">

<img src="desktop/src/assets/brand-logo.png" width="64" alt="撒豆自动投稿 Sadou Logo" />

# 撒豆自动投稿 · Sadou

**`social-auto-upload-desktop`** — 开源免费的 23 平台批量投稿软件桌面版、CLI 与 MCP Server

[![Website](https://img.shields.io/badge/Website-sadou.makergain.com-10B981)](https://sadou.makergain.com)
![Status: Alpha 预览版](https://img.shields.io/badge/Status-Alpha%20%E9%A2%84%E8%A7%88%E7%89%88-F59E0B)
[![GitHub Releases](https://img.shields.io/github/v/release/makergain-labs/social-auto-upload-desktop?label=Release&color=111827)](https://github.com/makergain-labs/social-auto-upload-desktop/releases)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
![macOS Universal](https://img.shields.io/badge/macOS-14%2B%20Universal%20(.pkg)-000000?logo=apple)
![Windows x64](https://img.shields.io/badge/Windows-x64%20(.exe)-0078D4?logo=windows)
![CLI & MCP Ready](https://img.shields.io/badge/AI%20Agent-CLI%20%26%20MCP%20Ready-10B981)

[English](README.en.md) · [官方网站](https://sadou.makergain.com) · [安装教程](https://sadou.makergain.com/install/) · [批量投稿对比](https://sadou.makergain.com/batch-publish/) · [MCP 指南](https://sadou.makergain.com/mcp/) · [下载安装](#安装与快速开始) · [界面预览](#界面预览) · [支持平台](#支持平台) · [建议与反馈](https://github.com/makergain-labs/social-auto-upload-desktop/issues)

<br />

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/hero-dashboard-dark.webp" />
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/hero-dashboard-light.webp" />
  <img src="docs/assets/screenshots/hero-dashboard-light.webp" width="100%" alt="撒豆自动投稿桌面工作台预览" />
</picture>

</div>

> **Unofficial Community Edition** — 基于 MIT 开源项目 [`dreammis/social-auto-upload`](https://github.com/dreammis/social-auto-upload) 构建的非官方开源桌面端、CLI 与 MCP Server。
>
> *An unofficial, zero-setup desktop app, CLI & MCP server built on top of `dreammis/social-auto-upload`.*

> [!NOTE]
> **关于「撒豆自动投稿（Sadou）」**
> 产品中文名为 **撒豆自动投稿**，英文名为 **Sadou**，取意“撒豆成兵”，也呼应 `social-auto-upload` 的桌面端形态——把一条内容一次分发到多个平台的繁琐流程，变成像“撒豆”一样轻松可控的本地工作流。
>
> **当前版本状态：Alpha（早期预览版）**
> 本项目目前处于 **Alpha 预览版**阶段，仍在快速迭代中，界面交互、功能细节与各平台适配可能会持续调整；首次上手建议先用「先演练」模式体验。**非常欢迎大家下载试用，并随时通过 [GitHub Issues](https://github.com/makergain-labs/social-auto-upload-desktop/issues) 提交使用体验、功能建议或平台适配问题反馈！**

---

## 界面预览

<table>
  <tr>
    <td width="50%" align="center">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/composer-dark.webp" />
        <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/composer-light.webp" />
        <img src="docs/assets/screenshots/composer-light.webp" width="100%" alt="新建投稿界面" />
      </picture>
      <br />
      <sub><b>新建投稿</b> · 多形态发片与多比例封面识别</sub>
    </td>
    <td width="50%" align="center">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/tasks-dark.webp" />
        <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/tasks-light.webp" />
        <img src="docs/assets/screenshots/tasks-light.webp" width="100%" alt="任务中心界面" />
      </picture>
      <br />
      <sub><b>任务中心</b> · 发布台账与防重投状态机</sub>
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/accounts-dark.webp" />
        <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/accounts-light.webp" />
        <img src="docs/assets/screenshots/accounts-light.webp" width="100%" alt="账号与分组界面" />
      </picture>
      <br />
      <sub><b>账号与分组</b> · 23 平台独立隔离管理</sub>
    </td>
    <td width="50%" align="center">
      <picture>
        <source media="(prefers-color-scheme: dark)" srcset="docs/assets/screenshots/ai-connect-dark.webp" />
        <source media="(prefers-color-scheme: light)" srcset="docs/assets/screenshots/ai-connect-light.webp" />
        <img src="docs/assets/screenshots/ai-connect-light.webp" width="100%" alt="AI Agent 接入界面" />
      </picture>
      <br />
      <sub><b>AI Agent 接入</b> · 一键配置 MCP 与 CLI</sub>
    </td>
  </tr>
</table>

> *界面截图自动跟随 GitHub 浅色 / 深色主题切换，均由 [`scripts/capture_readme_screenshots.py`](scripts/capture_readme_screenshots.py) 使用隔离演示数据自动生成。*

---

## 核心特性

- **双击即用，零环境配置**
  安装包内嵌裁剪后的独立 Python 运行时与锁定依赖，无需安装 Python / `uv` / `git`；直接复用本机已安装的 Chrome / Edge / Brave（不打包 300 MB 浏览器），为每个账号分配独立的本地隔离空间。
- **一站式多形态发片工作台**
  完整提供「工作台、新建投稿、批量投稿、草稿箱、任务中心、账号与分组、设置」流程；支持 **视频、图文、文章、音频** 四种内容形态、多分组与多账号管理、发布模板、素材拖拽自动识别封面比例与 SHA-256，以及北京时间定时排期。
- **防重投安全状态机**
  同平台任务串行执行；显式区分 `waiting_human`（扫码 / 滑块人工接力）与 `unknown`（点击发布后断连或超时，**永不自动盲目重投**），支持先演练、单平台失败一键补投与人工确认结果。
- **默认手动发布：软件填好，你点发布**
  软件打开平台自己的发布页，慢慢填好视频、文案和封面。全部账号都填好后只提醒你一次，你看一遍再点发布，点完一个，下一个窗口自动到前面。定时投稿也一样：在支持平台定时的平台上点完就可以关电脑。想更省时间，可以切到「自动发布」，由软件自己点；有的平台不允许这样做，账号被限制的风险更高。微信公众号只能手动发布。
- **尽量降低账号风险，但不保证**
  使用你本机的真实浏览器和平台自带的发布页面，优先用平台自己的定时功能。短信验证码和安全验证都由你自己完成。发得太密时会先问你；平台提示「太频繁」或账号受限时，这个账号后面的投稿会先停下。这些做法能降低风险，**但不保证账号不被限制**。
- **Cookie 零上云 & 多渠道提醒**
  账号登录态、浏览器 Profile、台账与日志全部保存在你自己的电脑本地；发布成功、失败或要你验证时弹出系统通知，或添加多个免密群机器人 / Webhook（自动识别飞书、企业微信、钉钉、Discord、Slack、Bark、Server酱及通用 Webhook）。
- **23 平台实时状态页 & 透明匿名共建**
  公开状态页 [`sadou-status.makergain.com`](https://sadou-status.makergain.com)（源码见 [`telemetry-worker/`](telemetry-worker/)）提供近 24h / 7d / 30d 社区平台健康度与版本×平台成功率。桌面端**默认仅只读拉取状态灯**，**匿名贡献投稿结果、风控情况与脱敏崩溃摘要默认关闭（严格 Opt-in）**，设置页可实时预览实际发送的 JSON 原文。
- **AI 辅助 & Agent 原生直连**
  内置 BYOK AI 供应商配置；提供 `sadou --json` CLI 与 `sadou-mcp`（`stdio`）MCP Server，与桌面端 100% 状态同源——Claude Code / Codex / Cursor / Antigravity 发起投稿时，桌面界面实时同步进度与日志。
- **安全静默更新**
  支持 Stable / Beta 更新通道、SHA-256 与 Ed25519 签名校验；当前存在进行中的投稿任务时自动延后安装，避免打断发片。

---

## 支持平台

已收录并接入 **23 个国内外主流平台**（国内 16 个、海外 7 个）：

### 国内平台（16 个）

| 平台 | 支持形态 | 当前状态 |
| --- | --- | --- |
| 抖音 | 视频 / 图文 | ✅ 已支持 |
| 视频号 | 视频 | ✅ 已支持 |
| B 站 | 视频 | ✅ 已支持 |
| 快手 | 视频 / 图文 | ✅ 已支持 |
| 百家号 | 视频 | ✅ 已支持 |
| 今日头条 | 视频 / 图文 / 文章 | ✅ 已支持（含视频 16:9 封面与定时排期） |
| 微信公众号 | 文章 | ✅ 已支持 |
| 微博 | 视频 | ✅ 已支持 |
| 大鱼号 | 视频 / 文章 | ✅ 已支持 |
| 知乎 | 视频 / 文章 | ✅ 已支持 |
| 支付宝生活号 | 视频 | ✅ 已支持 |
| 虎扑 | 视频 | ✅ 已支持 |
| 雪球 | 文章 | ✅ 已支持 |
| 爱奇艺 | 视频 | ✅ 已支持 |
| 小宇宙 | 音频 | ✅ 已支持 |
| 小红书 | 视频 / 图文 | ⛔ 暂不支持自动投稿（为保护账号，软件、CLI 与 MCP 均不可用） |

### 海外平台（7 个）

| 平台 | 支持形态 | 当前状态 |
| --- | --- | --- |
| YouTube | 视频 | ✅ 已支持 |
| TikTok | 视频 / 图文 | ✅ 已支持（TikTok Studio，含封面与定时排期） |
| Instagram | 视频 / 图文 | ✅ 已支持 |
| Facebook 个人 | 视频 / 图文 | ✅ 已支持 |
| Facebook 专页 | 视频 / 图文 | ✅ 已支持 |
| Threads | 视频 / 图文 | ✅ 已支持 |
| X / Twitter | 视频 / 图文 | ✅ 已支持（X API v2 + OAuth 2.0 PKCE 一键授权与自动续期，无需浏览器 Cookie） |

> 各平台字段上限、排期规则与引擎状态以 [`engine-manifest.json`](engine-manifest.json) 和应用内 **「设置 → 开发者与 AI 接入」** 为准。

---

## 安装与快速开始

> 完整图文安装与免部署对比教程请访问官网：**[sadou.makergain.com/install/](https://sadou.makergain.com/install/)**

### 环境要求

- 本机已安装 **Chrome**（兼容 Edge / Brave）
- **macOS 14.0+**（Apple Silicon 与 2018+ Intel 通用）或 **Windows 10/11 x64**

### 下载安装包

前往 **[GitHub Releases](https://github.com/makergain-labs/social-auto-upload-desktop/releases)** 下载对应系统安装包：

- **macOS**：下载单一通用安装包 **`Sadou-mac-<版本>.pkg`**（自动识别 Apple Silicon / Intel 芯片并安装对应原生版本，同时自动配置 `sadou` 与 `sadou-mcp` 命令，并保留 `sau-desk`/`sau-mcp` 兼容别名；覆盖升级会保留 `~/.sadou` 或旧版 `~/.sau-desktop` 中的本地数据）。
- **Windows**：下载 x64 安装包 **`Sadou-Setup-<版本>.exe`**（Inno Setup 6）。

### 三步发出第一条内容

1. 打开「撒豆自动投稿」，在 **「账号与分组」** 新建账号并扫码登录（每个账号使用独立本地浏览器 Profile，互不串号）。
   已经在日常浏览器里登录过，或者换了电脑，可以点「导入登录」：从 Chrome / Edge / Brave 导入、粘贴 Cookie，或用加密的搬家文件整体搬过来。B 站、YouTube、X 不能从浏览器导入，仍要在软件里登录；导入的登录也可能被平台要求重新验证。
2. 进入 **「新建投稿」** 或 **「批量投稿」**，拖入视频 / 图文 / 文章素材，填写标题、标签、封面或套用发布模板。
3. 选择立即发布或按北京时间定时排期。软件填好内容后，在打开的窗口里看一遍，再点发布（在 **「任务中心」** 实时查看进度、日志与回执；首次使用建议先选「先演练」）。

---

## AI Agent 接入（CLI & MCP）

通过安装包安装的普通用户**无需安装 Python 或 `uv`**。

- 使用 macOS 通用 `.pkg` 安装后，终端与 AI Agent 可直接调用 `sadou` 和 `sadou-mcp`（兼容旧别名 `sau-desk`、`sau-mcp`）；
- 也可以打开桌面端 **「设置 → 开发者与 AI 接入」**，一键复制已填入本机真实路径的 MCP 配置（支持 Claude Code / Codex / Cursor / Antigravity）。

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

常用 CLI 命令示例（均与桌面端共享同一个本地控制面，绝不直写数据库）：

```bash
sadou --json health
sadou --json status
sadou --json accounts list
sadou --json publish --video /path/to/video.mp4 --account acc_xxx --title "标题" --tags "ai,coding" --dry-run
sadou --json batches retry-failed bat_xxx
```

完整的 Agent 规范、安全约束与 MCP 工具说明见 **[`SKILL.md`](SKILL.md)**。

---

## 本地数据、隐私与日志策略

所有运行态数据均保存在本机 `~/.sadou/`（可通过环境变量 `SADOU_HOME` 覆盖；若本机仅存在旧目录 `~/.sau-desktop/` 或设置了 `SAU_DESKTOP_HOME` 将自动兼容读取）：

| 路径 | 权限 | 内容与保留策略 |
| --- | --- | --- |
| `~/.sadou/state.db`（及 `-wal` / `-shm`） | `0600` / `0700` 目录 | SQLite WAL 唯一台账（账号、分组、批次、任务状态、回执、通知配置） |
| `~/.sadou/profiles/<account_id>/` | `0700` | 各账号隔离浏览器 Profile 与 `storage_state.json`（Cookie 零上云） |
| `~/.sadou/logs/daemon-YYYY-MM-DD.log` | `0700` 目录 / `0600` 文件 | 每日滚动运行日志，**启动时与每 6 小时自动清理 7 天前日志**（含 `job_logs` 表中 7 天前记录；投稿任务台账本身永久保留） |
| `~/.sadou/daemon.token` & `daemon.json` | `0600` | 本地随机 32 字节 Bearer Token 与动态端口 |

你可以在桌面端 **「设置 → 常规与提醒 → 本地数据与日志」** 中一键导出脱敏日志包（自动剔除 Token、Cookie、代理密码与本机用户路径）、清理旧日志，或清理可释放的孤立媒体副本（**绝不会触碰你的原始素材文件**）；任务级日志也可在侧边栏 **「任务中心」** 中查看。

```bash
uv run --directory backend sadou --json storage
uv run --directory backend sadou --json logs export --output ./sadou-logs.zip
uv run --directory backend sadou --json logs prune --days 7
```

---

## 技术架构与本地开发

- **Tauri v2 极薄壳（<200 行 Rust）**：仅负责窗口、系统托盘、Python Daemon 托管与 Keychain 轻量桥接。
- **全 Python 业务控制面**：FastAPI + SQLite WAL 单写者 + 防重投状态机 + 调度器 + SSE 实时事件流 + `sadou` CLI + `stdio` MCP Server；每次上传在独立短命 `sau_runner.py` 子进程中执行（输出结构化 JSONL 事件），单任务崩溃互不拖垮主服务。
- **桌面前端**：React 19 + Tailwind CSS + shadcn/ui（Neutral OKLCH + Geist 字体 + Framer Motion 动效），支持浅色 / 深色主题与实时看板。

详细架构设计与安全边界见 **[`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md)**。

```bash
# 1. 后端测试与端到端冒烟
uv sync --directory backend
uv run --directory backend pytest -v
uv run --directory backend python ../packaging/smoke_test_bundle.py

# 1.5 自动化全流程模拟测试（API/状态机/故障注入/CLI/MCP + 真实无头 Chrome 走通 8 个界面视图）
uv run --directory backend python ../scripts/simulate_e2e.py --mode all --artifacts-dir /tmp/sau-sim-report
# 可按需仅跑单层或输出 JSON 报告：
uv run --directory backend python ../scripts/simulate_e2e.py --mode api --json
uv run --directory backend python ../scripts/simulate_e2e.py --mode ui --artifacts-dir /tmp/sau-sim-ui

# 1.8 一键生成 / 刷新 README 亮暗双主题界面截图（隔离演示数据，零隐私泄露）
uv run --directory backend python ../scripts/capture_readme_screenshots.py

# 2. 启动/构建桌面前端
npm install --prefix desktop
npm run --prefix desktop build

# 3. CLI / MCP 本地运行（详情见 SKILL.md）
uv run --directory backend sadou --json health
uv run --directory backend sadou-mcp

# 4. 打包脚本
# macOS Universal .pkg (arm64 + x86_64, macOS 14.0+)
bash packaging/macos/build_native_app.sh --arch arm64 --version 0.1.0
bash packaging/macos/build_native_app.sh --arch x86_64 --version 0.1.0
bash packaging/macos/package-universal-release.sh --version 0.1.0 \
  --arm64-zip packaging/macos/dist/arm64/mac-app-arm64.zip \
  --intel-zip packaging/macos/dist/x86_64/mac-app-x86_64.zip

# Windows x64 (Inno Setup 6)
pwsh -ExecutionPolicy Bypass -File packaging/windows/build.ps1 -Version 0.1.0
```

---

## 路线图（Roadmap）

| 阶段 | 状态 | 核心范围 |
| --- | --- | --- |
| **核心底座与桌面端** | ✅ 已完成 | 纯 Python 单写者控制面、防重投执行器与调度器、Tauri v2 薄壳 + shadcn/ui、CLI / MCP / [`SKILL.md`](SKILL.md)、macOS Universal `.pkg` & Windows x64 `.exe` 自动打包与签名更新 |
| **创作者工作流增强** | ✅ 已完成 | 23 平台全量接入（含今日头条、TikTok、Threads 及 X 官方 API 密钥模式）、视频 / 图文 / 文章三形态、批量投稿、草稿箱、发布日历、发布模板、BYOK AI 接入、多渠道 Webhook 自动识别通知、7 天日志与孤立媒体缓存清理 |
| **后续规划** | 🚧 规划中 | 官方 API 通道扩展（`NativeApiAdapter`，如 B 站 / YouTube）；多平台发布后数据复盘 |

---

## 免责声明与开源致谢

### 免责声明

1. **工具定位**：撒豆自动投稿为社区开源的多平台内容发布辅助工具（MIT 协议），仅用于帮助创作者管理自己合法拥有的账号与原创内容，不提供批量营销、代发或绕过平台验证的能力。
2. **隐私与本地安全**：账号登录状态、浏览器环境、稿件记录及运行日志均仅保存在本机，绝不采集稿件内容或 Cookie；默认仅只读拉取公开的 [23 平台实时状态](https://sadou-status.makergain.com) 与 GitHub 更新检查（均可关闭），匿名投稿成功率与脱敏崩溃摘要默认关闭（严格 Opt-in）。
3. **合规与风险自担**：各内容平台规则与风控策略可能随时调整，请遵守所在平台服务条款与当地法律法规；因违规内容、高频操作或平台规则变化导致的限流、封禁等风险由使用者自行承担。

### 开源致谢

- 本项目代码采用 **[MIT License](LICENSE)** 开源，上游署名见 [`NOTICE`](NOTICE)。
- 感谢 [`dreammis/social-auto-upload`](https://github.com/dreammis/social-auto-upload)（MIT）及上游贡献者。
- 打包脚本结构参考了双架构通用 macOS `.pkg` 与 Inno Setup Windows 发布流程的最佳实践。

<div align="center">

*Built by [MakerGain Labs](https://github.com/makergain-labs).*

</div>
