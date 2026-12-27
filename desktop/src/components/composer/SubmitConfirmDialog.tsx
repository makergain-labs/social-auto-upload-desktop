import { useEffect, useState } from "react";
import { AlertTriangle, CheckCircle2, Loader2, QrCode, Send } from "lucide-react";
import { AccountIdentity } from "@/components/PlatformIcon";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import {
  sauApi,
  type Account,
  type PreflightResult,
} from "@/lib/api";
import { formatBeijingDisplay } from "@/lib/beijingTime";
import { normalizeDeliveryMode, type DeliveryMode, type ExecutionMode, type UnifiedPublishAction } from "@/components/composer/draftStorage";

function describeMode(executionMode: ExecutionMode, deliveryMode: DeliveryMode): string {
  if (executionMode === "dry_run") return "先演练：不会发到平台";
  if (deliveryMode === "scheduled") return "定时发布，下面都是北京时间";
  if (deliveryMode === "manual") return "软件填好并存到平台草稿箱，你检查后自己点发布";
  return "立即发布";
}

export function SubmitConfirmDialog({
  open,
  onClose,
  preflight,
  publishAction,
  executionMode,
  deliveryMode,
  workTitle,
  customizedAccountIds,
  coverPreviewByPath,
  accounts,
  submitting,
  onConfirmSubmit,
  onLoginAccount,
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
  workTitle?: string;
  customizedAccountIds: Set<string>;
  coverPreviewByPath: Record<string, string>;
  accounts?: Account[];
  submitting: boolean;
  onConfirmSubmit: (accountIds: string[]) => void;
  onLoginAccount: (accountId: string) => Promise<void>;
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

  const confirmText =
    readyAccounts.length === 0
      ? "请先登录或修复问题"
      : effExec === "dry_run"
        ? `开始模拟（${readyAccounts.length} 个账号）`
        : effDelivery === "scheduled"
          ? `确认排期（${readyAccounts.length} 个账号）`
          : isPartial
            ? effDelivery === "manual"
              ? `只填写能用的 ${readyAccounts.length} 个账号`
              : `仅发布已就绪的 ${readyAccounts.length} 个账号`
            : effDelivery === "manual"
              ? `开始填写（${readyAccounts.length} 个账号）`
              : `确认发布到 ${readyAccounts.length} 个账号`;

  return (
    <Dialog
      open={open}
      onClose={() => {
        if (!submitting) onClose();
      }}
      hideCloseButton={submitting}
      title={workTitle ? `投稿前最终确认 · ${workTitle}` : "投稿前最终确认"}
      description={describeMode(effExec, effDelivery)}
      maxWidthClass="max-w-4xl"
    >
      <div className="flex max-h-[min(72vh,calc(90vh-140px))] flex-col gap-3">
        {effExec === "dry_run" && (
          <div className="shrink-0 rounded-lg border border-sky-200 bg-sky-50/70 px-3 py-2 text-[11px] text-sky-900 dark:border-sky-900 dark:bg-sky-950/35 dark:text-sky-200">
            演练仅验证本地参数、文件路径与提交流程，<strong>未验证</strong>线上登录态、上传速度、平台审核与真实发布结果。
          </div>
        )}

        <div className="min-h-0 flex-1 overflow-auto overscroll-contain rounded-xl border border-border">
          <table className="w-full text-left text-xs">
            <thead className="sticky top-0 z-10 border-b border-border bg-surface-subtle text-[11px] text-muted-foreground">
              <tr>
                <th className="min-w-[160px] px-3 py-2 font-medium">账号 / 平台</th>
                <th className="min-w-[170px] px-3 py-2 font-medium">实际稿件参数</th>
                <th className="min-w-[145px] px-3 py-2 font-medium">实际发送封面</th>
                <th className="min-w-[130px] whitespace-nowrap px-3 py-2 font-medium">方式 / 时间</th>
                <th className="min-w-[170px] px-3 py-2 font-medium">检查状态</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border/70">
              {preflight.accounts.map((item) => {
                const blocked = item.errors.length > 0;
                const hasWarn = item.warnings.length > 0;
                const effectiveFiles =
                  item.resolved_cover?.effective_files && item.resolved_cover.effective_files.length > 0
                    ? item.resolved_cover.effective_files
                    : item.resolved_cover?.path
                      ? [
                          {
                            slot: item.resolved_cover.slot,
                            slot_label: item.resolved_cover.slot_label,
                            path: item.resolved_cover.path,
                            fallback: item.resolved_cover.fallback,
                          },
                        ]
                      : [];

                return (
                  <tr key={item.account_id} className={blocked ? "bg-rose-50/40 dark:bg-rose-950/15" : ""}>
                    <td className="px-3 py-2.5 align-middle">
                      <AccountIdentity
                        account={accountById[item.account_id]}
                        accountId={item.account_id}
                        platform={item.platform}
                        displayName={item.display_name}
                        size="sm"
                        showStatusDot
                      />
                    </td>
                    <td className="max-w-[220px] px-3 py-2.5 align-top">
                      <div className="truncate font-medium">
                        {item.effective_title || <span className="text-muted-foreground">（未填写标题）</span>}
                      </div>
                      <div className="mt-1 flex flex-wrap gap-1">
                        {customizedAccountIds.has(item.account_id) && (
                          <Badge variant="info" className="px-1.5 py-0 text-[10px]">
                            已单独修改
                          </Badge>
                        )}
                        {item.ai_declaration_status === "auto" && (
                          <Badge variant="secondary" className="px-1.5 py-0 text-[10px]">
                            AI 声明：自动勾选
                          </Badge>
                        )}
                        {item.ai_declaration_status === "unsupported" && (
                          <Badge variant="warning" className="px-1.5 py-0 text-[10px]">
                            AI 声明：不支持
                          </Badge>
                        )}
                        {item.effective_channel_name && (
                          <Badge variant="outline" className="px-1.5 py-0 text-[10px]">
                            主体：{item.effective_channel_name}
                          </Badge>
                        )}
                        {item.effective_tags && item.effective_tags.length > 0 && (
                          <span className="text-[10px] text-muted-foreground">
                            {item.effective_tags.length} 个标签
                          </span>
                        )}
                        {item.skipped_tags && item.skipped_tags.length > 0 && (
                          <span
                            className="text-[10px] text-amber-600 dark:text-amber-400"
                            title={item.skipped_tags
                              .map((s) => `#${s.tag}（${s.detail || s.reason}）`)
                              .join("、")}
                          >
                            （已自动跳过 {item.skipped_tags.length} 个）
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="px-3 py-2.5 align-top">
                      {effectiveFiles.length > 0 ? (
                        <div className="space-y-1.5">
                          {effectiveFiles.map((f, idx) => {
                            const thumbUrl = coverPreviewByPath[f.path] ?? fetchedThumbs[f.path];
                            return (
                              <div key={`${f.slot}-${idx}`} className="flex items-center gap-2">
                                {thumbUrl ? (
                                  <img
                                    src={thumbUrl}
                                    alt={f.slot_label}
                                    className="h-9 w-9 shrink-0 rounded border border-border object-cover"
                                  />
                                ) : (
                                  <div className="flex h-9 w-9 shrink-0 items-center justify-center rounded border border-border bg-muted text-[9px] text-muted-foreground">
                                    图
                                  </div>
                                )}
                                <div className="min-w-0 text-[11px]">
                                  <div className="truncate font-medium">{f.slot_label}</div>
                                  {item.resolved_cover?.source === "account_override" && (
                                    <span className="text-sky-600 dark:text-sky-400">专属覆盖</span>
                                  )}
                                  {f.fallback && (
                                    <span className="text-amber-600 dark:text-amber-400">备选比例</span>
                                  )}
                                </div>
                              </div>
                            );
                          })}
                        </div>
                      ) : item.resolved_cover?.ready ? (
                        <span className="text-[11px]">{item.resolved_cover.slot_label}</span>
                      ) : (
                        <span className="whitespace-nowrap text-[11px] text-muted-foreground">未设置封面</span>
                      )}
                    </td>
                    <td className="whitespace-nowrap px-3 py-2.5 align-top text-[11px]">
                      {effDelivery === "scheduled" && item.effective_scheduled_at ? (
                        <div>
                          <div className="font-medium tabular-nums">
                            {formatBeijingDisplay(item.effective_scheduled_at)}
                          </div>
                          <div className="mt-0.5 text-muted-foreground">
                            {item.schedule_strategy === "platform" ? "平台提前排期" : "本机到点执行"}
                          </div>
                        </div>
                      ) : effExec === "dry_run" ? (
                        <span>立即模拟</span>
                      ) : effDelivery === "manual" ? (
                        <span>填好，等你点发布</span>
                      ) : staggeredTimes[item.account_id] ? (
                        <div>
                          <div className="font-medium tabular-nums">
                            {formatBeijingDisplay(staggeredTimes[item.account_id])}
                          </div>
                          <div className="mt-0.5 text-muted-foreground">本机到点发布</div>
                        </div>
                      ) : (
                        <span>立即发布</span>
                      )}
                    </td>
                    <td className="min-w-[170px] px-3 py-2.5 align-top">
                      {blocked ? (
                        <div className="space-y-1">
                          <Badge variant="danger">
                            <AlertTriangle className="h-3 w-3" />
                            需修复
                          </Badge>
                          {item.errors.map((e, i) => (
                            <div key={i} className="text-[11px] text-rose-700 dark:text-rose-300">
                              • {e}
                            </div>
                          ))}
                          {item.needs_login && effExec !== "dry_run" && (
                            <Button
                              type="button"
                              size="sm"
                              variant="outline"
                              disabled={loggingInId === item.account_id}
                              onClick={async () => {
                                setLoggingInId(item.account_id);
                                try {
                                  await onLoginAccount(item.account_id);
                                } finally {
                                  setLoggingInId(null);
                                }
                              }}
                            >
                              {loggingInId === item.account_id ? (
                                <Loader2 className="h-3 w-3 animate-spin" />
                              ) : (
                                <QrCode className="h-3 w-3" />
                              )}
                              去登录并重检
                            </Button>
                          )}
                        </div>
                      ) : hasWarn ? (
                        <div className="space-y-1">
                          <Badge variant="warning">
                            {effExec === "dry_run"
                              ? item.needs_login
                                ? "可演练 · 正式需登录"
                                : "可演练 · 有建议"
                              : "可发布 · 有建议"}
                          </Badge>
                          {item.warnings.map((w, i) => (
                            <div key={i} className="text-[11px] text-amber-700 dark:text-amber-300">
                              • {w}
                            </div>
                          ))}
                        </div>
                      ) : (
                        <Badge variant="success">
                          <CheckCircle2 className="h-3 w-3" />
                          {effExec === "dry_run" ? "可演练" : "可发布"}
                        </Badge>
                      )}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        {blockedAccounts.length > 0 && (
          <div className="shrink-0 rounded-lg border border-amber-300/70 bg-amber-50/70 px-3 py-2 text-xs text-amber-900 dark:border-amber-900 dark:bg-amber-950/35 dark:text-amber-200">
            {readyAccounts.length > 0 ? (
              <span>
                有 {blockedAccounts.length} 个账号未通过检查，将不会被提交：
                <strong>{blockedAccounts.map((a) => a.display_name).join("、")}</strong>。你可以先返回修复，或明确点击下方按钮仅提交已就绪的 {readyAccounts.length} 个账号。
              </span>
            ) : (
              <span>所有所选账号都存在需修复项，请返回修改或先完成账号登录。</span>
            )}
          </div>
        )}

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
            disabled={submitting || readyAccounts.length === 0}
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
