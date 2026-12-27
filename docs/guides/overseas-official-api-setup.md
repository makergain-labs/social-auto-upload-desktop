# 海外平台官方 API 接入指南（YouTube Data API v3 / Threads API）

> **推荐策略**：Sadou 优先推荐通过平台官方 API 接入 **YouTube** 与 **Threads**（稳定性远高于网页自动化，不受弹窗/改版/风控影响），同时**完整保留原有的浏览器登录与上传方式**作为备用通道。

---

## 一、YouTube Data API v3（官方推荐）

### 为什么推荐
- **免费额度充足**：Google Cloud 免费开通；`videos.insert` 视频上传接口独立配额约 **100 次/天**（每次仅 1 单位），其他读写接口共享 10,000 单位/天。
- **原生定时发布**：支持通过 `publishAt`（UTC ISO-8601）直接设置定时公开，不再受浏览器上传限制。
- **稳定断点续传**：采用 8 MiB 分片断点续传，支持自定义封面（频道完成手机号验证后自动生效；未验证仅提示警告，不影响视频发布）。
- **零侵入双模式**：配置官方 API 后自动优先走 API；若想继续用浏览器方式，点击「浏览器登录」即可并行保留。

### 配置步骤
1. 打开 [Google Cloud Console](https://console.cloud.google.com/)，新建一个项目（或选择已有项目）。
2. 在左侧菜单进入 **API 和服务 → 库**，搜索并启用 **YouTube Data API v3**。
3. 进入 **API 和服务 → OAuth 同意屏幕**：
   - 用户类型选择 **External（外部）**。
   - 填写应用名称与联系邮箱，保存。
   - 在 **测试用户（Test users）** 中添加你要授权的 Google 账号邮箱。
   - 点击 **发布应用（Publish app）**，把状态从“测试”改成“正式版（In production）”。不做这一步，授权 7 天后就会失效。
4. 进入 **API 和服务 → 凭据 → 创建凭据 → OAuth 客户端 ID**：
   - 应用类型推荐选择 **Desktop app（桌面应用）**（若选择 Web 应用，请将 `http://127.0.0.1:8788/callback` 加入「已获授权的重定向 URI」）。
   - 创建后点击 **下载 JSON**（`client_secret_*.json`）。
5. 回到 **Sadou → 添加账号 / 账号管理 → YouTube → API 授权（推荐）**：
   - 直接粘贴下载的 JSON 内容（会自动提取 `Client ID` 和 `Client Secret`），或手动填写 `Client ID` / `Client Secret`。
   - 点击 **浏览器一键授权**，在弹出的 Google 授权页面确认权限。
   - 授权完成后，凭据会以 `0600` 权限仅保存在本机 `youtube_api_credentials.json`，并自动同步频道名、频道 ID 与头像。

### 官方文档与参考地址
- Google Cloud Console：<https://console.cloud.google.com/>
- YouTube Data API v3 快速入门：<https://developers.google.com/youtube/v3/getting-started>
- `videos.insert` 上传接口文档：<https://developers.google.com/youtube/v3/docs/videos/insert>

### 常见问题
- **提示 `Error 403: access_denied`**：确认你的 Google 账号已加入 OAuth 同意屏幕的 **Test users**。
- **提示自定义封面上传跳过**：YouTube 要求频道完成一次手机号验证后才允许通过 API 上传自定义封面，不影响视频本体上传。
- **Token 会过期吗？**：授权时已自动请求 `access_type=offline` 与 `prompt=consent`，Sadou 会自动续期。但如果 Google 后台还停在“测试（Testing）”状态，Google 会让授权在 7 天后失效，需要点 **发布应用** 后重新授权一次。改密码或在 Google 账号里撤销授权后，也要重新授权。

---

## 二、Threads 官方 API（官方推荐）

### 为什么推荐
- **官方合规接口**：基于 Meta 官方 Graph API (`https://graph.threads.net/v1.0`)，支持发纯文字、单图、视频及轮播图（CAROUSEL）。
- **长期 Token**：支持通过 Meta 控制台直接生成或换取 **60 天长期 User Token**（可刷新续期）。
- **智能双模式回退（重要）**：
  - Meta Threads API **不支持直接上传本地视频/图片二进制文件**，平台必须从**公网可访问的 HTTPS URL** 拉取媒体。
  - 若你在 Sadou 配置了 `media_base_url`（如 Cloudflare R2 / OSS / CDN 公网前缀），发布时优先走官方 API；
  - 若仅使用本地视频/图片且未配置公网 URL，但账号同时保留了 **浏览器登录**，Sadou 会自动回退到原有的 Playwright 浏览器通道完成上传。

### 配置步骤
1. 登录 [Meta for Developers](https://developers.facebook.com/apps/)，点击 **创建应用（Create App）**。
2. 用途选择 **Access the Threads API**（创建后应用包含 **Threads API** 产品）。
3. 在应用设置中添加你的 Threads 账号为 **Threads Tester（测试用户）**：
   - 在手机 **Threads App → 设置 → 账号 → 网站权限 → 邀请** 中接受测试员邀请。
4. 获取 Access Token（二选一）：
   - **方式 A（最简单，推荐）**：在 Meta 开发者后台 **Use Cases → Customize → Settings** 中使用 **User Token Generator** 直接为你的测试账号生成一个 **长期 Access Token**，粘贴到 Sadou 即可。
   - **方式 B（OAuth 换取）**：填写 `App ID`、`App Secret`、HTTPS `Redirect URI` 与回调 `code`，点击换取并自动升级为 60 天长期 Token。
5. （可选）如果希望通过官方 API 直接发视频/图片，请填写公网 HTTPS 媒体前缀 `media_base_url`（例如 `https://cdn.example.com/uploads`），发布时会将本地文件名拼接为公网地址提交给 Meta 拉取。
6. 若不想搭建公网图床/对象存储，可在 Sadou 中同时点击一次 **浏览器登录**，本地视频/图文将自动无缝走浏览器方式上传。

### 官方文档与参考地址
- Meta for Developers 应用后台：<https://developers.facebook.com/apps/>
- Threads API 快速开始：<https://developers.facebook.com/docs/threads/get-started>
- Threads 发帖与媒体规范：<https://developers.facebook.com/docs/threads/posts>

### 常见问题
- **为什么 API 提示需要公网 HTTPS URL？**：这是 Meta Threads API 的官方限制（服务器侧异步拉取 `video_url` / `image_url`），Sadou 已内置「配置公网前缀走 API，否则自动回退浏览器」的双模式机制。
- **找不到测试员邀请？**：请确认手机 Threads App 已登录对应的测试账号，并在「网站权限 → 邀请」中手动点「接受」。
- **可以只用原来的浏览器方式吗？**：完全可以。添加账号时切换到「浏览器登录（传统方式）」即可，原有登录与上传流程 100% 保留。
