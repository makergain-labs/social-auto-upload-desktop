import { motion } from "framer-motion";
import { MOTION_SPRINGS } from "@/lib/motion";
import {
  FileEdit,
  Home,
  Layers,
  ListTodo,
  Moon,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Settings,
  Sun,
  Users,
} from "lucide-react";
import { cn } from "@/lib/utils";
import { BrandLogo, type BrandLogoMood } from "@/components/BrandLogo";
import {
  FontScalePopover,
  type UiFontScalePreset,
} from "@/components/FontScalePopover";
import type { HealthInfo, TelemetryStateResponse } from "@/lib/api";
import { getVersionStage } from "@/lib/version";

export type NavKey =
  | "dashboard"
  | "publish"
  | "batch"
  | "drafts"
  | "logs"
  | "accounts"
  | "settings";

const PRIMARY_NAV_ITEMS: Array<{ key: NavKey; label: string; icon: typeof Home }> = [
  { key: "dashboard", label: "工作台", icon: Home },
  { key: "drafts", label: "草稿箱", icon: FileEdit },
  { key: "logs", label: "任务中心", icon: ListTodo },
];

const MANAGE_NAV_ITEMS: Array<{ key: NavKey; label: string; icon: typeof Home }> = [
  { key: "accounts", label: "账号与分组", icon: Users },
];

export function Sidebar({
  active,
  onSelect,
  onOpenAttentionLogs,
  health,
  sseConnected,
  dark,
  onToggleTheme,
  collapsed,
  onToggleCollapse,
  draftCount = 0,
  waitingDraftCount = 0,
  attentionCount = 0,
  expiredAccountCount = 0,
  hasUpdateAvailable = false,
  publishingCount = 0,
  publishBurstKey = 0,
  logoMood = "idle",
  fontScalePreset = "auto",
  onSelectFontScale,
  appVersion,
  onOpenAbout,
}: {
  active: NavKey;
  onSelect: (key: NavKey) => void;
  onOpenAttentionLogs?: () => void;
  health: HealthInfo | null;
  sseConnected: boolean;
  dark: boolean;
  onToggleTheme: () => void;
  onOpenDisclaimer?: () => void;
  collapsed: boolean;
  onToggleCollapse: () => void;
  draftCount?: number;
  /** Saved to a platform's drafts, waiting for the user to publish there. */
  waitingDraftCount?: number;
  attentionCount?: number;
  expiredAccountCount?: number;
  hasUpdateAvailable?: boolean;
  publishingCount?: number;
  publishBurstKey?: number;
  logoMood?: BrandLogoMood;
  telemetryState?: TelemetryStateResponse | null;
  fontScalePreset?: UiFontScalePreset;
  onSelectFontScale?: (preset: UiFontScalePreset) => void;
  appVersion?: string;
  onOpenAbout?: () => void;
}) {
  const resolvedVersion = appVersion ?? health?.version;
  const versionStage = getVersionStage(resolvedVersion);
  const baseBrandTooltip =
    logoMood === "publishing"
      ? `正在撒豆投稿（${publishingCount} 个任务进行中）`
      : logoMood === "harvest"
        ? "有投稿已完成"
        : "撒豆自动投稿";
  const brandTooltip = versionStage.isPrerelease
    ? `${baseBrandTooltip}（${versionStage.fullLabel}）`
    : baseBrandTooltip;
  const browserStatusText = health
    ? health.browser_detected
      ? "浏览器已就绪"
      : "未找到浏览器"
    : "正在检测浏览器";
  const statusTooltip = `${sseConnected ? "本机服务在线" : "正在连接服务"} · 本地运行 · ${browserStatusText}`;

  const renderNavItem = ({ key, label, icon: Icon }: { key: NavKey; label: string; icon: typeof Home }) => {
    const isActive = active === key;
    const showWaitingBadge = key === "drafts" && waitingDraftCount > 0;
    const showDraftBadge = key === "drafts" && draftCount > 0 && !showWaitingBadge;
    const showAttentionBadge = key === "logs" && attentionCount > 0;
    const showExpiredDot = key === "accounts" && expiredAccountCount > 0;
    const showUpdateDot = key === "settings" && hasUpdateAvailable;
    let collapsedTitle = label;
    if (showWaitingBadge) collapsedTitle += `（${waitingDraftCount} 篇等你发布）`;
    if (showDraftBadge) collapsedTitle += `（${draftCount} 个草稿）`;
    if (showAttentionBadge) collapsedTitle += `（${attentionCount} 个待处理）`;
    if (showExpiredDot) collapsedTitle += `（${expiredAccountCount} 个账号需重登）`;
    if (showUpdateDot) collapsedTitle += "（发现新版本）";

    if (key === "logs" && showAttentionBadge && !collapsed) {
      return (
        <div
          key={key}
          className={cn(
            "relative flex w-full items-center rounded-lg pr-2 transition-colors",
            isActive ? "text-foreground" : "text-muted-foreground hover:text-foreground",
          )}
        >
          {isActive && (
            <motion.span
              layoutId="sidebar-active-pill"
              transition={MOTION_SPRINGS.indicator}
              className="pointer-events-none absolute inset-0 rounded-lg border border-border bg-card shadow-2xs"
            />
          )}
          <button
            type="button"
            onClick={() => onSelect(key)}
            aria-current={isActive ? "page" : undefined}
            className="relative z-10 flex min-w-0 flex-1 items-center gap-2.5 rounded-lg py-2 pl-3 pr-1.5 text-sm font-medium text-inherit"
          >
            <Icon className="h-4 w-4 shrink-0" />
            <span className="flex-1 truncate text-left">{label}</span>
          </button>
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              if (onOpenAttentionLogs) {
                onOpenAttentionLogs();
              } else {
                onSelect("logs");
              }
            }}
            title={`查看 ${attentionCount} 个待处理异常任务`}
            aria-label={`查看 ${attentionCount} 个待处理异常任务`}
            className="relative z-10 shrink-0 rounded-full bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold tabular-nums leading-none text-amber-700 transition-colors hover:bg-amber-500/25 active:scale-95 dark:text-amber-300"
          >
            <motion.span
              key={attentionCount}
              initial={{ scale: 0.8, opacity: 0.6 }}
              animate={{ scale: 1, opacity: 1 }}
              transition={MOTION_SPRINGS.iconSwap}
              className="inline-block"
            >
              {attentionCount}
            </motion.span>
          </button>
        </div>
      );
    }

    return (
      <button
        key={key}
        type="button"
        onClick={() => onSelect(key)}
        title={collapsed ? collapsedTitle : undefined}
        aria-current={isActive ? "page" : undefined}
        className={cn(
          "relative flex w-full items-center rounded-lg py-2 text-sm font-medium transition-colors",
          collapsed ? "justify-center px-2" : "gap-2.5 px-3",
          isActive ? "text-foreground" : "text-muted-foreground hover:text-foreground",
        )}
      >
        {isActive && (
          <motion.span
            layoutId={collapsed ? "sidebar-active-icon" : "sidebar-active-pill"}
            transition={MOTION_SPRINGS.indicator}
            className="pointer-events-none absolute inset-0 rounded-lg border border-border bg-card shadow-2xs"
          />
        )}
        <Icon className="relative z-10 h-4 w-4 shrink-0" />
        {!collapsed && <span className="relative z-10 flex-1 truncate text-left">{label}</span>}
        {showWaitingBadge && !collapsed && (
          <span className="relative z-10 shrink-0 rounded-full bg-amber-500/15 px-1.5 py-0.5 text-[10px] font-semibold tabular-nums leading-none text-amber-700 dark:text-amber-300">
            {waitingDraftCount} 篇等你发布
          </span>
        )}
        {showWaitingBadge && collapsed && (
          <span className="pointer-events-none absolute right-1.5 top-1.5 z-10 h-2 w-2 rounded-full bg-amber-500" />
        )}
        {showDraftBadge && !collapsed && (
          <span className="relative z-10 rounded-full bg-muted px-1.5 py-0.5 text-[10px] font-semibold tabular-nums leading-none text-muted-foreground">
            {draftCount}
          </span>
        )}
        {showDraftBadge && collapsed && (
          <span className="pointer-events-none absolute right-1.5 top-1.5 z-10 h-2 w-2 rounded-full bg-muted-foreground/60" />
        )}
        {showAttentionBadge && collapsed && (
          <span className="pointer-events-none absolute right-1.5 top-1.5 z-10 h-2 w-2 rounded-full bg-amber-500" />
        )}
        {showExpiredDot && !collapsed && (
          <span
            title={`${expiredAccountCount} 个账号需要重新登录`}
            className="relative z-10 h-2 w-2 shrink-0 rounded-full bg-amber-500"
          />
        )}
        {showExpiredDot && collapsed && (
          <span
            title={`${expiredAccountCount} 个账号需要重新登录`}
            className="pointer-events-none absolute right-1.5 top-1.5 z-10 h-2 w-2 rounded-full bg-amber-500"
          />
        )}
        {showUpdateDot && !collapsed && (
          <span
            title="发现新版本"
            className="relative z-10 h-2 w-2 shrink-0 rounded-full bg-emerald-500"
          />
        )}
        {showUpdateDot && collapsed && (
          <span
            title="发现新版本"
            className="pointer-events-none absolute right-1.5 top-1.5 z-10 h-2 w-2 rounded-full bg-emerald-500"
          />
        )}
      </button>
    );
  };

  return (
    <aside
      className={cn(
        "sticky top-0 z-30 flex h-screen shrink-0 flex-col border-r border-border bg-surface-subtle/75 py-4 backdrop-blur-sm transition-[width,padding] duration-200 ease-[var(--ease-apple)]",
        // Cap spacing in short windows without reducing text size or the expanded label area.
        "[--spacing:clamp(4px,0.7vh,0.25rem)]",
        collapsed ? "w-17 px-2" : "w-[14rem] px-3",
      )}
    >
      {/* Brand mark + top collapse toggle */}
      {!collapsed ? (
        <div className="mb-4 flex shrink-0 items-center justify-between gap-1 pl-0.5">
          <div className="flex min-w-0 items-center gap-2 overflow-visible" title={brandTooltip}>
            <BrandLogo
              size={34}
              animated
              mood={logoMood}
              burstKey={publishBurstKey}
            />
            <div className="min-w-0 overflow-clip leading-tight">
              <div className="flex min-w-0 items-center gap-1.5">
                <div className="whitespace-nowrap text-base font-semibold leading-tight">撒豆</div>
                {versionStage.isPrerelease && (
                  <button
                    type="button"
                    onClick={() => onOpenAbout?.()}
                    title={`${versionStage.fullLabel} · 快速迭代中，点击查看版本与反馈入口`}
                    className="shrink-0 rounded-md border border-amber-500/30 bg-amber-500/12 px-1.5 py-0.5 text-[10px] font-semibold leading-none text-amber-700 transition-colors hover:bg-amber-500/20 dark:border-amber-400/30 dark:text-amber-300"
                  >
                    {versionStage.shortLabel}
                  </button>
                )}
              </div>
              <div
                className={cn(
                  "truncate text-[11px] transition-colors",
                  logoMood === "publishing"
                    ? "font-medium text-sky-700 dark:text-cyan-300"
                    : logoMood === "harvest"
                      ? "font-medium text-amber-700 dark:text-amber-400"
                      : "text-muted-foreground",
                )}
              >
                {logoMood === "publishing"
                  ? `投稿中 · ${publishingCount}`
                  : logoMood === "harvest"
                    ? "投稿完成"
                    : "本地多端发片台"}
              </div>
            </div>
          </div>
          <button
            type="button"
            onClick={onToggleCollapse}
            aria-label="收起侧边栏"
            title="收起侧边栏"
            className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted/70 hover:text-foreground"
          >
            <PanelLeftClose className="h-3.5 w-3.5" />
          </button>
        </div>
      ) : (
        <div className="mb-4 flex shrink-0 flex-col items-center gap-2">
          <div className="flex items-center justify-center overflow-visible" title={brandTooltip}>
            <BrandLogo
              size={34}
              animated
              mood={logoMood}
              burstKey={publishBurstKey}
            />
          </div>
          <button
            type="button"
            onClick={onToggleCollapse}
            aria-label="展开侧边栏"
            title="展开侧边栏"
            className="flex h-7 w-7 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted/70 hover:text-foreground"
          >
            <PanelLeftOpen className="h-3.5 w-3.5" />
          </button>
        </div>
      )}

      {/* Creation CTA Zone: 1 primary + 1 secondary */}
      <div className={cn("shrink-0 space-y-1.5", collapsed && "flex flex-col items-center")}>
        <button
          type="button"
          onClick={() => onSelect("publish")}
          title={collapsed ? "新建投稿" : undefined}
          aria-label="新建投稿"
          aria-current={active === "publish" ? "page" : undefined}
          className={cn(
            "flex h-9 items-center justify-center gap-2 rounded-lg bg-primary text-sm font-medium text-primary-foreground shadow-xs transition-[transform,background-color,box-shadow] duration-150 ease-[var(--ease-apple)] hover:bg-primary/90 active:scale-[0.98]",
            collapsed ? "w-9" : "w-full px-3",
            active === "publish" && "ring-2 ring-primary/30 ring-offset-1 ring-offset-background",
          )}
        >
          <Plus className="h-4 w-4 shrink-0" />
          {!collapsed && <span className="truncate">新建投稿</span>}
        </button>
        <button
          type="button"
          onClick={() => onSelect("batch")}
          title={collapsed ? "批量投稿" : undefined}
          aria-label="批量投稿"
          aria-current={active === "batch" ? "page" : undefined}
          className={cn(
            "flex h-9 items-center justify-center gap-2 rounded-lg border text-sm font-medium transition-[transform,background-color,border-color,color] duration-150 ease-[var(--ease-apple)] active:scale-[0.98]",
            collapsed ? "w-9" : "w-full px-3",
            active === "batch"
              ? "border-primary/60 bg-primary/8 font-semibold text-foreground shadow-2xs"
              : "border-border bg-card text-foreground hover:bg-muted/60",
          )}
        >
          <Layers className="h-4 w-4 shrink-0" />
          {!collapsed && <span className="truncate">批量投稿</span>}
        </button>
      </div>

      <div className="my-3 shrink-0 border-t border-border/60" />

      {/* Navigation */}
      <nav className="min-h-0 flex-1 overflow-x-hidden overflow-y-auto" aria-label="主导航">
        <div className="space-y-1">
          {PRIMARY_NAV_ITEMS.map(renderNavItem)}
        </div>

        <div className="my-3 border-t border-border/60" />

        <div className="space-y-1">
          {MANAGE_NAV_ITEMS.map(renderNavItem)}
        </div>
      </nav>

      {/* Bottom pinned settings + utility controls + status */}
      <div className="mt-auto shrink-0 space-y-2 border-t border-border/60 pt-2.5">
        {renderNavItem({ key: "settings", label: "设置", icon: Settings })}

        {!collapsed ? (
          <>
            {/* Utility bar */}
            <div className="flex items-center justify-between gap-1 px-0.5">
              <button
                type="button"
                onClick={onToggleTheme}
                aria-label={dark ? "切换浅色模式" : "切换深色模式"}
                title={dark ? "切换浅色模式" : "切换深色模式"}
                className="inline-flex h-7 items-center gap-1.5 rounded-md px-2 text-xs text-muted-foreground transition-colors hover:bg-muted/70 hover:text-foreground"
              >
                <motion.span
                  key={dark ? "sun" : "moon"}
                  initial={{ rotate: -45, opacity: 0, scale: 0.8 }}
                  animate={{ rotate: 0, opacity: 1, scale: 1 }}
                  transition={MOTION_SPRINGS.iconSwap}
                  className="flex items-center justify-center"
                >
                  {dark ? <Sun className="h-3.5 w-3.5" /> : <Moon className="h-3.5 w-3.5" />}
                </motion.span>
                <span>{dark ? "浅色模式" : "深色模式"}</span>
              </button>
              {onSelectFontScale && (
                <FontScalePopover
                  value={fontScalePreset}
                  onChange={onSelectFontScale}
                />
              )}
            </div>

            {/* Status & version */}
            <div className="flex flex-wrap items-center justify-between gap-x-1.5 gap-y-0.5 px-2 text-[11px] text-muted-foreground">
              <div className="flex shrink-0 items-center gap-1.5" title={statusTooltip}>
                <span className="relative flex h-2 w-2 shrink-0">
                  {sseConnected && (
                    <span className="pulse-ring absolute inline-flex h-full w-full rounded-full bg-emerald-400" />
                  )}
                  <span
                    className={cn(
                      "relative inline-flex h-2 w-2 rounded-full",
                      sseConnected ? "bg-emerald-500" : "bg-amber-500",
                    )}
                  />
                </span>
                <span className="truncate text-foreground/80">
                  {sseConnected ? "本机服务在线" : "正在连接服务"}
                </span>
              </div>
              <span
                title={resolvedVersion ? `v${resolvedVersion}` : undefined}
                className="ml-auto max-w-full text-[10px] tabular-nums text-muted-foreground/80 [overflow-wrap:anywhere]"
              >
                {resolvedVersion ? `v${resolvedVersion}` : "..."}
              </span>
            </div>
          </>
        ) : (
          <div className="flex flex-col items-center gap-1.5 pt-0.5">
            <button
              type="button"
              onClick={onToggleTheme}
              aria-label={dark ? "切换浅色模式" : "切换深色模式"}
              title={dark ? "切换浅色模式" : "切换深色模式"}
              className="flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-muted/70 hover:text-foreground"
            >
              <motion.span
                key={dark ? "sun" : "moon"}
                initial={{ rotate: -45, opacity: 0, scale: 0.8 }}
                animate={{ rotate: 0, opacity: 1, scale: 1 }}
                transition={MOTION_SPRINGS.iconSwap}
                className="flex items-center justify-center"
              >
                {dark ? <Sun className="h-4 w-4" /> : <Moon className="h-4 w-4" />}
              </motion.span>
            </button>
            {onSelectFontScale && (
              <FontScalePopover
                value={fontScalePreset}
                onChange={onSelectFontScale}
                collapsed
              />
            )}
            <span
              title={statusTooltip}
              className={cn(
                "h-2 w-2 rounded-full",
                sseConnected ? "bg-emerald-500" : "bg-amber-500",
              )}
            />
          </div>
        )}
      </div>
    </aside>
  );
}
