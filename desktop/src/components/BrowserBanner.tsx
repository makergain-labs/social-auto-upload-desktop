import { motion } from "framer-motion";
import { AlertTriangle, ExternalLink } from "lucide-react";
import type { BrowserListResponse } from "@/lib/api";

export function BrowserBanner({ info }: { info: BrowserListResponse | null }) {
  // Collapse the banner when a compatible browser is healthy so the workspace stays calm.
  if (!info || info.preferred) return null;

  return (
    <motion.div
      initial={{ opacity: 0, y: -6 }}
      animate={{ opacity: 1, y: 0 }}
      className="mb-5 rounded-xl border border-amber-300/70 bg-amber-50/70 px-4 py-3 text-xs text-amber-900 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 font-medium">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>未检测到 Chrome / Edge / Brave，请先安装其中任意一款浏览器以支持扫码登录与自动发布：</span>
        </div>
        <div className="flex items-center gap-3">
          {Object.entries(info.install_links).map(([key, url]) => (
            <a
              key={key}
              href={url}
              target="_blank"
              rel="noreferrer"
              className="inline-flex items-center gap-1 underline underline-offset-2 hover:opacity-80"
            >
              {key.toUpperCase()}
              <ExternalLink className="h-3 w-3" />
            </a>
          ))}
        </div>
      </div>
    </motion.div>
  );
}
