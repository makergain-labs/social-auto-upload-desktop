import type { ImageMetadata } from "astro";

import baijiahaoIcon from "../assets/_synced/platforms/baijiahao.png";
import bilibiliIcon from "../assets/_synced/platforms/bilibili.png";
import dayuIcon from "../assets/_synced/platforms/dayu.png";
import douyinIcon from "../assets/_synced/platforms/douyin.png";
import kuaishouIcon from "../assets/_synced/platforms/kuaishou.png";
import tencentIcon from "../assets/_synced/platforms/tencent.png";
import toutiaoIcon from "../assets/_synced/platforms/toutiao.png";
import wechatIcon from "../assets/_synced/platforms/wechat.png";
import weiboIcon from "../assets/_synced/platforms/weibo.png";
import xiaohongshuIcon from "../assets/_synced/platforms/xiaohongshu.png";
import xueqiuIcon from "../assets/_synced/platforms/xueqiu.png";
import zhihuIcon from "../assets/_synced/platforms/zhihu.png";

export type PlatformContentType = "video" | "image_note" | "article" | "audio";

export interface PlatformSpec {
  key: string;
  zhName: string;
  enName: string;
  region: "domestic" | "overseas";
  contentTypes: PlatformContentType[];
  brandBg: string;
  brandFg: string;
  whiteBg?: boolean;
  instagramGradient?: boolean;
  icon?: ImageMetadata;
  highRisk?: boolean;
  officialApi?: boolean;
  noteZh?: string;
  noteEn?: string;
}

export const PLATFORMS: PlatformSpec[] = [
  // Domestic (16)
  {
    key: "douyin",
    zhName: "抖音",
    enName: "Douyin",
    region: "domestic",
    contentTypes: ["video", "image_note"],
    brandBg: "#000000",
    brandFg: "#FFFFFF",
    icon: douyinIcon,
  },
  {
    key: "tencent",
    zhName: "视频号",
    enName: "WeChat Channels",
    region: "domestic",
    contentTypes: ["video"],
    brandBg: "#FA9D3B",
    brandFg: "#FFFFFF",
    icon: tencentIcon,
  },
  {
    key: "bilibili",
    zhName: "B 站",
    enName: "Bilibili",
    region: "domestic",
    contentTypes: ["video"],
    brandBg: "#FB7299",
    brandFg: "#FFFFFF",
    icon: bilibiliIcon,
  },
  {
    key: "kuaishou",
    zhName: "快手",
    enName: "Kuaishou",
    region: "domestic",
    contentTypes: ["video", "image_note"],
    brandBg: "#FF4906",
    brandFg: "#FFFFFF",
    icon: kuaishouIcon,
  },
  {
    key: "baijiahao",
    zhName: "百家号",
    enName: "Baijiahao",
    region: "domestic",
    contentTypes: ["video"],
    brandBg: "#FFFFFF",
    brandFg: "#2932E1",
    whiteBg: true,
    icon: baijiahaoIcon,
  },
  {
    key: "toutiao",
    zhName: "今日头条",
    enName: "Toutiao",
    region: "domestic",
    contentTypes: ["video", "image_note", "article"],
    brandBg: "#FFFFFF",
    brandFg: "#F85959",
    whiteBg: true,
    icon: toutiaoIcon,
    noteZh: "含视频 16:9 封面与定时排期",
    noteEn: "16:9 video cover & scheduling",
  },
  {
    key: "wechat",
    zhName: "微信公众号",
    enName: "WeChat Official Account",
    region: "domestic",
    contentTypes: ["article"],
    brandBg: "#FFFFFF",
    brandFg: "#07C160",
    whiteBg: true,
    icon: wechatIcon,
  },
  {
    key: "weibo",
    zhName: "微博",
    enName: "Weibo",
    region: "domestic",
    contentTypes: ["video"],
    brandBg: "#FFE47B",
    brandFg: "#E6162D",
    icon: weiboIcon,
  },
  {
    key: "dayu",
    zhName: "大鱼号",
    enName: "Dayu",
    region: "domestic",
    contentTypes: ["video", "article"],
    brandBg: "#FFFFFF",
    brandFg: "#FF6A00",
    whiteBg: true,
    icon: dayuIcon,
  },
  {
    key: "zhihu",
    zhName: "知乎",
    enName: "Zhihu",
    region: "domestic",
    contentTypes: ["video", "article"],
    brandBg: "#0066FF",
    brandFg: "#FFFFFF",
    icon: zhihuIcon,
  },
  {
    key: "alipay",
    zhName: "支付宝生活号",
    enName: "Alipay Life",
    region: "domestic",
    contentTypes: ["video"],
    brandBg: "#FFFFFF",
    brandFg: "#1677FF",
    whiteBg: true,
  },
  {
    key: "hupu",
    zhName: "虎扑",
    enName: "Hupu",
    region: "domestic",
    contentTypes: ["video"],
    brandBg: "#E1251B",
    brandFg: "#FFFFFF",
  },
  {
    key: "xueqiu",
    zhName: "雪球",
    enName: "Xueqiu",
    region: "domestic",
    contentTypes: ["article"],
    brandBg: "#FFFFFF",
    brandFg: "#1D6AE5",
    whiteBg: true,
    icon: xueqiuIcon,
  },
  {
    key: "iqiyi",
    zhName: "爱奇艺",
    enName: "iQIYI",
    region: "domestic",
    contentTypes: ["video"],
    brandBg: "linear-gradient(135deg, #00D632 0%, #00C284 48%, #7B4FF2 100%)",
    brandFg: "#FFFFFF",
  },
  {
    key: "xiaoyuzhou",
    zhName: "小宇宙",
    enName: "Xiaoyuzhou",
    region: "domestic",
    contentTypes: ["audio"],
    brandBg: "#FAF8F6",
    brandFg: "#0EA5E9",
    whiteBg: true,
  },
  {
    key: "xiaohongshu",
    zhName: "小红书",
    enName: "Xiaohongshu",
    region: "domestic",
    contentTypes: ["video", "image_note"],
    brandBg: "#FF2442",
    brandFg: "#FFFFFF",
    icon: xiaohongshuIcon,
    highRisk: true,
    noteZh: "默认高风控保护，需手动确认启用",
    noteEn: "High-risk guard on by default (opt-in)",
  },

  // Overseas (7)
  {
    key: "youtube",
    zhName: "YouTube",
    enName: "YouTube",
    region: "overseas",
    contentTypes: ["video"],
    brandBg: "#FFFFFF",
    brandFg: "#FF0000",
    whiteBg: true,
  },
  {
    key: "tiktok",
    zhName: "TikTok",
    enName: "TikTok",
    region: "overseas",
    contentTypes: ["video", "image_note"],
    brandBg: "#000000",
    brandFg: "#FFFFFF",
    noteZh: "TikTok Studio · 含封面与排期",
    noteEn: "TikTok Studio · cover & scheduling",
  },
  {
    key: "instagram",
    zhName: "Instagram",
    enName: "Instagram",
    region: "overseas",
    contentTypes: ["video", "image_note"],
    brandBg: "#E1306C",
    brandFg: "#FFFFFF",
    instagramGradient: true,
  },
  {
    key: "facebook",
    zhName: "Facebook 个人",
    enName: "Facebook Profile",
    region: "overseas",
    contentTypes: ["video", "image_note"],
    brandBg: "#0866FF",
    brandFg: "#FFFFFF",
  },
  {
    key: "facebook-page",
    zhName: "Facebook 专页",
    enName: "Facebook Page",
    region: "overseas",
    contentTypes: ["video", "image_note"],
    brandBg: "#0866FF",
    brandFg: "#FFFFFF",
  },
  {
    key: "threads",
    zhName: "Threads",
    enName: "Threads",
    region: "overseas",
    contentTypes: ["video", "image_note"],
    brandBg: "#101010",
    brandFg: "#FFFFFF",
  },
  {
    key: "x",
    zhName: "X / Twitter",
    enName: "X / Twitter",
    region: "overseas",
    contentTypes: ["video", "image_note"],
    brandBg: "#0F1419",
    brandFg: "#FFFFFF",
    officialApi: true,
    noteZh: "X API v2 + OAuth 2.0 PKCE 一键授权",
    noteEn: "X API v2 + OAuth 2.0 PKCE (no cookies)",
  },
];

export const DOMESTIC_PLATFORMS = PLATFORMS.filter((p) => p.region === "domestic");
export const OVERSEAS_PLATFORMS = PLATFORMS.filter((p) => p.region === "overseas");

export const TIKTOK_SVG_PATH =
  "M12.525.02c1.31-.02 2.61-.01 3.91-.02c.08 1.53.63 3.09 1.75 4.17c1.12 1.11 2.7 1.62 4.24 1.79v4.03c-1.44-.05-2.89-.35-4.2-.97c-.57-.26-1.1-.59-1.62-.93c-.01 2.92.01 5.84-.02 8.75c-.08 1.4-.54 2.79-1.35 3.94c-1.31 1.92-3.58 3.17-5.91 3.21c-1.43.08-2.86-.31-4.08-1.03c-2.02-1.19-3.44-3.37-3.65-5.71c-.02-.5-.03-1-.01-1.49c.18-1.9 1.12-3.72 2.58-4.96c1.66-1.44 3.98-2.13 6.15-1.72c.02 1.48-.04 2.96-.04 4.44c-.99-.32-2.15-.23-3.02.37c-.63.41-1.11 1.04-1.36 1.75c-.21.51-.15 1.07-.14 1.61c.24 1.64 1.82 3.02 3.5 2.87c1.12-.01 2.19-.66 2.77-1.61c.19-.33.4-.67.41-1.06c.1-1.79.06-3.57.07-5.36c.01-4.03-.01-8.05.02-12.07";
