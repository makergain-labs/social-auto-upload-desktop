# 撒豆自动投稿 · 透明遥测与 21 平台实时状态服务 (`sadou-telemetry`)

本目录是 [撒豆自动投稿（Sadou）](https://github.com/makergain-labs/social-auto-upload-desktop) 公开状态页 **`https://sadou-status.makergain.com`** 的全部服务端源码，采用 MIT 协议开源。

设计借鉴了 **Go `telemetry.go.dev`**、**Syncthing `data.syncthing.net`**、**Home Assistant Analytics** 与 **CodexBar Live Status**：

- **零 IP 落库、零 Cookie、零用户/设备 ID、零稿件内容**：Worker 仅在内存中将 `CF-Connecting-IP` 加当日盐做单向 SHA-256 哈希，用于边缘限流（`INGEST_LIMITER`，每 60 秒 30 次/IP/路由），**绝不记录或存储原始 IP**。
- **60 秒边缘缓存**：`GET /api/v1/status` 与 `GET /` 使用 `caches.default` 缓存 D1 查询结果 60 秒（返回 `X-Sadou-Cache: HIT|MISS`），保护 D1 读取额度。
- **纯聚合计数**：投稿事件仅按 `UTC 小时 × 版本 × 平台 × 内容形态 × 系统架构` 累加计数；崩溃事件先经客户端脱敏、再经服务端二次脱敏后按指纹去重计数。
- **双开关解耦**：
  - 桌面端默认开启只读拉取 `GET /api/v1/status`（展示 21 平台社区健康度，不上传任何数据）。
  - 桌面端默认**关闭**匿名上报（`POST /api/v1/events/*`），需用户主动开启（严格 Opt-in）。
- **90 天自动清理**：每日 Cron 清理 90 天前的聚合行与异常摘要。

## 接口一览

| 方法与路径 | 说明 |
| --- | --- |
| `GET /` | 21 平台实时状态页（无外部 CDN，自动跟随浅/深色主题） |
| `GET /health` | 健康检查与 D1 连通性探测 |
| `GET /api/v1/status?window=24h\|7d\|30d` | 公开聚合状态 JSON（`Cache-Control: public, max-age=60`） |
| `POST /api/v1/events/publish` | 匿名上报单次非 Dry-Run 投稿终态（上限 4 KB） |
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

## 本地测试

```bash
node --test telemetry-worker/test/worker.test.mjs
```

## 自托管部署

1. 在 Cloudflare 创建 D1 数据库 `sadou-telemetry` 并执行 [`schema.sql`](schema.sql)。
2. 部署 [`src/worker.js`](src/worker.js)，绑定 D1 变量名为 `DB`，开启 Workers Logs / Traces 与每日 Cron。
3. 绑定自定义域名（或在桌面端「设置」或环境变量 `SAU_TELEMETRY_ENDPOINT` 指向你的私有实例）。
