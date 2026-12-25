import { useEffect, useMemo, useRef, useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  Copy,
  ExternalLink,
  FileEdit,
  FileText,
  Film,
  Headphones,
  History,
  Images,
  Loader2,
  Play,
  RotateCcw,
  Search,
  Send,
  Trash2,
  X,
} from "lucide-react";
import { MOTION_TRANSITIONS } from "@/lib/motion";
import { clearAutosaveDraftIfMatches } from "@/components/composer/draftStorage";
import { AccountAvatar, PlatformIcon } from "@/components/PlatformIcon";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { TabsBar } from "@/components/ui/tabs";
import {
  CONTENT_TYPE_LABELS,
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type ContentType,
  type EngineManifest,
  type LocalDraft,
  type LocalDraftVersion,
  type PlatformPolicyItem,
  type PublishBatch,
} from "@/lib/api";

function resolveDraftTitle(draft: LocalDraft): string {
  const t = draft.title?.trim();
  if (t) return t;
  if (draft.content_type === "article") {
    const body = String(draft.data?.articleBody ?? "");
    const m = body.match(/^\s*#\s+(.+)$/m);
    if (m?.[1]?.trim()) return m[1].trim();
  }
  return "未命名草稿";
}

function formatBeijingTime(iso: string | null | undefined): string {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleString("zh-CN", {
      timeZone: "Asia/Shanghai",
      hour12: false,
    });
  } catch {
    return iso;
  }
}

function contentIcon(ct: ContentType) {
  if (ct === "image_note") return Images;
  if (ct === "article") return FileText;
  if (ct === "audio") return Headphones;
  return Film;
}

export function DraftsView({
  drafts,
  batches,
  accounts,
  manifest,
  onRefresh,
  onOpenDraft,
  onOpenLogs,
  onNewPublish,
}: {
  drafts: LocalDraft[];
  batches: PublishBatch[];
  accounts: Account[];
  policies?: Record<string, PlatformPolicyItem>;
  manifest?: EngineManifest | null;
  onRefresh: () => void;
  onOpenDraft: (draft: LocalDraft) => void;
  onOpenLogs: (batchId: string, jobId?: string) => void;
  onNewPublish: () => void;
}) {
  const accountById = useMemo(
    () => Object.fromEntries(accounts.map((a) => [a.id, a])),
    [accounts],
  );
  const accountNameMap = useMemo(
    () => Object.fromEntries(accounts.map((a) => [a.id, a.display_name])),
    [accounts],
  );
  const [tab, setTab] = useState<"local" | "platform">("local");
  const [draftSearch, setDraftSearch] = useState("");
  const [notice, setNotice] = useState<string | null>(null);
  const [lastDeletedDraft, setLastDeletedDraft] = useState<LocalDraft | null>(null);
  const [markDraftTarget, setMarkDraftTarget] = useState<PublishBatch["jobs"][number] | null>(null);
  const [markDraftUrl, setMarkDraftUrl] = useState("");
  const [versionsDraft, setVersionsDraft] = useState<LocalDraft | null>(null);
  const [draftVersions, setDraftVersions] = useState<LocalDraftVersion[]>([]);
  const [loadingVersions, setLoadingVersions] = useState(false);
  const [missingMap, setMissingMap] = useState<Record<string, boolean>>({});
  const existsCacheRef = useRef<Record<string, boolean>>({});
  const [busyId, setBusyId] = useState<string | null>(null);
  const [openingBrowserJobId, setOpeningBrowserJobId] = useState<string | null>(null);

  const visibleDrafts = useMemo(() => {
    const q = draftSearch.trim().toLowerCase();
    if (!q) return drafts;
    return drafts.filter((d) => {
      const hay = `${resolveDraftTitle(d)} ${CONTENT_TYPE_LABELS[d.content_type] ?? ""} ${String(d.data?.videoFilename ?? "")}`.toLowerCase();
      return hay.includes(q);
    });
  }, [draftSearch, drafts]);

  const collectDraftMediaPaths = (d: LocalDraft): string[] => {
    const out: string[] = [];
    const data = d.data ?? {};
    const vp = String(data.videoPath ?? data.video_path ?? "").trim();
    if (vp) out.push(vp);
    if (Array.isArray(data.noteImages)) {
      for (const item of data.noteImages) {
        const p = String((item as { path?: unknown } | null)?.path ?? "").trim();
        if (p) out.push(p);
      }
    }
    if (Array.isArray(data.media_paths)) {
      for (const item of data.media_paths) {
        const p = String(item ?? "").trim();
        if (p) out.push(p);
      }
    }
    const covers = data.covers ?? data.cover_map;
    if (covers && typeof covers === "object") {
      for (const val of Object.values(covers as Record<string, unknown>)) {
        if (typeof val === "string" && val.trim()) out.push(val.trim());
        else if (val && typeof val === "object") {
          const p = String((val as { path?: unknown }).path ?? "").trim();
          if (p) out.push(p);
        }
      }
    }
    return Array.from(new Set(out));
  };

  const [focusTick, setFocusTick] = useState(0);
  useEffect(() => {
    const onFocus = () => {
      existsCacheRef.current = {};
      setFocusTick((t) => t + 1);
    };
    window.addEventListener("focus", onFocus);
    return () => window.removeEventListener("focus", onFocus);
  }, []);

  useEffect(() => {
    let active = true;
    const uniquePaths = Array.from(new Set(drafts.flatMap(collectDraftMediaPaths)));
    const computeNext = () => {
      const next: Record<string, boolean> = {};
      for (const d of drafts) {
        const paths = collectDraftMediaPaths(d);
        if (paths.some((p) => p in existsCacheRef.current && !existsCacheRef.current[p])) {
          next[d.id] = true;
        }
      }
      setMissingMap(next);
    };
    const missingPaths = uniquePaths.filter((p) => !(p in existsCacheRef.current));
    if (missingPaths.length === 0) {
      computeNext();
      return;
    }
    void Promise.all(
      missingPaths.map(async (vp) => {
        try {
          const res = await sauApi.checkMediaExists(vp);
          existsCacheRef.current[vp] = Boolean(res.exists);
        } catch {
          existsCacheRef.current[vp] = false;
        }
      }),
    ).then(() => {
      if (!active) return;
      computeNext();
    });
    return () => {
      active = false;
    };
  }, [drafts, focusTick]);

  const platformDraftJobs = useMemo(() => {
    const rows: Array<{
      batch: PublishBatch;
      job: PublishBatch["jobs"][number];
      draftPublished: boolean;
    }> = [];
    for (const b of batches) {
      for (const j of b.jobs) {
        if (Boolean(j.payload?.dry_run)) continue;
        const isDraftIntent =
          Boolean(j.payload?.save_draft) ||
          String(j.payload?.publish_mode ?? "").toLowerCase() === "manual";
        const isPendingDraft = isDraftIntent && !Boolean(j.payload?.draft_published);
        const isPublishedDraft =
          (Boolean(j.payload?.origin_save_draft) || isDraftIntent) &&
          Boolean(j.payload?.draft_published);
        if (isPendingDraft || isPublishedDraft) {
          rows.push({ batch: b, job: j, draftPublished: isPublishedDraft });
        }
      }
    }
    return rows;
  }, [batches]);
  const effectiveTab: "local" | "platform" = platformDraftJobs.length > 0 ? tab : "local";

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">草稿箱</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            保存在本机的编辑草稿，支持版本回溯、一键复制与随时继续编辑发布。
          </p>
        </div>
        <div className="flex items-center gap-2">
          {platformDraftJobs.length > 0 && (
            <TabsBar
              layoutId="drafts-view-tab"
              value={effectiveTab}
              onChange={(v) => setTab(v as "local" | "platform")}
              options={[
                { value: "local", label: "本地草稿", count: drafts.length },
                { value: "platform", label: "平台草稿", count: platformDraftJobs.length },
              ]}
            />
          )}
          <Button size="sm" onClick={onNewPublish}>
            新建投稿
          </Button>
        </div>
      </div>

      <AnimatePresence initial={false}>
        {notice && (
          <motion.div
            key="drafts-notice"
            initial={{ opacity: 0, y: -6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4, transition: MOTION_TRANSITIONS.exit }}
            transition={MOTION_TRANSITIONS.disclosure}
            className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-card px-4 py-2.5 text-xs text-foreground"
          >
            <span>{notice}</span>
            <div className="flex items-center gap-2">
              {lastDeletedDraft && (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={async () => {
                    const target = lastDeletedDraft;
                    setLastDeletedDraft(null);
                    await sauApi.saveDraft({
                      title: target.title,
                      content_type: target.content_type,
                      data: target.data,
                      is_autosave: false,
                    });
                    setNotice(`已撤销删除，恢复草稿「${resolveDraftTitle(target)}」`);
                    onRefresh();
                  }}
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  撤销删除
                </Button>
              )}
              <button
                type="button"
                aria-label="关闭提示"
                onClick={() => {
                  setNotice(null);
                  setLastDeletedDraft(null);
                }}
                className="rounded p-1 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            </div>
          </motion.div>
        )}
      </AnimatePresence>

      {effectiveTab === "local" && (drafts.length >= 2 || draftSearch.length > 0) && (
        <div className="relative max-w-sm">
          <Search className="pointer-events-none absolute left-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={draftSearch}
            onChange={(e) => setDraftSearch(e.target.value)}
            placeholder="搜索本地草稿标题或文件名"
            className="pl-8 pr-7"
          />
          {draftSearch && (
            <button
              type="button"
              onClick={() => setDraftSearch("")}
              aria-label="清空搜索"
              className="absolute right-2 top-1/2 -translate-y-1/2 rounded p-0.5 text-muted-foreground transition-colors hover:text-foreground"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          )}
        </div>
      )}

      <motion.div
        key={effectiveTab}
        initial={{ opacity: 0, y: 5 }}
        animate={{ opacity: 1, y: 0 }}
        transition={MOTION_TRANSITIONS.page}
      >

      {effectiveTab === "local" ? (
        visibleDrafts.length === 0 ? (
          <Card className="border-dashed py-14 text-center">
            <FileEdit className="mx-auto mb-2.5 h-7 w-7 text-muted-foreground/70" />
            <p className="text-sm font-medium">
              {drafts.length === 0 ? "暂无本地草稿" : "没有匹配的本地草稿"}
            </p>
            <p className="mt-1 text-xs text-muted-foreground">
              在「新建投稿」中输入内容后会自动保存到这里，切换页面也不会丢失。
            </p>
            <Button size="sm" className="mt-4" onClick={onNewPublish}>
              去写第一篇稿件
            </Button>
          </Card>
        ) : (
          <div className="grid gap-4 md:grid-cols-2">
            {visibleDrafts.map((draft) => {
              const Icon = contentIcon(draft.content_type || "video");
              const selIds = Array.isArray(draft.data?.selectedIds)
                ? (draft.data.selectedIds as string[])
                : [];
              const fileMissing = missingMap[draft.id] === true;
              const displayTitle = resolveDraftTitle(draft);
              return (
                <Card key={draft.id} className="hover:border-foreground/20">
                  <CardHeader className="pb-3">
                    <div className="flex items-start justify-between gap-2">
                      <div className="min-w-0">
                        <CardTitle className="flex items-center gap-2 text-base">
                          <Icon className="h-4 w-4 shrink-0 text-muted-foreground" />
                          <span className="truncate">{displayTitle}</span>
                        </CardTitle>
                        <CardDescription className="mt-1 text-xs">
                          {CONTENT_TYPE_LABELS[draft.content_type] ?? draft.content_type} · 更新于{" "}
                          {formatBeijingTime(draft.updated_at)}
                        </CardDescription>
                      </div>
                      <div className="flex shrink-0 items-center gap-1.5">
                        {draft.is_autosave && <Badge variant="secondary">自动保存</Badge>}
                        {fileMissing && <Badge variant="warning">文件已移动</Badge>}
                      </div>
                    </div>
                  </CardHeader>
                  <CardContent className="space-y-3">
                    <div className="text-xs text-muted-foreground">
                      已选账号：{selIds.length} 个
                      {draft.data?.videoFilename ? ` · 视频：${String(draft.data.videoFilename)}` : ""}
                    </div>
                    <div className="flex flex-wrap items-center gap-2">
                      <Button size="sm" onClick={() => onOpenDraft(draft)}>
                        <Play className="h-3.5 w-3.5" />
                        继续编辑
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={busyId === draft.id}
                        onClick={async () => {
                          setBusyId(draft.id);
                          try {
                            await sauApi.duplicateDraft(draft.id);
                            setNotice(`已复制草稿「${draft.title || "未命名草稿"}」`);
                            onRefresh();
                          } finally {
                            setBusyId(null);
                          }
                        }}
                      >
                        <Copy className="h-3.5 w-3.5" />
                        复制
                      </Button>
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={busyId === draft.id}
                        onClick={async () => {
                          setVersionsDraft(draft);
                          setLoadingVersions(true);
                          setDraftVersions([]);
                          try {
                            const list = await sauApi.listDraftVersions(draft.id);
                            setDraftVersions(list);
                          } catch (err) {
                            setNotice(err instanceof Error ? err.message : String(err));
                          } finally {
                            setLoadingVersions(false);
                          }
                        }}
                      >
                        <History className="h-3.5 w-3.5" />
                        历史版本
                      </Button>
                      <Button
                        variant="ghost"
                        size="sm"
                        className="ml-auto text-muted-foreground hover:text-rose-600"
                        disabled={busyId === draft.id}
                        onClick={async () => {
                          setBusyId(draft.id);
                          try {
                            await sauApi.deleteDraft(draft.id);
                            clearAutosaveDraftIfMatches(draft.id);
                            setLastDeletedDraft(draft);
                            setNotice(`已删除本地草稿「${displayTitle}」`);
                            onRefresh();
                          } finally {
                            setBusyId(null);
                          }
                        }}
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                        删除
                      </Button>
                    </div>
                  </CardContent>
                </Card>
              );
            })}
          </div>
        )
      ) : platformDraftJobs.length === 0 ? (
        <Card className="border-dashed py-14 text-center">
          <Send className="mx-auto mb-2.5 h-7 w-7 text-muted-foreground/70" />
          <p className="text-sm font-medium">暂无已保存的平台草稿</p>
          <p className="mt-1 text-xs text-muted-foreground">
            仅支持平台草稿的账号（视频号视频、大鱼号视频/文章、知乎视频/文章、公众号文章、雪球文章）可在此查看状态；最终发布请前往对应平台后台完成。
          </p>
        </Card>
      ) : (
        <div className="space-y-3">
          {platformDraftJobs.map(({ batch, job, draftPublished }) => {
            const isUncertain =
              Boolean(job.payload?.draft_publish_uncertain) || job.status === "unknown";
            const isPublishing = Boolean(job.payload?.draft_publishing_in_progress);
            const canPublish = !draftPublished && !isUncertain && !isPublishing && job.status === "success";
            const statusBadge = draftPublished
              ? { label: "已正式发布", variant: "success" as const }
              : isUncertain
                ? { label: "结果待核对", variant: "warning" as const }
                : isPublishing
                  ? { label: "正在发布草稿", variant: "info" as const }
                  : job.status === "success"
                    ? { label: "已存入平台草稿箱", variant: "info" as const }
                  : job.status === "failed"
                    ? { label: "存稿失败", variant: "danger" as const }
                    : job.status === "cancelled"
                      ? { label: "已取消", variant: "secondary" as const }
                      : { label: "正在存稿", variant: "outline" as const };
            const effectiveTitle =
              String(job.payload?.title || "").trim() || batch.title_hint || "未命名稿件";
            const accountLabel = accountNameMap[job.account_id] ?? job.account_id;
            return (
              <Card key={job.id}>
                <CardContent className="flex flex-wrap items-center justify-between gap-3 py-4 text-xs">
                  <div className="flex min-w-0 items-center gap-3">
                    <AccountAvatar
                      account={
                        accountById[job.account_id] ?? {
                          id: job.account_id,
                          platform: job.platform,
                          display_name: accountLabel,
                          health_status: "unknown",
                        }
                      }
                      size="md"
                      showPlatformBadge={false}
                      showStatusDot={false}
                    />
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2 font-medium text-foreground">
                        <span className="truncate text-sm">{effectiveTitle}</span>
                        <Badge variant={statusBadge.variant}>{statusBadge.label}</Badge>
                      </div>
                      <div className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5 text-muted-foreground">
                        <span className="font-medium text-foreground">{accountLabel}</span>
                        <span className="inline-flex items-center gap-1">
                          <PlatformIcon platform={job.platform} size="xs" />
                          <span>{PLATFORM_LABELS[job.platform] ?? job.platform}</span>
                        </span>
                        <span className="tabular-nums">· {formatBeijingTime(job.updated_at)}</span>
                        {job.error_detail && !draftPublished ? ` · ${job.error_detail}` : ""}
                      </div>
                    </div>
                  </div>
                  <div className="flex items-center gap-2">
                    <Button
                      variant="outline"
                      size="sm"
                      onClick={() => onOpenLogs(batch.id, job.id)}
                    >
                      查看详情
                    </Button>
                    {canPublish && (
                      <>
                        {accounts.some((a) => a.id === job.account_id) ? (
                          <Button
                            size="sm"
                            variant="outline"
                            disabled={openingBrowserJobId === job.id}
                            title="以当前账号登录态打开平台创作后台发布草稿"
                            onClick={async () => {
                              setOpeningBrowserJobId(job.id);
                              try {
                                const res = await sauApi.openAccountBrowser(job.account_id);
                                setNotice(res.message);
                              } catch (err) {
                                setNotice(
                                  `进入创作后台失败：${err instanceof Error ? err.message : String(err)}`,
                                );
                              } finally {
                                setOpeningBrowserJobId((curr) =>
                                  curr === job.id ? null : curr,
                                );
                              }
                            }}
                          >
                            前往平台后台发布
                            {openingBrowserJobId === job.id ? (
                              <Loader2 className="h-3 w-3 animate-spin" />
                            ) : (
                              <ExternalLink className="h-3 w-3" />
                            )}
                          </Button>
                        ) : (
                          manifest?.platforms?.[job.platform]?.creator_url && (
                            <a
                              href={manifest.platforms[job.platform].creator_url}
                              target="_blank"
                              rel="noreferrer"
                              className="inline-flex h-8 items-center gap-1 rounded-md border border-border bg-card px-2.5 text-xs font-medium hover:bg-muted"
                            >
                              前往平台后台发布
                              <ExternalLink className="h-3 w-3" />
                            </a>
                          )
                        )}
                        <Button
                          size="sm"
                          variant="outline"
                          disabled={busyId === job.id}
                          onClick={() => {
                            setMarkDraftUrl("");
                            setMarkDraftTarget(job);
                          }}
                        >
                          标记已手动发布
                        </Button>
                      </>
                    )}
                  </div>
                </CardContent>
              </Card>
            );
          })}
        </div>
      )}
      </motion.div>

      <Dialog
        open={versionsDraft !== null}
        onClose={() => {
          setVersionsDraft(null);
          setDraftVersions([]);
        }}
        title={versionsDraft ? `「${resolveDraftTitle(versionsDraft)}」历史版本` : "历史版本记录"}
        description="每次保存本地草稿时自动留存最近 20 个快照，恢复前会先自动备份当前内容。"
        maxWidthClass="max-w-lg"
      >
        <div className="space-y-2.5 text-xs">
          {loadingVersions ? (
            <div className="py-6 text-center text-muted-foreground">正在加载历史版本...</div>
          ) : draftVersions.length === 0 ? (
            <div className="rounded-lg border border-dashed border-border py-6 text-center text-muted-foreground">
              暂无历史版本快照（后续修改并保存该草稿时会自动生成）。
            </div>
          ) : (
            <div className="max-h-80 space-y-2 overflow-y-auto pr-1">
              {draftVersions.map((ver) => (
                <div
                  key={ver.id}
                  className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-border bg-surface-subtle/50 px-3 py-2"
                >
                  <div className="min-w-0">
                    <div className="flex flex-wrap items-center gap-1.5 font-medium">
                      <span className="truncate">{ver.title || "未命名草稿"}</span>
                      <Badge variant={ver.reason === "before_restore" ? "warning" : "secondary"} className="text-[10px]">
                        {ver.reason === "before_restore" ? "恢复前备份" : "保存快照"}
                      </Badge>
                    </div>
                    <div className="mt-0.5 text-[11px] text-muted-foreground">
                      {formatBeijingTime(ver.created_at)} · 正文 {ver.summary.char_count ?? 0} 字 · 媒体 {ver.summary.media_count ?? 0} · 账号 {ver.summary.account_count ?? 0}
                    </div>
                  </div>
                  <Button
                    size="sm"
                    variant="outline"
                    disabled={!versionsDraft || busyId === ver.id}
                    onClick={async () => {
                      if (!versionsDraft) return;
                      setBusyId(ver.id);
                      try {
                        await sauApi.restoreDraftVersion(versionsDraft.id, ver.id);
                        setNotice(`已将草稿「${resolveDraftTitle(versionsDraft)}」恢复到 ${formatBeijingTime(ver.created_at)} 的版本`);
                        setVersionsDraft(null);
                        setDraftVersions([]);
                        onRefresh();
                      } catch (err) {
                        setNotice(err instanceof Error ? err.message : String(err));
                      } finally {
                        setBusyId(null);
                      }
                    }}
                  >
                    <RotateCcw className="h-3 w-3" />
                    恢复此版本
                  </Button>
                </div>
              ))}
            </div>
          )}
        </div>
      </Dialog>

      <Dialog
        open={markDraftTarget !== null}
        onClose={() => {
          setMarkDraftTarget(null);
          setMarkDraftUrl("");
        }}
        title="标记平台草稿已手动发布"
        description="上游发布引擎暂不支持直接转正远端草稿。如果你已在平台创作者后台发布，可在此记录最终作品链接。"
      >
        <div className="space-y-3 text-xs">
          <div>
            <label className="mb-1 block font-medium">最终作品链接（选填）</label>
            <Input
              value={markDraftUrl}
              onChange={(e) => setMarkDraftUrl(e.target.value)}
              placeholder="https://..."
            />
          </div>
          <div className="flex justify-end gap-2 pt-1">
            <Button variant="outline" onClick={() => setMarkDraftTarget(null)}>
              取消
            </Button>
            <Button
              disabled={!markDraftTarget || busyId === markDraftTarget?.id}
              onClick={async () => {
                if (!markDraftTarget) return;
                setBusyId(markDraftTarget.id);
                try {
                  await sauApi.markDraftPublished(markDraftTarget.id, {
                    work_url: markDraftUrl.trim() || undefined,
                  });
                  setNotice("已记录该平台草稿正式发布");
                  setMarkDraftTarget(null);
                  setMarkDraftUrl("");
                  onRefresh();
                } catch (err) {
                  setNotice(err instanceof Error ? err.message : String(err));
                } finally {
                  setBusyId(null);
                }
              }}
            >
              确认已发布
            </Button>
          </div>
        </div>
      </Dialog>
    </div>
  );
}
