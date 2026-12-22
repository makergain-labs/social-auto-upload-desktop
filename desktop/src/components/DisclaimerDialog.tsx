import { ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { getVersionStage } from "@/lib/version";

export const DISCLAIMER_STORAGE_KEY = "sadou_disclaimer_ack_v1";
export const LEGACY_DISCLAIMER_STORAGE_KEY = "sau_desktop_disclaimer_ack_v1";

export const DISCLAIMER_ITEMS: Array<{ title: string; body: string }> = [
  {
    title: "1. 工具用途",
    body: "用于把你的原创内容同步发到自己的各平台账号，不支持批量营销或绕过平台验证。",
  },
  {
    title: "2. 隐私与本地安全",
    body: "账号登录态、稿件与日志仅保存在你的电脑本地，绝不上传。平台状态仅公开只读查看，匿名共享默认关闭。",
  },
  {
    title: "3. 合规提醒",
    body: "请遵守各平台规则与法律法规；因违规内容或平台风控导致的限流、封禁等风险需自行承担。",
  },
];

export function DisclaimerDialog({
  open,
  onAccept,
  onClose,
  requireAck = false,
  appVersion,
}: {
  open: boolean;
  onAccept: () => void;
  onClose: () => void;
  requireAck?: boolean;
  appVersion?: string;
}) {
  const versionStage = getVersionStage(appVersion);
  return (
    <Dialog
      open={open}
      onClose={requireAck ? () => {} : onClose}
      hideCloseButton={requireAck}
      title="免责声明与隐私承诺"
      description="首次使用前，花 5 秒了解一下使用边界。"
    >
      <div className="space-y-3 text-xs leading-relaxed">
        {versionStage.isPrerelease && (
          <div className="rounded-lg border border-amber-200 bg-amber-50/70 p-3 dark:border-amber-900/60 dark:bg-amber-950/35">
            <div className="font-medium text-amber-900 dark:text-amber-200">
              {versionStage.fullLabel}
              {appVersion ? `（v${appVersion}）` : ""}
            </div>
            <p className="mt-1 text-amber-800/90 dark:text-amber-300/90">
              软件目前处于早期预览与快速迭代阶段，首次使用建议先通过 Dry-Run 演练熟悉流程，欢迎随时向我们反馈体验与建议。
            </p>
          </div>
        )}
        {DISCLAIMER_ITEMS.map((item) => (
          <div key={item.title} className="rounded-lg border border-border bg-surface-subtle/60 p-3">
            <div className="font-medium text-foreground">{item.title}</div>
            <p className="mt-1 text-muted-foreground">{item.body}</p>
          </div>
        ))}
        <div className="flex items-center justify-end gap-2 pt-2">
          {!requireAck && (
            <Button variant="outline" size="sm" onClick={onClose}>
              关闭
            </Button>
          )}
          <Button size="sm" onClick={onAccept}>
            <ShieldCheck className="h-3.5 w-3.5" />
            {requireAck ? "我已了解并同意" : "知道了"}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
