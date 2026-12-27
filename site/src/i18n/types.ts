import desktopPackage from "../../../desktop/package.json";
import type { ScreenshotKey } from "../data/screenshots";
import type { PlatformContentType } from "../data/platforms";

export type Locale = "zh" | "en";

export const LINKS = {
  repo: "https://github.com/makergain-labs/social-auto-upload-desktop",
  releases: "https://github.com/makergain-labs/social-auto-upload-desktop/releases",
  issues: "https://github.com/makergain-labs/social-auto-upload-desktop/issues",
  skill: "https://github.com/makergain-labs/social-auto-upload-desktop/blob/main/SKILL.md",
  architecture:
    "https://github.com/makergain-labs/social-auto-upload-desktop/blob/main/docs/ARCHITECTURE.md",
  license: "https://github.com/makergain-labs/social-auto-upload-desktop/blob/main/LICENSE",
  status: "https://sadou-status.makergain.com",
  statusApi: "https://sadou-status.makergain.com/api/v1/status?window=24h",
  org: "https://github.com/makergain-labs",
  upstream: "https://github.com/dreammis/social-auto-upload",
} as const;

/** Build-time version. BaseLayout replaces it with the newest GitHub release in the browser. */
export const APP_VERSION = `v${desktopPackage.version}`;

export interface SiteCopy {
  lang: string;
  locale: Locale;
  otherLocaleLabel: string;
  otherLocaleHref: string;
  meta: {
    title: string;
    description: string;
  };
  nav: {
    brandName: string;
    brandSub: string;
    features: string;
    platforms: string;
    agent: string;
    privacy: string;
    faq: string;
    status: string;
    download: string;
    toggleTheme: string;
    openMenu: string;
  };
  hero: {
    alphaBadge: string;
    titleLine1: string;
    titleHighlight: string;
    subtitle: string;
    ctaPrimary: string;
    ctaMacHint: string;
    ctaWinHint: string;
    ctaDefaultHint: string;
    ctaGithub: string;
    ctaStatus: string;
    requirements: string;
    unofficialNote: string;
    unofficialPrefix: string;
    unofficialSuffix: string;
    previewTabs: Array<{
      key: ScreenshotKey;
      label: string;
      caption: string;
      alt: string;
    }>;
  };
  platforms: {
    eyebrow: string;
    title: string;
    subtitle: string;
    domesticTitle: string;
    overseasTitle: string;
    contentTypeLabels: Record<PlatformContentType, string>;
    highRiskBadge: string;
    officialApiBadge: string;
    statusBanner: {
      loading: string;
      liveLabel: string;
      fallbackLabel: string;
      operational: string;
      degraded: string;
      outage: string;
      highRisk: string;
      noData: string;
      updatedPrefix: string;
      cta: string;
    };
    manifestNote: string;
  };
  features: {
    eyebrow: string;
    title: string;
    subtitle: string;
    items: Array<{
      id: string;
      tag: string;
      title: string;
      description: string;
      bullets: string[];
    }>;
    stateFlow: {
      queued: string;
      running: string;
      waitingHuman: string;
      unknown: string;
      succeeded: string;
    };
  };
  agent: {
    eyebrow: string;
    title: string;
    subtitle: string;
    syncNote: string;
    toolsTitle: string;
    tools: Array<{ name: string; desc: string }>;
    skillLinkLabel: string;
    tabs: {
      mcp: string;
      cli: string;
      prompts: string;
    };
    copyLabel: string;
    copiedLabel: string;
    prompts: Array<{ label: string; text: string }>;
  };
  quickStart: {
    eyebrow: string;
    title: string;
    subtitle: string;
    steps: Array<{ num: string; title: string; desc: string }>;
  };
  faq: {
    eyebrow: string;
    title: string;
    items: Array<{ q: string; a: string }>;
  };
  ctaFooter: {
    title: string;
    subtitle: string;
    primary: string;
    secondary: string;
  };
  footer: {
    tagline: string;
    columns: Array<{
      title: string;
      links: Array<{ label: string; href: string; external?: boolean }>;
    }>;
    disclaimerTitle: string;
    disclaimer: string;
    copyright: string;
    upstreamPrefix: string;
    upstreamSuffix: string;
  };
  statusLabelsJs: {
    operational: string;
    degraded: string;
    outage: string;
    high_risk: string;
    no_data: string;
    liveSummary: string;
    healthyCount: string;
    fluctuatingCount: string;
    outageCount: string;
    offlineFallback: string;
  };
}
