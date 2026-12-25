import { useState } from "react";
import { ArrowLeft, ArrowRight } from "lucide-react";
import { AccountAvatar, PlatformIcon } from "@/components/PlatformIcon";
import { MarkdownPreview, type ArticleTheme } from "@/components/MarkdownPreview";
import {
  getRecommendedCoverLabel,
  getRecommendedRatioKey,
} from "@/components/composer/AccountConfigPanel";
import {
  hasAccountOverrideContent,
  parseTagsInput,
  type AccountOverride,
  type CoverRatioKey,
  type ExecutionMode,
  type TagOverflowPolicy,
} from "@/components/composer/draftStorage";
import { Badge } from "@/components/ui/badge";
import {
  resolveTagsForPlatformClient,
  type PerAccountLiveValidation,
} from "@/lib/publishValidation";
import {
  PLATFORM_LABELS,
  type Account,
  type ContentType,
  type PlatformPolicyItem,
} from "@/lib/api";

const VERTICAL_PLATFORMS = new Set([
  "douyin",
  "tencent",
  "kuaishou",
  "tiktok",
  "alipay",
  "xiaohongshu",
]);

const HORIZONTAL_PLATFORMS = new Set(["bilibili", "youtube", "hupu"]);

interface PreviewImageItem {
  path: string;
  name: string;
  previewUrl?: string;
}

export function PlatformPreviewPanel({
  activeTarget,
  selectedAccounts,
  policies,
  contentType,
  title,
  shortTitle,
  description,
  tags,
  tagOverflowPolicy = "strict",
  category,
  articleBody,
  articleTheme,
  noteImages,
  covers,
  coverPreviewByPath,
  accountOverrides,
  perAccountValidation,
  executionMode,
  aiDeclaration,
  onSelectAccount,
}: {
  activeTarget: "__common__" | string;
  selectedAccounts: Account[];
  policies: Record<string, PlatformPolicyItem>;
  contentType: ContentType;
  title: string;
  shortTitle: string;
  description: string;
  tags: string;
  tagOverflowPolicy?: TagOverflowPolicy;
  category: string;
  articleBody: string;
  articleTheme: ArticleTheme;
  noteImages: PreviewImageItem[];
  covers: Partial<Record<CoverRatioKey, { path: string; name: string; previewUrl?: string }>>;
  coverPreviewByPath: Record<string, string>;
  accountOverrides: Record<string, AccountOverride>;
  perAccountValidation: Record<string, PerAccountLiveValidation>;
  executionMode: ExecutionMode;
  aiDeclaration: boolean;
  onSelectAccount: (accountId: string) => void;
}) {
  const [commonTab, setCommonTab] = useState<"preview" | "radar">("preview");
  const [commonPlat, setCommonPlat] = useState<string>("");
  const [slideIdx, setSlideIdx] = useState(0);

  const resolveEffectiveCover = (acc: Account) => {
    const ov = accountOverrides[acc.id] ?? {};
    const pol = policies[acc.platform];
    const recRatio = getRecommendedRatioKey(pol);
    if (ov.coverPath) {
      return {
        url: ov.coverPreviewUrl || coverPreviewByPath[ov.coverPath],
        label: "账号专属封面",
      };
    }
    if (ov.coverSlot && ov.coverSlot !== "auto" && ov.coverSlot !== "custom") {
      return {
        url: covers[ov.coverSlot]?.previewUrl,
        label: `指定 ${ov.coverSlot}`,
      };
    }
    const autoUrl =
      covers[recRatio]?.previewUrl ||
      covers["4:3"]?.previewUrl ||
      covers["3:4"]?.previewUrl ||
      covers["16:9"]?.previewUrl;
    const autoSlot = covers[recRatio]?.previewUrl
      ? recRatio
      : covers["4:3"]?.previewUrl
        ? "4:3"
        : covers["3:4"]?.previewUrl
          ? "3:4"
          : covers["16:9"]?.previewUrl
            ? "16:9"
            : null;
    return {
      url: autoUrl,
      label: autoSlot ? `自动匹配 (${autoSlot})` : `未设封面（推荐 ${getRecommendedCoverLabel(pol)}）`,
    };
  };

  const renderMockup = (acc: Account) => {
    const ov = accountOverrides[acc.id] ?? {};
    const pol = policies[acc.platform];
    const plat = acc.platform.trim().toLowerCase();
    const effTitle = ov.title?.trim() || title.trim() || "（未填写标题）";
    const effShortTitle = ov.shortTitle?.trim() || shortTitle.trim();
    const effDesc = ov.description?.trim() || description.trim();
    const rawEffTags = ov.tags?.trim() ? parseTagsInput(ov.tags) : parseTagsInput(tags);
    const tagFit = resolveTagsForPlatformClient(
      acc.platform,
      pol,
      rawEffTags,
      tagOverflowPolicy,
    );
    const effTags = tagFit.applied;
    const effCat = ov.category?.trim() || category.trim();
    const effCover = resolveEffectiveCover(acc);
    const aiSupported = (pol?.ai_declaration_content_types ?? []).includes(contentType);

    if (contentType === "audio") {
      return (
        <div className="space-y-2.5 rounded-xl border border-border bg-surface-subtle/50 p-3 text-xs">
          <div className="flex items-start gap-2.5">
            <div className="h-16 w-16 shrink-0 overflow-hidden rounded-lg border border-border bg-muted">
              {effCover?.url ? (
                <img src={effCover.url} alt="播客单集封面" className="h-full w-full object-cover" />
              ) : (
                <div className="flex h-full w-full items-center justify-center text-[10px] text-muted-foreground">
                  1:1 封面
                </div>
              )}
            </div>
            <div className="min-w-0 flex-1 space-y-1">
              <div className="line-clamp-2 text-xs font-semibold text-foreground">{effTitle}</div>
              <div className="truncate text-[11px] text-muted-foreground">
                {acc.display_name} · {PLATFORM_LABELS[acc.platform] ?? acc.platform}
              </div>
              {effTags.length > 0 && (
                <div className="flex flex-wrap gap-1 pt-0.5">
                  {effTags.slice(0, 4).map((t) => (
                    <span key={t} className="rounded bg-muted px-1.5 py-0.5 text-[10px] text-muted-foreground">
                      #{t}
                    </span>
                  ))}
                </div>
              )}
            </div>
          </div>
          {effDesc && (
            <p className="line-clamp-4 whitespace-pre-wrap border-t border-border/60 pt-2 text-[11px] leading-relaxed text-muted-foreground">
              {effDesc}
            </p>
          )}
        </div>
      );
    }

    if (contentType === "image_note") {
      const safeIdx = noteImages.length > 0 ? slideIdx % noteImages.length : 0;
      const activeSlide = noteImages[safeIdx];
      const isDy = plat === "douyin";
      const isGrid = plat !== "xiaohongshu" && !isDy && noteImages.length > 1;
      return (
        <div className="space-y-2 rounded-xl border border-border bg-surface-subtle/50 p-2.5 text-xs">
          {isGrid ? (
            <div className="grid grid-cols-3 gap-1">
              {noteImages.slice(0, 9).map((im, i) => (
                <div key={`${im.path}-${i}`} className="aspect-square overflow-hidden rounded bg-muted">
                  {im.previewUrl && <img src={im.previewUrl} alt={im.name} className="h-full w-full object-cover" />}
                </div>
              ))}
            </div>
          ) : activeSlide ? (
            <div className="relative aspect-[3/4] overflow-hidden rounded-lg border border-border bg-muted">
              {activeSlide.previewUrl && (
                <img src={activeSlide.previewUrl} alt={activeSlide.name} className="h-full w-full object-cover" />
              )}
              {noteImages.length > 1 && (
                <>
                  <button
                    type="button"
                    aria-label="上一张预览"
                    onClick={() => setSlideIdx((i) => (i - 1 + noteImages.length) % noteImages.length)}
                    className="absolute left-1.5 top-1/2 -translate-y-1/2 rounded-full bg-black/55 p-1 text-white"
                  >
                    <ArrowLeft className="h-3 w-3" />
                  </button>
                  <button
                    type="button"
                    aria-label="下一张预览"
                    onClick={() => setSlideIdx((i) => (i + 1) % noteImages.length)}
                    className="absolute right-1.5 top-1/2 -translate-y-1/2 rounded-full bg-black/55 p-1 text-white"
                  >
                    <ArrowRight className="h-3 w-3" />
                  </button>
                </>
              )}
              {isDy && (
                <div className="pointer-events-none absolute inset-x-0 bottom-0 bg-gradient-to-t from-black/80 via-black/35 to-transparent p-2.5 text-white">
                  <div className="text-[11px] font-semibold">@{acc.display_name}</div>
                  <div className="line-clamp-2 text-[10px] opacity-90">{effTitle}</div>
                </div>
              )}
            </div>
          ) : (
            <div className="flex h-28 items-center justify-center rounded-lg border border-dashed border-border text-[11px] text-muted-foreground">
              添加图片后显示图文预览
            </div>
          )}
          {!isDy && (
            <>
              <div className="font-medium text-foreground">{effTitle}</div>
              {effDesc && <p className="line-clamp-3 whitespace-pre-wrap text-[11px] text-muted-foreground">{effDesc}</p>}
            </>
          )}
        </div>
      );
    }

    if (contentType === "article") {
      return (
        <div className="space-y-2 rounded-xl border border-border bg-surface-subtle/50 p-2.5 text-xs">
          {effCover.url && (
            <img src={effCover.url} alt="文章封面" className="h-24 w-full rounded-md object-cover" />
          )}
          <div className="font-semibold text-foreground">{effTitle}</div>
          <div className="max-h-56 overflow-y-auto rounded-md border border-border/60 bg-background p-2">
            <MarkdownPreview content={articleBody || "（正文为空）"} theme={articleTheme} />
          </div>
        </div>
      );
    }

    if (VERTICAL_PLATFORMS.has(plat)) {
      return (
        <div className="mx-auto w-full max-w-[236px] overflow-hidden rounded-[20px] border-2 border-foreground/15 bg-zinc-950 shadow-md">
          <div className="relative flex aspect-[9/14] flex-col justify-between p-2.5 text-white">
            {effCover.url && (
              <img
                src={effCover.url}
                alt="视频封面预览"
                className="absolute inset-0 h-full w-full object-cover opacity-80"
              />
            )}
            <div className="relative flex items-center justify-between text-[10px]">
              <span className="rounded-full bg-black/50 px-2 py-0.5 backdrop-blur-xs">
                {PLATFORM_LABELS[acc.platform] ?? acc.platform}
              </span>
            </div>
            <div className="relative -mx-2.5 -mb-2.5 bg-gradient-to-t from-black/90 via-black/55 to-transparent p-3 pt-10">
              <div className="text-[11px] font-semibold">@{acc.display_name}</div>
              {plat === "tencent" && effShortTitle && (
                <div className="mt-1 inline-block rounded bg-amber-400/90 px-1.5 py-0.5 text-[10px] font-semibold text-black">
                  {effShortTitle}
                </div>
              )}
              <div className="mt-1 line-clamp-2 text-[11px] leading-snug opacity-95">{effTitle}</div>
              {effTags.length > 0 && (
                <div className="mt-1 line-clamp-1 text-[10px] text-sky-200">
                  {effTags.slice(0, 4).map((t) => `#${t}`).join(" ")}
                </div>
              )}
              {aiDeclaration && aiSupported && (
                <div className="mt-1 inline-block rounded bg-white/20 px-1.5 py-0.5 text-[10px]">
                  含 AI 生成内容
                </div>
              )}
            </div>
          </div>
        </div>
      );
    }

    if (HORIZONTAL_PLATFORMS.has(plat)) {
      return (
        <div className="overflow-hidden rounded-xl border border-border bg-surface-subtle/50 shadow-xs">
          {effCover.url ? (
            <img src={effCover.url} alt="横版封面预览" className="aspect-video w-full object-cover" />
          ) : (
            <div className="flex aspect-video w-full items-center justify-center bg-muted text-[11px] text-muted-foreground">
              建议上传 16:9 / 4:3 横版封面
            </div>
          )}
          <div className="space-y-1.5 p-2.5 text-xs">
            <div className="line-clamp-2 font-semibold text-foreground">{effTitle}</div>
            {effCat && (
              <Badge variant="secondary" className="text-[10px] font-normal">
                分区：{effCat}
              </Badge>
            )}
            <div className="flex items-center gap-1.5 pt-0.5 text-[11px] text-muted-foreground">
              <AccountAvatar account={acc} size="sm" showPlatformBadge={false} showStatusDot={false} />
              <span className="truncate">{acc.display_name}</span>
            </div>
          </div>
        </div>
      );
    }

    return (
      <div className="space-y-2 rounded-xl border border-border bg-surface-subtle/50 p-3 text-xs">
        <div className="flex items-center gap-2">
          <AccountAvatar account={acc} size="sm" showPlatformBadge={false} showStatusDot={false} />
          <div className="min-w-0">
            <div className="truncate font-semibold text-foreground">{acc.display_name}</div>
            <div className="mt-0.5 flex items-center gap-1 text-[10px] text-muted-foreground">
              <PlatformIcon platform={acc.platform} size="xs" className="h-3.5 w-3.5 rounded-[3px]" />
              <span className="truncate">{PLATFORM_LABELS[acc.platform] ?? acc.platform}</span>
            </div>
          </div>
        </div>
        <div className="line-clamp-2 font-semibold text-foreground">{effTitle}</div>
        {effCover.url && (
          <img src={effCover.url} alt="封面预览" className="aspect-video w-full rounded-lg object-cover" />
        )}
        {effDesc && <p className="line-clamp-2 text-[11px] text-muted-foreground">{effDesc}</p>}
      </div>
    );
  };

  if (activeTarget !== "__common__") {
    const acc = selectedAccounts.find((a) => a.id === activeTarget);
    if (acc) {
      const ov = accountOverrides[acc.id] ?? {};
      const pol = policies[acc.platform];
      const effTitle = ov.title?.trim() || title.trim();
      const effCover = resolveEffectiveCover(acc);
      const aiSupported = (pol?.ai_declaration_content_types ?? []).includes(contentType);
      const maxTitle = pol?.title_max_chars;

      return (
        <div className="space-y-3.5">
          <div className="flex items-center justify-between gap-2">
            <div className="flex items-center gap-1.5 text-xs font-semibold text-foreground">
              <PlatformIcon platform={acc.platform} size="xs" />
              <span>实时拟真预览</span>
            </div>
            <Badge variant="secondary" className="text-[10px] font-normal">
              {PLATFORM_LABELS[acc.platform] ?? acc.platform}
            </Badge>
          </div>

          {renderMockup(acc)}
          {(() => {
            const ov = accountOverrides[acc.id] ?? {};
            const rawTags = ov.tags?.trim() ? parseTagsInput(ov.tags) : parseTagsInput(tags);
            const fit = resolveTagsForPlatformClient(
              acc.platform,
              pol,
              rawTags,
              tagOverflowPolicy,
            );
            if (!fit.skipped.length) return null;
            return (
              <div className="rounded-lg border border-amber-200/80 bg-amber-50/60 px-2.5 py-1.5 text-[11px] text-amber-800 dark:border-amber-900/60 dark:bg-amber-950/25 dark:text-amber-200">
                已自动采用前 {fit.applied.length} 个标签 · 跳过 {fit.skipped.length} 个（
                {fit.skipped.slice(0, 3).map((s) => `#${s.tag}`).join("、")}
                {fit.skipped.length > 3 ? " 等" : ""}）
              </div>
            );
          })()}

          <div className="space-y-2 rounded-xl border border-border bg-surface-subtle/50 p-3 text-[11px]">
            <div className="text-xs font-semibold text-foreground">最终生效配置核对</div>
            <div className="flex items-center justify-between gap-2 border-t border-border/60 pt-2">
              <span className="text-muted-foreground">标题来源</span>
              <span className="font-medium text-foreground">
                {ov.title?.trim() ? "账号独立" : "跟随通用"}
                {maxTitle ? `（${effTitle.length}/${maxTitle}）` : ""}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-muted-foreground">生效封面</span>
              <span className="truncate font-medium text-foreground">{effCover.label}</span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-muted-foreground">定时策略</span>
              <span className="font-medium text-foreground">
                {pol?.supports_platform_schedule ? "平台提前排期" : "本机到点执行"}
              </span>
            </div>
            <div className="flex items-center justify-between gap-2">
              <span className="text-muted-foreground">AI 声明</span>
              <span className="font-medium text-foreground">
                {aiDeclaration ? (aiSupported ? "支持自动标记" : "此平台不支持") : "未开启"}
              </span>
            </div>
            {executionMode === "dry_run" && (
              <div className="pt-1">
                <Badge variant="secondary" className="text-[10px]">
                  模拟演练模式
                </Badge>
              </div>
            )}
          </div>
        </div>
      );
    }
  }

  // Common mode: Multi-platform preview + diff radar
  const uniqPlats = Array.from(new Set(selectedAccounts.map((a) => a.platform)));
  const activePlat = uniqPlats.includes(commonPlat) ? commonPlat : uniqPlats[0];
  const sampleAcc = selectedAccounts.find((a) => a.platform === activePlat) ?? selectedAccounts[0];

  return (
    <div className="space-y-3">
      <div className="grid grid-cols-2 gap-1 rounded-xl border border-border bg-surface-subtle/60 p-0.5 text-xs">
        <button
          type="button"
          onClick={() => setCommonTab("preview")}
          className={`rounded-lg py-1.5 font-medium transition-colors ${
            commonTab === "preview" ? "bg-card text-foreground shadow-xs" : "text-muted-foreground"
          }`}
        >
          多平台预览
        </button>
        <button
          type="button"
          onClick={() => setCommonTab("radar")}
          className={`rounded-lg py-1.5 font-medium transition-colors ${
            commonTab === "radar" ? "bg-card text-foreground shadow-xs" : "text-muted-foreground"
          }`}
        >
          配置差异雷达
        </button>
      </div>

      {selectedAccounts.length === 0 ? (
        <div className="rounded-xl border border-dashed border-border px-3 py-8 text-center text-xs text-muted-foreground">
          请先点击上方「选择 / 管理账号」勾选目标账号，即可预览各平台效果与差异。
        </div>
      ) : commonTab === "preview" ? (
        <div className="space-y-3">
          <div className="flex flex-wrap gap-1">
            {uniqPlats.map((pk) => {
              const active = pk === activePlat;
              return (
                <button
                  key={pk}
                  type="button"
                  onClick={() => setCommonPlat(pk)}
                  className={`inline-flex items-center gap-1 rounded-lg border px-2 py-1 text-[11px] font-medium transition-colors ${
                    active
                      ? "border-primary bg-primary/10 text-foreground"
                      : "border-border bg-card text-muted-foreground hover:text-foreground"
                  }`}
                >
                  <PlatformIcon platform={pk} size="xs" />
                  <span>{PLATFORM_LABELS[pk] ?? pk}</span>
                </button>
              );
            })}
          </div>
          {sampleAcc && renderMockup(sampleAcc)}
          {sampleAcc && (
            <div className="text-center text-[11px] text-muted-foreground">
              预览：{sampleAcc.display_name} ·{" "}
              <button
                type="button"
                onClick={() => onSelectAccount(sampleAcc.id)}
                className="font-medium text-[var(--brand)] hover:underline"
              >
                单独精修
              </button>
            </div>
          )}
        </div>
      ) : (
        <div className="space-y-1.5">
          <div className="text-[11px] text-muted-foreground">点击任意账号直达单独配置：</div>
          <div className="max-h-[420px] space-y-1.5 overflow-y-auto pr-0.5">
            {selectedAccounts.map((acc) => {
              const ov = accountOverrides[acc.id];
              const custom = hasAccountOverrideContent(ov);
              const errs = perAccountValidation[acc.id]?.all ?? [];
              const cover = resolveEffectiveCover(acc);
              return (
                <button
                  key={acc.id}
                  type="button"
                  onClick={() => onSelectAccount(acc.id)}
                  className="flex w-full items-center justify-between gap-2 rounded-xl border border-border bg-surface-subtle/40 px-2.5 py-2 text-left text-xs transition-colors hover:border-primary/50 hover:bg-accent/50"
                >
                  <div className="flex min-w-0 items-center gap-2">
                    <PlatformIcon platform={acc.platform} size="xs" />
                    <div className="min-w-0">
                      <div className="truncate font-medium text-foreground">{acc.display_name}</div>
                      <div className="truncate text-[10px] text-muted-foreground">
                        {cover.label} · {custom ? "已单独修改" : "跟随通用"}
                      </div>
                    </div>
                  </div>
                  <Badge variant={errs.length > 0 ? "danger" : "success"} className="shrink-0 text-[10px]">
                    {errs.length > 0 ? `需修 ${errs.length}` : "就绪"}
                  </Badge>
                </button>
              );
            })}
          </div>
        </div>
      )}
    </div>
  );
}
