import { motion } from "framer-motion";
import {
  LayoutDashboard,
  Moon,
  PlusSquare,
  Settings,
  Sun,
  Users,
} from "lucide-react";
import { cn } from "@/lib/utils";
import type { HealthInfo } from "@/lib/api";

export type NavKey = "dashboard" | "publish" | "accounts" | "settings";

const NAV_ITEMS: Array<{ key: NavKey; label: string; icon: typeof LayoutDashboard }> = [
  { key: "dashboard", label: "工作台看板", icon: LayoutDashboard },
  { key: "publish", label: "新建投稿", icon: PlusSquare },
  { key: "accounts", label: "账号与分组", icon: Users },
  { key: "settings", label: "Agent 与设置", icon: Settings },
];

export function Sidebar({
  active,
  onSelect,
  health,
  sseConnected,
  dark,
  onToggleTheme,
}: {
  active: NavKey;
  onSelect: (key: NavKey) => void;
  health: HealthInfo | null;
  sseConnected: boolean;
  dark: boolean;
  onToggleTheme: () => void;
}) {
  return (
    <aside className="flex h-screen w-60 shrink-0 flex-col border-r border-border bg-surface-subtle/70 px-3 py-4 backdrop-blur-sm">
      {/* Brand mark */}
      <div className="mb-6 flex items-center justify-between px-2">
        <div className="flex items-center gap-2.5">
          <div className="flex h-8 w-8 items-center justify-center rounded-lg bg-primary text-xs font-bold text-primary-foreground shadow-sm">
            S
          </div>
          <div className="leading-tight">
            <div className="text-sm font-semibold tracking-tight">SAU Desktop</div>
            <div className="text-[11px] text-muted-foreground">MakerGain Labs</div>
          </div>
        </div>
        <button
          type="button"
          onClick={onToggleTheme}
          title={dark ? "切换浅色模式" : "切换深色模式"}
          className="flex h-7 w-7 items-center justify-center rounded-md border border-border bg-background text-muted-foreground transition-colors hover:text-foreground"
        >
          <motion.span
            key={dark ? "sun" : "moon"}
            initial={{ rotate: -45, opacity: 0, scale: 0.8 }}
            animate={{ rotate: 0, opacity: 1, scale: 1 }}
            transition={{ type: "spring", stiffness: 400, damping: 22 }}
          >
            {dark ? <Sun className="h-3.5 w-3.5" /> : <Moon className="h-3.5 w-3.5" />}
          </motion.span>
        </button>
      </div>

      {/* Navigation */}
      <nav className="flex-1 space-y-1">
        {NAV_ITEMS.map(({ key, label, icon: Icon }) => {
          const isActive = active === key;
          return (
            <button
              key={key}
              type="button"
              onClick={() => onSelect(key)}
              className={cn(
                "relative flex w-full items-center gap-2.5 rounded-lg px-3 py-2 text-sm font-medium transition-colors",
                isActive ? "text-foreground" : "text-muted-foreground hover:text-foreground",
              )}
            >
              {isActive && (
                <motion.span
                  layoutId="sidebar-active-pill"
                  transition={{ type: "spring", stiffness: 450, damping: 34 }}
                  className="absolute inset-0 rounded-lg border border-border bg-card shadow-2xs"
                />
              )}
              <Icon className="relative z-10 h-4 w-4 shrink-0" />
              <span className="relative z-10">{label}</span>
            </button>
          );
        })}
      </nav>

      {/* Live daemon status footer */}
      <div className="mt-auto rounded-xl border border-border bg-card p-3 text-xs">
        <div className="flex items-center justify-between">
          <div className="flex items-center gap-2 font-medium">
            <span className="relative flex h-2 w-2">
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
            <span>{sseConnected ? "本地控制面在线" : "正在连接控制面"}</span>
          </div>
          <span className="font-mono text-[10px] text-muted-foreground">
            {health ? `v${health.version}` : "..."}
          </span>
        </div>
        <div className="mt-2 flex items-center justify-between text-[11px] text-muted-foreground">
          <span>SQLite {health?.db_journal_mode?.toUpperCase() ?? "WAL"}</span>
          <span>{health?.browser_detected ? "Chrome 已就绪" : "未检测到浏览器"}</span>
        </div>
      </div>
    </aside>
  );
}
