import { useState } from "react";
import { motion } from "framer-motion";
import { FolderLock, Plus, QrCode, ShieldCheck, Trash2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { PLATFORM_LABELS, sauApi, type Account, type AccountGroup } from "@/lib/api";

export function AccountsView({
  groups,
  accounts,
  onRefresh,
}: {
  groups: AccountGroup[];
  accounts: Account[];
  onRefresh: () => void;
}) {
  const [showAddAccount, setShowAddAccount] = useState(false);
  const [showAddGroup, setShowAddGroup] = useState(false);
  const [platform, setPlatform] = useState("douyin");
  const [displayName, setDisplayName] = useState("");
  const [groupId, setGroupId] = useState("");
  const [groupName, setGroupName] = useState("");
  const [groupTags, setGroupTags] = useState("");
  const [feedback, setFeedback] = useState<string | null>(null);

  const handleCreateAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!displayName.trim()) return;
    await sauApi.createAccount({
      platform,
      display_name: displayName.trim(),
      group_id: groupId || null,
    });
    setDisplayName("");
    setShowAddAccount(false);
    onRefresh();
  };

  const handleCreateGroup = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!groupName.trim()) return;
    await sauApi.createGroup({
      name: groupName.trim(),
      default_tags: groupTags
        .split(",")
        .map((s) => s.trim())
        .filter(Boolean),
      default_ai_declaration: false,
    });
    setGroupName("");
    setGroupTags("");
    setShowAddGroup(false);
    onRefresh();
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">账号与分组</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            每个账号独占 <code className="rounded bg-muted px-1 py-0.5 text-xs">0700</code> 本地浏览器 Profile 目录，Cookie 零上云。
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={() => setShowAddGroup(true)}>
            <Plus className="h-3.5 w-3.5" />
            新建分组
          </Button>
          <Button size="sm" onClick={() => setShowAddAccount(true)}>
            <Plus className="h-3.5 w-3.5" />
            添加账号
          </Button>
        </div>
      </div>

      {feedback && (
        <motion.div
          initial={{ opacity: 0, y: -4 }}
          animate={{ opacity: 1, y: 0 }}
          className="rounded-lg border border-border bg-card px-4 py-2.5 text-xs text-foreground"
        >
          {feedback}
        </motion.div>
      )}

      {groups.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {groups.map((g) => (
            <Badge key={g.id} variant="outline" className="px-3 py-1 text-xs">
              {g.name}
              {g.default_tags.length > 0 && (
                <span className="ml-1 text-muted-foreground">· {g.default_tags.join(" / ")}</span>
              )}
            </Badge>
          ))}
        </div>
      )}

      {accounts.length === 0 ? (
        <Card className="border-dashed py-14 text-center">
          <p className="text-sm font-medium">尚未添加任何创作者账号</p>
          <p className="mt-1 text-xs text-muted-foreground">
            添加后将自动在 ~/.sau-desktop/profiles/ 下创建独立 0700 隔离目录。
          </p>
        </Card>
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          {accounts.map((acc) => (
            <motion.div key={acc.id} layout initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }}>
              <Card className="hover:border-foreground/20">
                <CardHeader className="flex-row items-start justify-between space-y-0 pb-3">
                  <div>
                    <CardTitle className="flex items-center gap-2 text-base">
                      {acc.display_name}
                      <Badge variant="outline">{PLATFORM_LABELS[acc.platform] ?? acc.platform}</Badge>
                    </CardTitle>
                    <CardDescription className="mt-1 font-mono text-[11px]">{acc.id}</CardDescription>
                  </div>
                  <Badge
                    variant={
                      acc.health_status === "ok"
                        ? "success"
                        : acc.health_status === "auth_required"
                          ? "warning"
                          : "secondary"
                    }
                  >
                    {acc.health_status === "ok"
                      ? "状态正常"
                      : acc.health_status === "auth_required"
                        ? "需重新登录"
                        : "未检测"}
                  </Badge>
                </CardHeader>
                <CardContent className="space-y-3">
                  <div className="flex items-center gap-2 rounded-md bg-muted/60 px-2.5 py-1.5 font-mono text-[11px] text-muted-foreground">
                    <FolderLock className="h-3.5 w-3.5 shrink-0" />
                    <span className="truncate">{acc.profile_dir}</span>
                  </div>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-2">
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={async () => {
                          const res = await sauApi.checkAccount(acc.id);
                          setFeedback(`${acc.display_name} 检测结果：${res.message}`);
                          onRefresh();
                        }}
                      >
                        <ShieldCheck className="h-3.5 w-3.5" />
                        被动检测
                      </Button>
                      <Button
                        variant="secondary"
                        size="sm"
                        onClick={async () => {
                          const res = await sauApi.loginAccount(acc.id);
                          setFeedback(`${acc.display_name} 扫码登录：${res.message}`);
                          onRefresh();
                        }}
                      >
                        <QrCode className="h-3.5 w-3.5" />
                        扫码登录
                      </Button>
                    </div>
                    <Button
                      variant="ghost"
                      size="icon"
                      title="删除账号"
                      onClick={async () => {
                        try {
                          await sauApi.deleteAccount(acc.id);
                          onRefresh();
                        } catch (err) {
                          setFeedback(err instanceof Error ? err.message : String(err));
                        }
                      }}
                    >
                      <Trash2 className="h-3.5 w-3.5 text-muted-foreground" />
                    </Button>
                  </div>
                </CardContent>
              </Card>
            </motion.div>
          ))}
        </div>
      )}

      <Dialog open={showAddAccount} onClose={() => setShowAddAccount(false)} title="添加创作者账号">
        <form onSubmit={handleCreateAccount} className="space-y-3">
          <div>
            <label className="mb-1 block text-xs font-medium">平台</label>
            <select
              value={platform}
              onChange={(e) => setPlatform(e.target.value)}
              className="flex h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
            >
              {Object.entries(PLATFORM_LABELS).map(([k, v]) => (
                <option key={k} value={k}>
                  {v} ({k})
                </option>
              ))}
            </select>
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium">账号备注名</label>
            <Input
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              placeholder="例如：主号 / 科技号"
            />
          </div>
          {groups.length > 0 && (
            <div>
              <label className="mb-1 block text-xs font-medium">所属分组（可选）</label>
              <select
                value={groupId}
                onChange={(e) => setGroupId(e.target.value)}
                className="flex h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
              >
                <option value="">不分组</option>
                {groups.map((g) => (
                  <option key={g.id} value={g.id}>
                    {g.name}
                  </option>
                ))}
              </select>
            </div>
          )}
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="outline" onClick={() => setShowAddAccount(false)}>
              取消
            </Button>
            <Button type="submit">创建隔离账号</Button>
          </div>
        </form>
      </Dialog>

      <Dialog open={showAddGroup} onClose={() => setShowAddGroup(false)} title="新建账号分组">
        <form onSubmit={handleCreateGroup} className="space-y-3">
          <div>
            <label className="mb-1 block text-xs font-medium">分组名称</label>
            <Input
              value={groupName}
              onChange={(e) => setGroupName(e.target.value)}
              placeholder="例如：MakerGain 矩阵"
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium">默认标签（逗号分隔）</label>
            <Input
              value={groupTags}
              onChange={(e) => setGroupTags(e.target.value)}
              placeholder="AI, 开源, 独立开发"
            />
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="outline" onClick={() => setShowAddGroup(false)}>
              取消
            </Button>
            <Button type="submit">创建分组</Button>
          </div>
        </form>
      </Dialog>
    </div>
  );
}
