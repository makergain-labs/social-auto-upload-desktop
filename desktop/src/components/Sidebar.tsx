import { motion } from "framer-motion";
import {
  FileEdit,
  Home,
  Layers,
  ListTodo,
  Loader2,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Settings,
  Users,
  type LucideIcon,
} from "lucide-react";
import { BrandLogo, type BrandLogoMood } from "@/components/BrandLogo";
import { MOTION_SPRINGS } from "@/lib/motion";
import { cn } from "@/lib/utils";

export type NavKey = "dashboard" | "publish" | "batch" | "drafts" | "logs" | "accounts" | "settings";

type Tone = "todo" | "active" | "new" | "count";

interface NavNote {
  /** Shown next to the label. */
  text: string;
  tone: Tone;
  onClick?: () => void;
}

const NOTE_STYLE: Record<Tone, string> = {
  todo: "bg-amber-500/15 text-amber-800 dark:text-amber-300",
  active: "bg-sky-500/12 text-sky-800 dark:text-sky-300",
  new: "bg-emerald-500/12 text-emerald-800 dark:text-emerald-300",
  count: "text-muted-foreground",
};

const DOT_STYLE: Record<Tone, string> = {
  todo: "bg-amber-500",
  active: "bg-sky-500",
  new: "bg-emerald-500",
  count: "bg-muted-foreground/50",
};

function NavItem({
  label,
  icon: Icon,
  active,
  collapsed,
  note,
  onClick,
}: {
  label: string;
  icon: LucideIcon;
  active: boolean;
  collapsed: boolean;
  note?: NavNote | null;
  onClick: () => void;
}) {
  const noteClass = cn(
    "shrink-0 rounded-full px-2 py-0.5 text-[11px] font-medium leading-4 tabular-nums",
    note && NOTE_STYLE[note.tone],
  );
  return (
    <div
      className={cn(
        "relative flex items-center rounded-lg transition-colors",
        !active && "hover:bg-foreground/[0.04]",
      )}
    >
      {active && (
        <motion.span
          layoutId="sidebar-active"
          transition={MOTION_SPRINGS.indicator}
          className="pointer-events-none absolute inset-0 rounded-lg bg-foreground/[0.07]"
        />
      )}
      <button
        type="button"
        onClick={onClick}
        aria-label={label}
        aria-current={active ? "page" : undefined}
        title={collapsed ? (note ? `${label}：${note.text}` : label) : undefined}
        className={cn(
          "relative flex h-10 min-w-0 flex-1 items-center rounded-lg text-sm outline-none transition-colors focus-visible:ring-2 focus-visible:ring-ring/60",
          collapsed ? "justify-center" : "gap-3 px-3",
          active
            ? "font-semibold text-foreground"
            : "font-medium text-foreground/70 hover:text-foreground",
        )}
      >
        <Icon className={cn("h-[18px] w-[18px] shrink-0", active && "text-emerald-600 dark:text-emerald-400")} />
        {!collapsed && <span className="truncate">{label}</span>}
        {collapsed && note && (
          <span className={cn("absolute right-2.5 top-2 h-2 w-2 rounded-full", DOT_STYLE[note.tone])} />
        )}
      </button>
      {!collapsed &&
        note &&
        (note.onClick ? (
          <button
            type="button"
            onClick={note.onClick}
            className={cn(noteClass, "relative mr-2 transition-colors hover:bg-amber-500/25")}
          >
            {note.text}
          </button>
        ) : (
          <span className={cn(noteClass, "pointer-events-none relative mr-2")}>{note.text}</span>
        ))}
    </div>
  );
}

export function Sidebar({
  active,
  onSelect,
  onOpenAttentionLogs,
  connected,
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
}: {
  active: NavKey;
  onSelect: (key: NavKey) => void;
  onOpenAttentionLogs: () => void;
  connected: boolean;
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
}) {
  const items: Array<{ key: NavKey; label: string; icon: LucideIcon; note?: NavNote | null }> = [
    { key: "dashboard", label: "工作台", icon: Home },
    { key: "batch", label: "批量投稿", icon: Layers },
    {
      key: "logs",
      label: "任务中心",
      icon: ListTodo,
      note:
        attentionCount > 0
          ? { text: `${attentionCount} 个待处理`, tone: "todo", onClick: onOpenAttentionLogs }
          : publishingCount > 0
            ? { text: `正在发 ${publishingCount}`, tone: "active" }
            : null,
    },
    {
      key: "drafts",
      label: "草稿箱",
      icon: FileEdit,
      note:
        waitingDraftCount > 0
          ? { text: `${waitingDraftCount} 篇等你发`, tone: "todo" }
          : draftCount > 0
            ? { text: String(draftCount), tone: "count" }
            : null,
    },
    {
      key: "accounts",
      label: "账号与分组",
      icon: Users,
      note: expiredAccountCount > 0 ? { text: `${expiredAccountCount} 个要登录`, tone: "todo" } : null,
    },
  ];
  const CollapseIcon = collapsed ? PanelLeftOpen : PanelLeftClose;

  return (
    <aside
      data-connected={connected}
      className={cn(
        "sticky top-0 z-30 flex h-screen shrink-0 flex-col border-r border-border bg-surface-subtle/75 py-4 backdrop-blur-sm transition-[width,padding] duration-200 ease-[var(--ease-apple)]",
        // Cap spacing in short windows without reducing text size.
        "[--spacing:clamp(3.2px,0.6vh,0.25rem)]",
        collapsed ? "w-17 px-2" : "w-[14rem] px-3",
      )}
    >
      <div className={cn("mb-5 flex shrink-0 items-center", collapsed ? "flex-col gap-2" : "justify-between pl-1.5")}>
        <div className="flex items-center gap-2.5">
          <BrandLogo size={32} animated mood={logoMood} burstKey={publishBurstKey} />
          {!collapsed && <span className="text-[17px] font-semibold tracking-wide">撒豆</span>}
        </div>
        <button
          type="button"
          onClick={onToggleCollapse}
          aria-label={collapsed ? "展开侧边栏" : "收起侧边栏"}
          title={collapsed ? "展开侧边栏" : "收起侧边栏"}
          className="flex h-8 w-8 items-center justify-center rounded-md text-muted-foreground transition-colors hover:bg-foreground/[0.05] hover:text-foreground"
        >
          <CollapseIcon className="h-4 w-4" />
        </button>
      </div>

      <button
        type="button"
        onClick={() => onSelect("publish")}
        title={collapsed ? "新建投稿" : undefined}
        aria-label="新建投稿"
        aria-current={active === "publish" ? "page" : undefined}
        className={cn(
          "mb-4 flex h-11 shrink-0 items-center justify-center gap-2 rounded-xl bg-primary text-sm font-semibold text-primary-foreground shadow-xs outline-none transition-[transform,background-color] duration-150 hover:bg-primary/90 focus-visible:ring-2 focus-visible:ring-ring/60 active:scale-[0.98]",
          active === "publish" && "ring-2 ring-emerald-500/60 ring-offset-2 ring-offset-background",
        )}
      >
        <Plus className="h-[18px] w-[18px] shrink-0" />
        {!collapsed && "新建投稿"}
      </button>

      <nav className="min-h-0 flex-1 space-y-1 overflow-x-hidden overflow-y-auto" aria-label="主导航">
        {items.map((item) => (
          <NavItem
            key={item.key}
            label={item.label}
            icon={item.icon}
            note={item.note}
            active={active === item.key}
            collapsed={collapsed}
            onClick={() => onSelect(item.key)}
          />
        ))}
      </nav>

      <div className="mt-2 shrink-0 space-y-1">
        {/* Says nothing while all is well. */}
        {!connected && (
          <div
            role="status"
            title={collapsed ? "正在连接…" : undefined}
            className={cn(
              "flex h-8 items-center gap-2 text-xs text-muted-foreground",
              collapsed ? "justify-center" : "px-3",
            )}
          >
            <Loader2 className="h-3.5 w-3.5 animate-spin" />
            {!collapsed && "正在连接…"}
          </div>
        )}
        <NavItem
          label="设置"
          icon={Settings}
          note={hasUpdateAvailable ? { text: "有新版本", tone: "new" } : null}
          active={active === "settings"}
          collapsed={collapsed}
          onClick={() => onSelect("settings")}
        />
      </div>
    </aside>
  );
}
