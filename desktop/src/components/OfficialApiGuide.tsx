import { BookOpen, ChevronDown, ExternalLink } from "lucide-react";

interface GuideLink {
  label: string;
  url: string;
}

const YOUTUBE_LINKS: GuideLink[] = [
  { label: "Google Cloud 控制台", url: "https://console.cloud.google.com/" },
  { label: "YouTube API 文档", url: "https://developers.google.com/youtube/v3/getting-started" },
  { label: "videos.insert", url: "https://developers.google.com/youtube/v3/docs/videos/insert" },
];

const THREADS_LINKS: GuideLink[] = [
  { label: "Meta 开发者后台", url: "https://developers.facebook.com/apps/" },
  { label: "Threads API 快速开始", url: "https://developers.facebook.com/docs/threads/get-started" },
  { label: "媒体规范", url: "https://developers.facebook.com/docs/threads/posts" },
];

/** Auto-extract client_id / client_secret when user pastes Google client_secret JSON into Client ID field. */
export function tryExtractGoogleClientSecret(
  raw: string,
): { clientId: string; clientSecret: string } | null {
  const text = raw.trim();
  if (!text.startsWith("{") || !text.endsWith("}")) return null;
  try {
    const parsed = JSON.parse(text) as Record<string, unknown>;
    const section =
      (parsed.installed as Record<string, unknown> | undefined) ??
      (parsed.web as Record<string, unknown> | undefined) ??
      parsed;
    const clientId = typeof section.client_id === "string" ? section.client_id.trim() : "";
    const clientSecret =
      typeof section.client_secret === "string" ? section.client_secret.trim() : "";
    if (!clientId) return null;
    return { clientId, clientSecret };
  } catch {
    return null;
  }
}

export function OfficialApiGuideTrigger({
  open,
  onToggle,
}: {
  open: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onToggle}
      aria-expanded={open}
      className="inline-flex shrink-0 items-center gap-1 rounded-md px-1.5 py-0.5 text-[11px] text-muted-foreground transition-colors hover:bg-muted/70 hover:text-foreground"
    >
      <BookOpen className="h-3 w-3" />
      <span>申请教程</span>
      <ChevronDown className={`h-3 w-3 transition-transform ${open ? "rotate-180" : ""}`} />
    </button>
  );
}

export function OfficialApiGuideBody({ platform }: { platform: "youtube" | "threads" }) {
  const isYouTube = platform === "youtube";
  const links = isYouTube ? YOUTUBE_LINKS : THREADS_LINKS;

  return (
    <div className="space-y-1.5 rounded-lg border border-border/70 bg-card/80 p-2.5 text-[11px] leading-relaxed text-muted-foreground">
      {isYouTube ? (
        <ol className="list-decimal space-y-0.5 pl-4">
          <li>Google Cloud 启用 <strong>YouTube Data API v3</strong>，并在 OAuth 同意屏幕添加你的邮箱为测试用户。</li>
          <li>在 Google 后台点<strong>“发布应用”</strong>。不点的话，授权 7 天后就会失效。</li>
          <li>创建 <strong>OAuth 客户端 ID</strong>（推荐 Desktop app；Web 应用填 <code>http://127.0.0.1:8788/callback</code>）。</li>
          <li>下载 JSON 直接粘贴到 Client ID 输入框即可自动填充，再点「一键授权」。</li>
        </ol>
      ) : (
        <ol className="list-decimal space-y-0.5 pl-4">
          <li>Meta 开发者后台创建应用并选择 <strong>Access the Threads API</strong>。</li>
          <li>添加账号为 <strong>Threads Tester</strong>，并在手机 Threads App「网站权限 → 邀请」中接受。</li>
          <li>用 <strong>User Token Generator</strong> 生成长期 Token 填入即可；未配公网前缀时本地视频自动回退浏览器。</li>
        </ol>
      )}
      <div className="flex flex-wrap items-center gap-1.5 pt-0.5">
        {links.map((link) => (
          <a
            key={link.url}
            href={link.url}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 rounded border border-border bg-surface-subtle px-1.5 py-0.5 text-[10px] font-medium text-foreground hover:border-primary/40 hover:text-primary"
          >
            <span>{link.label}</span>
            <ExternalLink className="h-2.5 w-2.5" />
          </a>
        ))}
        <span className="text-[10px] text-muted-foreground/75">
          docs/guides/overseas-official-api-setup.md
        </span>
      </div>
    </div>
  );
}
