# 撒豆自动投稿（Sadou）架构设计与开发方案（方案 B：Tauri 极薄壳 + 全 Python 后端）

> 仓库：`makergain-labs/social-auto-upload-desktop` · 应用名：**撒豆自动投稿（Sadou）** · CLI：`sadou` · 协议：**MIT**

本文档记录经评审收敛后的最终技术架构、安全边界、打包公证方案、协议设计与分阶段开发路线，供后续各阶段干净会话直接照图执行。

---

## 1. 设计目标与核心取舍

1. **下载即用（Zero-setup）**：安装包内置裁剪后的独立 Python 运行时 + 锁定版 `dreammis/social-auto-upload` + `patchright` 驱动包，用户双击打开即可使用，零 `git` / `uv` / Python 环境配置成本。
2. **绝不打包浏览器**：自动探测并复用本机 Chrome（兼容 Edge / Brave），为每个账号分配独立 `user-data-dir` 隔离，不碰用户日常 Chrome 默认配置目录。
3. **Tauri 极薄壳（<200 行 Rust）+ 全 Python 业务底座（方案 B）**：
   - 不使用 Rust 重写 15,000+ 行浏览器上传器，也不把控制面拆进 Rust（避免长期维护 Rust + TypeScript + Python 三套语言导致社区贡献门槛过高）；
   - **Tauri v2 壳（<200 行 Rust）**：只负责开窗、系统托盘、托管 Python Daemon 启停生命周期与系统 Keychain 轻量桥接；
   - **Python 唯一控制面（FastAPI + SQLite + APScheduler/asyncio）**：统一承接任务调度、台账写入、本地鉴权 API、WS/SSE 实时事件流、`sadou` CLI 与 `stdio` MCP Server，和上游 `social-auto-upload` 同语言零隔阂，挂机内存约 **65 MB**；
   - **短命执行器进程（`sau_runner.py`）**：每次实际上传仍由 Python Daemon 拉起独立短命子进程执行（直接调用上游 uploader Python 接口，逐行输出 JSON Lines 事件），确保单个浏览器任务崩溃或卡死绝不拖垮主服务，发完立即退出释放 Chrome 与运行内存；
   - 上层保留 `EngineAdapter` 抽象隔离，未来可为 B 站、YouTube Data API v3 等纯 HTTP/官方 API 平台平滑引入零浏览器原生适配器（`NativeApiAdapter`）。
4. **UI 与 Agent 同源**：SQLite **仅允许唯一的 Python Daemon 进程写入**；`sadou` CLI 与 `stdio` MCP Server 均为薄代理，通过本地鉴权 HTTP 转发给 Daemon，界面未打开时自动以无界面模式拉起同一个 Daemon。
5. **诚实的打包与公证口径**：预计最终 macOS 公证 `.dmg` 约 **55–85 MB**（含 Tauri + 精简嵌入式 Python + 依赖，不含 Chrome）。

---

## 2. 总体架构

```text
┌─────────────────────────────────────────────────────────────────────────┐
│        Tauri v2 极薄壳 (<200 行 Rust) + React 19 / TS / Tailwind         │
│  Rust：开窗 · 系统托盘 · 托管 Daemon 生命周期 · Keychain 桥接              │
│  UI  ：欢迎/Chrome检测 · 账号分组与扫码 · 投稿表单/多封面 · 实时看板/补投   │
└────────────────────────────────────┬────────────────────────────────────┘
                                     │ HTTP / SSE(WS) on 127.0.0.1 (Bearer Token)
┌────────────────────────────────────▼────────────────────────────────────┐
│               Python 唯一控制面 (FastAPI Local Daemon)                   │
│  - 状态库 (SQLite: ~/.sadou/state.db, WAL 单写者)                        │
│  - 调度器 (并发控制 / 同平台串行 / 租约心跳 / 防重投幂等)                    │
│  - 本地鉴权 (启动随机 Token 0600 文件 + Host/Origin 校验)                  │
│  - 无界面独立运行 & 托盘托管模式                                           │
└──────────▲───────────────────────────────────────────────┬──────────────┘
           │ 本地受保护 HTTP (Token)                         │ EngineAdapter
┌──────────┴──────────────────┐             ┌──────────────▼──────────────┐
│  CLI (`sadou --json`)       │             │  SauAdapter (v0.1 内置)      │
│  MCP Server (`stdio`)       │             │  - 探测本机 Chrome           │
│  Agent `SKILL.md`           │             │  - 独立 Profile (0700)       │
│  (薄代理，Daemon未开则自启)  │             │  - 短命 sau_runner.py (JSONL)│
└─────────────────────────────┘             ├─────────────────────────────┤
                                            │  NativeApiAdapter (预留)     │
                                            │  - 纯 API 平台 (B站/YT 等)   │
                                            └─────────────────────────────┘
```

---

## 3. 下载即用打包与 Apple 公证方案

### 3.1 `.app` / `.dmg` 内置组成（macOS 优先）
| 组件 | 预估体积 | 说明 |
| --- | --- | --- |
| Tauri v2 极薄壳 + React 前端 | ~12 MB | 极薄 Rust 壳（<200 行）+ 静态前端资源 |
| 精简嵌入式 Python (`python-build-standalone`) | ~25–35 MB | 裁剪 `test/`、`tkinter`、`idlelib`、`ensurepip` 等无用模块 |
| FastAPI / `sadou` + 锁定版 `social-auto-upload` + `patchright` driver（**无 Chromium**） | ~18–28 MB | 通过验证兼容清单锁定上游 commit；评估用 `opencv-python-headless` 替代 `opencv-python` 进一步瘦身 |
| **合计 `.dmg`** | **~55–85 MB** | 离线即用，无需联网下载任何运行时 |

### 3.2 本机浏览器探测与 Profile 隔离
- 探测优先级：用户手动指定路径 → `/Applications/Google Chrome.app/Contents/MacOS/Google Chrome` → Edge → Brave。
- 新版 Chrome 不允许远程调试接管默认 `User Data Dir`，因此每个账号强制使用独立目录：
  `~/.sadou/profiles/<account_id>/`（目录权限 `0700`）。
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
   - Python Daemon 启动时生成随机 32 字节 Bearer Token，写入 `~/.sadou/daemon.token`（权限 `0600`）；
   - 本地 FastAPI 服务仅绑定 `127.0.0.1`（端口记录在 `~/.sadou/daemon.json`，权限 `0600`），中间件严格校验 `Authorization: Bearer <token>`、`Host`（仅允许 `127.0.0.1:<port>`）及 `Origin`（仅允许 Tauri 本地源或空 Origin 的 CLI 调用，拒绝任意外部网页来源）。
2. **MCP 安全收口**：
   - v0.1 仅提供 **`stdio` 模式 MCP Server**（无公网/HTTP 暴露面），内部仅通过 Bearer Token 转发给 Python Daemon，绝不直接打开写入 SQLite。
3. **凭据与隐私**：
   - `~/.sadou/profiles/` 与 Cookie 文件目录权限 `0700`，**永不上传任何服务器**；
   - BYOK AI API Key 存入 **macOS Keychain**（经 Tauri 或 `keyring` 读取），SQLite 仅存引用名；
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
2. **任务租约与崩溃恢复**：Python Daemon 启动时将所有遗留 `running` 任务置为 `unknown`（绝不盲目重置为 `queued` 或 `failed`）。
3. **幂等键**：`idempotency_key = sha256(video_sha256 + account_id + platform + canonical_payload_hash)`。单平台补投仅重跑 `failed` 状态任务，跳过 `success` 与 `unknown`。
4. **滑块与验证码**：仅在有界面浏览器中交由用户完成（进入 `waiting_human` 状态并弹桌面通知），后台运行时遇验证码直接暂停，绝不硬闯。
   - **手动发布（默认）**：`commit_mode=manual` 时，引擎把内容填好后发出 `waiting_human`（`confirm_publish`，官方接口的平台是 `confirm_publish_app`），由用户点发布；用户点下去之后才发 `commit_point`。等待中的任务不占同平台的位置，下一个账号可以接着填，全部填好后只通知一次。`auto` 要用户主动切换，微信公众号始终是 `manual`。
   - **自动发布不打扰**：`auto` 的窗口也是正常 Chrome（不用 headless），但打开后收到后面（macOS / Linux 最小化，Windows 放到其他窗口后面），不抢用户正在用的窗口（`utils/quiet_window.py`）。平台弹出验证时，`utils/check_watch.py` 发 `waiting_human` 并把同一个窗口放到最前面，处理完再收回去。设置里的「自动发布时显示窗口」（KV `publish.show_window`，默认关）对软件、命令行和 MCP 投稿都生效。
   - **后台窗口占住账号**：用户开着账号后台时，这个账号的投稿会排队等它关掉。调度器通过 `GET /api/v1/blocked-posts` 和 `blocked_posts_updated` 事件告诉界面，并在本机定时到点前 10 分钟和到点后各提醒一次；只有用户点了「关掉并投稿」才会关窗口。
   - **风控信号**：平台提示按 `risk_signals.py` 的固定名单归类。`rate_limited` 和 `account_restricted` 会暂停同一账号后面排队的投稿。用户同意时，只上报名单里的名字，不带原文。
5. **被动式 Cookie 状态灯**：依据「上次登录/发布成功时间」及用户手动点击「检测」刷新，**不在后台高频静默拉起浏览器巡检**，降低平台风控概率。
6. **错误责任分类**：`user_input` / `auth_required` / `platform_risk` / `engine_bug` / `network`。`engine_bug` 支持一键生成脱敏反馈包（引擎 commit、适配层版本、平台、脱敏日志与截图）。

---

## 6. 核心 SQLite 数据模型

位置：`~/.sadou/state.db`（WAL 模式，仅唯一的 Python Daemon 单写者）

- `account_groups (id, name, default_tags_json, default_ai_declaration, created_at)`
- `accounts (id, platform, display_name, group_id, profile_dir, health_status, last_ok_at, last_checked_at, created_at)`
- `publish_batches (id, title_hint, video_path, video_sha256, cover_map_json, scheduled_at, ai_declaration, created_at)`
- `publish_jobs (id, batch_id, account_id, platform, payload_json, status, idempotency_key, work_id, work_url, error_code, error_detail, clicked_publish, lease_until, created_at, updated_at)`
- `job_logs (id, job_id, ts, level, message)`
- `ai_providers (id, name, kind, base_url, model, keychain_ref, enabled)`

---

## 7. `sau_runner.py` JSON Lines 执行协议

Python Daemon 拉起独立短命子进程 `sau_runner.py`，通过 `stdin` 传入单行 JSON 请求，子进程通过 `stdout` 逐行输出 JSON 事件（`stderr` 仅作异常兜底诊断），**不依赖解析人类可读日志**：

**输入（stdin）**：
```json
{
  "action": "publish_video",
  "job_id": "job_01...",
  "platform": "douyin",
  "profile_dir": "/Users/xxx/.sadou/profiles/acc_01",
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
- `sadou` CLI、`stdio` MCP Server、`SKILL.md`；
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
| **Stage 1：纯 Python 控制面底座**（暂无需装 Rust） | 初始化 Python `backend/` 包（`uv` 管理）：FastAPI + SQLite WAL 单写者 Schema + 防重投状态机（含 `waiting_human`/`unknown`/崩溃恢复/幂等键）+ 启动随机 Token（`0600`）与 `Host`/`Origin` 校验 + 本机 Chrome/Edge/Brave 探测与 `0700` 独立 Profile 创建 | `pytest` 状态机、幂等与鉴权单测全过；本地 API 可独立启动并响应健康检查 |
| **Stage 2：Python 执行器打通** | 实现短命子进程 `sau_runner.py` 与 JSONL 协议，集成锁定版 `social-auto-upload`，独立 Profile 目录复用本机 Chrome | 用 **1 个稳定平台**（抖音或 B 站）跑通真实扫码登录与投稿（含 `dry_run` 与回执解析） |
| **Stage 3：Tauri v2 极薄壳 + React UI** | 安装 Rust (`rustup`) 初始化 Tauri v2 极薄壳（<200 行 Rust：开窗、托盘、托管 Python Daemon 启停）+ React 19 + TS + Tailwind 前端（欢迎/Chrome 检测、账号分组与状态灯、投稿表单与多封面、实时并发看板与日志抽屉、单平台补投 & `unknown` 人工核对） | 全链路可在桌面 GUI 顺畅完成，关窗退至托盘，退出时干净回收 Daemon |
| **Stage 4：Agent 一等公民接口** | Python 实现 `sadou` CLI（全命令 `--json`）+ `stdio` MCP Server（Daemon 未开则自动无界面拉起，绝不直写 SQLite）+ 标准 `SKILL.md` | Agent 发起投稿时桌面 UI 实时跳进度；CLI/MCP 与 GUI 共享同一台账无锁冲突 |
| **Stage 5：内嵌打包与 Apple 公证** | 构建精简嵌入式 Python 包、递归 `codesign` 与 `notarytool` 公证 `.dmg`、GitHub Actions CI、多平台冒烟测试 | 干净环境双击 `.dmg` 无“已损坏”警告、零联网装 Python 直接跑通 2–3 个平台 |

---

## 10. 架构演进记录（P0–P1）

1. **桌面外壳路线（Tauri v2 唯一桌面壳 + 本机原生 Chrome/Edge/Brave）**：
   - 桌面端统一使用 **Tauri v2 极薄壳**（`desktop/src-tauri/src/*.rs` < 200 行 Rust），不内置浏览器；登录与后台访问均直接复用用户本机 Chrome / Edge / Brave（Chrome Hub），若未检测到浏览器则在顶部横幅与设置页明确提示用户自行安装并提供下载入口。
   - Electron 壳（原 `desktop/electron/`）与内嵌多账号浏览器标签页逻辑已正式退役。
   - 浏览器探测支持环境变量 `SAU_CHROME_PATH`、持久化自定义路径（`browser_config.json` / 设置页手动指定 `.app`、`.exe` 或安装目录）以及 Windows 注册表 / macOS Spotlight 兜底发现。
   - 前端通过 `desktop/src/lib/runtime/`（`DesktopHost`：`tauriHost`、`webHost`）统一抽象宿主能力。
2. **后端控制面模块化**：
   - 原 `sadou/service.py` 拆分为 `sadou/services/`（`common`、`identity`、`accounts`、`credentials`、`publishing`、`ai`、`analytics`、`maintenance`、`drafts_templates`、`settings_store`），`service.py` 保留薄组合 Facade。
   - 原 `sadou/app.py` 拆分为 `sadou/routers/`（`system`、`embedded_browser`、`accounts`、`oauth`、`media`、`settings_ops`、`publishing`、`ai`、`drafts_templates` + `deps.py`），并保持 129 条既有路由 100% 契约兼容。
3. **单一平台注册表（Single Source of Truth）**：
   - `sadou/platforms/registry.py`（`PLATFORM_REGISTRY`）统一声明 23 个平台的基础信息、风险等级、认证模式、执行通道、Cookie 域名与运行时参数；所有后端模块均从此处派生。
   - `scripts/sync_platform_registry.py --check/--write` 自动校验并同步 `engine-manifest.json` 与 `telemetry-worker/src/worker.js`，并由 `backend/tests/test_platform_registry.py` 守卫。
4. **执行链路压平与 `NativeApiAdapter` 落地**：
   - 原 `sadou/sau_runner.py` 拆分为 `sadou/runner/`（`events`、`error_classifier`、`bilibili_login`、`clean_login`、`profile_browser`、`engine_exec`）。
   - `vendor/upstream_sau/utils/sau_events.py` 支持线程本地直连回调（`set_event_sink`）；`SauAdapter` 默认注入 `SAU_RUNNER_INPROCESS=1`，在短命隔离的 `sau_runner` 子进程内直接调用内嵌引擎（消除双层 Python 子进程开销，保留 `subprocess.Popen` 兼容回退）。
   - `sadou/adapters/native_api.py`（`NativeApiAdapter`）已真实接入 X API v2、YouTube Data API v3（配置 API 凭据时）与 Threads 官方 API（配置 Token + `media_base_url` 时），在不可逆发布请求前显式发出 `commit_point` 事件；由 `CompositeAdapter`（`sadou/adapters/router.py`）与 `SauAdapter` 统一路由。
5. **契约生成与密钥存储口径校准**：
   - `scripts/generate_openapi_types.py` 从 FastAPI OpenAPI Schema 自动生成 `desktop/src/lib/api/generated.ts`，配合 `backend/tests/test_openapi_contract.py` 防止前后端类型漂移。
   - 密钥存储实际采用双轨：BYOK AI Key 落盘于 `~/.sadou/ai_secrets.json`（`0600` 权限，保证无头 CLI / MCP 可直接读取），桌面宿主同时提供系统 Keychain 桥接能力。
