import { useMemo } from "react";
import { ExternalLink, Loader2, RefreshCw, Sparkles } from "lucide-react";
import { PlatformIcon } from "@/components/PlatformIcon";
import { PlatformStatusBadge } from "@/components/PlatformStatusBadge";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  DEFAULT_STATUS_PAGE_URL,
  PLATFORM_LABELS,
  buildStatusPageUrl,
  type PlatformLiveStatusResponse,
  type PublishBatch,
  type PublishJob,
  type TelemetryStateResponse,
} from "@/lib/api";

function isJobDryRun(job: PublishJob): boolean {
  if (Boolean(job.payload?.dry_run)) return true;
  if (job.work_id?.startsWith("dryrun_")) return true;
  if (job.work_url?.includes("dry-run.sadou.local") || job.work_url?.includes("dry-run.sau-desktop.local")) return true;
  return false;
}

export function PlatformHealthOverview({
  batches,
  platformStatus,
  telemetryState,
  refreshing = false,
  onRefreshStatus,
  onOpenStatusSettings,
}: {
  batches: PublishBatch[];
  platformStatus?: PlatformLiveStatusResponse | null;
  telemetryState?: TelemetryStateResponse | null;
  refreshing?: boolean;
  onRefreshStatus?: () => void;
  onOpenStatusSettings?: () => void;
}) {
  const localComparisonRows = useMemo(() => {
    const cutoffMs = Date.now() - 30 * 24 * 3600 * 1000;
    const stats = new Map<
      string,
      {
        platform: string;
        total: number;
        success: number;
        failed: number;
        unknown: number;
        authErrors: number;
        userInputErrors: number;
      }
    >();
    for (const b of batches) {
      for (const j of b.jobs) {
        if (isJobDryRun(j)) continue;
        if (!["success", "failed", "unknown"].includes(j.status)) continue;
        const ts = new Date(j.updated_at || j.created_at).getTime();
        if (!Number.isNaN(ts) && ts < cutoffMs) continue;
        const cur = stats.get(j.platform) ?? {
          platform: j.platform,
          total: 0,
          success: 0,
          failed: 0,
          unknown: 0,
          authErrors: 0,
          userInputErrors: 0,
        };
        cur.total += 1;
        if (j.status === "success") cur.success += 1;
        else if (j.status === "failed") {
          cur.failed += 1;
          if (j.error_code === "auth_required") cur.authErrors += 1;
          else if (j.error_code === "user_input") cur.userInputErrors += 1;
        } else {
          cur.unknown += 1;
        }
        stats.set(j.platform, cur);
      }
    }
    return Array.from(stats.values())
      .map((s) => {
        const eff = Math.max(0, s.total - s.authErrors - s.userInputErrors);
        const localHealthRate = eff > 0 ? s.success / eff : null;
        const comm = platformStatus?.platforms?.[s.platform];
        const commRate = comm?.health_rate ?? null;
        const latestVer = platformStatus?.latest_release?.version?.trim() || "";
        const clientVer = (platformStatus?.client_version || telemetryState?.app_version || "").trim();
        const latestRow =
          latestVer && latestVer !== clientVer
            ? (platformStatus?.versions ?? []).find(
                (v) => v.platform === s.platform && v.app_version === latestVer,
              )
            : undefined;
        let diagnosis = "社区样本积累中，你的匿名心跳正在建立基线";
        let tone: "emerald" | "amber" | "rose" | "muted" = "muted";
        if (
          s.failed + s.unknown > 0 &&
          latestRow &&
          latestRow.effective_samples >= 5 &&
          (latestRow.health_rate ?? 0) >= 0.85
        ) {
          diagnosis = `新版 v${latestVer} 该平台已恢复正常（${Math.round((latestRow.health_rate ?? 0) * 100)}%），建议升级客户端`;
          tone = "emerald";
        } else if (
          comm &&
          (comm.status === "outage" || comm.status === "degraded") &&
          s.failed + s.unknown > 0
        ) {
          diagnosis = "与社区一致波动，疑似平台改版，建议暂缓重试防风控";
          tone = comm.status === "outage" ? "rose" : "amber";
        } else if (
          comm &&
          comm.effective_samples >= 5 &&
          commRate !== null &&
          commRate >= 0.85 &&
          ((localHealthRate !== null && commRate - localHealthRate >= 0.2) ||
            (s.authErrors > 0 && s.success === 0))
        ) {
          diagnosis = "偏低于社区均值，建议排查账号登录或本机代理";
          tone = "amber";
        } else if (
          comm &&
          comm.effective_samples >= 5 &&
          commRate !== null &&
          commRate >= 0.85 &&
          localHealthRate !== null &&
          localHealthRate >= 0.85
        ) {
          diagnosis = "本机与社区均运行稳定";
          tone = "emerald";
        }
        return { ...s, localEff: eff, localHealthRate, comm, diagnosis, tone };
      })
      .sort((a, b) => b.total - a.total)
      .slice(0, 8);
  }, [batches, platformStatus, telemetryState?.app_version]);

  // Too little has been shared to judge any platform, so there is nothing to say.
  if (!platformStatus?.enabled || (!platformStatus.offline && platformStatus.summary.operational + platformStatus.summary.degraded + platformStatus.summary.outage === 0)) return null;

  const s = platformStatus.summary;
  const flagged = Object.values(platformStatus.platforms ?? {}).filter(
    (p) => p.status === "outage" || p.status === "degraded",
  );
  const statusUrl = buildStatusPageUrl(
    platformStatus.status_page_url || DEFAULT_STATUS_PAGE_URL,
    platformStatus.client_version ?? telemetryState?.app_version,
  );

  return (
    <div className="space-y-4">
      {/* Community 23-Platform Live Health Strip (CodexBar-inspired, read-only) */}
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-card px-4 py-2.5 text-xs">
        <div className="flex flex-wrap items-center gap-2.5">
          <span className="font-medium text-foreground">大家最近的发布情况</span>
          {platformStatus.offline ? (
            <Badge variant="outline" className="text-[10px]">
              暂未连上状态页
            </Badge>
          ) : (
            <>
              <span className="inline-flex items-center gap-1 tabular-nums text-emerald-700 dark:text-emerald-300">
                <span className="h-1.5 w-1.5 rounded-full bg-emerald-500" />
                正常 {s.operational}
              </span>
              {s.degraded > 0 && (
                <span className="inline-flex items-center gap-1 tabular-nums text-amber-700 dark:text-amber-300">
                  <span className="h-1.5 w-1.5 rounded-full bg-amber-500" />
                  波动 {s.degraded}
                </span>
              )}
              {s.outage > 0 && (
                <span className="inline-flex items-center gap-1 tabular-nums text-rose-700 dark:text-rose-300">
                  <span className="h-1.5 w-1.5 rounded-full bg-rose-500" />
                  异常 {s.outage}
                </span>
              )}
              <span className="tabular-nums text-muted-foreground">样本 {s.total_samples}</span>
            </>
          )}
          {flagged.length > 0 && (
            <div className="flex flex-wrap items-center gap-1.5">
              {flagged.slice(0, 4).map((entry) => (
                <span key={entry.platform} className="inline-flex items-center gap-1">
                  <span className="text-muted-foreground">{entry.display_name}</span>
                  <PlatformStatusBadge entry={entry} />
                </span>
              ))}
            </div>
          )}
        </div>
        <div className="flex items-center gap-3">
          {onRefreshStatus && (
            <button
              type="button"
              disabled={refreshing}
              onClick={onRefreshStatus}
              className="inline-flex items-center gap-1 text-[11px] text-muted-foreground transition-colors hover:text-foreground disabled:opacity-50"
            >
              {refreshing ? (
                <Loader2 className="h-3 w-3 animate-spin" />
              ) : (
                <RefreshCw className="h-3 w-3" />
              )}
              刷新
            </button>
          )}
          {onOpenStatusSettings && (
            <button
              type="button"
              onClick={onOpenStatusSettings}
              className="text-[11px] text-muted-foreground transition-colors hover:text-foreground"
            >
              状态设置
            </button>
          )}
          <a
            href={statusUrl}
            target="_blank"
            rel="noreferrer"
            className="inline-flex items-center gap-1 text-[11px] font-medium text-foreground hover:underline"
          >
            状态页
            <ExternalLink className="h-3 w-3" />
          </a>
        </div>
      </div>

      {/* Local vs. Community Health Comparison Card (Contributor-exclusive local perk) */}
      {telemetryState?.settings.share_anonymous_telemetry && localComparisonRows.length > 0 && (
        <Card>
          <CardHeader className="flex-row flex-wrap items-center justify-between gap-2 space-y-0 pb-3">
            <div>
              <CardTitle className="flex items-center gap-2 text-base">
                <Sparkles className="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
                本机 vs 社区健康度对照
              </CardTitle>
              <CardDescription className="mt-0.5 text-xs">
                纯本地比对：用你近 30 天的正式任务记录对照社区 24h 状态，一眼区分「账号/网络问题」与「平台改版」。
              </CardDescription>
            </div>
          </CardHeader>
          <CardContent className="grid gap-2 sm:grid-cols-2">
            {localComparisonRows.map((row) => {
              const localPct =
                row.localHealthRate !== null ? `${Math.round(row.localHealthRate * 100)}%` : "—";
              const diagClass =
                row.tone === "rose"
                  ? "text-rose-700 dark:text-rose-300"
                  : row.tone === "amber"
                    ? "text-amber-700 dark:text-amber-300"
                    : row.tone === "emerald"
                      ? "text-emerald-700 dark:text-emerald-300"
                      : "text-muted-foreground";
              return (
                <div
                  key={row.platform}
                  className="flex flex-col gap-1.5 rounded-lg border border-border bg-surface-subtle/45 px-3 py-2.5 text-xs"
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 font-medium">
                      <PlatformIcon platform={row.platform} size="xs" />
                      <span>{PLATFORM_LABELS[row.platform] ?? row.platform}</span>
                    </div>
                    <div className="flex items-center gap-2 text-[11px] tabular-nums">
                      <span className="text-muted-foreground">
                        本机 <strong className="text-foreground">{localPct}</strong> ({row.total})
                      </span>
                      <PlatformStatusBadge entry={row.comm} />
                    </div>
                  </div>
                  <div className={`text-[11px] ${diagClass}`}>{row.diagnosis}</div>
                </div>
              );
            })}
          </CardContent>
        </Card>
      )}
    </div>
  );
}
