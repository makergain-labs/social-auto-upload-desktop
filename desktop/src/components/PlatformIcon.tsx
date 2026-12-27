import { useEffect, useState } from "react";
import { cn } from "@/lib/utils";
import { PLATFORM_LABELS, type Account } from "@/lib/api";

import baijiahaoIcon from "@/assets/platforms/baijiahao.png";
import bilibiliIcon from "@/assets/platforms/bilibili.png";
import dayuIcon from "@/assets/platforms/dayu.png";
import douyinIcon from "@/assets/platforms/douyin.png";
import kuaishouIcon from "@/assets/platforms/kuaishou.png";
import tencentIcon from "@/assets/platforms/tencent.png";
import toutiaoIcon from "@/assets/platforms/toutiao.png";
import wechatIcon from "@/assets/platforms/wechat.png";
import weiboIcon from "@/assets/platforms/weibo.png";
import xiaohongshuIcon from "@/assets/platforms/xiaohongshu.png";
import xueqiuIcon from "@/assets/platforms/xueqiu.png";
import zhihuIcon from "@/assets/platforms/zhihu.png";

interface PlatformBrandSpec {
  bg: string;
  fg: string;
  short: string;
  title: string;
}

const PLATFORM_ICON_IMAGES: Record<string, string> = {
  douyin: douyinIcon,
  kuaishou: kuaishouIcon,
  tencent: tencentIcon,
  xiaohongshu: xiaohongshuIcon,
  bilibili: bilibiliIcon,
  baijiahao: baijiahaoIcon,
  toutiao: toutiaoIcon,
  weibo: weiboIcon,
  zhihu: zhihuIcon,
  dayu: dayuIcon,
  wechat: wechatIcon,
  xueqiu: xueqiuIcon,
};

const WHITE_BG_ICON_KEYS = new Set([
  "baijiahao",
  "toutiao",
  "dayu",
  "wechat",
  "xueqiu",
  "youtube",
  "alipay",
  "xiaoyuzhou",
]);

export const PLATFORM_BRANDS: Record<string, PlatformBrandSpec> = {
  douyin: { bg: "#000000", fg: "#FFFFFF", short: "抖", title: "抖音" },
  tencent: { bg: "#FA9D3B", fg: "#FFFFFF", short: "视", title: "视频号" },
  bilibili: { bg: "#FB7299", fg: "#FFFFFF", short: "B", title: "B 站" },
  kuaishou: { bg: "#FF4906", fg: "#FFFFFF", short: "快", title: "快手" },
  baijiahao: { bg: "#FFFFFF", fg: "#2932E1", short: "百", title: "百家号" },
  toutiao: { bg: "#FFFFFF", fg: "#F85959", short: "头", title: "今日头条" },
  wechat: { bg: "#FFFFFF", fg: "#07C160", short: "公", title: "微信公众号" },
  weibo: { bg: "#FFE47B", fg: "#E6162D", short: "微", title: "微博" },
  dayu: { bg: "#FFFFFF", fg: "#FF6A00", short: "鱼", title: "大鱼号" },
  zhihu: { bg: "#0066FF", fg: "#FFFFFF", short: "知", title: "知乎" },
  alipay: { bg: "#FFFFFF", fg: "#1677FF", short: "支", title: "支付宝生活号" },
  hupu: { bg: "#E1251B", fg: "#FFFFFF", short: "虎扑", title: "虎扑" },
  xueqiu: { bg: "#FFFFFF", fg: "#1D6AE5", short: "雪", title: "雪球" },
  xiaohongshu: { bg: "#FF2442", fg: "#FFFFFF", short: "红", title: "小红书" },
  youtube: { bg: "#FFFFFF", fg: "#FF0000", short: "YT", title: "YouTube" },
  tiktok: { bg: "#000000", fg: "#FFFFFF", short: "TT", title: "TikTok" },
  instagram: { bg: "#E1306C", fg: "#FFFFFF", short: "IG", title: "Instagram" },
  facebook: { bg: "#0866FF", fg: "#FFFFFF", short: "f", title: "Facebook 个人" },
  "facebook-page": { bg: "#0866FF", fg: "#FFFFFF", short: "fp", title: "Facebook 专页" },
  x: { bg: "#0F1419", fg: "#FFFFFF", short: "𝕏", title: "X / Twitter" },
  threads: { bg: "#101010", fg: "#FFFFFF", short: "@", title: "Threads" },
  iqiyi: {
    bg: "linear-gradient(135deg, #00D632 0%, #00C284 48%, #7B4FF2 100%)",
    fg: "#FFFFFF",
    short: "爱",
    title: "爱奇艺",
  },
  xiaoyuzhou: { bg: "#FAF8F6", fg: "#0EA5E9", short: "宇", title: "小宇宙" },
};

const TIKTOK_PATH =
  "M12.525.02c1.31-.02 2.61-.01 3.91-.02c.08 1.53.63 3.09 1.75 4.17c1.12 1.11 2.7 1.62 4.24 1.79v4.03c-1.44-.05-2.89-.35-4.2-.97c-.57-.26-1.1-.59-1.62-.93c-.01 2.92.01 5.84-.02 8.75c-.08 1.4-.54 2.79-1.35 3.94c-1.31 1.92-3.58 3.17-5.91 3.21c-1.43.08-2.86-.31-4.08-1.03c-2.02-1.19-3.44-3.37-3.65-5.71c-.02-.5-.03-1-.01-1.49c.18-1.9 1.12-3.72 2.58-4.96c1.66-1.44 3.98-2.13 6.15-1.72c.02 1.48-.04 2.96-.04 4.44c-.99-.32-2.15-.23-3.02.37c-.63.41-1.11 1.04-1.36 1.75c-.21.51-.15 1.07-.14 1.61c.24 1.64 1.82 3.02 3.5 2.87c1.12-.01 2.19-.66 2.77-1.61c.19-.33.4-.67.41-1.06c.1-1.79.06-3.57.07-5.36c.01-4.03-.01-8.05.02-12.07";

const GROUP_PALETTE = [
  "#2563eb",
  "#059669",
  "#d97706",
  "#7c3aed",
  "#e11d48",
  "#0891b2",
  "#4f46e5",
  "#ca8a04",
];

export function getGroupColor(groupId: string, index?: number): string {
  if (groupId === "__ungrouped__") return "#64748b";
  if (typeof index === "number" && index >= 0) {
    return GROUP_PALETTE[index % GROUP_PALETTE.length];
  }
  let hash = 0;
  for (let i = 0; i < groupId.length; i += 1) {
    hash = (hash * 31 + groupId.charCodeAt(i)) >>> 0;
  }
  return GROUP_PALETTE[hash % GROUP_PALETTE.length];
}

function renderPlatformGlyph(platform: string, short: string) {
  switch (platform) {
    case "tiktok":
      return (
        <svg viewBox="-2 -2 28 28" className="h-[68%] w-[68%]" aria-hidden="true">
          <path d={TIKTOK_PATH} transform="translate(-1, -0.8)" fill="#25F4EE" />
          <path d={TIKTOK_PATH} transform="translate(1, 0.8)" fill="#FE2C55" />
          <path d={TIKTOK_PATH} fill="#FFFFFF" />
        </svg>
      );
    case "youtube":
      return (
        <svg viewBox="0 0 24 24" className="h-[72%] w-[72%]" fill="#FF0000" aria-hidden="true">
          <path d="M23.498 6.186a3.016 3.016 0 0 0-2.122-2.136C19.505 3.545 12 3.545 12 3.545s-7.505 0-9.377.505A3.017 3.017 0 0 0 .502 6.186C0 8.07 0 12 0 12s0 3.93.502 5.814a3.016 3.016 0 0 0 2.122 2.136c1.871.505 9.376.505 9.376.505s7.505 0 9.377-.505a3.015 3.015 0 0 0 2.122-2.136C24 15.93 24 12 24 12s0-3.93-.502-5.814zM9.545 15.568V8.432L15.818 12l-6.273 3.568z" />
        </svg>
      );
    case "facebook":
      return (
        <svg
          viewBox="0 0 24 24"
          className="h-[82%] w-[82%] self-end"
          fill="#FFFFFF"
          aria-hidden="true"
        >
          <path d="M9.101 23.691v-7.98H6.627v-3.667h2.474v-1.58c0-4.085 1.848-5.978 5.858-5.978c.401 0 .955.042 1.468.103a9 9 0 0 1 1.141.195v3.325a9 9 0 0 0-.653-.036a27 27 0 0 0-.733-.009c-.707 0-1.259.096-1.675.309a1.7 1.7 0 0 0-.679.622c-.258.42-.374.995-.374 1.602v1.57h3.717l-.393 3.667h-3.324v7.98z" />
        </svg>
      );
    case "facebook-page":
      return (
        <svg viewBox="0 0 24 24" className="h-[64%] w-[64%]" fill="none" aria-hidden="true">
          <path
            d="M6.2 4.5v15"
            stroke="#FFFFFF"
            strokeWidth="2.1"
            strokeLinecap="round"
          />
          <path
            d="M6.2 5.4h11.3c.7 0 1.1.8.6 1.4l-2.1 2.7a1 1 0 0 0 0 1.2l2.1 2.7c.5.6.1 1.4-.6 1.4H6.2V5.4Z"
            fill="#FFFFFF"
          />
        </svg>
      );
    case "instagram":
      return (
        <svg viewBox="0 0 24 24" className="h-[64%] w-[64%]" fill="#FFFFFF" aria-hidden="true">
          <path d="M12 0C8.74 0 8.333.015 7.053.072C5.775.132 4.905.333 4.14.63c-.789.306-1.459.717-2.126 1.384S.935 3.35.63 4.14C.333 4.905.131 5.775.072 7.053.012 8.333 0 8.74 0 12s.015 3.667.072 4.947c.06 1.277.261 2.148.558 2.913a5.885 5.885 0 0 0 1.384 2.126A5.868 5.868 0 0 0 4.14 23.37c.766.296 1.636.499 2.913.558C8.333 23.988 8.74 24 12 24s3.667-.015 4.947-.072c1.277-.06 2.148-.262 2.913-.558a5.898 5.898 0 0 0 2.126-1.384 5.86 5.86 0 0 0 1.384-2.126c.296-.765.499-1.636.558-2.913.06-1.28.072-1.687.072-4.947s-.015-3.667-.072-4.947c-.06-1.277-.262-2.149-.558-2.913a5.89 5.89 0 0 0-1.384-2.126A5.847 5.847 0 0 0 19.86.63c-.765-.297-1.636-.499-2.913-.558C15.667.012 15.26 0 12 0zm0 2.16c3.203 0 3.585.016 4.85.071 1.17.055 1.805.249 2.227.415.562.217.96.477 1.382.896.419.42.679.819.896 1.381.164.422.36 1.057.413 2.227.057 1.266.07 1.646.07 4.85s-.015 3.585-.074 4.85c-.061 1.17-.256 1.805-.421 2.227a3.81 3.81 0 0 1-.899 1.382 3.744 3.744 0 0 1-1.38.896c-.42.164-1.065.36-2.235.413-1.274.057-1.649.07-4.859.07-3.211 0-3.586-.015-4.859-.074-1.171-.061-1.816-.256-2.236-.421a3.716 3.716 0 0 1-1.379-.899 3.644 3.644 0 0 1-.9-1.38c-.165-.42-.359-1.065-.42-2.235-.045-1.26-.061-1.649-.061-4.844 0-3.196.016-3.586.061-4.861.061-1.17.255-1.814.42-2.234.21-.57.479-.96.9-1.381.419-.419.81-.689 1.379-.898.42-.166 1.051-.361 2.221-.421 1.275-.045 1.65-.06 4.859-.06l.045.03zm0 3.678a6.162 6.162 0 1 0 0 12.324 6.162 6.162 0 1 0 0-12.324zM12 16c-2.21 0-4-1.79-4-4s1.79-4 4-4 4 1.79 4 4-1.79 4-4 4zm7.846-10.405a1.441 1.441 0 0 1-2.88 0 1.44 1.44 0 0 1 2.88 0z" />
        </svg>
      );
    case "x":
      return (
        <svg viewBox="0 0 24 24" className="h-[56%] w-[56%]" fill="currentColor" aria-hidden="true">
          <path d="M17.5 4h2.6l-5.7 6.5L21 20h-5.2l-4.1-5.4L6.9 20H4.3l6.1-7L4 4h5.3l3.7 4.9L17.5 4Zm-.9 14.4h1.4L8.6 5.5H7.1l9.5 12.9Z" />
        </svg>
      );
    case "threads":
      return (
        <svg viewBox="0 0 24 24" className="h-[66%] w-[66%]" fill="currentColor" aria-hidden="true">
          <path d="M12.186 24h-.007c-3.581-.024-6.334-1.205-8.184-3.509C2.35 18.44 1.5 15.586 1.472 12.01v-.017c.03-3.579.879-6.43 2.525-8.482C5.845 1.205 8.6.024 12.18 0h.014c2.746.02 5.043.725 6.826 2.098c1.677 1.29 2.858 3.13 3.509 5.467l-2.04.569c-1.104-3.96-3.898-5.984-8.304-6.015c-2.91.022-5.11.936-6.54 2.717C4.307 6.504 3.616 8.914 3.589 12c.027 3.086.718 5.496 2.057 7.164c1.43 1.783 3.631 2.698 6.54 2.717c2.623-.02 4.358-.631 5.8-2.045c1.647-1.613 1.618-3.593 1.09-4.798c-.31-.71-.873-1.3-1.634-1.75c-.192 1.352-.622 2.446-1.284 3.272c-.886 1.102-2.14 1.704-3.73 1.79c-1.202.065-2.361-.218-3.259-.801c-1.063-.689-1.685-1.74-1.752-2.964c-.065-1.19.408-2.285 1.33-3.082c.88-.76 2.119-1.207 3.583-1.291a14 14 0 0 1 3.02.142c-.126-.742-.375-1.332-.75-1.757c-.513-.586-1.308-.883-2.359-.89h-.029c-.844 0-1.992.232-2.721 1.32l-1.757-1.18c.98-1.454 2.568-2.256 4.478-2.256h.044c3.194.02 5.097 1.975 5.287 5.388q.163.07.321.142c1.49.7 2.58 1.761 3.154 3.07c.797 1.82.871 4.79-1.548 7.158c-1.85 1.81-4.094 2.628-7.277 2.65Zm1.003-11.69q-.362 0-.739.021c-1.836.103-2.98.946-2.916 2.143c.067 1.256 1.452 1.839 2.784 1.767c1.224-.065 2.818-.543 3.086-3.71a10.5 10.5 0 0 0-2.215-.221z" />
        </svg>
      );
    case "iqiyi":
      return (
        <svg viewBox="0 0 24 24" className="h-full w-full" aria-hidden="true">
          <text
            x="12"
            y="12.3"
            textAnchor="middle"
            dominantBaseline="central"
            fill="#FFFFFF"
            fontSize="7.8"
            fontWeight="800"
            fontFamily="SF Pro Display, PingFang SC, Helvetica Neue, Arial, sans-serif"
            letterSpacing="-0.2"
          >
            iQIYI
          </text>
        </svg>
      );
    case "xiaoyuzhou":
      return (
        <svg viewBox="0 0 24 24" className="h-[88%] w-[88%]" fill="none" aria-hidden="true">
          <defs>
            <linearGradient id="xyz-planet-grad" x1="5" y1="6" x2="18" y2="18" gradientUnits="userSpaceOnUse">
              <stop offset="0%" stopColor="#60D5FF" />
              <stop offset="100%" stopColor="#0EA5E9" />
            </linearGradient>
          </defs>
          <g transform="rotate(-24 12 12)">
            <path
              d="M2.2 12a9.8 3.2 0 0 1 19.6 0"
              stroke="#111827"
              strokeWidth="1.9"
              strokeLinecap="round"
            />
          </g>
          <circle cx="12" cy="12" r="5.6" fill="url(#xyz-planet-grad)" />
          <g transform="rotate(-24 12 12)">
            <path
              d="M2.2 12a9.8 3.2 0 0 0 19.6 0"
              stroke="#111827"
              strokeWidth="1.9"
              strokeLinecap="round"
            />
          </g>
        </svg>
      );
    case "alipay":
      return (
        <svg
          viewBox="0 0 24 24"
          className="h-full w-full scale-[1.06]"
          fill="#1677FF"
          aria-hidden="true"
        >
          <path d="M19.695 15.07c3.426 1.158 4.203 1.22 4.203 1.22V3.846c0-2.124-1.705-3.845-3.81-3.845H3.914C1.808.001.102 1.722.102 3.846v16.31c0 2.123 1.706 3.845 3.813 3.845h16.173c2.105 0 3.81-1.722 3.81-3.845v-.157s-6.19-2.602-9.315-4.119c-2.096 2.602-4.8 4.181-7.607 4.181-4.75 0-6.361-4.19-4.112-6.949.49-.602 1.324-1.175 2.617-1.497 2.025-.502 5.247.313 8.266 1.317a16.796 16.796 0 0 0 1.341-3.302H5.781v-.952h4.799V6.975H4.77v-.953h5.81V3.591s0-.409.411-.409h2.347v2.84h5.744v.951h-5.744v1.704h4.69a19.453 19.453 0 0 1-1.986 5.06c1.424.52 2.702 1.011 3.654 1.333m-13.81-2.032c-.596.06-1.71.325-2.321.869-1.83 1.608-.735 4.55 2.968 4.55 2.151 0 4.301-1.388 5.99-3.61-2.403-1.182-4.438-2.028-6.637-1.809" />
        </svg>
      );
    case "hupu":
      return (
        <svg viewBox="0 0 24 24" className="h-full w-full" aria-hidden="true">
          <text
            x="12"
            y="12.5"
            textAnchor="middle"
            dominantBaseline="central"
            fill="#FFFFFF"
            fontSize="9.2"
            fontWeight="800"
            fontFamily="PingFang SC, Hiragino Sans GB, Microsoft YaHei, sans-serif"
            letterSpacing="-0.2"
          >
            虎扑
          </text>
        </svg>
      );
    default:
      return <span className="leading-none font-bold">{short}</span>;
  }
}

export function PlatformIcon({
  platform,
  size = "sm",
  className,
}: {
  platform: string;
  size?: "xs" | "sm" | "md" | "lg";
  className?: string;
}) {
  const key = platform.trim().toLowerCase();
  const brand = PLATFORM_BRANDS[key] ?? {
    bg: "#52525b",
    fg: "#ffffff",
    short: (platform || "?").slice(0, 1).toUpperCase(),
    title: platform,
  };
  const imgSrc = PLATFORM_ICON_IMAGES[key];
  const isWhiteBg = WHITE_BG_ICON_KEYS.has(key);
  const sizeClass =
    size === "xs"
      ? "h-4 w-4 rounded-[4px] text-[9px]"
      : size === "sm"
        ? "h-5 w-5 rounded-[6px] text-[10px]"
        : size === "md"
          ? "h-7 w-7 rounded-lg text-xs"
          : "h-9 w-9 rounded-xl text-sm";

  return (
    <span
      title={brand.title}
      style={{
        background: imgSrc
          ? isWhiteBg
            ? "#FFFFFF"
            : brand.bg
          : key === "instagram"
            ? "radial-gradient(circle at 30% 107%, #fdf497 0%, #fdf497 5%, #fd5949 45%, #d6249f 60%, #285AEB 90%)"
            : brand.bg,
        color: brand.fg,
      }}
      className={cn(
        "inline-flex shrink-0 select-none items-center justify-center overflow-hidden shadow-2xs",
        isWhiteBg
          ? "ring-1 ring-black/10 dark:ring-white/15"
          : "dark:ring-1 dark:ring-white/15",
        sizeClass,
        className,
      )}
    >
      {imgSrc ? (
        <img
          src={imgSrc}
          alt={brand.title}
          draggable={false}
          className="h-full w-full object-cover"
        />
      ) : (
        renderPlatformGlyph(key, brand.short)
      )}
    </span>
  );
}

const AVATAR_GRADIENTS = [
  "linear-gradient(135deg, #2563eb 0%, #4f46e5 100%)",
  "linear-gradient(135deg, #059669 0%, #0d9488 100%)",
  "linear-gradient(135deg, #ea580c 0%, #e11d48 100%)",
  "linear-gradient(135deg, #7c3aed 0%, #c026d3 100%)",
  "linear-gradient(135deg, #0284c7 0%, #2563eb 100%)",
  "linear-gradient(135deg, #334155 0%, #0f172a 100%)",
];

function hashIndex(seed: string, mod: number): number {
  let h = 0;
  for (let i = 0; i < seed.length; i += 1) {
    h = (h * 33 + seed.charCodeAt(i)) >>> 0;
  }
  return h % mod;
}

export function AccountAvatar({
  account,
  size = "md",
  showStatusDot = false,
  showPlatformBadge = false,
  className,
}: {
  account: Pick<Account, "id" | "platform" | "display_name" | "health_status"> & {
    platform_avatar_url?: string | null;
  };
  size?: "sm" | "md" | "lg";
  showStatusDot?: boolean;
  showPlatformBadge?: boolean;
  className?: string;
}) {
  const initial = (account.display_name || "?").trim().slice(0, 1).toUpperCase();
  const bg = AVATAR_GRADIENTS[hashIndex(account.id || account.display_name, AVATAR_GRADIENTS.length)];
  const boxClass =
    size === "sm" ? "h-7 w-7 text-[11px]" : size === "lg" ? "h-11 w-11 text-sm" : "h-9 w-9 text-xs";
  const badgeSize = size === "lg" ? "sm" : "xs";
  const avatarUrl = (account.platform_avatar_url || "").trim();
  const [imgFailed, setImgFailed] = useState(false);
  useEffect(() => {
    setImgFailed(false);
  }, [avatarUrl]);
  const showImage = Boolean(avatarUrl && /^https?:\/\//i.test(avatarUrl) && !imgFailed);

  return (
    <span className={cn("relative inline-flex shrink-0", className)}>
      <span
        style={{ background: bg }}
        className={cn(
          "inline-flex items-center justify-center overflow-hidden rounded-full font-semibold text-white shadow-2xs ring-1 ring-black/10 dark:ring-white/15",
          boxClass,
        )}
      >
        {showImage ? (
          <img
            src={avatarUrl}
            alt={account.display_name}
            referrerPolicy="no-referrer"
            className="h-full w-full rounded-full object-cover"
            onError={() => setImgFailed(true)}
          />
        ) : (
          initial
        )}
      </span>
      {showPlatformBadge && (
        <PlatformIcon
          platform={account.platform}
          size={badgeSize}
          className={cn(
            "absolute bottom-0 right-0",
            size === "sm" && "h-3.5 w-3.5 rounded-[3px]",
          )}
        />
      )}
      {showStatusDot && (() => {
        const statusLabel =
          account.health_status === "ok"
            ? "已登录"
            : account.health_status === "auth_required"
              ? "需重登"
              : "待登录";
        return (
          <span
            title={statusLabel}
            aria-label={statusLabel}
            className={cn(
              "absolute rounded-full ring-2 ring-card",
              showPlatformBadge
                ? "-left-0.5 -top-0.5"
                : size === "lg"
                  ? "bottom-0 right-0"
                  : "-bottom-0.5 -right-0.5",
              size === "sm" ? "h-2 w-2" : size === "lg" ? "h-3 w-3" : "h-2.5 w-2.5",
              account.health_status === "ok"
                ? "bg-emerald-500"
                : account.health_status === "auth_required"
                  ? "bg-amber-500"
                  : "bg-zinc-400",
            )}
          />
        );
      })()}
    </span>
  );
}

export function AccountIdentity({
  account,
  accountId,
  platform,
  displayName,
  size = "md",
  showStatusDot = false,
  className,
}: {
  account?: Pick<Account, "id" | "platform" | "display_name" | "health_status"> & {
    platform_avatar_url?: string | null;
  };
  accountId?: string;
  platform: string;
  displayName?: string;
  size?: "sm" | "md";
  showStatusDot?: boolean;
  className?: string;
}) {
  const name = displayName?.trim() || account?.display_name || accountId || "未命名账号";
  const resolvedAccount = account ?? {
    id: accountId || name,
    platform,
    display_name: name,
    health_status: "unknown",
  };
  const platformLabel =
    PLATFORM_LABELS[platform] ??
    PLATFORM_BRANDS[platform.trim().toLowerCase()]?.title ??
    platform;

  return (
    <div className={cn("flex min-w-0 items-center gap-2.5", className)}>
      <AccountAvatar
        account={resolvedAccount}
        size={size}
        showPlatformBadge={false}
        showStatusDot={Boolean(showStatusDot && account)}
      />
      <div className="min-w-0 flex-1">
        <div
          title={name}
          className={cn(
            "truncate font-semibold text-foreground",
            size === "md" ? "text-[13px]" : "text-xs",
          )}
        >
          {name}
        </div>
        <div className="mt-0.5 flex items-center gap-1 text-[11px] text-muted-foreground">
          <PlatformIcon platform={platform} size="xs" />
          <span className="truncate">{platformLabel}</span>
        </div>
      </div>
    </div>
  );
}
