import { useEffect, useState } from "react";
import { BookmarkPlus, ChevronUp, Plus, RotateCcw, Trash2 } from "lucide-react";
import {
  BILIBILI_LEAF_CATEGORY_PRESETS,
  CategoryCombobox,
} from "@/components/composer/CategoryCombobox";
import { parseTagsInput } from "@/components/composer/draftStorage";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select } from "@/components/ui/select";
import {
  CONTENT_TYPE_LABELS,
  sauApi,
  type AccountGroup,
  type ContentType,
  type PublishTemplate,
} from "@/lib/api";

export function PublishTemplatesDialog({
  open,
  onClose,
  templates,
  groups,
  defaultContentType = "video",
  categoryPresets,
  onRefreshTemplates,
  onApply,
  applyLabel = "套用",
  canApply = true,
  applyDisabledReason,
  onSaveCurrentAsTemplate,
}: {
  open: boolean;
  onClose: () => void;
  templates: PublishTemplate[];
  groups: AccountGroup[];
  defaultContentType?: ContentType;
  categoryPresets?: string[];
  onRefreshTemplates: () => void;
  onApply?: (tpl: PublishTemplate) => void;
  applyLabel?: string;
  canApply?: boolean;
  applyDisabledReason?: string;
  onSaveCurrentAsTemplate?: () => void;
}) {
  const effectiveCategoryPresets =
    categoryPresets && categoryPresets.length > 0
      ? categoryPresets
      : BILIBILI_LEAF_CATEGORY_PRESETS;
  const [showCreateForm, setShowCreateForm] = useState(templates.length === 0);
  const [tplName, setTplName] = useState("");
  const [tplType, setTplType] = useState<ContentType>(defaultContentType);
  const [tplGroupId, setTplGroupId] = useState("");
  const [tplCategory, setTplCategory] = useState("");
  const [tplTags, setTplTags] = useState("");
  const [tplSuffix, setTplSuffix] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [notice, setNotice] = useState<string | null>(null);
  const [deletedTemplateUndo, setDeletedTemplateUndo] = useState<PublishTemplate | null>(null);

  useEffect(() => {
    if (!open) return;
    setTplType(defaultContentType);
    setShowCreateForm(templates.length === 0);
    setNotice(null);
    // Only reset defaults when the dialog opens or the caller's default content type changes.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, defaultContentType]);

  const handleCreate = async () => {
    const name = tplName.trim();
    if (!name || submitting) return;
    setSubmitting(true);
    try {
      await sauApi.createTemplate({
        name,
        content_type: tplType,
        group_ids: tplGroupId ? [tplGroupId] : [],
        account_ids: [],
        category: tplCategory.trim(),
        tags: parseTagsInput(tplTags),
        description_suffix: tplSuffix.trim(),
        originality: "",
        creation_statement: "",
        default_publish_mode: "keep",
        default_schedule_time: "18:00",
      });
      setTplName("");
      setTplCategory("");
      setTplTags("");
      setTplSuffix("");
      setTplGroupId("");
      setShowCreateForm(false);
      setNotice("已创建发布模板");
      onRefreshTemplates();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  const handleUndoDelete = async () => {
    if (!deletedTemplateUndo || submitting) return;
    setSubmitting(true);
    try {
      await sauApi.createTemplate({
        name: deletedTemplateUndo.name,
        content_type: deletedTemplateUndo.content_type,
        group_ids: deletedTemplateUndo.group_ids ?? [],
        account_ids: deletedTemplateUndo.account_ids ?? [],
        category: deletedTemplateUndo.category ?? "",
        tags: deletedTemplateUndo.tags ?? [],
        description_suffix: deletedTemplateUndo.description_suffix ?? "",
        originality: deletedTemplateUndo.originality ?? "",
        creation_statement: deletedTemplateUndo.creation_statement ?? "",
        default_publish_mode: deletedTemplateUndo.default_publish_mode || "keep",
        default_schedule_time: deletedTemplateUndo.default_schedule_time || "18:00",
      });
      setNotice(`已恢复模板「${deletedTemplateUndo.name}」`);
      setDeletedTemplateUndo(null);
      onRefreshTemplates();
    } catch (err) {
      setNotice(err instanceof Error ? err.message : String(err));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title="发布模板"
      description="预设常用账号组、分类、标签与简介尾注，在新建投稿与批量投稿中一键套用。"
      maxWidthClass="max-w-2xl"
    >
      <div className="max-h-[75vh] space-y-4 overflow-y-auto pr-1 text-xs">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="font-medium text-foreground">
            已保存模板（{templates.length}）
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {onSaveCurrentAsTemplate && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => {
                  onClose();
                  onSaveCurrentAsTemplate();
                }}
              >
                <BookmarkPlus className="h-3.5 w-3.5" />
                从当前内容保存
              </Button>
            )}
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setShowCreateForm((prev) => !prev)}
            >
              {showCreateForm ? (
                <ChevronUp className="h-3.5 w-3.5" />
              ) : (
                <Plus className="h-3.5 w-3.5" />
              )}
              {showCreateForm ? "收起新建" : "新建模板"}
            </Button>
          </div>
        </div>

        {notice && (
          <div className="rounded-lg border border-border bg-surface-subtle px-3 py-2 text-xs text-foreground">
            {notice}
          </div>
        )}

        {deletedTemplateUndo && (
          <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50/70 px-3 py-2 text-xs text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-200">
            <span>已删除模板「{deletedTemplateUndo.name}」</span>
            <div className="flex items-center gap-2">
              <Button
                type="button"
                variant="outline"
                size="sm"
                className="h-7 text-xs"
                disabled={submitting}
                onClick={() => void handleUndoDelete()}
              >
                <RotateCcw className="h-3 w-3" />
                撤销删除
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                className="h-7 text-xs"
                onClick={() => setDeletedTemplateUndo(null)}
              >
                关闭
              </Button>
            </div>
          </div>
        )}

        {showCreateForm && (
          <div className="space-y-3 rounded-lg border border-border bg-surface-subtle/50 p-3.5">
            <div className="flex items-center gap-1.5 font-medium text-foreground">
              <BookmarkPlus className="h-3.5 w-3.5" />
              新建发布模板
            </div>
            <div className="grid gap-3 md:grid-cols-2">
              <Input
                value={tplName}
                onChange={(e) => setTplName(e.target.value)}
                placeholder="模板名称（如：财经短视频 / AI 热点）"
              />
              <Select
                value={tplType}
                onChange={(v) => setTplType(v as ContentType)}
                aria-label="内容形态"
                className="w-full"
                options={[
                  { value: "video", label: "视频" },
                  { value: "image_note", label: "图文" },
                  { value: "article", label: "文章" },
                  { value: "audio", label: "音频" },
                ]}
              />
              <Select
                value={tplGroupId}
                onChange={setTplGroupId}
                aria-label="默认账号组"
                className="w-full"
                options={[
                  { value: "", label: "不限定账号组" },
                  ...groups.map((g) => ({ value: g.id, label: g.name })),
                ]}
              />
              <CategoryCombobox
                value={tplCategory}
                onChange={setTplCategory}
                options={effectiveCategoryPresets}
                placeholder="选择默认分类 / 分区（选填）"
                hint="从平台官方分区 / 分类中选择，保存后可在投稿页一键复用"
              />
              <Input
                value={tplTags}
                onChange={(e) => setTplTags(e.target.value)}
                placeholder="默认标签（逗号分隔）"
              />
              <Input
                value={tplSuffix}
                onChange={(e) => setTplSuffix(e.target.value)}
                placeholder="常用简介尾注（可选）"
              />
            </div>
            <div className="flex justify-end">
              <Button
                type="button"
                size="sm"
                disabled={!tplName.trim() || submitting}
                onClick={() => void handleCreate()}
              >
                <Plus className="h-3.5 w-3.5" />
                创建模板
              </Button>
            </div>
          </div>
        )}

        <div className="space-y-2.5">
          {templates.length === 0 ? (
            <div className="rounded-lg border border-dashed border-border py-8 text-center text-muted-foreground">
              暂无发布模板，可在上方新建，或在投稿时点击「存为模板」。
            </div>
          ) : (
            templates.map((tpl) => {
              const groupNames = (tpl.group_ids ?? [])
                .map((gid) => groups.find((g) => g.id === gid)?.name)
                .filter(Boolean) as string[];
              const coveredFields: string[] = [];
              if (groupNames.length > 0) coveredFields.push(`账号组：${groupNames.join("、")}`);
              if ((tpl.account_ids ?? []).length > 0) {
                coveredFields.push(`指定账号 ${tpl.account_ids.length} 个`);
              }
              if (tpl.category) coveredFields.push(`分类：${tpl.category}`);
              if (tpl.tags.length > 0) coveredFields.push(`标签：${tpl.tags.join("、")}`);
              if (tpl.description_suffix) coveredFields.push(`尾注：${tpl.description_suffix}`);
              if (tpl.default_publish_mode === "keep" || !tpl.default_publish_mode) {
                coveredFields.push("保留当前发布方式");
              } else if (tpl.default_publish_mode === "scheduled") {
                coveredFields.push(`定时（${tpl.default_schedule_time || "18:00"}）`);
              }
              return (
                <div
                  key={tpl.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border bg-card px-3.5 py-2.5"
                >
                  <div className="min-w-0 flex-1">
                    <div className="flex flex-wrap items-center gap-2 font-medium text-foreground">
                      <span>{tpl.name}</span>
                      <Badge variant="outline">
                        {CONTENT_TYPE_LABELS[tpl.content_type] ?? tpl.content_type}
                      </Badge>
                      {tpl.category && <Badge variant="secondary">{tpl.category}</Badge>}
                    </div>
                    {coveredFields.length > 0 && (
                      <div className="mt-1 text-muted-foreground">
                        覆盖字段：{coveredFields.join(" · ")}
                      </div>
                    )}
                  </div>
                  <div className="flex shrink-0 items-center gap-1.5">
                    {onApply && (
                      <Button
                        type="button"
                        size="sm"
                        variant="secondary"
                        disabled={!canApply}
                        title={!canApply ? applyDisabledReason : undefined}
                        onClick={() => {
                          onApply(tpl);
                          onClose();
                        }}
                      >
                        {applyLabel}
                      </Button>
                    )}
                    <Button
                      type="button"
                      variant="ghost"
                      size="icon"
                      aria-label={`删除模板 ${tpl.name}`}
                      onClick={async () => {
                        try {
                          await sauApi.deleteTemplate(tpl.id);
                          setDeletedTemplateUndo(tpl);
                          setNotice(`已删除模板「${tpl.name}」，可点击上方「撤销删除」恢复`);
                          onRefreshTemplates();
                        } catch (err) {
                          setNotice(err instanceof Error ? err.message : String(err));
                        }
                      }}
                    >
                      <Trash2 className="h-3.5 w-3.5 text-muted-foreground" />
                    </Button>
                  </div>
                </div>
              );
            })
          )}
        </div>
      </div>
    </Dialog>
  );
}
