# SAU Desktop 架构设计与开发方案

> 仓库：`makergain-labs/social-auto-upload-desktop` · 应用名：**SAU Desktop** · CLI：`sau-desk` · 协议：**MIT**

本文档记录经评审收敛后的最终技术架构、安全边界、打包公证方案、协议设计与分阶段开发路线，供后续各阶段干净会话直接照图执行。

---

## 1. 设计目标与核心取舍

1. **下载即用（Zero-setup）**：安装包内置裁剪后的独立 Python 运行时 + 锁定版 `dreammis/social-auto-upload` + `patchright` 驱动包，用户双击打开即可使用，零 `git` / `uv` / Python 环境配置成本。
2. **绝不打包浏览器**：自动探测并复用本机 Chrome（兼容 Edge / Brave），为每个账号分配独立 `user-data-dir` 隔离，不碰用户日常 Chrome 默认配置目录。
3. **Rust 常驻控制面 + 短命 Python 执行器**：
   - 不使用纯 Rust 重写 15,000+ 行浏览器上传器（Rust 生态缺少 `patchright` 级反检测补丁，且会丢失上游社区维护红利；真实内存大户是 Chrome 300–600 MB 而非 Python）；
   - 常驻桌面壳、托盘、SQLite、调度器、本地鉴权 API 与 CLI/MCP 全部用 **Rust (Tauri v2)**，挂机内存约 **20–35 MB**；
   - 仅在执行任务时拉起短命 `sau_runner.py` 子进程（直接调用上游 uploader Python 接口，逐行输出 JSON Lines 事件），跑完立即退出释放内存；
   - 上层通过 `EngineAdapter` 抽象隔离，未来可为 B 站（如 `biliup-rs`）、YouTube Data API v3 等纯 HTTP/官方 API 平台平滑引入零浏览器 `NativeRustAdapter`。
4. **UI 与 Agent 同源**：SQLite **仅允许唯一的 Rust Daemon 进程写入**；`sau-desk` CLI 与 `stdio` MCP Server 均为薄代理，通过本地鉴权通道转发给 Daemon，界面未打开时自动以无界面/托盘模式拉起。
5. **诚实的打包与公证口径**：预计最终 macOS 公证 `.dmg` 约 **55–85 MB**（含 Tauri + 精简嵌入式 Python + 依赖，不含 Chrome）。

---

## 2. 总体架构

```text
┌─────────────────────────────────────────────────────────────────────────┐
│                    Tauri v2 桌面层 (React 19 + TS + Tailwind)            │
│  欢迎/Chrome检测 · 账号分组与扫码 · 投稿表单/多封面 · 实时看板/单平台补投   │
└────────────────────────────────────┬────────────────────────────────────┘
                                     │ Tauri IPC / Events
┌────────────────────────────────────▼────────────────────────────────────┐
│               Rust 唯一控制面 (Single Local Daemon)                       │
│  - 状态库 (SQLite: ~/.sau-desktop/state.db, 单写者)                      │
│  - 调度器 (并发控制 / 同平台串行 / 租约心跳 / 防重投幂等)                    │
│  - 本地鉴权 (启动随机 Token 0600 文件 + Host/Origin 校验)                  │
│  - 托盘常驻 & 无头自动拉起                                                │
└──────────▲───────────────────────────────────────────────┬──────────────┘
           │ 本地受保护 IPC/HTTP                             │ EngineAdapter
┌──────────┴──────────────────┐             ┌──────────────▼──────────────┐
│  CLI (`sau-desk --json`)    │             │  SauAdapter (v0.1 内置)      │
│  MCP Server (`stdio`)       │             │  - 探测本机 Chrome           │
│  Agent `SKILL.md`           │             │  - 独立 Profile (0700)       │
└─────────────────────────────┘             │  - 短命 sau_runner.py (JSONL)│
                                            ├─────────────────────────────┤
                                            │  NativeRustAdapter (预留)    │
                                            │  - 纯 API 平台 (B站/YT 等)   │
                                            └─────────────────────────────┘
```

---

## 3. 下载即用打包与 Apple 公证方案

### 3.1 `.app` / `.dmg` 内置组成（macOS 优先）
| 组件 | 预估体积 | 说明 |
| --- | --- | --- |
| Tauri v2 + React 前端 | ~12 MB | Rust 二进制 + 静态前端资源 |
| 精简嵌入式 Python (`python-build-standalone`) | ~25–35 MB | 裁剪 `test/`、`tkinter`、`idlelib`、`ensurepip` 等无用模块 |
| 锁定版 `social-auto-upload` + `patchright` driver（**无 Chromium**） | ~15–25 MB | 通过验证兼容清单锁定上游 commit；评估用 `opencv-python-headless` 替代 `opencv-python` 进一步瘦身 |
| **合计 `.dmg`** | **~55–85 MB** | 离线即用，无需联网下载任何运行时 |

### 3.2 本机浏览器探测与 Profile 隔离
- 探测优先级：用户手动指定路径 → `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome` → Edge → Brave。
- 新版 Chrome 不允许远程调试接管默认 `User Data Dir`，因此每个账号强制使用独立目录：
  `~/.sau-desktop/profiles/<account_id>/`（目录权限 `0700`）。
- 若未检测到任何可用浏览器，向导页提示明确的安装引导链接，不静默失败、不自动偷偷下载 300 MB 浏览器。

### 3.3 Apple Developer ID 签名与公证
- 在 GitHub Actions CI（macOS runner）中，使用仓库 Encrypted Secrets 保存 `Developer ID Application` 证书（`.p12`）与 App Store Connect API Key（绝不入库）。
- 打包阶段对 `.app` 内所有嵌入 Mach-O 二进制（嵌入式 `python`、`*.dylib`、`*.so`、`patchright` 内置 `node` 可执行文件）按从内到外顺序递归执行：
  `codesign --force --options runtime --timestamp --sign "$IDENTITY" <file>`
- 对最终 `.dmg` 执行 `xcrun notarytool submit --wait` 与 `xcrun stapler staple`。
- 若未来支持 Windows，可申请 [SignPath.io](https://signpath.io/) 开源代码签名。

### 3.4 兼容清单机制
- 仓库维护 `engine-manifest.json`，记录随 App 打包验证过的上游 `social-auto-upload` commit SHA、适配层版本、已验证平台列表及已测 Chrome 主版本区间。
- 引擎升级默认随 App 版本发版完成，避免上游突然改 CLI/DOM 导致在线更新弄崩用户环境。

---

## 4. 安全与本地鉴权

1. **防跨站 / DNS Rebinding**：
   - Rust Daemon 启动时生成随机 32 字节 Bearer Token，写入 `~/.sau-desktop/daemon.token`（权限 `0600`）；
   - 本地 HTTP 服务仅绑定 `127.0.0.1`，严格校验 `Authorization: Bearer <token>`、`Host`（仅允许 `127.0.0.1:<port>`）及 `Origin`（拒绝任意外部网页来源）。
2. **MCP 安全收口**：
   - v0.1 仅提供 **`stdio` 模式 MCP Server**（无公网/HTTP 暴露面），内部仅做请求转发给 Daemon，绝不直接打开写入 SQLite。
3. **凭据与隐私**：
   - `~/.sau-desktop/profiles/` 与 Cookie 文件目录权限 `0700`，**永不上传任何服务器**；
   - BYOK AI API Key 存入 **macOS Keychain**，SQLite 仅存引用名；
   - 默认零遥测，崩溃诊断包需用户手动点击导出并自动脱敏（去掉 Cookie、Token、密钥、用户路径）。
4. **AI 内容声明开关**：
   - 界面提供清晰开关、CLI/MCP 支持显式参数传入；默认不自动勾选可选 AI 标识，避免误标，也不做反人类的强制三态弹窗阻断普通实拍投稿。

---

## 5. 防重投状态机与风控设计

浏览器自动化无法从协议层保证 `exactly-once`，必须围绕 **「已点击发布但未拿到回执」** 设计状态机：

```text
draft → validating → queued → running
running → waiting_human  (需扫码/滑块人工处理; 超时 → failed:auth_required)
running → success        (已取得作品 ID / URL / 明确成功信号)
running → failed         (按责任方分类，可安全补投)
running → unknown        (点击发布后崩溃/断连/超时/回执缺失)
unknown → 人工核对或后台检查 → success / failed
任意未终态 → cancelled
```

### 核心约束
1. **`unknown` 永不自动重试**：必须由用户前往创作者后台确认或通过后续列表核对后，手工标记为 `success` 或 `failed`。
2. **任务租约与崩溃恢复**：Daemon 启动时将所有遗留 `running` 任务置为 `unknown`（绝不盲目重置为 `queued` 或 `failed`）。
3. **幂等键**：`idempotency_key = sha256(video_sha256 + account_id + platform + canonical_payload_hash)`。单平台补投仅重跑 `failed` 状态任务，跳过 `success` 与 `unknown`。
4. **滑块与验证码**：仅在有界面浏览器中交由用户完成（进入 `waiting_human` 状态并弹桌面通知），无头/定时模式遇验证码直接暂停，绝不硬闯。
5. **被动式 Cookie 状态灯**：依据「上次登录/发布成功时间」及用户手动点击「检测」刷新，**不在后台高频静默拉起浏览器巡检**，降低平台风控概率。
6. **错误责任分类**：`user_input` / `auth_required` / `platform_risk` / `engine_bug` / `network`。`engine_bug` 支持一键生成脱敏反馈包（引擎 commit、适配层版本、平台、脱敏日志与截图）。

---

## 6. 核心 SQLite 数据模型

位置：`~/.sau-desktop/state.db`（WAL 模式，仅 Rust Daemon 单写者）

- `account_groups (id, name, default_tags_json, default_ai_declaration, created_at)`
- `accounts (id, platform, display_name, group_id, profile_dir, health_status, last_ok_at, last_checked_at, created_at)`
- `publish_batches (id, title_hint, video_path, video_sha256, cover_map_json, scheduled_at, ai_declaration, created_at)`
- `publish_jobs (id, batch_id, account_id, platform, payload_json, status, idempotency_key, work_id, work_url, error_code, error_detail, clicked_publish, lease_until, created_at, updated_at)`
- `job_logs (id, job_id, ts, level, message)`
- `ai_providers (id, name, kind, base_url, model, keychain_ref, enabled)`

---

## 7. `sau_runner.py` JSON Lines 执行协议

Rust Daemon 通过 `stdin` 传入单行 JSON 请求，Python 执行器通过 `stdout` 逐行输出 JSON 事件（`stderr` 仅作异常兜底诊断），**不依赖解析人类可读日志**：

**输入（stdin）**：
```json
{
  "action": "publish_video",
  "job_id": "job_01...",
  "platform": "douyin",
  "profile_dir": "/Users/xxx/.sau-desktop/profiles/acc_01",
  "chrome_executable": "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
  "video_path": "/path/to/video.mp4",
  "cover_path": "/path/to/cover.jpg",
  "title": "标题",
  "description": "简介",
  "tags": ["tag1", "tag2"],
  "ai_declaration": false,
  "scheduled_at": null,
  "dry_run": false
}
```

**输出事件（stdout，每行一个 JSON）**：
- `{"event": "log", "level": "info", "message": "正在上传视频..."}`
- `{"event": "progress", "percent": 45, "phase": "uploading"}`
- `{"event": "waiting_human", "reason": "captcha", "message": "请在打开的浏览器窗口完成滑块验证"}`
- `{"event": "commit_point", "message": "即将点击发布按钮"}` ← Daemon 收到后标记 `clicked_publish = 1`，之后若进程异常退出则落入 `unknown`
- `{"event": "receipt", "status": "success", "work_id": "...", "work_url": "..."}`
- `{"event": "error", "code": "auth_required", "message": "登录已过期", "retryable": false}`

---

## 8. Open-Core 边界与未来创收扩展点

### 永久 100% MIT 免费开源
- 全部本地发布能力、多账号分组、扫码登录、实时看板、定时排期、失败单平台补投；
- `sau-desk` CLI、`stdio` MCP Server、`SKILL.md`；
- BYOK AI（用户自带 Gemini / OpenAI / DeepSeek 等 Key）；
- Apple Developer ID 公证签名版 macOS `.dmg`。

### 未来可扩展的非侵入式增值服务（与平台自动化解耦，v0.1 仅预留接口、零弹窗）
1. **`AIProvider` → MakerGain AI 创意算力包**：按量/月包提供免配 Key 的一键大字封面生成（16:9 / 4:3 / 3:4 / 9:16 + 320px 缩略图体检）、多平台标题/标签改写、限流词预检。
2. **`Notifier` / 团队协同云服务**：剪辑师→负责人审片批准发布流、飞书/企微/Telegram/微信状态与 Cookie 过期提醒、模板/排期加密云同步（**严禁同步 Cookie 与浏览器 Profile**）。
3. **数据复盘面板**：基于各平台官方开放数据或用户手动导出 CSV 的跨平台表现复盘。
4. **品牌导流与定制**：关于页克制露出 `Built by MakerGain Labs`，不售卖违反平台协议的 RPA/群控插件。

---

## 9. v0.1 五阶段开发与验证路线（建议分干净会话执行）

| 阶段 | 目标与交付 | 关键验收 |
| --- | --- | --- |
| **Stage 1：骨架与 Rust 控制面** | 安装 Rust (`rustup`)、初始化 Tauri v2 工程、SQLite Schema、防重投状态机、本地 Token 鉴权 IPC/HTTP、Chrome 探测 | `cargo test` 状态机与幂等单测全过；桌面空壳窗口与托盘可启动 |
| **Stage 2：Python 薄执行器打通** | 实现 `sau_runner.py` 与 JSONL 协议，集成锁定版 `social-auto-upload`，独立 Profile 目录复用本机 Chrome | 用 **1 个稳定平台**（抖音或 B 站）跑通真实扫码登录与投稿（含 `dry_run` 与回执解析） |
| **Stage 3：React 桌面 UI** | 欢迎/Chrome 检测页、账号分组与状态灯、投稿表单与多封面、实时并发看板与日志抽屉、单平台补投 & `unknown` 人工核对 | 全链路可在 GUI 顺畅完成，关窗可退到托盘 |
| **Stage 4：Agent 一等公民接口** | `sau-desk` CLI（全命令 `--json`）、`stdio` MCP Server（自动拉起 Daemon）、标准 `SKILL.md` | Agent 发起投稿时桌面 UI 实时跳进度；CLI 与 GUI 共享同一台账无锁冲突 |
| **Stage 5：内嵌打包与 Apple 公证** | 构建精简嵌入式 Python 包、递归 `codesign` 与 `notarytool` 公证 `.dmg`、GitHub Actions CI、多平台冒烟测试 | 干净环境双击 `.dmg` 无“已损坏”警告、零联网装 Python 直接跑通 2–3 个平台 |
