import { useEffect, useMemo, useState } from "react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { effectiveScheduleStrategy } from "@/components/tasks/taskStatus";
import { getDesktopHost } from "@/lib/runtime";
import type { PlatformPolicyItem, PublishBatch } from "@/lib/api";

const AUTOSTART_ASKED_KEY = "sadou_autostart_asked_v1";
/** Posts spread over the next minutes don't need the app to survive a restart. */
const ASK_FROM_MS = 2 * 3600_000;

/** Is there a post this PC itself has to send, far enough away that a restart could come first? */
export function hasDistantLocalSchedule(
  batches: PublishBatch[],
  policies: Record<string, PlatformPolicyItem>,
  now = Date.now(),
): boolean {
  return batches.some((b) =>
    b.jobs.some((j) => {
      if (j.status !== "queued" || j.paused || j.payload?.dry_run) return false;
      const due = String(j.payload?.scheduled_at ?? b.scheduled_at ?? "");
      return (
        new Date(due).getTime() - now > ASK_FROM_MS && effectiveScheduleStrategy(j, b, policies) === "local"
      );
    }),
  );
}

/** The two questions only the installed app asks: what closing means, and whether to open at sign-in. */
export function DesktopPrompts({
  batches,
  policies,
}: {
  batches: PublishBatch[];
  policies: Record<string, PlatformPolicyItem>;
}) {
  const [host] = useState(getDesktopHost);
  const [closeOpen, setCloseOpen] = useState(false);
  const [autostartOpen, setAutostartOpen] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    let stop: (() => void) | undefined;
    let gone = false;
    void host.onCloseAsked(() => setCloseOpen(true)).then((fn) => {
      if (gone) fn();
      else stop = fn;
    });
    return () => {
      gone = true;
      stop?.();
    };
  }, [host]);

  const needsAutostart = useMemo(() => hasDistantLocalSchedule(batches, policies), [batches, policies]);
  useEffect(() => {
    if (!needsAutostart || !host.capabilities.tray) return;
    try {
      if (localStorage.getItem(AUTOSTART_ASKED_KEY)) return;
    } catch {
      return;
    }
    let active = true;
    void host
      .autostartEnabled()
      .then((on) => active && !on && setAutostartOpen(true))
      .catch(() => {});
    return () => {
      active = false;
    };
  }, [host, needsAutostart]);

  const answerAutostart = async (enable: boolean) => {
    try {
      if (enable) await host.setAutostart(true);
      localStorage.setItem(AUTOSTART_ASKED_KEY, "1");
      setAutostartOpen(false);
    } catch {
      setError("没有打开成功，可以稍后在“设置”里再试。");
    }
  };

  return (
    <>
      <Dialog
        open={closeOpen}
        onClose={() => setCloseOpen(false)}
        title="软件会留在后台"
        description="这样定时投稿才能按时发。想再打开，点桌面图标，或屏幕角落的小豆子图标。"
      >
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={() => void host.quitApp()}>
            完全退出
          </Button>
          <Button
            onClick={() => {
              setCloseOpen(false);
              void host.keepInBackground();
            }}
          >
            留在后台
          </Button>
        </div>
      </Dialog>

      <Dialog
        open={autostartOpen && !closeOpen}
        onClose={() => void answerAutostart(false)}
        title="开机时自动打开撒豆？"
        description="你有定时投稿要靠这台电脑发。如果电脑重启后软件没打开，就会错过时间。"
      >
        {error && <p className="mb-3 text-xs text-rose-600 dark:text-rose-400">{error}</p>}
        <div className="flex justify-end gap-2">
          <Button variant="outline" onClick={() => void answerAutostart(false)}>
            不用
          </Button>
          <Button onClick={() => void answerAutostart(true)}>自动打开</Button>
        </div>
      </Dialog>
    </>
  );
}
