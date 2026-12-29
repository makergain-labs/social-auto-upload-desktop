# 撒豆自动投稿 · 透明遥测与 23 平台实时状态服务 (`sadou-telemetry`)

本目录是 [撒豆自动投稿（Sadou）](https://github.com/makergain-labs/social-auto-upload-desktop) 公开状态页 **`https://sadou-status.makergain.com`** 的全部服务端源码，采用 MIT 协议开源。

设计借鉴了 **Go `telemetry.go.dev`**、**Syncthing `data.syncthing.net`**、**Home Assistant Analytics** 与 **CodexBar Live Status**：

- **零 IP 落库、零 Cookie、零用户/设备 ID、零稿件内容**：Worker 仅在内存中将 `CF-Connecting-IP` 加当日盐做单向 SHA-256 哈希，用于边缘限流（`INGEST_LIMITER`，每 60 秒 30 次/IP/路由），**绝不记录或存储原始 IP**。
- **60 秒边缘缓存**：`GET /api/v1/status` 与 `GET /` 使用 `caches.default` 缓存 D1 查询结果 60 秒（返回 `X-Sadou-Cache: HIT|MISS`），保护 D1 读取额度。
- **纯聚合计数**：投稿事件仅按 `UTC 小时 × 版本 × 平台 × 内容形态 × 系统架构` 累加计数；崩溃事件先经客户端脱敏、再经服务端二次脱敏后按指纹去重计数。
- **双开关解耦**：
  - 桌面端默认开启只读拉取 `GET /api/v1/status`（展示 23 平台社区健康度，不上传任何数据）。
  - 桌面端默认**关闭**匿名上报（`POST /api/v1/events/*`），需用户主动开启（严格 Opt-in）。
- **14 天自动清理**：每日 Cron 清理 14 天前的聚合行与异常摘要。

## 接口一览

| 方法与路径 | 说明 |
| --- | --- |
| `GET /` | 撒豆·平台气象台（23 平台动画天气页，无外部 CDN，自动跟随浅/深色主题） |
| `GET /health` | 健康检查与 D1 连通性探测 |
| `GET /api/v1/status?window=24h\|7d\|14d` | 公开聚合状态 JSON（`24h` 按小时、`7d`/`14d` 按天历史，最多保留 14 天；`Cache-Control: public, max-age=60`） |
| `POST /api/v1/events/publish` | 匿名上报单次非 Dry-Run 投稿终态（上限 4 KB） |
| `POST /api/v1/events/risk` | 匿名上报发布之后的风控情况（没有播放量、被删除、收到警告、账号被限制）。只收固定名单里的值，没有自由文字 |
| `POST /api/v1/events/crash` | 匿名上报脱敏异常摘要（上限 4 KB，服务端二次脱敏） |

## 平台健康度计算口径

为了避免用户本地 Cookie 过期或填错参数导致某个平台被误报为「故障」，适配器健康率（`health_rate`）分母剔除 `user_input` 和 `auth_required`：

- `effective_samples = success + engine_bug + platform_risk + network + unknown`
- `health_rate = success / effective_samples`
- `raw success_rate = success / total`

状态等级：
- 有效样本 `< 5`：高风控平台（小红书）标为 `high_risk`，其余标为 `no_data`
- `health_rate >= 0.85`：`operational`（正常）
- `0.60 <= health_rate < 0.85`：`degraded`（波动）
- `health_rate < 0.60`：`outage`（异常）

### 时间窗口、比较与显示规则

- **时间窗口**支持 `24h`（按小时）、`7d` 和 `14d`（按 UTC 自然日）。旧参数 `30d` 按 `14d` 处理。
- **变天与恢复**默认比较此前 6 天和近 24 小时。此前 6 天有效样本少于 5 条时，基线扩大到此前 13 天。若未触发按天的变天预警，还会检查近 6 小时是否骤降。此前 18 小时至少有 5 条有效样本且健康率不低于 85%，近 6 小时至少有 3 条有效样本且健康率低于 70%，才触发小时级预警。
- **接口**保留所选窗口的 `status` 与 `health_rate`。`baseline_kind` 指明比较时段，`delta_rate` 为 `comparison_rate - baseline_rate`。页面把差值显示为百分点，例如从 100% 到 73.3% 下降了 26.7 个百分点。
- **平台列表**按近期变天或恢复后的状态分组，每个平台只出现一次。右侧健康率仍对应所选统计窗口。固定高风控平台在有效样本不足 5 条时保留提醒，隐藏主健康率，不能单独触发晴天。

## 本地测试

```bash
node --test telemetry-worker/test/worker.test.mjs
```

## 自托管部署

1. 在 Cloudflare 创建 D1 数据库 `sadou-telemetry` 并执行 [`schema.sql`](schema.sql)。
2. 在 [`cloudflare.config.ts`](cloudflare.config.ts) 中替换 Worker 名称、D1 数据库名与 ID、限流命名空间以及自定义域名。保留绑定名 `DB` 和 `INGEST_LIMITER`。
3. 在 `telemetry-worker` 目录执行 `npm ci`，再执行 `npm run deploy -- --dry-run` 核对配置。确认目标账号及绑定后，用 `npm run deploy` 发布。该命令通过 cf CLI 构建，并从仓库的 `desktop/` 目录同步夜森林图标到同域静态资源。每日定时任务会清理超过 14 天的记录。
   从旧版本升级时，先在 D1 里重新执行一次 [`schema.sql`](schema.sql)（只会新建缺少的 `risk_signal_daily` 表，不影响已有数据），再发布。没建表也不影响原来的成功率统计。
4. 在桌面端设置或环境变量 `SAU_TELEMETRY_ENDPOINT` 中填入你的私有实例地址。
