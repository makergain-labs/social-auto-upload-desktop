# 撒豆自动投稿 · Sadou 落地页 (`site/`)

官方落地页源码，部署于 **`https://sadou.makergain.com`**（Cloudflare Workers Static Assets）。

## 特性

- **中英双语 + SEO 专题指南页**：`/` 与 `/en/` 首页，以及 `/install/`（桌面版安装教程）、`/batch-publish/`（开源免费批量投稿软件对比）、`/mcp/`（AI Agent 与 MCP 指南）及其英文对应页 `/en/install/`、`/en/batch-publish/`、`/en/mcp/`，自动包含 `canonical` / `hreflang` / JSON-LD / `sitemap.xml`。
- **Studio Prism 亮暗双主题**：复用桌面端 OKLCH 设计 Token 与 Geist 字体。
- **AVIF 自动优化**：构建时由 `scripts/sync-assets.mjs` 从 `../docs/assets/screenshots/` 与 `../desktop/src/assets/platforms/` 同步源图，再经 Astro `sharp` 管线输出 `<picture>` 的 **AVIF + WebP** 双格式（社交分享图 `og-cover.png` 保持 PNG 以兼容微信/X/Discord 爬虫）。
- **23 平台实时状态联动**：客户端异步只读拉取 `https://sadou-status.makergain.com/api/v1/status?window=24h`，离线或超时自动回退静态提示。
- **直链 GitHub Releases**：所有下载按钮均指向 `https://github.com/makergain-labs/social-auto-upload-desktop/releases`。

## 本地开发与构建

```bash
cd site
npm install
npm run dev          # 自动同步资源并启动开发服务器
npm run check        # TypeScript / Astro 类型检查
npm run build        # 构建静态产物至 dist/（含 AVIF）
npm run preview      # 本地预览 dist/
```

## 部署到 Cloudflare (`sadou.makergain.com`)

```bash
cd site
npm run deploy:dry-run   # 构建并校验 cloudflare.config.ts 与静态资源上传清单
npm run deploy           # 正式发布至 sadou.makergain.com（需已登录 cf CLI）
```
