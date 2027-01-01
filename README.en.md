<div align="center">

<img src="desktop/src/assets/brand-logo.png" width="64" alt="Sadou logo" />

# Sadou

**`social-auto-upload-desktop`**: a free, open-source desktop app, CLI and MCP server for posting one piece of content to many platforms

[简体中文](README.md) · [Website](https://sadou.makergain.com/en/) · [Install guide](https://sadou.makergain.com/en/install/) · [Downloads](https://github.com/makergain-labs/social-auto-upload-desktop/releases) · [Feedback](https://github.com/makergain-labs/social-auto-upload-desktop/issues)

<img src="docs/assets/screenshots/hero-dashboard-light.webp" width="100%" alt="Sadou dashboard" />

</div>

Sadou posts your videos, image posts, articles and audio to your own accounts on 22 platforms. It runs entirely on your computer. It is an unofficial community project built on [`dreammis/social-auto-upload`](https://github.com/dreammis/social-auto-upload) (MIT).

> **Status: alpha.** Things still change quickly. Try **先演练 (rehearse)** first: it checks your files and text without posting anything. The app interface is currently in Chinese.

## What it does

- **Install and use.** No Python, no terminal. It uses the Chrome, Edge or Brave you already have.
- **Four steps to post.** Add the file, pick accounts, write the text, choose a time.
- **Batch posting, drafts, schedules and templates.** All times are shown in Beijing time.
- **No double posting.** If the connection drops after the publish click, Sadou asks you to check instead of posting again.
- **You click publish.** By default Sadou opens each platform's own page, fills everything in and reminds you once when all accounts are ready. You check it and click publish. You can switch to automatic publishing, which saves more time but carries a higher risk: some platforms do not allow it. WeChat official accounts are always manual.
- **Private by default.** Logins, files and history stay on your computer. Anonymous statistics are off unless you turn them on.
- **Works with AI assistants.** Includes a CLI (`sadou --json`) and an MCP server (`sadou-mcp`). See [`SKILL.md`](SKILL.md).

## Account safety

Sadou uses your own browser and each platform's own publishing page, prefers the platform's own scheduling, asks before you post too often, and pauses an account's queue when the platform says it is posting too frequently. You complete every SMS code and security check yourself. This lowers the risk, **but it cannot guarantee that an account will not be restricted**. Post at a reasonable pace and follow each platform's rules.

## Platforms

| Region | Platforms |
| --- | --- |
| China | Douyin, WeChat Channels, Bilibili, Kuaishou, Baijiahao, Toutiao, WeChat Official Accounts, Weibo, Dayu, Zhihu, Alipay, Hupu, Xueqiu, iQIYI, Xiaoyuzhou |
| International | YouTube, TikTok, Instagram, Facebook (profile and page), Threads, X |
| Not available | Xiaohongshu (RED): turned off everywhere to protect accounts |

What each platform supports differs. See the [Chinese README](README.md#支持平台) for the full table.

## Install

1. Have Chrome, Edge or Brave installed.
2. Download from [Releases](https://github.com/makergain-labs/social-auto-upload-desktop/releases): `Sadou-mac-<version>.pkg` (macOS 14+) or `Sadou-Setup-<version>.exe` (Windows 10/11 x64).
3. Open the app, add an account, log in, and create your first post.

Already logged in in your everyday browser, or moving to another computer? Use **导入登录** (Import logins) on the accounts page: import from Chrome, Edge or Brave, paste cookies, or bring everything over in an encrypted move file. Bilibili, YouTube and X cannot be imported from a browser and need a login in the app. A platform may still ask you to log in again.

## Development

```bash
uv sync --directory backend
uv run --directory backend pytest -v
npm install --prefix desktop
npm run --prefix desktop build
npm test --prefix desktop
```

Architecture: [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) (Chinese).

## License

[MIT](LICENSE). Upstream attribution is in [`NOTICE`](NOTICE).
