import { useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import { AlertTriangle, ExternalLink, FolderOpen, Loader2, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { MOTION_TRANSITIONS } from "@/lib/motion";
import { getDesktopHost } from "@/lib/runtime";
import type { BrowserListResponse } from "@/lib/api";

const EDGE_DOWNLOAD_URL = "https://www.microsoft.com/zh-cn/edge/download";
const CHROME_CN_DOWNLOAD_URL = "https://www.google.cn/chrome/";

export function BrowserBanner({
  info,
  onConfigureBrowser,
  onRecheck,
}: {
  info: BrowserListResponse | null;
  onConfigureBrowser?: () => void;
  onRecheck?: () => Promise<void> | void;
}) {
  const [checking, setChecking] = useState(false);

  const visible = Boolean(info && !info.preferred);

  const handleRecheck = async () => {
    if (!onRecheck || checking) return;
    setChecking(true);
    try {
      await onRecheck();
    } finally {
      setChecking(false);
    }
  };

  const openDownloadUrl = async (url: string) => {
    try {
      await getDesktopHost().openExternalUrl(url);
    } catch {
      if (typeof window !== "undefined") {
        window.open(url, "_blank", "noopener,noreferrer");
      }
    }
  };

  return (
    <AnimatePresence initial={false}>
      {visible && (
        <motion.div
          key="browser-banner"
          initial={{ opacity: 0, y: -6 }}
          animate={{ opacity: 1, y: 0 }}
          exit={{ opacity: 0, y: -4, transition: MOTION_TRANSITIONS.exit }}
          transition={MOTION_TRANSITIONS.disclosure}
          className="mb-5 rounded-xl border border-amber-300/70 bg-amber-50/70 px-4 py-3 text-xs text-amber-900 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-200"
        >
          <div className="flex flex-wrap items-center justify-between gap-2.5">
            <div className="flex items-center gap-2 font-medium">
              <AlertTriangle className="h-4 w-4 shrink-0" />
              <span>
                本软件不内置浏览器。未检测到 Chrome / Edge / Brave，请先自行安装 Chrome
                等 Chromium 内核浏览器；若已安装在自定义目录，可手动指定路径。
              </span>
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <Button
                type="button"
                size="sm"
                className="h-7 bg-amber-600 text-xs text-white hover:bg-amber-700 dark:bg-amber-500 dark:text-amber-950 dark:hover:bg-amber-400"
                onClick={() => void openDownloadUrl(EDGE_DOWNLOAD_URL)}
              >
                <ExternalLink className="h-3.5 w-3.5" />
                下载 Edge
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-7 border-amber-400/70 bg-background/80 text-xs text-amber-900 hover:bg-background dark:border-amber-800 dark:text-amber-100"
                onClick={() => void openDownloadUrl(CHROME_CN_DOWNLOAD_URL)}
              >
                <ExternalLink className="h-3.5 w-3.5" />
                下载 Chrome
              </Button>
              {onConfigureBrowser && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  className="h-7 border-amber-400/70 bg-background/80 text-xs text-amber-900 hover:bg-background dark:border-amber-800 dark:text-amber-100"
                  onClick={onConfigureBrowser}
                >
                  <FolderOpen className="h-3.5 w-3.5" />
                  指定浏览器路径
                </Button>
              )}
              {onRecheck && (
                <Button
                  type="button"
                  variant="outline"
                  size="sm"
                  disabled={checking}
                  className="h-7 border-amber-400/70 bg-background/80 text-xs text-amber-900 hover:bg-background dark:border-amber-800 dark:text-amber-100"
                  onClick={() => void handleRecheck()}
                >
                  {checking ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" />
                  ) : (
                    <RefreshCw className="h-3.5 w-3.5" />
                  )}
                  重新检测
                </Button>
              )}
            </div>
          </div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
