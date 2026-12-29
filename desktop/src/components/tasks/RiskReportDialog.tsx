import { useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { PLATFORM_LABELS, sauApi, type PublishJob, type TelemetryStateResponse } from "@/lib/api";

export interface RiskReportTarget {
  job: PublishJob;
  /** failure = 没发出去；feedback = 发出去之后出了问题 */
  kind: "failure" | "feedback";
}

const FEEDBACK_OPTIONS = [
  { value: "no_views", label: "没有播放量" },
  { value: "removed", label: "被平台删除" },
  { value: "warned", label: "收到平台警告" },
  { value: "account_limited", label: "账号被限制" },
] as const;

type Share = "always" | "once" | "never";

/** 匿名上报前先问用户：以后都报、只报这次、不报。 */
export function RiskReportDialog({
  target,
  sharing,
  onClose,
  onDone,
}: {
  target: RiskReportTarget | null;
  /** 已经打开了匿名共享，就不用再问 */
  sharing: boolean;
  onClose: () => void;
  onDone: (message: string, state?: TelemetryStateResponse) => void;
}) {
  const [signal, setSignal] = useState("");
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState("");
  useEffect(() => {
    setSignal("");
    setFailure("");
  }, [target]);

  const feedback = target?.kind === "feedback";
  const submit = async (share: Share) => {
    if (!target) return;
    if (!feedback && share === "never") {
      onClose();
      return;
    }
    setBusy(true);
    setFailure("");
    try {
      if (feedback) {
        await sauApi.sendRiskFeedback(target.job.id, signal, share);
        onDone(
          share === "never" ? "已记在这条投稿上，没有上报" : "已匿名上报，谢谢",
          share === "always" ? await sauApi.getTelemetryState() : undefined,
        );
      } else {
        const res = await sauApi.reportJobTelemetry(target.job.id, share === "always");
        onDone("已匿名上报，谢谢", res.state);
      }
    } catch (err) {
      setFailure(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  };

  const platform = target ? (PLATFORM_LABELS[target.job.platform] ?? target.job.platform) : "";
  const blocked = busy || (feedback && !signal);
  return (
    <Dialog
      open={target !== null}
      hideCloseButton={busy}
      onClose={() => {
        if (!busy) onClose();
      }}
      title={feedback ? `${platform}这条发完出了什么问题？` : "匿名上报这次的问题？"}
      description="我们靠这些情况知道哪个平台管得严，再改进软件。"
    >
      <div className="space-y-4 text-sm">
        {feedback && (
          <div role="radiogroup" aria-label="出了什么问题" className="grid grid-cols-2 gap-2">
            {FEEDBACK_OPTIONS.map((opt) => (
              <button
                key={opt.value}
                type="button"
                role="radio"
                aria-checked={signal === opt.value}
                onClick={() => setSignal(opt.value)}
                className={`rounded-lg border px-3 py-2.5 text-left text-xs ${
                  signal === opt.value
                    ? "border-primary bg-primary/10 font-semibold"
                    : "border-border bg-card hover:border-foreground/30"
                }`}
              >
                {opt.label}
              </button>
            ))}
          </div>
        )}
        <div className="grid grid-cols-2 gap-3 rounded-lg border border-border bg-surface-subtle/50 p-3 text-xs">
          <div>
            <div className="font-medium">会上报</div>
            <div className="mt-1 text-muted-foreground">
              平台、视频还是图文、手动还是自动、遇到哪种情况、软件版本和系统
              {!feedback && target && (target.job.error_code === "engine_bug" || !target.job.payload?.risk_signal) ? "，还有去掉隐私的报错" : ""}
            </div>
          </div>
          <div>
            <div className="font-medium">不会上报</div>
            <div className="mt-1 text-muted-foreground">账号、标题、视频、作品链接</div>
          </div>
        </div>
        {failure && <p className="text-xs text-rose-700 dark:text-rose-300">{failure}</p>}
        <div className="flex flex-wrap justify-end gap-2">
          {sharing ? (
            <Button size="sm" disabled={blocked} onClick={() => void submit("once")}>
              上报
            </Button>
          ) : (
            <>
              <Button size="sm" variant="ghost" disabled={blocked} onClick={() => void submit("never")}>
                不上报
              </Button>
              <Button size="sm" variant="outline" disabled={blocked} onClick={() => void submit("once")}>
                只报这一次
              </Button>
              <Button size="sm" disabled={blocked} onClick={() => void submit("always")}>
                以后都匿名上报
              </Button>
            </>
          )}
        </div>
      </div>
    </Dialog>
  );
}
