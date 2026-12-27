import { LINKS, type SiteCopy } from "./types";

export const zhCopy: SiteCopy = {
  lang: "zh-CN",
  locale: "zh",
  otherLocaleLabel: "EN",
  otherLocaleHref: "/en/",
  meta: {
    title: "撒豆自动投稿 (social-auto-upload-desktop) — 开源免费的 23 平台批量投稿软件桌面版、CLI 与 MCP",
    description:
      "免费开源的 social-auto-upload 桌面版本（social-auto-upload-desktop），免配 Python 与 Playwright 双击安装。支持抖音、视频号、B 站、快手、YouTube、TikTok、X 等 23 平台批量定时发布，Cookie 零上云，原生支持 Claude Code / Cursor MCP 自动投稿。",
  },
  nav: {
    brandName: "撒豆自动投稿",
    brandSub: "Sadou",
    features: "核心特性",
    platforms: "23 平台",
    agent: "AI / MCP",
    privacy: "隐私安全",
    faq: "常见问题",
    status: "实时状态",
    download: "前往下载",
    toggleTheme: "切换浅色/深色主题",
    openMenu: "展开菜单",
  },
  hero: {
    alphaBadge: `开源免费 · MIT · social-auto-upload-desktop`,
    titleLine1: "一条内容，",
    titleHighlight: "撒豆分发 23 个平台",
    subtitle:
      "开源免费的 social-auto-upload 桌面版（social-auto-upload-desktop），免配 Python 与 Playwright 双击安装。这款本地多平台批量投稿软件内嵌 Python 运行时、复用本机 Chrome、Cookie 零上云，支持 23 个国内外平台批量定时发布，并内置 CLI 与 MCP Server。",
    ctaPrimary: "前往 GitHub Releases 下载",
    ctaMacHint: "已为你识别 macOS：推荐下载 Sadou-mac-*.pkg（Apple Silicon / Intel 通用）",
    ctaWinHint: "已为你识别 Windows：推荐下载 Sadou-Setup-*.exe（x64）",
    ctaDefaultHint: "提供 macOS 通用安装包 (.pkg) 与 Windows x64 安装包 (.exe)",
    ctaGithub: "GitHub 仓库",
    ctaStatus: "平台气象台",
    requirements: "需本机已安装 Chrome（兼容 Edge / Brave）· macOS 14.0+ / Windows 10/11 x64 · 首次上手建议开启 Dry-Run 演练",
    unofficialNote: "非官方社区开源版",
    unofficialPrefix: "基于 MIT 开源项目 ",
    unofficialSuffix: " 构建的桌面端、CLI 与 MCP Server。",
    previewTabs: [
      {
        key: "dashboard",
        label: "工作台",
        caption: "统一查看排期计划、草稿数量、KPI 指标与正式发布趋势",
        alt: "撒豆自动投稿桌面工作台界面预览",
      },
      {
        key: "composer",
        label: "新建投稿",
        caption: "支持视频、图文、文章、音频四形态，自动识别封面比例与 SHA-256",
        alt: "撒豆自动投稿新建投稿界面预览",
      },
      {
        key: "tasks",
        label: "任务中心",
        caption: "防重投安全状态机、完整发布台账与单平台失败一键补投",
        alt: "撒豆自动投稿任务中心界面预览",
      },
      {
        key: "accounts",
        label: "账号与分组",
        caption: "23 平台独立浏览器 Profile 隔离管理，多分组互不串号",
        alt: "撒豆自动投稿账号与分组管理界面预览",
      },
      {
        key: "ai-connect",
        label: "AI 与 MCP",
        caption: "一键复制 Claude Code / Codex / Cursor / Antigravity MCP 配置",
        alt: "撒豆自动投稿 AI Agent 接入配置界面预览",
      },
    ],
  },
  platforms: {
    eyebrow: "PLATFORM MATRIX",
    title: "覆盖 23 个国内外主流平台",
    subtitle: "国内 16 个 + 海外 7 个，涵盖视频、图文、文章与音频四种内容形态。状态灯实时联动公开平台气象台，不上报任何个人数据。",
    domesticTitle: "国内平台（16）",
    overseasTitle: "海外平台（7）",
    contentTypeLabels: {
      video: "视频",
      image_note: "图文",
      article: "文章",
      audio: "音频",
    },
    highRiskBadge: "暂不支持投稿",
    officialApiBadge: "官方 API",
    statusBanner: {
      loading: "正在同步 23 平台近 24 小时实时状态…",
      liveLabel: "实时状态已同步",
      fallbackLabel: "默认只读拉取公开气象台",
      operational: "正常",
      degraded: "波动",
      outage: "异常",
      highRisk: "暂不支持投稿",
      noData: "样本不足",
      updatedPrefix: "统计窗口：近 24h",
      cta: "打开平台气象台",
    },
    manifestNote: "各平台字段上限、排期规则与引擎适配状态以仓库 engine-manifest.json 及应用内设置页为准。",
  },
  features: {
    eyebrow: "CORE CAPABILITIES",
    title: "专为可控、稳妥的多平台分发而设计",
    subtitle: "不只是把网页脚本套个壳，而是用单写者台账、隔离空间与显式状态机，把“发片”变成可靠的工作流。",
    items: [
      {
        id: "zero-setup",
        tag: "零环境配置",
        title: "双击即用，不打包 300 MB 浏览器",
        description:
          "安装包内嵌裁剪后的独立 Python 运行时与锁定依赖，无需折腾 Python、uv 或 git。直接复用本机 Chrome / Edge / Brave，并为每个账号分配独立隔离空间。",
        bullets: [
          "macOS Universal (.pkg) 原生支持 Apple Silicon 与 Intel",
          "Windows x64 (.exe) 一键安装与覆盖升级保留数据",
          "每个账号独立浏览器 Profile，彻底避免串号",
        ],
      },
      {
        id: "state-machine",
        tag: "防重投状态机",
        title: "宁可停下等你确认，绝不盲目重投",
        description:
          "同平台任务串行执行，每次上传在独立短命子进程中运行，单任务崩溃互不拖垮主服务。显式区分人工接力与结果未知状态。",
        bullets: [
          "waiting_human：遇到扫码或滑块时暂停，人工接力继续",
          "unknown：点击发布后断连或超时，永不自动重复发布",
          "内置 Dry-Run 演练与单平台失败一键补投",
        ],
      },
      {
        id: "privacy",
        tag: "本地优先 & 隐私",
        title: "Cookie 零上云，透明遥测默认关闭",
        description:
          "所有登录态、浏览器 Profile、台账与运行日志仅保存在本机 ~/.sadou/。公开气象台默认仅只读拉取状态灯，匿名上报严格 Opt-in。",
        bullets: [
          "SQLite WAL 本地台账（0700 目录 / 0600 文件）",
          "设置页可实时预览匿名上报将发送的 JSON 原文",
          "7 天日志自动清理，支持一键导出脱敏日志包",
        ],
      },
      {
        id: "workflow",
        tag: "创作者工作流",
        title: "从批量排期到多渠道群机器人提醒",
        description:
          "完整提供工作台、新建投稿、批量投稿、草稿箱、发布日历、投稿记录与发布模板，覆盖日常创作者全流程。",
        bullets: [
          "支持视频 / 图文 / 文章 / 音频四形态与多比例封面自动识别",
          "自动识别飞书、企微、钉钉、Discord、Slack、Bark、Server酱 Webhook",
          "Ed25519 + SHA-256 签名更新，发片期间自动延后安装",
        ],
      },
    ],
    stateFlow: {
      queued: "排队中",
      running: "执行中",
      waitingHuman: "waiting_human · 人工接力",
      unknown: "unknown · 禁止盲目重投",
      succeeded: "已发布",
    },
  },
  agent: {
    eyebrow: "AI AGENT READY",
    title: "原生直连 Claude Code、Codex、Cursor 与 Antigravity",
    subtitle:
      "内置 sadou --json CLI 与 sadou-mcp（stdio）MCP Server，与桌面端 100% 状态同源、共享同一本地守护进程，绝不直写数据库。",
    syncNote: "当你让 AI Agent 发起投稿或补投时，桌面端界面会通过 SSE 实时同步任务进度与日志。",
    toolsTitle: "核心 MCP 工具一览",
    tools: [
      { name: "sau_platform_status", desc: "只读查询 23 平台聚合健康度" },
      { name: "sau_plan_publish", desc: "发布前预检：封面、AI 声明与平台限制" },
      { name: "sau_publish_video", desc: "提交多账号视频批次（支持定时与 dry_run）" },
      { name: "sau_retry_failed_batch", desc: "仅补投 failed，跳过 success 与 unknown" },
      { name: "sau_resolve_unknown_job", desc: "人工核对后标记 unknown 任务终态" },
    ],
    skillLinkLabel: "阅读完整 SKILL.md 规范",
    tabs: {
      mcp: "MCP 配置",
      cli: "CLI 命令",
      prompts: "示例指令",
    },
    copyLabel: "复制",
    copiedLabel: "已复制",
    prompts: [
      {
        label: "检查平台健康",
        text: "查看我已绑定的账号，并调用 sau_platform_status 检查各平台最近 24 小时的健康状态。",
      },
      {
        label: "发片前演练",
        text: "先调用 sau_plan_publish，检查把 <视频路径> 发到我所有账号的计划（封面、AI 声明和平台限制），先不要真发。",
      },
      {
        label: "安全补投失败项",
        text: "只补投批次 <batch_id> 里失败的任务（sau_retry_failed_batch），不要重复发已成功或 unknown 状态的任务。",
      },
    ],
  },
  quickStart: {
    eyebrow: "QUICK START",
    title: "三步发出你的第一条多平台内容",
    subtitle: "零命令行门槛，装完即可开始体验 Dry-Run 演练。",
    steps: [
      {
        num: "01",
        title: "下载并安装",
        desc: "前往 GitHub Releases 下载 macOS 通用包（.pkg）或 Windows x64 安装包（.exe），双击完成安装；自动附带 sadou 与 sadou-mcp 命令。",
      },
      {
        num: "02",
        title: "创建账号并登录",
        desc: "在「账号管理」中添加平台账号并扫码登录（X 支持官方 API OAuth 2.0 一键授权）。每个账号独享隔离浏览器目录，互不串号。",
      },
      {
        num: "03",
        title: "拖入素材，先演练再发布",
        desc: "在「新建投稿」或「批量投稿」中拖入素材、套用发布模板并设置北京时间排期。建议首次勾选 Dry-Run 演练确认无误后正式发出。",
      },
    ],
  },
  faq: {
    eyebrow: "FAQ",
    title: "常见问题",
    items: [
      {
        q: "social-auto-upload 桌面版怎么安装？还需要配置 Python 和 Playwright 吗？",
        a: "不需要。撒豆自动投稿（social-auto-upload-desktop）安装包已内嵌独立裁剪的 Python 运行时，并直接复用你本机已安装的 Chrome / Edge / Brave。前往 GitHub Releases 下载 macOS 通用包（.pkg）或 Windows x64 安装包（.exe）双击即可安装，无需 git、pip、uv 或额外下载 300 MB 浏览器。完整图文步骤见 /install/ 安装教程页。",
      },
      {
        q: "撒豆自动投稿是完全免费的批量投稿软件吗？和商业多平台分发工具有什么区别？",
        a: "是的，撒豆自动投稿采用 MIT 开源协议，永久免费且不限制本地账号数量。与传统商业云端分发 SaaS 相比，所有 Cookie 与浏览器 Profile 仅保存在你的电脑本地（~/.sadou/），不经第三方云端中转；同时提供防重投状态机、macOS/Windows 原生桌面端、国内与出海 23 平台覆盖，以及 CLI / MCP 自动投稿能力。",
      },
      {
        q: "目前处于 Alpha 预览版，日常使用要注意什么？",
        a: "项目正在快速迭代，界面与部分平台适配可能随平台网页改版持续调整。首次上手某个平台时，建议先开启内置的 Dry-Run 演练模式；遇到问题欢迎到 GitHub Issues 反馈并附上脱敏日志包。",
      },
      {
        q: "用它发稿，账号会被限制吗？",
        a: "能降低风险，但不保证账号不被限制。软件用你自己的浏览器和平台自带的发布页面，同平台账号会自动错开时间，也不会重复发。发得太频繁、内容违规或平台改规则，都可能让账号受限。",
      },
      {
        q: "为什么不打包内置浏览器？",
        a: "打包 Chromium 会让安装包暴涨约 300 MB，且容易触发平台风控指纹异常。撒豆直接复用你本机已安装的 Chrome / Edge / Brave，既大幅缩小安装包体积，也更贴近正常日常浏览环境。",
      },
      {
        q: "我的 Cookie、账号密码和稿件会上传吗？",
        a: "不会。账号登录态、浏览器 Profile、台账与运行日志全部保存在你电脑本地的 ~/.sadou/ 目录（0700/0600 权限）。桌面端默认仅只读拉取公开的 23 平台状态灯；匿名投稿结果与脱敏崩溃摘要上报默认关闭，需你主动开启（严格 Opt-in）。",
      },
      {
        q: "可以自动发小红书吗？",
        a: "暂时不可以。小红书对自动发布管得很严，为了保护你的账号，软件、命令行和 AI 助手里都不能发小红书。",
      },
      {
        q: "这个项目与 dreammis/social-auto-upload 是什么关系？",
        a: "撒豆自动投稿（Sadou）是基于 MIT 开源项目 dreammis/social-auto-upload 构建的非官方社区开源桌面端、CLI 与 MCP Server，在此基础上重构了本地单写者控制面、防重投状态机、多平台适配器、桌面工作台与自动打包发布流程。",
      },
      {
        q: "如何下载历史版本或验证安装包完整性？",
        a: "所有版本的安装包、release-manifest.json 与 SHA256SUMS.txt 均统一发布在 GitHub Releases 页面。应用内也支持 Stable / Beta 更新通道的 SHA-256 与 Ed25519 签名校验。",
      },
    ],
  },
  ctaFooter: {
    title: "准备好把多平台投稿变得更省心了吗？",
    subtitle: "免费、MIT 协议开源、数据留在本地。前往 GitHub Releases 获取最新 Alpha 预览版安装包。",
    primary: "前往 GitHub Releases 下载",
    secondary: "在 GitHub 查看源码",
  },
  footer: {
    tagline: "取意“撒豆成兵”——把一次多平台分发变成轻松、透明、可控的本地工作流。",
    columns: [
      {
        title: "产品与指南",
        links: [
          { label: "GitHub Releases 下载", href: LINKS.releases, external: true },
          { label: "social-auto-upload 桌面版安装教程", href: "/install/" },
          { label: "开源免费批量投稿软件对比", href: "/batch-publish/" },
          { label: "AI Agent 与 MCP 自动投稿指南", href: "/mcp/" },
          { label: "23 平台实时状态", href: LINKS.status, external: true },
        ],
      },
      {
        title: "开发者与 AI",
        links: [
          { label: "SKILL.md Agent 规范", href: LINKS.skill, external: true },
          { label: "架构说明 ARCHITECTURE.md", href: LINKS.architecture, external: true },
          { label: "遥测 Worker 源码", href: `${LINKS.repo}/tree/main/telemetry-worker`, external: true },
          { label: "MIT 许可证", href: LINKS.license, external: true },
        ],
      },
      {
        title: "社区",
        links: [
          { label: "GitHub 仓库", href: LINKS.repo, external: true },
          { label: "问题与建议 (Issues)", href: LINKS.issues, external: true },
          { label: "MakerGain Labs", href: LINKS.org, external: true },
          { label: "上游 social-auto-upload", href: LINKS.upstream, external: true },
        ],
      },
    ],
    disclaimerTitle: "免责声明",
    disclaimer:
      "撒豆自动投稿为社区开源的多平台内容发布辅助工具（MIT 协议），仅用于帮助创作者管理自己合法拥有的账号与原创内容，不提供批量营销、代发或绕过平台验证的能力。各平台规则与风控策略可能随时调整，请遵守平台服务条款与当地法律法规；因违规内容、高频操作或平台规则变化导致的风险由使用者自行承担。",
    copyright: "© 2026 MakerGain Labs · MIT License",
    upstreamPrefix: "基于 ",
    upstreamSuffix: "（MIT）构建的非官方社区版。",
  },
  statusLabelsJs: {
    operational: "正常",
    degraded: "波动",
    outage: "异常",
    high_risk: "暂不支持投稿",
    no_data: "样本不足",
    liveSummary: "近 24h 实时监测中",
    healthyCount: "正常",
    fluctuatingCount: "波动",
    outageCount: "异常",
    offlineFallback: "暂时无法连上实时状态接口，可点击右侧直达平台气象台查看。",
  },
};
