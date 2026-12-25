import { useEffect, useRef, useState } from "react";
import { AlertTriangle, Camera, Loader2, ShieldAlert, X } from "lucide-react";
import {
  sauApi,
  type FailureSnapshotItem,
  type JobStatus,
} from "@/lib/api";
import { formatBeijingTimestamp } from "@/components/tasks/taskStatus";

const SNAPSHOT_ELIGIBLE_STATUSES = new Set<JobStatus>([
  "failed",
  "unknown",
  "waiting_human",
]);

export function FailureSnapshotPanel({
  jobId,
  status,
}: {
  jobId: string;
  status: JobStatus;
}) {
  const [snapshots, setSnapshots] = useState<FailureSnapshotItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [blobUrls, setBlobUrls] = useState<Record<string, string>>({});
  const [loadingShots, setLoadingShots] = useState<Record<string, boolean>>({});
  const [previewShot, setPreviewShot] = useState<{
    filename: string;
    title: string;
    url: string;
  } | null>(null);

  const blobUrlsRef = useRef<Record<string, string>>({});
  const abortRef = useRef<AbortController | null>(null);

  const revokeAll = () => {
    for (const url of Object.values(blobUrlsRef.current)) {
      try {
        URL.revokeObjectURL(url);
      } catch {
        // ignore
      }
    }
    blobUrlsRef.current = {};
  };

  useEffect(() => {
    // Cancel in-flight requests and revoke all previous blob URLs on job change.
    abortRef.current?.abort();
    const controller = new AbortController();
    abortRef.current = controller;

    revokeAll();
    setBlobUrls({});
    setLoadingShots({});
    setPreviewShot(null);

    if (!jobId || !SNAPSHOT_ELIGIBLE_STATUSES.has(status)) {
      setSnapshots([]);
      setLoading(false);
      return () => {
        controller.abort();
      };
    }

    setLoading(true);
    void sauApi
      .getJobFailureSnapshots(jobId, controller.signal)
      .then((res) => {
        if (controller.signal.aborted) return;
        const list = Array.isArray(res.snapshots) ? res.snapshots : [];
        setSnapshots(list);

        // Lazily load only the first safe screenshot of the newest snapshot.
        const newest = list.find(
          (item) => !item.legacy_redacted && item.safe_screenshots.length > 0,
        );
        if (newest) {
          void loadScreenshot(jobId, newest.safe_screenshots[0], controller.signal);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setSnapshots([]);
        }
      })
      .finally(() => {
        if (!controller.signal.aborted) {
          setLoading(false);
        }
      });

    return () => {
      controller.abort();
      revokeAll();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [jobId, status]);

  const loadScreenshot = async (
    targetJobId: string,
    filename: string,
    signal?: AbortSignal,
  ) => {
    if (!filename || blobUrlsRef.current[filename]) return;
    setLoadingShots((prev) => ({ ...prev, [filename]: true }));
    const activeSignal = signal ?? abortRef.current?.signal;
    const url = await sauApi.fetchFailureSnapshotBlobUrl(
      targetJobId,
      filename,
      activeSignal,
    );
    if (activeSignal?.aborted || abortRef.current?.signal !== activeSignal) {
      if (url) URL.revokeObjectURL(url);
      return;
    }
    setLoadingShots((prev) => {
      const next = { ...prev };
      delete next[filename];
      return next;
    });
    if (!url) return;
    blobUrlsRef.current[filename] = url;
    setBlobUrls((prev) => ({ ...prev, [filename]: url }));
  };

  if (!SNAPSHOT_ELIGIBLE_STATUSES.has(status)) return null;
  if (!loading && snapshots.length === 0) return null;

  return (
    <div className="space-y-2.5 rounded-lg border border-amber-200/80 bg-amber-50/35 p-3 text-xs dark:border-amber-900/60 dark:bg-amber-950/15">
      <div className="flex items-center justify-between gap-2">
        <div className="flex items-center gap-1.5 font-medium text-amber-900 dark:text-amber-200">
          <Camera className="h-3.5 w-3.5" />
          <span>脱敏失败现场快照（{snapshots.length}）</span>
        </div>
        {loading && <Loader2 className="h-3.5 w-3.5 animate-spin text-muted-foreground" />}
      </div>

      <div className="space-y-2.5">
        {snapshots.map((snap) => (
          <div
            key={snap.snapshot_id}
            className="space-y-2 rounded-md border border-border/70 bg-background/90 p-2.5"
          >
            <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
              <div className="flex flex-wrap items-center gap-1.5">
                <span className="rounded bg-muted px-1.5 py-0.5 font-medium text-foreground">
                  第 {snap.attempt_index} 次尝试
                </span>
                {snap.error_type && (
                  <span className="font-mono text-[10px] text-rose-600 dark:text-rose-400">
                    {snap.error_type}
                  </span>
                )}
              </div>
              {snap.ts && (
                <span className="text-[10px] text-muted-foreground tabular-nums">
                  {formatBeijingTimestamp(snap.ts)}
                </span>
              )}
            </div>

            {snap.legacy_redacted ? (
              <div className="flex items-center gap-1.5 rounded border border-border/60 bg-muted/40 px-2 py-1.5 text-[11px] text-muted-foreground">
                <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
                <span>旧版未脱敏快照，已隐藏截图与页面摘录</span>
              </div>
            ) : (
              <>
                {snap.error_message && (
                  <div className="break-words text-[11px] text-foreground/90">
                    {snap.error_message}
                  </div>
                )}

                {snap.pages.map((page) => {
                  const shot = page.screenshot;
                  const imgUrl = shot ? blobUrls[shot] : undefined;
                  const shotLoading = shot ? Boolean(loadingShots[shot]) : false;
                  const errClues = page.dom_clues?.errors ?? [];
                  const dialogClues = page.dom_clues?.dialogs ?? [];

                  return (
                    <div
                      key={`${snap.snapshot_id}-p${page.index}`}
                      className="space-y-1.5 rounded border border-border/60 bg-card/70 p-2"
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px]">
                        <span className="truncate font-medium text-foreground">
                          页面 #{page.index + 1}
                          {page.title ? ` · ${page.title}` : ""}
                        </span>
                        {page.redacted_reason && (
                          <span className="inline-flex items-center gap-1 rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">
                            <AlertTriangle className="h-3 w-3" />
                            涉及登录或验证页，已隐藏截图
                          </span>
                        )}
                      </div>

                      {page.url && (
                        <div className="truncate font-mono text-[10px] text-muted-foreground">
                          {page.url}
                        </div>
                      )}

                      {shot && (
                        <div>
                          {imgUrl ? (
                            <button
                              type="button"
                              onClick={() =>
                                setPreviewShot({
                                  filename: shot,
                                  title: page.title || `第 ${snap.attempt_index} 次尝试 · 页面 #${page.index + 1}`,
                                  url: imgUrl,
                                })
                              }
                              className="group relative block overflow-hidden rounded border border-border bg-muted/40 transition hover:border-foreground/40"
                            >
                              <img
                                src={imgUrl}
                                alt={`失败截图 ${shot}`}
                                className="max-h-40 w-auto object-contain"
                              />
                              <span className="absolute bottom-1 right-1 rounded bg-black/65 px-1.5 py-0.5 text-[10px] text-white opacity-90 group-hover:opacity-100">
                                点击放大
                              </span>
                            </button>
                          ) : (
                            <button
                              type="button"
                              disabled={shotLoading}
                              onClick={() => void loadScreenshot(jobId, shot)}
                              className="inline-flex h-7 items-center gap-1.5 rounded border border-border bg-background px-2.5 text-[11px] font-medium hover:bg-muted disabled:opacity-60"
                            >
                              {shotLoading ? (
                                <Loader2 className="h-3 w-3 animate-spin" />
                              ) : (
                                <Camera className="h-3 w-3" />
                              )}
                              {shotLoading ? "加载截图中..." : "加载脱敏截图"}
                            </button>
                          )}
                        </div>
                      )}

                      {errClues.length > 0 && (
                        <div className="space-y-0.5 text-[11px]">
                          <div className="text-[10px] font-medium text-muted-foreground">
                            页面错误提示：
                          </div>
                          <ul className="list-inside list-disc space-y-0.5 text-rose-700 dark:text-rose-300">
                            {errClues.map((msg, i) => (
                              <li key={i} className="break-words">
                                {msg}
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}

                      {dialogClues.length > 0 && (
                        <div className="space-y-0.5 text-[11px]">
                          <div className="text-[10px] font-medium text-muted-foreground">
                            可见弹窗/遮罩：
                          </div>
                          {dialogClues.slice(0, 3).map((d, i) => (
                            <div
                              key={i}
                              className="truncate rounded bg-muted/50 px-1.5 py-0.5 font-mono text-[10px] text-muted-foreground"
                            >
                              {d.text || d.cls || d.tag}
                            </div>
                          ))}
                        </div>
                      )}
                    </div>
                  );
                })}
              </>
            )}
          </div>
        ))}
      </div>

      {previewShot && (
        <div
          className="fixed inset-0 z-[120] flex items-center justify-center bg-black/75 p-4"
          onClick={() => setPreviewShot(null)}
        >
          <div
            className="relative flex max-h-[90vh] max-w-[92vw] flex-col overflow-hidden rounded-xl border border-border bg-background shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="flex items-center justify-between gap-4 border-b border-border px-4 py-2.5">
              <div className="min-w-0 truncate text-xs font-medium text-foreground">
                {previewShot.title}
              </div>
              <button
                type="button"
                aria-label="关闭大图预览"
                onClick={() => setPreviewShot(null)}
                className="rounded p-1 text-muted-foreground hover:bg-muted hover:text-foreground"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="overflow-auto bg-muted/30 p-3">
              <img
                src={previewShot.url}
                alt={previewShot.title}
                className="max-h-[78vh] w-auto max-w-full object-contain"
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
