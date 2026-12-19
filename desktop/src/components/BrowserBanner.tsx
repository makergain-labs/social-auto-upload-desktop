import { motion } from "framer-motion";
import { AlertTriangle, CheckCircle2, ExternalLink } from "lucide-react";
import type { BrowserListResponse } from "@/lib/api";

export function BrowserBanner({ info }: { info: BrowserListResponse | null }) {
  if (!info) return null;

  if (info.preferred) {
    return (
      <motion.div
        initial={{ opacity: 0, y: -6 }}
        animate={{ opacity: 1, y: 0 }}
        title={info.preferred.executable_path}
        className="mb-5 flex items-center justify-between rounded-xl border border-border bg-card px-4 py-2.5 text-xs"
      >
        <div className="flex items-center gap-2 text-muted-foreground">
          <CheckCircle2 className="h-3.5 w-3.5 text-emerald-600 dark:text-emerald-400" />
          <span>
            已连接本机 <strong className="font-medium text-foreground">{info.preferred.name}</strong>
          </span>
          <span className="hidden text-[11px] opacity-80 sm:inline">
            · 每个账号独立空间，不碰你的日常浏览器记录
          </span>
        </div>
        <span className="shrink-0 rounded-full border border-border bg-secondary px-2.5 py-0.5 text-[10px] font-medium">
          隐私隔离已开启
        </span>
      </motion.div>
    );
  }

  return (
    <motion.div
      initial={{ opacity: 0, y: -6 }}
      animate={{ opacity: 1, y: 0 }}
      className="mb-5 rounded-xl border border-amber-300/70 bg-amber-50/70 px-4 py-3 text-xs text-amber-900 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex items-center gap-2 font-medium">
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span>未检测到 Chrome / Edge / Brave，请先安装其中任意一款浏览器：</span>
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
