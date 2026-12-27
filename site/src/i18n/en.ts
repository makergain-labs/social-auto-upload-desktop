import { LINKS, type SiteCopy } from "./types";

export const enCopy: SiteCopy = {
  lang: "en",
  locale: "en",
  otherLocaleLabel: "中文",
  otherLocaleHref: "/",
  meta: {
    title: "Sadou (social-auto-upload-desktop) — Free Open-Source Bulk Video Publisher for 23 Platforms",
    description:
      "Free MIT open-source desktop app for social-auto-upload (social-auto-upload-desktop). Double-click macOS & Windows installer with zero Python/Playwright setup. Cross-post & schedule to YouTube, TikTok, X, Bilibili, Douyin & 18 more locally with CLI & MCP.",
  },
  nav: {
    brandName: "Sadou",
    brandSub: "撒豆自动投稿",
    features: "Features",
    platforms: "23 Platforms",
    agent: "AI & MCP",
    privacy: "Privacy",
    faq: "FAQ",
    status: "Live Status",
    download: "Releases",
    toggleTheme: "Toggle light/dark theme",
    openMenu: "Open menu",
  },
  hero: {
    alphaBadge: `Free & MIT Open Source · social-auto-upload-desktop`,
    titleLine1: "One piece of content,",
    titleHighlight: "scattered to 23 platforms",
    subtitle:
      "The free, open-source social-auto-upload desktop app (social-auto-upload-desktop) with zero Python or Playwright setup. A local-first bulk multi-platform publisher for 23 global & China platforms that reuses your local Chrome, keeps cookies on-device, and ships built-in CLI & MCP.",
    ctaPrimary: "Download on GitHub Releases",
    ctaMacHint: "Detected macOS: grab Sadou-mac-*.pkg (Apple Silicon & Intel Universal)",
    ctaWinHint: "Detected Windows: grab Sadou-Setup-*.exe (x64)",
    ctaDefaultHint: "macOS Universal (.pkg) and Windows x64 (.exe) installers available",
    ctaGithub: "GitHub",
    ctaStatus: "Live Status",
    requirements: "Requires local Chrome (Edge / Brave supported) · macOS 14.0+ / Windows 10/11 x64 · Start with Dry-Run mode",
    unofficialNote: "Unofficial Community Edition",
    unofficialPrefix: "Built on top of the MIT-licensed ",
    unofficialSuffix: " project.",
    previewTabs: [
      {
        key: "dashboard",
        label: "Dashboard",
        caption: "Track schedules, drafts, KPIs, and published trends in one calm workspace",
        alt: "Sadou desktop dashboard preview",
      },
      {
        key: "composer",
        label: "Composer",
        caption: "Video, image-note, article, and audio publishing with auto cover ratio & SHA-256 detection",
        alt: "Sadou multi-platform composer preview",
      },
      {
        key: "tasks",
        label: "Task Ledger",
        caption: "Anti-duplicate state machine, detailed logs, and one-click retry for failed jobs",
        alt: "Sadou task ledger preview",
      },
      {
        key: "accounts",
        label: "Accounts",
        caption: "23 platforms organized in groups with isolated per-account browser profiles",
        alt: "Sadou accounts and groups view preview",
      },
      {
        key: "ai-connect",
        label: "AI & MCP",
        caption: "One-click MCP config for Claude Code, Codex, Cursor, and Antigravity",
        alt: "Sadou AI agent integration settings preview",
      },
    ],
  },
  platforms: {
    eyebrow: "PLATFORM MATRIX",
    title: "23 major domestic & global platforms",
    subtitle:
      "16 Chinese + 7 international platforms across video, image notes, articles, and audio. Status dots sync read-only from our public status page — zero personal data uploaded.",
    domesticTitle: "China Platforms (16)",
    overseasTitle: "Global Platforms (7)",
    contentTypeLabels: {
      video: "Video",
      image_note: "Image",
      article: "Article",
      audio: "Audio",
    },
    highRiskBadge: "Posting not available",
    officialApiBadge: "Official API",
    statusBanner: {
      loading: "Syncing 24h community health for 23 platforms…",
      liveLabel: "Live status synced",
      fallbackLabel: "Read-only public status page",
      operational: "Operational",
      degraded: "Degraded",
      outage: "Outage",
      highRisk: "Posting not available",
      noData: "Low sample",
      updatedPrefix: "Window: last 24h",
      cta: "Open Status Page",
    },
    manifestNote: "Field limits, scheduling rules, and adapter status follow engine-manifest.json and in-app settings.",
  },
  features: {
    eyebrow: "CORE CAPABILITIES",
    title: "Engineered for calm, reliable multi-platform publishing",
    subtitle:
      "More than a thin wrapper around browser scripts: a single-writer local control plane, isolated profiles, and an explicit safety state machine.",
    items: [
      {
        id: "zero-setup",
        tag: "Zero Setup",
        title: "Double-click ready, no 300 MB browser bundle",
        description:
          "Ships with a trimmed embedded Python runtime and locked dependencies — no Python, uv, or git required. Reuses your installed Chrome, Edge, or Brave with isolated per-account profiles.",
        bullets: [
          "macOS Universal (.pkg) native for Apple Silicon & Intel",
          "Windows x64 (.exe) installer preserving local data on upgrade",
          "Dedicated browser profile per account to prevent cross-login",
        ],
      },
      {
        id: "state-machine",
        tag: "Anti-Duplicate",
        title: "Stops for confirmation instead of double-posting",
        description:
          "Same-platform jobs execute serially inside short-lived worker subprocesses so a crash never takes down the daemon. Human checkpoints and unknown outcomes are first-class states.",
        bullets: [
          "waiting_human: pauses for QR login or captcha handoff",
          "unknown: post-click timeout/disconnect — never blindly retried",
          "Built-in Dry-Run simulation & single-platform retry",
        ],
      },
      {
        id: "privacy",
        tag: "Local-First Privacy",
        title: "Zero cloud cookies & opt-in transparent telemetry",
        description:
          "Cookies, browser profiles, task ledgers, and logs stay strictly inside ~/.sadou/ on your machine. Status polling is read-only; anonymous reporting is off by default.",
        bullets: [
          "SQLite WAL ledger (0700 directories / 0600 files)",
          "Inspect the exact JSON payload in Settings before opting in",
          "7-day auto log pruning & redacted diagnostic export",
        ],
      },
      {
        id: "workflow",
        tag: "Creator Workflow",
        title: "Batch scheduling, templates & webhook alerts",
        description:
          "Everything from Dashboard, Composer, Batch Publish, Drafts, and Calendar to publish templates and multi-channel notifications in one desktop app.",
        bullets: [
          "Video, image note, article, and audio publishing with cover detection",
          "Auto-detects Feishu, WeCom, DingTalk, Discord, Slack, Bark & ServerChan",
          "Ed25519 + SHA-256 signed updates deferred while jobs are running",
        ],
      },
    ],
    stateFlow: {
      queued: "queued",
      running: "running",
      waitingHuman: "waiting_human · handoff",
      unknown: "unknown · no auto-retry",
      succeeded: "succeeded",
    },
  },
  agent: {
    eyebrow: "AI AGENT READY",
    title: "Native control for Claude Code, Codex, Cursor & Antigravity",
    subtitle:
      "Ships with sadou --json CLI and sadou-mcp (stdio) MCP server. Both talk to the same local daemon as the desktop app — never writing to SQLite directly.",
    syncNote: "When an AI agent queues or retries a batch, progress and logs stream live inside the desktop UI over SSE.",
    toolsTitle: "Key MCP tools",
    tools: [
      { name: "sau_platform_status", desc: "Read-only 23-platform health check" },
      { name: "sau_plan_publish", desc: "Pre-flight check for covers, AI labels & limits" },
      { name: "sau_publish_video", desc: "Submit multi-account batch (schedule / dry_run)" },
      { name: "sau_retry_failed_batch", desc: "Retry only failed jobs (skips success & unknown)" },
      { name: "sau_resolve_unknown_job", desc: "Mark unknown jobs after manual verification" },
    ],
    skillLinkLabel: "Read full SKILL.md guide",
    tabs: {
      mcp: "MCP Config",
      cli: "CLI Usage",
      prompts: "Sample Prompts",
    },
    copyLabel: "Copy",
    copiedLabel: "Copied",
    prompts: [
      {
        label: "Check platform health",
        text: "List my connected accounts and call sau_platform_status to inspect 24h health across platforms.",
      },
      {
        label: "Dry-run publish plan",
        text: "Call sau_plan_publish first to validate publishing <video-path> to all my accounts (covers, AI disclosure, limits) without actually posting.",
      },
      {
        label: "Retry failed only",
        text: "Retry only failed jobs in batch <batch_id> via sau_retry_failed_batch — never re-post succeeded or unknown jobs.",
      },
    ],
  },
  quickStart: {
    eyebrow: "QUICK START",
    title: "Publish your first batch in three steps",
    subtitle: "No terminal setup required — install and run a safe Dry-Run first.",
    steps: [
      {
        num: "01",
        title: "Install the app",
        desc: "Download the macOS Universal (.pkg) or Windows x64 (.exe) installer from GitHub Releases. Includes sadou and sadou-mcp commands out of the box.",
      },
      {
        num: "02",
        title: "Connect accounts",
        desc: "Create accounts and sign in via QR code (X supports Official API OAuth 2.0 PKCE). Each account gets an isolated local browser profile.",
      },
      {
        num: "03",
        title: "Drop media & Dry-Run",
        desc: "Drag in videos, images, or articles, apply a template, and schedule times. Run a Dry-Run check before publishing live.",
      },
    ],
  },
  faq: {
    eyebrow: "FAQ",
    title: "Frequently asked questions",
    items: [
      {
        q: "How do I install the social-auto-upload desktop app without Python or Playwright?",
        a: "Download the macOS Universal (.pkg) or Windows x64 (.exe) installer from GitHub Releases and double-click to install. Sadou bundles a trimmed Python runtime and reuses your local Chrome, Edge, or Brave — no git, pip, uv, or 300 MB Chromium download required. See /en/install/ for the full guide.",
      },
      {
        q: "Is Sadou a free open-source bulk video publisher? How does it differ from cloud SaaS tools?",
        a: "Yes — Sadou is MIT-licensed and free with no account cap. Unlike cloud schedulers (such as Buffer, Hootsuite, or hosted tools), cookies and browser profiles stay locally inside ~/.sadou/, paired with an anti-duplicate state machine, 23 China + global platforms, and native CLI/MCP control.",
      },
      {
        q: "What should I keep in mind during the Alpha preview?",
        a: "Sadou is actively iterating and platform web layouts change frequently. Start with Dry-Run mode when testing a platform for the first time, and share feedback or redacted diagnostic zips on GitHub Issues.",
      },
      {
        q: "Why doesn't Sadou bundle its own browser?",
        a: "Bundling Chromium adds ~300 MB to every installer and can trigger stricter anti-bot checks. Reusing your locally installed Chrome, Edge, or Brave keeps downloads lean and closer to everyday browsing sessions.",
      },
      {
        q: "Can my accounts get restricted?",
        a: "Sadou lowers the risk but cannot guarantee your accounts won't be restricted. It uses your own browser and each platform's own publishing page, spreads out posts on the same platform, and never posts twice blindly. Posting too often, breaking content rules or platform changes can still lead to limits.",
      },
      {
        q: "Are my cookies, credentials, or content ever uploaded?",
        a: "No. Session state, browser profiles, task ledgers, and logs live only in ~/.sadou/ (0700/0600 permissions). Fetching public platform status is read-only; anonymous outcome & redacted crash reporting is strictly opt-in and off by default.",
      },
      {
        q: "Can it post to Xiaohongshu (RED)?",
        a: "Not at the moment. Xiaohongshu is very strict about automated posting, so to protect your account it is turned off in the app, the CLI and the MCP server.",
      },
      {
        q: "How does Sadou relate to dreammis/social-auto-upload?",
        a: "Sadou is an unofficial MIT-licensed community desktop app, CLI, and MCP server built on top of dreammis/social-auto-upload, adding a single-writer daemon, anti-duplicate state machine, 23-platform adapters, desktop UI, and signed cross-platform installers.",
      },
      {
        q: "Where can I find older versions or verify checksums?",
        a: "Every installer, release-manifest.json, and SHA256SUMS.txt is published on GitHub Releases. In-app updates verify SHA-256 checksums and Ed25519 signatures across Stable and Beta channels.",
      },
    ],
  },
  ctaFooter: {
    title: "Ready for calmer multi-platform publishing?",
    subtitle: "Free, MIT-licensed, and local-first. Grab the latest Alpha installer directly from GitHub Releases.",
    primary: "Download on GitHub Releases",
    secondary: "Browse source on GitHub",
  },
  footer: {
    tagline: "Named after “scattering beans into soldiers” — turning multi-platform distribution into a calm, local workflow.",
    columns: [
      {
        title: "Product & Guides",
        links: [
          { label: "GitHub Releases", href: LINKS.releases, external: true },
          { label: "Desktop Install Guide", href: "/en/install/" },
          { label: "Open-Source Bulk Publisher Comparison", href: "/en/batch-publish/" },
          { label: "MCP Server & CLI Guide", href: "/en/mcp/" },
          { label: "23-Platform Live Status", href: LINKS.status, external: true },
        ],
      },
      {
        title: "Developers & AI",
        links: [
          { label: "SKILL.md Agent Guide", href: LINKS.skill, external: true },
          { label: "ARCHITECTURE.md", href: LINKS.architecture, external: true },
          { label: "Telemetry Worker Source", href: `${LINKS.repo}/tree/main/telemetry-worker`, external: true },
          { label: "MIT License", href: LINKS.license, external: true },
        ],
      },
      {
        title: "Community",
        links: [
          { label: "GitHub Repository", href: LINKS.repo, external: true },
          { label: "Issues & Feedback", href: LINKS.issues, external: true },
          { label: "MakerGain Labs", href: LINKS.org, external: true },
          { label: "Upstream social-auto-upload", href: LINKS.upstream, external: true },
        ],
      },
    ],
    disclaimerTitle: "Disclaimer",
    disclaimer:
      "Sadou is an open-source publishing assistant (MIT) intended solely for creators managing their own authorized accounts and original content. It does not offer spam automation or captcha bypassing. Platform rules and risk policies may change at any time; users are responsible for complying with each platform's terms and local laws.",
    copyright: "© 2026 MakerGain Labs · MIT License",
    upstreamPrefix: "Unofficial community edition built on ",
    upstreamSuffix: " (MIT).",
  },
  statusLabelsJs: {
    operational: "Operational",
    degraded: "Degraded",
    outage: "Outage",
    high_risk: "Posting not available",
    no_data: "Low sample",
    liveSummary: "Live 24h monitoring",
    healthyCount: "operational",
    fluctuatingCount: "degraded",
    outageCount: "outage",
    offlineFallback: "Could not reach the live status endpoint right now. Open the status page to inspect directly.",
  },
};
