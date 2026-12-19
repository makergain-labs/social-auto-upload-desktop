import { useState } from "react";
import { AnimatePresence, motion } from "framer-motion";
import {
  AlertTriangle,
  Check,
  FolderKanban,
  FolderLock,
  Globe,
  Plus,
  QrCode,
  ShieldCheck,
  Tag,
  Trash2,
  UserPlus,
  Users,
  X,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { TabsBar } from "@/components/ui/tabs";
import {
  PLATFORM_CATALOG,
  PLATFORM_LABELS,
  sauApi,
  type Account,
  type AccountGroup,
} from "@/lib/api";

type WorkspaceTab = "accounts" | "groups";

function healthLabel(status: string): string {
  if (status === "ok") return "状态正常";
  if (status === "auth_required") return "需重新登录";
  return "未检测";
}

function healthBadgeVariant(status: string): "success" | "warning" | "secondary" {
  if (status === "ok") return "success";
  if (status === "auth_required") return "warning";
  return "secondary";
}

function toggleId(list: string[], id: string): string[] {
  return list.includes(id) ? list.filter((x) => x !== id) : [...list, id];
}

export function AccountsView({
  groups,
  accounts,
  onRefresh,
}: {
  groups: AccountGroup[];
  accounts: Account[];
  onRefresh: () => void;
}) {
  const [tab, setTab] = useState<WorkspaceTab>("accounts");
  const [feedback, setFeedback] = useState<string | null>(null);

  // Add account modal
  const [showAddAccount, setShowAddAccount] = useState(false);
  const [platform, setPlatform] = useState("douyin");
  const [displayName, setDisplayName] = useState("");
  const [newAccGroupIds, setNewAccGroupIds] = useState<string[]>([]);
  const [proxyUrl, setProxyUrl] = useState("");
  const [notes, setNotes] = useState("");

  // Edit single account's joined groups
  const [editingAccount, setEditingAccount] = useState<Account | null>(null);
  const [selectedGroupIds, setSelectedGroupIds] = useState<string[]>([]);

  // Add group modal
  const [showAddGroup, setShowAddGroup] = useState(false);
  const [groupName, setGroupName] = useState("");
  const [groupTags, setGroupTags] = useState("");
  const [newGroupAccountIds, setNewGroupAccountIds] = useState<string[]>([]);
  const [excludedPlatforms, setExcludedPlatforms] = useState<string[]>(["xiaohongshu"]);

  // Manage single group's member accounts
  const [managingGroup, setManagingGroup] = useState<AccountGroup | null>(null);
  const [selectedMemberIds, setSelectedMemberIds] = useState<string[]>([]);

  // Confirm delete group modal
  const [deletingGroup, setDeletingGroup] = useState<AccountGroup | null>(null);

  const openEditAccountGroups = (acc: Account) => {
    setEditingAccount(acc);
    setSelectedGroupIds(Array.from(new Set(acc.group_ids ?? [])));
  };

  const openManageGroupMembers = (group: AccountGroup) => {
    setManagingGroup(group);
    setSelectedMemberIds(Array.from(new Set(group.account_ids ?? [])));
  };

  const handleCreateAccount = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!displayName.trim()) return;
    try {
      await sauApi.createAccount({
        platform,
        display_name: displayName.trim(),
        group_ids: Array.from(new Set(newAccGroupIds)),
        proxy_url: proxyUrl.trim() || null,
        notes: notes.trim(),
      });
      setDisplayName("");
      setNewAccGroupIds([]);
      setProxyUrl("");
      setNotes("");
      setShowAddAccount(false);
      setFeedback("已创建独立账号空间");
      onRefresh();
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : String(err));
    }
  };

  const handleSaveAccountGroups = async () => {
    if (!editingAccount) return;
    try {
      await sauApi.setAccountGroups(editingAccount.id, Array.from(new Set(selectedGroupIds)));
      setFeedback(`已更新「${editingAccount.display_name}」的所属分组`);
      setEditingAccount(null);
      onRefresh();
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : String(err));
    }
  };

  const handleCreateGroup = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!groupName.trim()) return;
    try {
      await sauApi.createGroup({
        name: groupName.trim(),
        default_tags: groupTags
          .split(",")
          .map((s) => s.trim())
          .filter(Boolean),
        default_ai_declaration: false,
        excluded_platforms: excludedPlatforms,
        account_ids: Array.from(new Set(newGroupAccountIds)),
      });
      setGroupName("");
      setGroupTags("");
      setNewGroupAccountIds([]);
      setExcludedPlatforms(["xiaohongshu"]);
      setShowAddGroup(false);
      setFeedback("已创建发布分组");
      onRefresh();
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : String(err));
    }
  };

  const handleSaveGroupMembers = async () => {
    if (!managingGroup) return;
    try {
      await sauApi.setGroupMembers(managingGroup.id, Array.from(new Set(selectedMemberIds)));
      setFeedback(`已更新分组「${managingGroup.name}」的成员`);
      setManagingGroup(null);
      onRefresh();
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : String(err));
    }
  };

  const handleRemoveMember = async (group: AccountGroup, accountId: string, accountName: string) => {
    try {
      await sauApi.removeGroupMember(group.id, accountId);
      setFeedback(`已将「${accountName}」移出分组「${group.name}」（账号本身保留）`);
      onRefresh();
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : String(err));
    }
  };

  const handleConfirmDeleteGroup = async () => {
    if (!deletingGroup) return;
    try {
      await sauApi.deleteGroup(deletingGroup.id);
      setFeedback(`已删除分组「${deletingGroup.name}」，所有账号均已保留`);
      setDeletingGroup(null);
      onRefresh();
    } catch (err) {
      setFeedback(err instanceof Error ? err.message : String(err));
    }
  };

  return (
    <div className="space-y-6">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">账号与分组</h1>
          <p className="mt-1 text-sm text-muted-foreground">
            {tab === "accounts"
              ? "「我的账号」只管理单个账号的登录与所属分组；一个账号可加入多个分组。"
              : "「发布分组」只管理一组要一起发稿的账号；每个账号在同组内唯一且不会重复。"}
          </p>
        </div>
        {tab === "accounts" ? (
          <Button size="sm" onClick={() => setShowAddAccount(true)}>
            <Plus className="h-3.5 w-3.5" />
            添加账号
          </Button>
        ) : (
          <Button size="sm" onClick={() => setShowAddGroup(true)}>
            <Plus className="h-3.5 w-3.5" />
            新建分组
          </Button>
        )}
      </div>

      <div className="flex flex-wrap items-center justify-between gap-3">
        <TabsBar
          layoutId="accounts-groups-tab"
          value={tab}
          onChange={(v) => setTab(v as WorkspaceTab)}
          options={[
            { value: "accounts", label: "我的账号", count: accounts.length },
            { value: "groups", label: "发布分组", count: groups.length },
          ]}
        />
        <span className="text-xs text-muted-foreground">
          {tab === "accounts"
            ? "点击账号卡片上的「调整分组」即可多选所属分组"
            : "移除成员或删除分组都不会删除你的账号"}
        </span>
      </div>

      {feedback && (
        <motion.div
          initial={{ opacity: 0, y: -4 }}
          animate={{ opacity: 1, y: 0 }}
          className="flex items-center justify-between gap-3 rounded-lg border border-border bg-card px-4 py-2.5 text-xs text-foreground"
        >
          <span>{feedback}</span>
          <button
            type="button"
            onClick={() => setFeedback(null)}
            className="rounded p-0.5 text-muted-foreground hover:text-foreground"
            title="关闭提示"
          >
            <X className="h-3.5 w-3.5" />
          </button>
        </motion.div>
      )}

      <AnimatePresence mode="wait">
        {tab === "accounts" ? (
          <motion.div
            key="tab-accounts"
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.16 }}
          >
            {accounts.length === 0 ? (
              <Card className="border-dashed py-14 text-center">
                <Users className="mx-auto mb-2.5 h-7 w-7 text-muted-foreground/70" />
                <p className="text-sm font-medium">还没有添加创作者账号</p>
                <p className="mt-1 text-xs text-muted-foreground">
                  每个账号都会获得独立的本地登录空间，安全隔离不串号。
                </p>
                <Button size="sm" className="mt-4" onClick={() => setShowAddAccount(true)}>
                  <Plus className="h-3.5 w-3.5" />
                  添加第一个账号
                </Button>
              </Card>
            ) : (
              <div className="grid gap-4 md:grid-cols-2">
                {accounts.map((acc) => {
                  const joinedGroups = acc.groups ?? [];
                  return (
                    <motion.div key={acc.id} layout>
                      <Card className="h-full hover:border-foreground/20">
                        <CardHeader className="flex-row items-start justify-between space-y-0 pb-3">
                          <div className="min-w-0">
                            <CardTitle className="flex flex-wrap items-center gap-2 text-base">
                              <span className="truncate">{acc.display_name}</span>
                              <Badge variant="outline">
                                {PLATFORM_LABELS[acc.platform] ?? acc.platform}
                              </Badge>
                              {acc.platform === "xiaohongshu" && (
                                <Badge variant="warning">
                                  <AlertTriangle className="h-3 w-3" />
                                  高风控
                                </Badge>
                              )}
                            </CardTitle>
                            <CardDescription className="mt-1 font-mono text-[11px]">
                              {acc.notes ? `${acc.notes} · ${acc.id}` : acc.id}
                            </CardDescription>
                          </div>
                          <Badge variant={healthBadgeVariant(acc.health_status)}>
                            {healthLabel(acc.health_status)}
                          </Badge>
                        </CardHeader>

                        <CardContent className="space-y-3">
                          <div className="rounded-lg border border-border/70 bg-surface-subtle/60 px-3 py-2.5">
                            <div className="mb-1.5 flex items-center justify-between gap-2">
                              <span className="text-[11px] font-medium text-muted-foreground">
                                已加入分组
                              </span>
                              <button
                                type="button"
                                onClick={() => openEditAccountGroups(acc)}
                                className="inline-flex items-center gap-1 rounded px-1.5 py-0.5 text-[11px] font-medium text-foreground transition-colors hover:bg-muted"
                              >
                                <FolderKanban className="h-3 w-3" />
                                调整分组
                              </button>
                            </div>
                            {joinedGroups.length === 0 ? (
                              <span className="text-xs text-muted-foreground">暂未分组</span>
                            ) : (
                              <div className="flex flex-wrap gap-1.5">
                                {joinedGroups.map((g) => (
                                  <Badge key={g.id} variant="secondary" className="font-normal">
                                    {g.name}
                                  </Badge>
                                ))}
                              </div>
                            )}
                          </div>

                          <div
                            title={acc.profile_dir}
                            className="flex items-center gap-2 rounded-md bg-muted/50 px-2.5 py-1.5 text-[11px] text-muted-foreground"
                          >
                            <FolderLock className="h-3.5 w-3.5 shrink-0" />
                            <span className="truncate">独立本地登录空间已就绪</span>
                          </div>

                          {acc.proxy_url_masked && (
                            <div className="flex items-center gap-2 text-[11px] text-muted-foreground">
                              <Globe className="h-3.5 w-3.5 shrink-0" />
                              <span className="font-mono">{acc.proxy_url_masked}</span>
                            </div>
                          )}

                          <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5">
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
                                  setFeedback(`已删除账号「${acc.display_name}」`);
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
                  );
                })}
              </div>
            )}
          </motion.div>
        ) : (
          <motion.div
            key="tab-groups"
            initial={{ opacity: 0, y: 6 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, y: -4 }}
            transition={{ duration: 0.16 }}
          >
            {groups.length === 0 ? (
              <Card className="border-dashed py-14 text-center">
                <FolderKanban className="mx-auto mb-2.5 h-7 w-7 text-muted-foreground/70" />
                <p className="text-sm font-medium">还没有创建发布分组</p>
                <p className="mt-1 text-xs text-muted-foreground">
                  把常一起发稿的账号放进同一个分组，新建投稿时可一键勾选整组账号。
                </p>
                <Button size="sm" className="mt-4" onClick={() => setShowAddGroup(true)}>
                  <Plus className="h-3.5 w-3.5" />
                  新建第一个分组
                </Button>
              </Card>
            ) : (
              <div className="space-y-4">
                {groups.map((group) => {
                  const members = group.accounts ?? [];
                  return (
                    <motion.div key={group.id} layout>
                      <Card className="hover:border-foreground/20">
                        <CardHeader className="flex-row flex-wrap items-start justify-between gap-3 space-y-0 pb-3">
                          <div className="flex items-start gap-3">
                            <div className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-border bg-surface-subtle text-foreground">
                              <FolderKanban className="h-5 w-5" />
                            </div>
                            <div>
                              <CardTitle className="flex flex-wrap items-center gap-2 text-base">
                                {group.name}
                                <Badge variant="secondary">{members.length} 个账号</Badge>
                              </CardTitle>
                              <div className="mt-1.5 flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
                                {group.default_tags.length > 0 && (
                                  <span className="inline-flex items-center gap-1">
                                    <Tag className="h-3 w-3" />
                                    默认标签：{group.default_tags.join("、")}
                                  </span>
                                )}
                                {group.excluded_platforms.length > 0 && (
                                  <span className="inline-flex items-center gap-1 text-amber-700 dark:text-amber-300">
                                    <AlertTriangle className="h-3 w-3" />
                                    按组发稿时跳过：
                                    {group.excluded_platforms
                                      .map((p) => PLATFORM_LABELS[p] ?? p)
                                      .join("、")}
                                  </span>
                                )}
                              </div>
                            </div>
                          </div>

                          <div className="flex items-center gap-2">
                            <Button
                              variant="outline"
                              size="sm"
                              onClick={() => openManageGroupMembers(group)}
                            >
                              <UserPlus className="h-3.5 w-3.5" />
                              管理成员
                            </Button>
                            <Button
                              variant="ghost"
                              size="sm"
                              className="text-muted-foreground hover:text-rose-600"
                              onClick={() => setDeletingGroup(group)}
                            >
                              <Trash2 className="h-3.5 w-3.5" />
                              删除分组
                            </Button>
                          </div>
                        </CardHeader>

                        <CardContent>
                          {members.length === 0 ? (
                            <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-dashed border-border bg-surface-subtle/40 px-4 py-3 text-xs text-muted-foreground">
                              <span>这个分组还没有成员账号。</span>
                              <button
                                type="button"
                                onClick={() => openManageGroupMembers(group)}
                                className="font-medium text-foreground underline-offset-2 hover:underline"
                              >
                                现在添加
                              </button>
                            </div>
                          ) : (
                            <div className="flex flex-wrap gap-2">
                              {members.map((m) => (
                                <div
                                  key={m.id}
                                  className="inline-flex items-center gap-2 rounded-lg border border-border bg-surface-subtle/70 py-1.5 pl-3 pr-1.5 text-xs"
                                >
                                  <span
                                    className={`h-2 w-2 rounded-full ${
                                      m.health_status === "ok"
                                        ? "bg-emerald-500"
                                        : m.health_status === "auth_required"
                                          ? "bg-amber-500"
                                          : "bg-muted-foreground/40"
                                    }`}
                                    title={healthLabel(m.health_status)}
                                  />
                                  <span className="font-medium">{m.display_name}</span>
                                  <span className="text-[11px] text-muted-foreground">
                                    {PLATFORM_LABELS[m.platform] ?? m.platform}
                                  </span>
                                  <button
                                    type="button"
                                    title={`从「${group.name}」移出（不删除账号）`}
                                    onClick={() => handleRemoveMember(group, m.id, m.display_name)}
                                    className="ml-0.5 rounded p-0.5 text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
                                  >
                                    <X className="h-3.5 w-3.5" />
                                  </button>
                                </div>
                              ))}
                            </div>
                          )}
                        </CardContent>
                      </Card>
                    </motion.div>
                  );
                })}
              </div>
            )}
          </motion.div>
        )}
      </AnimatePresence>

      {/* Dialog: Add Account */}
      <Dialog open={showAddAccount} onClose={() => setShowAddAccount(false)} title="添加创作者账号">
        <form onSubmit={handleCreateAccount} className="space-y-3.5">
          <div>
            <label className="mb-1 block text-xs font-medium">平台</label>
            <select
              value={platform}
              onChange={(e) => setPlatform(e.target.value)}
              className="flex h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
            >
              <optgroup label={`国内平台（${PLATFORM_CATALOG.filter((p) => p.region === "domestic").length}）`}>
                {PLATFORM_CATALOG.filter((p) => p.region === "domestic").map((p) => (
                  <option key={p.key} value={p.key}>
                    {p.label}
                    {p.highRisk ? "（高风控 · 默认仅试跑）" : ""}
                  </option>
                ))}
              </optgroup>
              <optgroup label={`海外平台（${PLATFORM_CATALOG.filter((p) => p.region === "overseas").length}）`}>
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
              <label className="mb-1.5 block text-xs font-medium">加入分组（可多选，可选）</label>
              <div className="max-h-36 space-y-1.5 overflow-y-auto rounded-lg border border-border bg-surface-subtle/40 p-2">
                {groups.map((g) => {
                  const checked = newAccGroupIds.includes(g.id);
                  return (
                    <button
                      key={g.id}
                      type="button"
                      onClick={() => setNewAccGroupIds((prev) => toggleId(prev, g.id))}
                      className={`flex w-full items-center justify-between rounded-md px-2.5 py-1.5 text-left text-xs transition-colors ${
                        checked
                          ? "bg-primary/10 text-foreground"
                          : "text-muted-foreground hover:bg-muted hover:text-foreground"
                      }`}
                    >
                      <span>{g.name}</span>
                      <span
                        className={`flex h-4 w-4 items-center justify-center rounded border ${
                          checked
                            ? "border-primary bg-primary text-primary-foreground"
                            : "border-border bg-background"
                        }`}
                      >
                        {checked && <Check className="h-3 w-3" />}
                      </span>
                    </button>
                  );
                })}
              </div>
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
            <Input
              value={notes}
              onChange={(e) => setNotes(e.target.value)}
              placeholder="账号定位或用途"
            />
          </div>
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="outline" onClick={() => setShowAddAccount(false)}>
              取消
            </Button>
            <Button type="submit">创建账号</Button>
          </div>
        </form>
      </Dialog>

      {/* Dialog: Edit Account's Groups */}
      <Dialog
        open={editingAccount !== null}
        onClose={() => setEditingAccount(null)}
        title={editingAccount ? `调整「${editingAccount.display_name}」所属分组` : "调整分组"}
        description="一个账号可同时属于多个发布分组，勾选即可加入，取消勾选即可移出。"
      >
        <div className="space-y-3">
          {groups.length === 0 ? (
            <p className="rounded-lg border border-dashed border-border px-3 py-5 text-center text-xs text-muted-foreground">
              还没有创建任何分组，请先切换到「发布分组」新建。
            </p>
          ) : (
            <div className="max-h-64 space-y-1.5 overflow-y-auto">
              {groups.map((g) => {
                const checked = selectedGroupIds.includes(g.id);
                return (
                  <button
                    key={g.id}
                    type="button"
                    onClick={() => setSelectedGroupIds((prev) => toggleId(prev, g.id))}
                    className={`flex w-full items-center justify-between rounded-lg border px-3 py-2 text-left text-xs transition-colors ${
                      checked
                        ? "border-primary bg-primary/5 text-foreground"
                        : "border-border hover:border-foreground/25"
                    }`}
                  >
                    <div>
                      <div className="font-medium">{g.name}</div>
                      <div className="text-[11px] text-muted-foreground">
                        当前 {(g.account_ids ?? []).length} 个账号
                      </div>
                    </div>
                    <span
                      className={`flex h-4 w-4 items-center justify-center rounded border ${
                        checked
                          ? "border-primary bg-primary text-primary-foreground"
                          : "border-border bg-background"
                      }`}
                    >
                      {checked && <Check className="h-3 w-3" />}
                    </span>
                  </button>
                );
              })}
            </div>
          )}
          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="outline" onClick={() => setEditingAccount(null)}>
              取消
            </Button>
            <Button type="button" onClick={handleSaveAccountGroups}>
              保存分组
            </Button>
          </div>
        </div>
      </Dialog>

      {/* Dialog: Create Group */}
      <Dialog open={showAddGroup} onClose={() => setShowAddGroup(false)} title="新建发布分组">
        <form onSubmit={handleCreateGroup} className="space-y-3.5">
          <div>
            <label className="mb-1 block text-xs font-medium">分组名称</label>
            <Input
              value={groupName}
              onChange={(e) => setGroupName(e.target.value)}
              placeholder="例如：主号矩阵 / 出海同步"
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
          {accounts.length > 0 && (
            <div>
              <label className="mb-1.5 block text-xs font-medium">
                初始成员账号（可选，自动去重）
              </label>
              <div className="max-h-40 space-y-1.5 overflow-y-auto rounded-lg border border-border bg-surface-subtle/40 p-2">
                {accounts.map((acc) => {
                  const checked = newGroupAccountIds.includes(acc.id);
                  return (
                    <button
                      key={acc.id}
                      type="button"
                      onClick={() => setNewGroupAccountIds((prev) => toggleId(prev, acc.id))}
                      className={`flex w-full items-center justify-between rounded-md px-2.5 py-1.5 text-left text-xs transition-colors ${
                        checked
                          ? "bg-primary/10 text-foreground"
                          : "text-muted-foreground hover:bg-muted hover:text-foreground"
                      }`}
                    >
                      <span>
                        <span className="font-medium text-foreground">{acc.display_name}</span>
                        <span className="ml-1.5 text-[11px] text-muted-foreground">
                          {PLATFORM_LABELS[acc.platform] ?? acc.platform}
                        </span>
                      </span>
                      <span
                        className={`flex h-4 w-4 items-center justify-center rounded border ${
                          checked
                            ? "border-primary bg-primary text-primary-foreground"
                            : "border-border bg-background"
                        }`}
                      >
                        {checked && <Check className="h-3 w-3" />}
                      </span>
                    </button>
                  );
                })}
              </div>
            </div>
          )}
          <div>
            <label className="mb-1.5 block text-xs font-medium">
              默认排除平台（按组发稿时自动跳过）
            </label>
            <div className="flex flex-wrap gap-1.5">
              {Object.entries(PLATFORM_LABELS).map(([key, label]) => {
                const active = excludedPlatforms.includes(key);
                return (
                  <button
                    key={key}
                    type="button"
                    onClick={() => setExcludedPlatforms((prev) => toggleId(prev, key))}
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

      {/* Dialog: Manage Group Members */}
      <Dialog
        open={managingGroup !== null}
        onClose={() => setManagingGroup(null)}
        title={managingGroup ? `管理「${managingGroup.name}」成员` : "管理成员"}
        description="勾选要纳入此分组的账号；系统自动去重，同一账号不会重复出现。"
      >
        <div className="space-y-3">
          {accounts.length === 0 ? (
            <p className="rounded-lg border border-dashed border-border px-3 py-5 text-center text-xs text-muted-foreground">
              还没有创作者账号，请先切换到「我的账号」添加。
            </p>
          ) : (
            <div className="max-h-64 space-y-1.5 overflow-y-auto">
              {accounts.map((acc) => {
                const checked = selectedMemberIds.includes(acc.id);
                return (
                  <button
                    key={acc.id}
                    type="button"
                    onClick={() => setSelectedMemberIds((prev) => toggleId(prev, acc.id))}
                    className={`flex w-full items-center justify-between rounded-lg border px-3 py-2 text-left text-xs transition-colors ${
                      checked
                        ? "border-primary bg-primary/5 text-foreground"
                        : "border-border hover:border-foreground/25"
                    }`}
                  >
                    <div className="flex items-center gap-2">
                      <span className="font-medium">{acc.display_name}</span>
                      <Badge variant="outline">
                        {PLATFORM_LABELS[acc.platform] ?? acc.platform}
                      </Badge>
                    </div>
                    <span
                      className={`flex h-4 w-4 items-center justify-center rounded border ${
                        checked
                          ? "border-primary bg-primary text-primary-foreground"
                          : "border-border bg-background"
                      }`}
                    >
                      {checked && <Check className="h-3 w-3" />}
                    </span>
                  </button>
                );
              })}
            </div>
          )}
          <div className="flex items-center justify-between pt-2">
            <span className="text-[11px] text-muted-foreground">
              已选 {selectedMemberIds.length} 个账号
            </span>
            <div className="flex gap-2">
              <Button type="button" variant="outline" onClick={() => setManagingGroup(null)}>
                取消
              </Button>
              <Button type="button" onClick={handleSaveGroupMembers}>
                保存成员
              </Button>
            </div>
          </div>
        </div>
      </Dialog>

      {/* Dialog: Confirm Delete Group */}
      <Dialog
        open={deletingGroup !== null}
        onClose={() => setDeletingGroup(null)}
        title={deletingGroup ? `删除分组「${deletingGroup.name}」？` : "删除分组"}
        description="删除分组不会删除里面的任何账号，只是解除分组关系。"
      >
        <div className="flex justify-end gap-2 pt-2">
          <Button type="button" variant="outline" onClick={() => setDeletingGroup(null)}>
            取消
          </Button>
          <Button
            type="button"
            variant="destructive"
            onClick={handleConfirmDeleteGroup}
          >
            确认删除分组
          </Button>
        </div>
      </Dialog>
    </div>
  );
}
