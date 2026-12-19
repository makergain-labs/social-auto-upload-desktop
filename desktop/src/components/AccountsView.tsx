import { useState } from "react";
import { motion } from "framer-motion";
import { AlertTriangle, FolderLock, Globe, Plus, QrCode, ShieldCheck, Trash2 } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { PLATFORM_CATALOG, PLATFORM_LABELS, sauApi, type Account, type AccountGroup } from "@/lib/api";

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
  const [activeGroup, setActiveGroup] = useState<string>("all");
  const [platform, setPlatform] = useState("douyin");
  const [displayName, setDisplayName] = useState("");
  const [groupId, setGroupId] = useState("");
  const [proxyUrl, setProxyUrl] = useState("");
  const [notes, setNotes] = useState("");
  const [groupName, setGroupName] = useState("");
  const [groupTags, setGroupTags] = useState("");
  const [excludedPlatforms, setExcludedPlatforms] = useState<string[]>(["xiaohongshu"]);
  const [feedback, setFeedback] = useState<string | null>(null);

  const visibleAccounts = accounts.filter((a) =>
    activeGroup === "all" ? true : a.group_id === activeGroup,
  );

  const handleCreateAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!displayName.trim()) return;
    try {
      await sauApi.createAccount({
        platform,
        display_name: displayName.trim(),
        group_id: groupId || null,
        proxy_url: proxyUrl.trim() || null,
        notes: notes.trim(),
      });
      setDisplayName("");
      setProxyUrl("");
      setNotes("");
      setShowAddAccount(false);
      onRefresh();
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : String(err));
    }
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
      excluded_platforms: excludedPlatforms,
    });
    setGroupName("");
    setGroupTags("");
    setExcludedPlatforms(["xiaohongshu"]);
    setShowAddGroup(false);
    onRefresh();
  };

  const toggleExcluded = (plat: string) => {
    setExcludedPlatforms((prev) =>
      prev.includes(plat) ? prev.filter((x) => x !== plat) : [...prev, plat],
    );
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">账号管理</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            每个账号拥有独立登录空间，登录态仅保存在你的电脑本地，绝不上传云端。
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
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setActiveGroup("all")}
            className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
              activeGroup === "all"
                ? "border-primary bg-primary text-primary-foreground"
                : "border-border bg-card text-muted-foreground hover:text-foreground"
            }`}
          >
            全部 ({accounts.length})
          </button>
          {groups.map((g) => {
            const count = accounts.filter((a) => a.group_id === g.id).length;
            return (
              <button
                key={g.id}
                type="button"
                onClick={() => setActiveGroup(g.id)}
                className={`rounded-full border px-3 py-1 text-xs font-medium transition-colors ${
                  activeGroup === g.id
                    ? "border-primary bg-primary text-primary-foreground"
                    : "border-border bg-card text-foreground hover:border-foreground/30"
                }`}
              >
                {g.name} ({count})
                {g.excluded_platforms?.length > 0 && (
                  <span className="ml-1 opacity-70">
                    · 排除 {g.excluded_platforms.map((p) => PLATFORM_LABELS[p] ?? p).join("/")}
                  </span>
                )}
              </button>
            );
          })}
        </div>
      )}

      {visibleAccounts.length === 0 ? (
        <Card className="border-dashed py-14 text-center">
          <p className="text-sm font-medium">当前分组暂无创作者账号</p>
          <p className="mt-1 text-xs text-muted-foreground">
            添加后将自动为该账号准备独立本地登录空间，安全隔离不串号。
          </p>
        </Card>
      ) : (
        <div className="grid gap-4 md:grid-cols-2">
          {visibleAccounts.map((acc) => (
            <motion.div key={acc.id} layout initial={{ opacity: 0, y: 8 }} animate={{ opacity: 1, y: 0 }}>
              <Card className="hover:border-foreground/20">
                <CardHeader className="flex-row items-start justify-between space-y-0 pb-3">
                  <div>
                    <CardTitle className="flex flex-wrap items-center gap-2 text-base">
                      {acc.display_name}
                      <Badge variant="outline">{PLATFORM_LABELS[acc.platform] ?? acc.platform}</Badge>
                      {acc.platform === "xiaohongshu" && (
                        <Badge variant="warning">
                          <AlertTriangle className="h-3 w-3" />
                          高风控
                        </Badge>
                      )}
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
                  <div
                    title={acc.profile_dir}
                    className="flex items-center gap-2 rounded-md bg-muted/60 px-2.5 py-1.5 text-[11px] text-muted-foreground"
                  >
                    <FolderLock className="h-3.5 w-3.5 shrink-0" />
                    <span className="truncate">独立本地空间已就绪（悬停查看位置）</span>
                  </div>
                  {acc.proxy_url_masked && (
                    <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
                      <Globe className="h-3.5 w-3.5 shrink-0" />
                      <span className="font-mono">{acc.proxy_url_masked}</span>
                    </div>
                  )}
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
              <optgroup label="国内平台（9）">
                {PLATFORM_CATALOG.filter((p) => p.region === "domestic").map((p) => (
                  <option key={p.key} value={p.key}>
                    {p.label}
                    {p.highRisk ? "（高风控 · 默认仅演练）" : ""}
                  </option>
                ))}
              </optgroup>
              <optgroup label="海外平台（5）">
                {PLATFORM_CATALOG.filter((p) => p.region === "overseas").map((p) => (
                  <option key={p.key} value={p.key}>
                    {p.label}
                  </option>
                ))}
              </optgroup>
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
          <div>
            <label className="mb-1 block text-xs font-medium">独立代理（可选，密码脱敏存储）</label>
            <Input
              value={proxyUrl}
              onChange={(e) => setProxyUrl(e.target.value)}
              placeholder="http://127.0.0.1:7890 或 socks5://..."
            />
          </div>
          <div>
            <label className="mb-1 block text-xs font-medium">备注（可选）</label>
            <Input value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="账号定位或用途" />
          </div>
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
          <div>
            <label className="mb-1.5 block text-xs font-medium">默认排除平台（按组投稿时自动跳过）</label>
            <div className="flex flex-wrap gap-1.5">
              {Object.entries(PLATFORM_LABELS).map(([key, label]) => {
                const active = excludedPlatforms.includes(key);
                return (
                  <button
                    key={key}
                    type="button"
                    onClick={() => toggleExcluded(key)}
                    className={`rounded-md border px-2 py-1 text-[11px] transition-colors ${
                      active
                        ? "border-amber-400 bg-amber-50 text-amber-800 dark:bg-amber-950/60 dark:text-amber-300"
                        : "border-border text-muted-foreground hover:text-foreground"
                    }`}
                  >
                    {label}
                  </button>
                );
              })}
            </div>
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
