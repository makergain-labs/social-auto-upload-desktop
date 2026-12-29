import { useEffect, useState } from "react";
import { ChevronDown, Loader2, QrCode, Send } from "lucide-react";
import { AccountIdentity, PlatformIcon } from "@/components/PlatformIcon";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import {
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type PreflightAccountResult,
  type PreflightResult,
} from "@/lib/api";
import { formatBeijingDisplay } from "@/lib/beijingTime";
import type { CommitMode } from "@/lib/commitMode";
import { normalizeDeliveryMode, type DeliveryMode, type ExecutionMode, type UnifiedPublishAction } from "@/components/composer/draftStorage";

function describeMode(
  executionMode: ExecutionMode,
  deliveryMode: DeliveryMode,
  commitMode: CommitMode,
): string {
  if (executionMode === "dry_run") return "先演练：不会发到平台";
  const last = commitMode === "manual" ? "软件填好后，由你点发布" : "软件会自己点发布";
  return deliveryMode === "scheduled" ? `定时发布，下面都是北京时间。${last}` : last;
}

/** A missing or cropped cover never stops a post, so it is mentioned once instead of on every account. */
const isCoverHint = (w: string) => /封面|备选比例裁剪/.test(w);

/** Same advice for several platforms becomes one line: "抖音、快手：……". */
export function groupNotes(items: PreflightAccountResult[]): Array<{ text: string; platforms: string[] }> {
  const byText = new Map<string, Set<string>>();
  for (const item of items) {
    const label = PLATFORM_LABELS[item.platform] ?? item.platform;
    for (const w of item.warnings) {
      if (isCoverHint(w) || item.limit_warnings?.includes(w)) continue;
      const text = w.startsWith(label) ? w.slice(label.length).trim() : w;
      if (!byText.has(text)) byText.set(text, new Set());
      byText.get(text)!.add(label);
    }
  }
  return Array.from(byText, ([text, labels]) => ({ text, platforms: Array.from(labels) }));
}

export function SubmitConfirmDialog({
  open,
  onClose,
  preflight,
  publishAction,
  executionMode,
  deliveryMode,
  commitMode,
  workTitle,
  customizedAccountIds,
  coverPreviewByPath,
  accounts,
  submitting,
  onConfirmSubmit,
  onLoginAccount,
  onEditAccount,
  staggeredTimes = {},
  autoStagger,
  canStagger,
  onAutoStaggerChange,
  onEditTimes,
}: {
  open: boolean;
  onClose: () => void;
  preflight: PreflightResult | null;
  publishAction: UnifiedPublishAction;
  executionMode?: ExecutionMode;
  deliveryMode?: DeliveryMode;
  commitMode: CommitMode;
  workTitle?: string;
  customizedAccountIds: Set<string>;
  coverPreviewByPath: Record<string, string>;
  accounts?: Account[];
  submitting: boolean;
  onConfirmSubmit: (accountIds: string[]) => void;
  onLoginAccount: (accountId: string) => Promise<void>;
  /** Close the dialog and open this account's own settings. */
  onEditAccount: (accountId: string) => void;
  /** New times of the accounts that were moved to keep same-platform posts apart. */
  staggeredTimes?: Record<string, string>;
  autoStagger: boolean;
  canStagger: boolean;
  onAutoStaggerChange: (next: boolean) => void;
  onEditTimes: () => void;
}) {
  const accountById = Object.fromEntries((accounts ?? []).map((a) => [a.id, a]));
  const effExec: ExecutionMode = executionMode ?? (publishAction === "dry_run" ? "dry_run" : "live");
  const effDelivery: DeliveryMode = normalizeDeliveryMode(
    deliveryMode ?? (publishAction === "dry_run" ? "immediate" : publishAction),
  );
  const [showAll, setShowAll] = useState(false);
  const [limitOk, setLimitOk] = useState(false);
  useEffect(() => setLimitOk(false), [open, preflight]);
  const [loggingInId, setLoggingInId] = useState<string | null>(null);
  const [fetchedThumbs, setFetchedThumbs] = useState<Record<string, string>>({});

  useEffect(() => {
    if (!open || !preflight) return;
    let active = true;
    const toRevoke: string[] = [];
    const revokedPaths: string[] = [];
    const pathsToFetch = new Set<string>();
    for (const item of preflight.accounts) {
      if (item.resolved_cover?.path) pathsToFetch.add(item.resolved_cover.path);
      for (const f of item.resolved_cover?.effective_files ?? []) {
        if (f.path) pathsToFetch.add(f.path);
      }
    }
    for (const path of pathsToFetch) {
      if (path && !coverPreviewByPath[path] && !fetchedThumbs[path]) {
        void sauApi.fetchMediaBlobUrl(path).then((url) => {
          if (!url) return;
          if (!active) {
            URL.revokeObjectURL(url);
            return;
          }
          toRevoke.push(url);
          revokedPaths.push(path);
          setFetchedThumbs((prev) => ({ ...prev, [path]: url }));
        });
      }
    }
    return () => {
      active = false;
      toRevoke.forEach((u) => URL.revokeObjectURL(u));
      if (revokedPaths.length > 0) {
        setFetchedThumbs((prev) => {
          const next = { ...prev };
          for (const p of revokedPaths) delete next[p];
          return next;
        });
      }
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, preflight]);

  if (!preflight) return null;

  const readyAccounts = preflight.accounts.filter((a) => a.errors.length === 0);
  const blockedAccounts = preflight.accounts.filter((a) => a.errors.length > 0);
  const isPartial = blockedAccounts.length > 0 && readyAccounts.length > 0;
  const verb = effExec === "dry_run" ? "演练" : commitMode === "manual" ? "填写" : "发布";
  const readyPlatforms = Array.from(new Set(readyAccounts.map((a) => a.platform)));
  const notes = groupNotes(readyAccounts);
  const noCover = readyAccounts.some((a) => a.warnings.some((w) => /建议(补充|为文章补充)/.test(w)));

  const timeOf = (item: PreflightAccountResult): string | null =>
    effExec === "dry_run"
      ? null
      : (effDelivery === "scheduled" ? item.effective_scheduled_at : staggeredTimes[item.account_id]) ?? null;
  const times = Array.from(
    new Set(readyAccounts.map(timeOf).filter((t): t is string => Boolean(t))),
  ).sort();
  const startsNow = readyAccounts.some((a) => !timeOf(a));
  const timeText =
    times.length === 0
      ? ""
      : startsNow
        ? `马上开始，最后一个在 ${formatBeijingDisplay(times[times.length - 1])}`
        : times.length === 1
          ? formatBeijingDisplay(times[0])
          : `${formatBeijingDisplay(times[0])} 到 ${formatBeijingDisplay(times[times.length - 1])}`;

  const confirmText =
    readyAccounts.length === 0
      ? "请先登录或修改"
      : effExec === "dry_run"
        ? `开始演练（${readyAccounts.length} 个）`
        : isPartial
          ? `先${verb === "填写" ? "填" : "发"}这 ${readyAccounts.length} 个`
          : effDelivery === "scheduled"
            ? commitMode === "manual"
              ? "开始填写"
              : "确认定时发布"
            : commitMode === "manual"
              ? "开始填写"
              : "确认发布";

  const overLimit = effExec === "dry_run" ? [] : readyAccounts.filter((a) => a.limit_warnings?.length);
  const needsLimitOk = overLimit.length > 0 && !limitOk;

  const login = async (accountId: string) => {
    setLoggingInId(accountId);
    try {
      await onLoginAccount(accountId);
    } finally {
      setLoggingInId(null);
    }
  };

  return (
    <Dialog
      open={open}
      onClose={() => {
        if (!submitting) onClose();
      }}
      hideCloseButton={submitting}
      title={`${verb}到 ${preflight.accounts.length} 个账号`}
      description={[workTitle, describeMode(effExec, effDelivery, commitMode)].filter(Boolean).join(" · ")}
      maxWidthClass="max-w-xl"
    >
      <div className="flex max-h-[min(72vh,calc(90vh-140px))] flex-col gap-3">
        <div className="min-h-0 flex-1 space-y-3 overflow-y-auto overscroll-contain text-xs">
          {blockedAccounts.length > 0 && (
            <section
              aria-label="要先处理"
              className="rounded-xl border border-rose-200 bg-rose-50/50 dark:border-rose-900 dark:bg-rose-950/20"
            >
              <h3 className="px-3 pt-2.5 text-[13px] font-semibold text-rose-700 dark:text-rose-300">
                {blockedAccounts.length} 个要先处理
              </h3>
              <ul className="divide-y divide-rose-200/70 dark:divide-rose-900/60">
                {blockedAccounts.map((item) => (
                  <li key={item.account_id} className="flex items-start justify-between gap-3 px-3 py-2.5">
                    <div className="min-w-0 space-y-1.5">
                      <AccountIdentity
                        account={accountById[item.account_id]}
                        accountId={item.account_id}
                        platform={item.platform}
                        displayName={item.display_name}
                        size="sm"
                      />
                      {item.errors.map((e, i) => (
                        <p key={i} className="text-foreground">
                          {e}
                        </p>
                      ))}
                    </div>
                    {item.needs_login && effExec !== "dry_run" ? (
                      <Button
                        type="button"
                        size="sm"
                        disabled={loggingInId === item.account_id}
                        onClick={() => void login(item.account_id)}
                      >
                        {loggingInId === item.account_id ? (
                          <Loader2 className="h-3 w-3 animate-spin" />
                        ) : (
                          <QrCode className="h-3 w-3" />
                        )}
                        去登录
                      </Button>
                    ) : (
                      <Button type="button" size="sm" onClick={() => onEditAccount(item.account_id)}>
                        去改
                      </Button>
                    )}
                  </li>
                ))}
              </ul>
            </section>
          )}

          {readyAccounts.length > 0 && (
            <section aria-label={`可以${verb}`} className="rounded-xl border border-border">
              <button
                type="button"
                aria-expanded={showAll}
                onClick={() => setShowAll((v) => !v)}
                className="flex w-full items-center justify-between gap-3 px-3 py-3 text-left"
              >
                <span className="min-w-0 space-y-1.5">
                  <span className="block text-[13px] font-semibold">
                    {blockedAccounts.length > 0 ? "其他 " : ""}
                    {readyAccounts.length} 个可以{verb}
                  </span>
                  <span className="flex flex-wrap items-center gap-1.5">
                    {readyPlatforms.map((p) => (
                      <PlatformIcon key={p} platform={p} size="xs" />
                    ))}
                  </span>
                  {timeText && <span className="block tabular-nums text-muted-foreground">{timeText}</span>}
                </span>
                <span className="flex shrink-0 items-center gap-1 text-muted-foreground">
                  {showAll ? "收起" : "逐个看"}
                  <ChevronDown className={`h-3.5 w-3.5 transition-transform ${showAll ? "rotate-180" : ""}`} />
                </span>
              </button>
              {showAll && (
                <ul className="divide-y divide-border/70 border-t border-border">
                  {readyAccounts.map((item) => {
                    const files = item.resolved_cover?.effective_files?.length
                      ? item.resolved_cover.effective_files
                      : item.resolved_cover?.path
                        ? [{ path: item.resolved_cover.path, slot_label: item.resolved_cover.slot_label }]
                        : [];
                    const time = timeOf(item);
                    return (
                      <li key={item.account_id} className="flex items-center gap-3 px-3 py-2.5">
                        <div className="w-40 shrink-0">
                          <AccountIdentity
                            account={accountById[item.account_id]}
                            accountId={item.account_id}
                            platform={item.platform}
                            displayName={item.display_name}
                            size="sm"
                          />
                        </div>
                        <div className="min-w-0 flex-1">
                          <div className="truncate" title={item.effective_title}>
                            {item.effective_title || "没有标题"}
                          </div>
                          <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                            {time && <span className="tabular-nums">{formatBeijingDisplay(time)}</span>}
                            {(item.effective_tags?.length ?? 0) > 0 && <span>{item.effective_tags!.length} 个标签</span>}
                            {item.effective_channel_name && <span>{item.effective_channel_name}</span>}
                            {customizedAccountIds.has(item.account_id) && (
                              <Badge variant="info" className="px-1.5 py-0 text-[10px]">
                                单独改过
                              </Badge>
                            )}
                          </div>
                        </div>
                        {files.map((f, i) => {
                          const url = coverPreviewByPath[f.path] ?? fetchedThumbs[f.path];
                          return url ? (
                            <img
                              key={i}
                              src={url}
                              alt={f.slot_label}
                              title={f.slot_label}
                              className="h-9 w-9 shrink-0 rounded border border-border object-cover"
                            />
                          ) : null;
                        })}
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          )}

          {overLimit.length > 0 && (
            <section
              aria-label="发得太密"
              className="space-y-2 rounded-xl border border-amber-300/70 bg-amber-50/70 px-3 py-3 text-amber-950 dark:border-amber-900 dark:bg-amber-950/30 dark:text-amber-100"
            >
              <h3 className="text-[13px] font-semibold">{overLimit.length} 个账号发得太密，容易被平台限制</h3>
              <ul className="space-y-1">
                {overLimit.map((item) => (
                  <li key={item.account_id}>
                    {PLATFORM_LABELS[item.platform] ?? item.platform} · {item.display_name}：
                    {item.limit_warnings!.join("；")}
                  </li>
                ))}
              </ul>
              <label className="flex cursor-pointer items-center gap-2 font-medium">
                <input type="checkbox" checked={limitOk} onChange={(e) => setLimitOk(e.target.checked)} />
                我知道风险，还是要发
              </label>
            </section>
          )}

          {(notes.length > 0 || noCover) && (
            <ul className="space-y-1 px-1 text-muted-foreground">
              {notes.map((n) => (
                <li key={n.text}>
                  {n.platforms.join("、")}：{n.text}
                </li>
              ))}
              {noCover && <li>有的平台还没放封面，也可以直接{verb}。</li>}
            </ul>
          )}
        </div>

        <div className="flex shrink-0 flex-wrap items-center justify-end gap-2 border-t border-border/60 pt-3">
          {canStagger && (
            <div className="mr-auto text-xs text-muted-foreground">
              {autoStagger
                ? effDelivery === "scheduled"
                  ? "同平台账号已自动错开时间，降低被限制的风险。"
                  : "同平台账号已自动错开时间。发完之前请不要关电脑和软件。"
                : "同平台账号会在同一时间发布，风险更高。"}
              <button
                type="button"
                disabled={submitting}
                onClick={() => onAutoStaggerChange(!autoStagger)}
                className="ml-2 text-foreground underline underline-offset-2"
              >
                {autoStagger ? "不错开" : "自动错开"}
              </button>
              {effDelivery === "scheduled" && (
                <button
                  type="button"
                  disabled={submitting}
                  onClick={onEditTimes}
                  className="ml-2 text-foreground underline underline-offset-2"
                >
                  我要自己定时间
                </button>
              )}
            </div>
          )}
          <Button type="button" variant="outline" onClick={onClose} disabled={submitting}>
            返回修改
          </Button>
          <Button
            type="button"
            disabled={submitting || readyAccounts.length === 0 || needsLimitOk}
            onClick={() => onConfirmSubmit(readyAccounts.map((a) => a.account_id))}
          >
            {submitting ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Send className="h-3.5 w-3.5" />
            )}
            {confirmText}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
