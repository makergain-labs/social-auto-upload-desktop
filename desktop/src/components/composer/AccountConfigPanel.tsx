import { useRef } from "react";
import {
  AlertTriangle,
  ArrowDown,
  ArrowUp,
  CheckCircle2,
  Copy,
  ImagePlus,
  Loader2,
  RotateCcw,
  Sparkles,
} from "lucide-react";
import { AccountAvatar, PlatformIcon, getGroupColor } from "@/components/PlatformIcon";
import { PlatformStatusBadge } from "@/components/PlatformStatusBadge";
import { AccountScheduleOverride } from "@/components/SchedulePicker";
import { CategoryCombobox } from "@/components/composer/CategoryCombobox";
import {
  hasAccountOverrideContent,
  type AccountCoverChoice,
  type AccountOverride,
  type CoverRatioKey,
  type DeliveryMode,
} from "@/components/composer/draftStorage";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import type { PerAccountLiveValidation } from "@/lib/publishValidation";
import {
  PLATFORM_LABELS,
  type Account,
  type ContentType,
  type PlatformLiveStatusResponse,
  type PlatformPolicyItem,
} from "@/lib/api";

const COVER_KEY_LABEL: Record<string, string> = {
  portrait_3_4: "3:4 竖版",
  landscape_4_3: "4:3 横版",
  landscape_16_9: "16:9 横版",
};

const COVER_KEY_TO_RATIO: Record<string, CoverRatioKey> = {
  portrait_3_4: "3:4",
  landscape_4_3: "4:3",
  landscape_16_9: "16:9",
};

export function getRecommendedCoverLabel(policy?: PlatformPolicyItem, platform?: string): string {
  const plat = (platform ?? policy?.key ?? "").trim().toLowerCase();
  if (plat === "douyin" || plat === "tencent") {
    return "3:4 竖版 + 4:3 横版（支持横竖双封面）";
  }
  const req = policy?.required_covers ?? [];
  if (req.length === 0) return "自动适配";
  return req.map((k) => COVER_KEY_LABEL[k] ?? k).join(" / ");
}

export function getRecommendedRatioKey(policy?: PlatformPolicyItem): CoverRatioKey {
  const first = policy?.required_covers?.[0];
  return (first && COVER_KEY_TO_RATIO[first]) || "16:9";
}

export function AccountConfigPanel({
  account,
  policy,
  contentType,
  override,
  commonTitle,
  commonShortTitle,
  commonDescription,
  commonTags,
  commonCategory,
  commonOriginality,
  commonStatement,
  commonChannelName,
  commonCovers,
  deliveryMode,
  scheduledAt,
  accLive,
  samePlatformCount,
  sameGroupCount,
  categoryOptions,
  platformStatus,
  optimizing,
  onUpdate,
  onResetAll,
  onSyncScope,
  onOptimizeAccount,
  onStep,
  onPickCover,
  onUploadCoverFile,
}: {
  account: Account;
  policy?: PlatformPolicyItem;
  contentType: ContentType;
  override: AccountOverride;
  commonTitle: string;
  commonShortTitle: string;
  commonDescription: string;
  commonTags: string;
  commonCategory: string;
  commonOriginality: string;
  commonStatement: string;
  commonChannelName: string;
  commonCovers: Partial<Record<CoverRatioKey, { path: string; name: string; previewUrl?: string }>>;
  deliveryMode: DeliveryMode;
  scheduledAt: string | null;
  accLive?: PerAccountLiveValidation;
  samePlatformCount: number;
  sameGroupCount: number;
  categoryOptions: string[];
  platformStatus?: PlatformLiveStatusResponse | null;
  optimizing: boolean;
  onUpdate: (patch: Partial<AccountOverride>) => void;
  onResetAll: () => void;
  onSyncScope: (scope: "platform" | "group") => void;
  onOptimizeAccount: () => void;
  onStep: (delta: -1 | 1) => void;
  onPickCover: (fallbackClick: () => void) => void;
  onUploadCoverFile: (file: File) => void;
}) {
  const fileRef = useRef<HTMLInputElement | null>(null);
  const plat = account.platform.trim().toLowerCase();
  const platLabel = PLATFORM_LABELS[account.platform] ?? account.platform;
  const hasOv = hasAccountOverrideContent(override);
  const effTitle = override.title?.trim() || commonTitle.trim();
  const effShortTitle = override.shortTitle?.trim() || commonShortTitle.trim();
  const effDesc = override.description?.trim() || commonDescription.trim();
  const effTagsStr = override.tags?.trim() || commonTags.trim();
  const effCategory = override.category?.trim() || commonCategory.trim();
  const effOriginality = override.originality || commonOriginality;
  const effStatement = override.creationStatement || commonStatement;
  const effChannelName = override.channelName?.trim() || commonChannelName.trim();
  const effCoverChoice: AccountCoverChoice = override.coverPath
    ? "custom"
    : override.coverSlot || "auto";

  const hasErrors = Boolean(accLive && accLive.all.length > 0);
  const showShortTitle = plat === "tencent";
  const showCategory = ["bilibili", "zhihu", "dayu"].includes(plat);
  // Strictly aligned with upstream_bridge.py CLI flag forwarding
  const showOriginality = ["zhihu", "dayu", "wechat"].includes(plat);
  const showStatement =
    ["douyin", "zhihu", "dayu"].includes(plat) || (plat === "xueqiu" && contentType === "article");
  const showDeclaration = showOriginality || showStatement;
  const showChannelName = Boolean(policy?.supports_channel_name);
  const isZhihuVideo = plat === "zhihu" && contentType === "video";
  const showCoverSection =
    contentType !== "image_note" && !isZhihuVideo && (policy?.required_covers?.length ?? 0) > 0;
  const showTagsSection = !isZhihuVideo;
  const recRatio = getRecommendedRatioKey(policy);
  const recLabel = getRecommendedCoverLabel(policy, plat);
  const step5 = policy?.schedule_minute_step === 5;
  const statementOptions =
    plat === "douyin"
      ? [
          { value: "", label: "无需声明" },
          { value: "内容由AI生成", label: "内容由AI生成" },
          { value: "内容为转载", label: "内容为转载" },
          { value: "含虚构演绎内容", label: "含虚构演绎内容" },
          { value: "内容含营销信息", label: "内容含营销信息" },
          { value: "个人观点，仅供参考", label: "个人观点，仅供参考" },
        ]
      : plat === "xueqiu"
        ? [
            { value: "", label: "不添加创作声明" },
            { value: "本文包含AI生成内容", label: "本文包含AI生成内容" },
          ]
        : [
            { value: "", label: "无需声明" },
            { value: "含AI生成内容", label: "含AI生成内容" },
            { value: "内容为转载", label: "内容为转载" },
            { value: "含虚构演绎内容", label: "含虚构演绎内容" },
            { value: "内容含营销信息", label: "内容含营销信息" },
            { value: "个人观点，仅供参考", label: "个人观点，仅供参考" },
          ];

  const statusDotClass =
    account.health_status === "ok"
      ? "bg-emerald-500"
      : account.health_status === "auth_required"
        ? "bg-amber-500"
        : "bg-zinc-400";
  const statusLabel =
    account.health_status === "ok"
      ? "已登录"
      : account.health_status === "auth_required"
        ? "需重登"
        : "待登录";

  const fieldSrcBadge = (isCustom: boolean) => (
    <Badge
      variant={isCustom ? "info" : "secondary"}
      className="px-1.5 py-0 text-[10px] font-normal"
    >
      {isCustom ? "已单独修改" : "沿用通用"}
    </Badge>
  );

  return (
    <div className="flex flex-col">
      {/* Header */}
      <div className="space-y-3 border-b border-border bg-surface-subtle/50 px-5 py-3.5">
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          <div className="flex min-w-0 items-center gap-3">
            <div className="relative shrink-0">
              <AccountAvatar account={account} size="lg" showPlatformBadge={false} showStatusDot={false} />
              <span className="absolute -bottom-0.5 -right-0.5 rounded-sm bg-card p-0.5 shadow-xs">
                <PlatformIcon platform={account.platform} size="xs" />
              </span>
            </div>
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h2 className="truncate text-sm font-semibold text-foreground">{account.display_name}</h2>
                <span className="inline-flex items-center gap-1 rounded-full border border-border bg-card px-2 py-0.5 text-[10px]">
                  <span className={`h-1.5 w-1.5 rounded-full ${statusDotClass}`} />
                  {statusLabel}
                </span>
                {platformStatus?.enabled && (
                  <PlatformStatusBadge entry={platformStatus.platforms?.[account.platform]} compact />
                )}
              </div>
              <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-[11px] text-muted-foreground">
                <span>{platLabel}</span>
                {(account.groups ?? []).map((g) => (
                  <span
                    key={g.id}
                    className="inline-flex items-center gap-1 rounded-full bg-secondary px-2 py-0.5 text-[10px]"
                  >
                    <span
                      className="h-1.5 w-1.5 rounded-full"
                      style={{ backgroundColor: getGroupColor(g.id) }}
                    />
                    {g.name}
                  </span>
                ))}
              </div>
            </div>
          </div>

          <div className="flex items-center gap-1">
            <Button type="button" variant="outline" size="sm" onClick={() => onStep(-1)} title="上一个账号 (↑)">
              <ArrowUp className="h-3.5 w-3.5" />
              上一个
            </Button>
            <Button type="button" variant="outline" size="sm" onClick={() => onStep(1)} title="下一个账号 (↓)">
              <ArrowDown className="h-3.5 w-3.5" />
              下一个
            </Button>
          </div>
        </div>

        {/* Efficiency Toolbar */}
        <div className="flex flex-wrap items-center gap-1.5">
          <Button
            type="button"
            variant="secondary"
            size="sm"
            disabled={optimizing}
            onClick={onOptimizeAccount}
          >
            {optimizing ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <Sparkles className="h-3.5 w-3.5 text-[var(--brand)]" />
            )}
            AI 智能优化此号
          </Button>
          {samePlatformCount > 0 && (
            <Button type="button" variant="outline" size="sm" onClick={() => onSyncScope("platform")}>
              <Copy className="h-3.5 w-3.5" />
              同步到同平台 ({samePlatformCount} 个)
            </Button>
          )}
          {sameGroupCount > 0 && (
            <Button type="button" variant="outline" size="sm" onClick={() => onSyncScope("group")}>
              同步到同分组 ({sameGroupCount})
            </Button>
          )}
          {hasOv && (
            <Button type="button" variant="ghost" size="sm" onClick={onResetAll}>
              <RotateCcw className="h-3.5 w-3.5" />
              恢复全部通用
            </Button>
          )}
        </div>
      </div>

      {/* Body */}
      <div className="space-y-4 p-5">
        {hasErrors && accLive ? (
          <div className="flex flex-wrap items-start justify-between gap-2 rounded-xl border border-rose-300/80 bg-rose-50/70 p-3 text-xs text-rose-800 dark:border-rose-900 dark:bg-rose-950/35 dark:text-rose-200">
            <div className="space-y-1">
              <div className="flex items-center gap-1.5 font-semibold">
                <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                <span>检测到 {accLive.all.length} 项待处理问题</span>
              </div>
              {accLive.all.map((msg, i) => (
                <div key={i} className="text-[11px]">
                  • {msg}
                </div>
              ))}
            </div>
            <Button type="button" size="sm" variant="outline" disabled={optimizing} onClick={onOptimizeAccount}>
              <Sparkles className="h-3.5 w-3.5" />
              智能精简修复
            </Button>
          </div>
        ) : (
          <div className="flex items-center gap-2 rounded-xl border border-emerald-300/60 bg-emerald-50/60 px-3 py-2 text-xs text-emerald-800 dark:border-emerald-900 dark:bg-emerald-950/30 dark:text-emerald-200">
            <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
            <span>此账号内容符合 {platLabel} 发布规则，可安心分发。</span>
          </div>
        )}

        {/* Title */}
        <div className="space-y-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <label htmlFor="acc-ov-title" className="text-xs font-medium">
                此账号标题
              </label>
              {fieldSrcBadge(Boolean(override.title?.trim()))}
            </div>
            <div className="flex items-center gap-2 text-[11px]">
              {(policy?.title_min_chars != null || policy?.title_max_chars != null) && (
                <span
                  className={`tabular-nums ${
                    (accLive?.title.length ?? 0) > 0
                      ? "font-medium text-rose-600 dark:text-rose-400"
                      : "text-muted-foreground"
                  }`}
                >
                  {effTitle.length} /{" "}
                  {policy.title_min_chars != null && policy.title_max_chars != null
                    ? `${policy.title_min_chars}~${policy.title_max_chars}`
                    : policy.title_max_chars != null
                      ? `${policy.title_max_chars}`
                      : `≥${policy.title_min_chars}`}{" "}
                  字
                </span>
              )}
              {override.title?.trim() && (
                <button
                  type="button"
                  onClick={() => onUpdate({ title: undefined })}
                  className="text-muted-foreground hover:text-foreground"
                >
                  重置
                </button>
              )}
            </div>
          </div>
          <Input
            id="acc-ov-title"
            value={override.title ?? ""}
            onChange={(e) => onUpdate({ title: e.target.value })}
            placeholder={commonTitle || "跟随通用标题"}
            className={
              accLive?.title.length
                ? "border-rose-500 focus-visible:border-rose-500 focus-visible:ring-rose-500/25"
                : undefined
            }
          />
        </div>

        {/* Platform-exclusive common parameters (only shown for platforms that need them) */}
        {(showShortTitle || showCategory || showDeclaration || showChannelName) && (
          <div className="space-y-3 rounded-xl border border-border bg-surface-subtle/50 p-3.5">
            <div className="flex items-center gap-2 text-xs font-medium text-foreground">
              <PlatformIcon platform={account.platform} size="xs" />
              <span>{platLabel} 常用专属字段</span>
            </div>

            {showShortTitle && (
              <div className="space-y-1">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <label htmlFor="acc-ov-short-title" className="text-[11px] font-medium">
                      视频号短标题（6~16 字符）
                    </label>
                    {fieldSrcBadge(Boolean(override.shortTitle?.trim()))}
                  </div>
                  <span className="text-[11px] tabular-nums text-muted-foreground">
                    {effShortTitle.length} / 6~16 字
                  </span>
                </div>
                <Input
                  id="acc-ov-short-title"
                  value={override.shortTitle ?? ""}
                  onChange={(e) => onUpdate({ shortTitle: e.target.value })}
                  placeholder={commonShortTitle || "留空或点「AI 智能优化」自动生成合规短标题"}
                  className="h-8 text-xs"
                />
              </div>
            )}

            {showCategory && (
              <div className="space-y-1">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-2">
                    <label htmlFor="acc-ov-cat" className="text-[11px] font-medium">
                      分区 / 领域分类
                    </label>
                    {fieldSrcBadge(Boolean(override.category?.trim()))}
                  </div>
                  {override.category?.trim() && (
                    <button
                      type="button"
                      onClick={() => onUpdate({ category: undefined })}
                      className="text-[11px] text-muted-foreground hover:text-foreground"
                    >
                      重置
                    </button>
                  )}
                </div>
                <CategoryCombobox
                  id="acc-ov-cat"
                  value={effCategory}
                  onChange={(next) => onUpdate({ category: next })}
                  options={categoryOptions}
                  quickPickCount={6}
                  placeholder="选择或输入分区名称"
                />
              </div>
            )}

            {showDeclaration && (
              <div className={`grid gap-2.5 ${showOriginality && showStatement ? "sm:grid-cols-2" : "grid-cols-1"}`}>
                {showOriginality && (
                  <div className="space-y-1">
                    <div className="flex items-center gap-1.5">
                      <label htmlFor="acc-ov-orig" className="text-[11px] font-medium">
                        原创 / 转载
                      </label>
                      {fieldSrcBadge(Boolean(override.originality))}
                    </div>
                    <Select
                      id="acc-ov-orig"
                      value={effOriginality}
                      onChange={(v) => onUpdate({ originality: v || undefined })}
                      className="w-full"
                      options={[
                        { value: "", label: "不单独声明" },
                        { value: "original", label: "原创" },
                        { value: "repost", label: "转载" },
                      ]}
                    />
                  </div>
                )}
                {showStatement && (
                  <div className="space-y-1">
                    <div className="flex items-center gap-1.5">
                      <label htmlFor="acc-ov-stmt" className="text-[11px] font-medium">
                        创作声明
                      </label>
                      {fieldSrcBadge(Boolean(override.creationStatement))}
                    </div>
                    <Select
                      id="acc-ov-stmt"
                      value={effStatement}
                      onChange={(v) => onUpdate({ creationStatement: v || undefined })}
                      className="w-full"
                      options={statementOptions}
                    />
                  </div>
                )}
              </div>
            )}

            {showChannelName && (
              <div className="space-y-1">
                <label htmlFor="acc-ov-channel" className="text-[11px] font-medium">
                  Facebook 专页主体名称（选填）
                </label>
                <Input
                  id="acc-ov-channel"
                  value={override.channelName ?? ""}
                  onChange={(e) => onUpdate({ channelName: e.target.value })}
                  placeholder={effChannelName || "留空则使用当前 Business Suite 主体"}
                  className="h-8 text-xs"
                />
              </div>
            )}
          </div>
        )}

        {/* Cover selector aligned with exact platform ratio */}
        {showCoverSection && (
          <div className="space-y-2">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <span className="text-xs font-medium">
                此账号封面
                {plat === "dayu" && contentType === "video" && (
                  <span className="ml-1.5 text-[11px] text-amber-700 dark:text-amber-300">（正式发布必填）</span>
                )}
              </span>
              <span className="text-[11px] text-muted-foreground">推荐：{recLabel}</span>
            </div>
            <input
              ref={fileRef}
              type="file"
              accept="image/*"
              className="hidden"
              onChange={(e) => {
                const file = e.target.files?.[0];
                e.target.value = "";
                if (file) onUploadCoverFile(file);
              }}
            />
            <div className="grid grid-cols-2 gap-2 sm:grid-cols-5">
              {(["auto", "16:9", "4:3", "3:4"] as const).map((choice) => {
                const active = effCoverChoice === choice;
                const previewUrl =
                  choice === "auto"
                    ? commonCovers[recRatio]?.previewUrl
                    : commonCovers[choice]?.previewUrl;
                const label =
                  choice === "auto"
                    ? "自动匹配"
                    : `${choice} ${choice === "3:4" ? "竖版" : "横版"}`;
                const sub =
                  choice === "auto"
                    ? `推荐 ${recRatio}`
                    : commonCovers[choice]?.path
                      ? "通用已填"
                      : "未填";
                return (
                  <button
                    key={choice}
                    type="button"
                    onClick={() =>
                      onUpdate({
                        coverSlot: choice === "auto" ? undefined : choice,
                        coverPath: undefined,
                        coverName: undefined,
                        coverPreviewUrl: undefined,
                      })
                    }
                    className={`overflow-hidden rounded-xl border p-1.5 text-left transition-colors ${
                      active
                        ? "border-primary bg-primary/5 ring-1 ring-primary/30"
                        : "border-border bg-card hover:border-foreground/25"
                    }`}
                  >
                    <div className="flex h-11 w-full items-center justify-center overflow-hidden rounded-md bg-muted text-[10px] text-muted-foreground">
                      {previewUrl ? (
                        <img src={previewUrl} alt={label} className="h-full w-full object-cover" />
                      ) : (
                        <span>{choice === "auto" ? recRatio : choice}</span>
                      )}
                    </div>
                    <div className="mt-1 text-[11px] font-medium text-foreground">{label}</div>
                    <div className="text-[10px] text-muted-foreground">{sub}</div>
                  </button>
                );
              })}

              <button
                type="button"
                onClick={() => onPickCover(() => fileRef.current?.click())}
                className={`overflow-hidden rounded-xl border border-dashed p-1.5 text-left transition-colors ${
                  effCoverChoice === "custom"
                    ? "border-primary bg-primary/5 ring-1 ring-primary/30"
                    : "border-border bg-surface-subtle/50 hover:border-foreground/30"
                }`}
              >
                <div className="flex h-11 w-full items-center justify-center overflow-hidden rounded-md bg-muted text-muted-foreground">
                  {override.coverPreviewUrl ? (
                    <img
                      src={override.coverPreviewUrl}
                      alt="专属封面"
                      className="h-full w-full object-cover"
                    />
                  ) : (
                    <ImagePlus className="h-4 w-4" />
                  )}
                </div>
                <div className="mt-1 truncate text-[11px] font-medium text-foreground">
                  {override.coverName ? "更换专属" : "独立上传"}
                </div>
                <div className="truncate text-[10px] text-muted-foreground">
                  {override.coverName || "仅此账号"}
                </div>
              </button>
            </div>
          </div>
        )}

        {/* Description */}
        <div className="space-y-1.5">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <label htmlFor="acc-ov-desc" className="text-xs font-medium">
                此账号简介
              </label>
              {fieldSrcBadge(Boolean(override.description?.trim()))}
            </div>
            <div className="flex items-center gap-2 text-[11px]">
              {policy?.description_max_chars != null && (
                <span className="tabular-nums text-muted-foreground">
                  {effDesc.length} / {policy.description_max_chars}
                </span>
              )}
              {override.description?.trim() && (
                <button
                  type="button"
                  onClick={() => onUpdate({ description: undefined })}
                  className="text-muted-foreground hover:text-foreground"
                >
                  重置
                </button>
              )}
            </div>
          </div>
          <Textarea
            id="acc-ov-desc"
            rows={2}
            value={override.description ?? ""}
            onChange={(e) => onUpdate({ description: e.target.value })}
            placeholder={commonDescription || "跟随通用简介"}
            className="text-xs"
          />
        </div>

        {/* Zhihu video note */}
        {isZhihuVideo && (
          <div className="rounded-lg border border-border bg-surface-subtle/50 px-3 py-2 text-[11px] text-muted-foreground">
            知乎视频当前上传通道不传入自定义封面与话题标签（封面使用平台默认帧）；如需自定义封面，知乎「文章」模式支持。
          </div>
        )}

        {/* Tags */}
        {showTagsSection && (
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex items-center gap-2">
                <label htmlFor="acc-ov-tags" className="text-xs font-medium">
                  此账号标签
                  {policy?.tag_max_count != null ? `（上限 ${policy.tag_max_count} 个）` : ""}
                </label>
                {fieldSrcBadge(Boolean(override.tags?.trim()))}
              </div>
              {override.tags?.trim() && (
                <button
                  type="button"
                  onClick={() => onUpdate({ tags: undefined })}
                  className="text-[11px] text-muted-foreground hover:text-foreground"
                >
                  重置
                </button>
              )}
            </div>
            <Input
              id="acc-ov-tags"
              value={override.tags ?? ""}
              onChange={(e) => onUpdate({ tags: e.target.value })}
              placeholder={effTagsStr || "跟随通用标签"}
              className="h-8 text-xs"
            />
          </div>
        )}

        {/* Schedule Override */}
        {deliveryMode === "scheduled" && (
          <div className="rounded-xl border border-border bg-surface-subtle/40 px-3.5 py-2.5">
            <AccountScheduleOverride
              common={scheduledAt}
              override={override.scheduledAt}
              step5={step5}
              onChange={(nextIso) => onUpdate({ scheduledAt: nextIso })}
            />
          </div>
        )}
      </div>
    </div>
  );
}
