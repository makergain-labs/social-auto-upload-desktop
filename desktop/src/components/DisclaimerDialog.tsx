import { ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";

export const DISCLAIMER_STORAGE_KEY = "sau_desktop_disclaimer_ack_v1";

export const DISCLAIMER_ITEMS: Array<{ title: string; body: string }> = [
  {
    title: "1. 工具定位",
    body: "SAU Desktop 为社区开源的多平台内容发布辅助工具（MIT 协议），仅用于帮助创作者管理自己合法拥有的账号与原创内容，不提供任何批量营销、代发或绕过平台验证的能力。",
  },
  {
    title: "2. 隐私与本地安全",
    body: "你的账号登录状态、浏览器环境、稿件记录及运行日志均仅保存在你自己的电脑本地，绝不上传至任何第三方服务器。日志仅保留最近 7 天，导出诊断包时自动隐藏敏感信息。",
  },
  {
    title: "3. 合规与风险自担",
    body: "各内容平台的规则与风控策略可能随时调整。使用前请遵守所在平台的服务条款与当地法律法规；因违规内容、高频操作或平台规则变化导致的限流、封禁等风险由使用者自行承担。",
  },
  {
    title: "4. 内容与 AI 标识",
    body: "如作品包含 AI 生成或合成内容，请主动勾选相应声明开关；本工具默认不替你预勾选可选声明，以避免误标普通实拍内容。",
  },
];

export function DisclaimerDialog({
  open,
  onAccept,
  onClose,
  requireAck = false,
}: {
  open: boolean;
  onAccept: () => void;
  onClose: () => void;
  requireAck?: boolean;
}) {
  return (
    <Dialog
      open={open}
      onClose={requireAck ? () => {} : onClose}
      title="免责声明与隐私承诺"
      description="首次使用前请花 10 秒钟了解本工具的定位与安全边界。"
    >
      <div className="space-y-3 text-xs leading-relaxed">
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
