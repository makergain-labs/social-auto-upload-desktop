import { useEffect, useRef, useState } from "react";
import {
  AlertCircle,
  BookOpen,
  Check,
  ChevronDown,
  ChevronUp,
  Copy,
  Files,
  FolderTree,
  Sparkles,
} from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent } from "@/components/ui/card";

interface BatchNamingGuideProps {
  isEmpty: boolean;
  autoSmartFill: boolean;
  onEnableAutoSmartFill: () => void;
}

const RULES_ROWS: Array<{ type: string; example: string; effect: string }> = [
  {
    type: "视频标题与标签",
    example: "标题 #标签1 #标签2.mp4",
    effect: "# 前为标题，后为标签（支持全角 ＃，自动保护 C# 等写法）",
  },
  {
    type: "排序序号",
    example: "01_标题.mp4",
    effect: "按数字顺序导入与排期，标题自动去掉 01_（可一键恢复）",
  },
  {
    type: "单张 / 多比例封面",
    example: "标题.jpg、标题_16x9.jpg、标题_3x4.jpg",
    effect: "按图片实际尺寸归入 16:9 / 4:3 / 3:4 槽位；同比例多张时在右侧点选",
  },
  {
    type: "简介文案",
    example: "标题.txt / 标题.md（或单稿目录内 简介.txt）",
    effect: "整篇内容填入简介，保留原有换行与段落",
  },
  {
    type: "一稿一文件夹",
    example: "01_标题 #标签/成片.mp4",
    effect: "通用视频名（如成片/final）自动继承文件夹标题与标签",
  },
];

const WORKFLOW_STEPS: Array<{ step: string; title: string; detail: string }> = [
  { step: "1", title: "选账号组 / 套模板", detail: "顶部批量工具栏一键应用到勾选行" },
  { step: "2", title: "补封面 / 排期", detail: "可选批量抽帧生封面、自动排期或右侧微调" },
  { step: "3", title: "点击「逐条检查」", detail: "核验本地文件、账号登录态与平台规则" },
  { step: "4", title: "核对并提交", detail: "未通过项会保留在列表中方便继续修改" },
];

const AI_NAMING_PROMPT = `请按照以下目录与命名规范帮我整理（或输出）批量视频投稿素材，以便桌面端软件「导入文件夹」后自动识别标题、标签、多比例封面和简介：

【推荐结构：一稿一个文件夹】
待投稿目录/
├── 01_视频标题 #标签1 #标签2/
│   ├── 成片.mp4
│   ├── 封面_16x9.jpg   （可选，16:9 横版）
│   ├── 封面_4x3.jpg    （可选，4:3 横版）
│   ├── 封面_3x4.jpg    （可选，3:4 竖版）
│   └── 简介.txt        （可选，UTF-8 纯文本或 .md）
└── 02_下一条视频标题 #标签1 #标签2/
    └── ...

【备选结构：单文件夹平铺】
待投稿目录/
├── 01_视频标题 #标签1 #标签2.mp4
├── 视频标题.jpg          （或 视频标题_16x9.jpg / 视频标题_3x4.jpg）
└── 视频标题.txt          （封面与简介无需重复 #标签 和 01_）

【必须遵守的规则】
1. 用 01_、02_、03_ 控制导入与排期顺序（导入时标题会自动去掉 01_ 序号）。
2. 标题与 #标签 之间用空格分隔（如「环湖骑行 #骑行 #户外」）。
3. 每个子文件夹只放 1 个成片视频；封面按图片实际宽高比自动归入 16:9 / 4:3 / 3:4 槽位，同一比例只放 1 张，不要在同目录混放 logo、二维码等无关图片。
4. 简介.txt / 简介.md 使用 UTF-8 编码，整篇正文会直接填入简介（不要加 Front Matter 或多余说明，不要把口播稿/脚本命名为 简介.txt）。
5. 跨平台文件名安全（兼容 Windows 与 macOS）：禁止使用 < > : " / \\ | ? *，比例一律写 16x9 / 4x3 / 3x4。
6. 封面和简介均为可选，只准备视频文件也能正常导入。`;

async function copyTextWithFallback(text: string): Promise<boolean> {
  if (typeof navigator !== "undefined" && navigator.clipboard?.writeText) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fallback below for WebView environments without Clipboard API permission
    }
  }
  try {
    const textarea = document.createElement("textarea");
    textarea.value = text;
    textarea.setAttribute("readonly", "");
    textarea.style.position = "fixed";
    textarea.style.opacity = "0";
    textarea.style.pointerEvents = "none";
    document.body.appendChild(textarea);
    textarea.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(textarea);
    return ok;
  } catch {
    return false;
  }
}

const BATCH_NAMING_GUIDE_OPEN_KEY = "sadou_batch_naming_guide_open_v1";
const LEGACY_BATCH_NAMING_GUIDE_OPEN_KEY = "sau_desktop_batch_naming_guide_open_v1";

function readGuidePref(): boolean | null {
  try {
    const raw =
      localStorage.getItem(BATCH_NAMING_GUIDE_OPEN_KEY) ??
      localStorage.getItem(LEGACY_BATCH_NAMING_GUIDE_OPEN_KEY);
    if (raw === "1") return true;
    if (raw === "0") return false;
    return null;
  } catch {
    return null;
  }
}

function writeGuidePref(open: boolean): void {
  try {
    localStorage.setItem(BATCH_NAMING_GUIDE_OPEN_KEY, open ? "1" : "0");
  } catch {
    // ignore storage errors
  }
}

export function BatchNamingGuide({
  isEmpty,
  autoSmartFill,
  onEnableAutoSmartFill,
}: BatchNamingGuideProps) {
  const [sectionOpen, setSectionOpen] = useState<boolean>(() => {
    const saved = readGuidePref();
    return saved !== null ? saved : isEmpty;
  });
  const [showFullRules, setShowFullRules] = useState(false);
  const [copied, setCopied] = useState(false);
  const prevIsEmptyRef = useRef(isEmpty);
  const copyTimerRef = useRef<number | null>(null);

  useEffect(() => {
    return () => {
      if (copyTimerRef.current !== null) {
        window.clearTimeout(copyTimerRef.current);
      }
    };
  }, []);

  const handleCopyForAi = async () => {
    const ok = await copyTextWithFallback(AI_NAMING_PROMPT);
    if (!ok) return;
    setCopied(true);
    if (copyTimerRef.current !== null) {
      window.clearTimeout(copyTimerRef.current);
    }
    copyTimerRef.current = window.setTimeout(() => {
      setCopied(false);
      copyTimerRef.current = null;
    }, 2000);
  };

  // Only auto-collapse once when transitioning from empty -> populated if the user hasn't
  // explicitly chosen a preference. Never override a saved collapse/expand choice.
  useEffect(() => {
    if (prevIsEmptyRef.current && !isEmpty && readGuidePref() === null) {
      setSectionOpen(false);
    }
    prevIsEmptyRef.current = isEmpty;
  }, [isEmpty]);

  const handleToggleSection = () => {
    setSectionOpen((prev) => {
      const next = !prev;
      writeGuidePref(next);
      return next;
    });
  };

  return (
    <Card className="border-border/80 bg-surface-subtle/30">
      <CardContent className={sectionOpen ? "space-y-3.5 p-4" : "px-4 py-2.5"}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex min-w-0 items-center gap-2">
            <BookOpen className="h-4 w-4 shrink-0 text-primary" />
            <span className="text-xs font-semibold text-foreground">
              批量导入使用姿势与命名规范
            </span>
            {!sectionOpen && (
              <span className="hidden truncate text-[11px] text-muted-foreground sm:inline">
                只选视频也能导入；支持「多文件一起选」与「一稿一文件夹」自动配对封面与简介
              </span>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-1">
            <button
              type="button"
              onClick={() => void handleCopyForAi()}
              title="复制给 AI 的目录与命名规范指令"
              className={`inline-flex shrink-0 items-center gap-1 rounded-md border px-2 py-1 text-[11px] font-medium transition-colors ${
                copied
                  ? "border-emerald-300 bg-emerald-50 text-emerald-700 dark:border-emerald-800 dark:bg-emerald-950/40 dark:text-emerald-300"
                  : "border-border bg-card text-foreground hover:bg-muted"
              }`}
            >
              {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
              <span>{copied ? "已复制" : "复制给 AI"}</span>
            </button>
            <button
              type="button"
              onClick={handleToggleSection}
              className="inline-flex shrink-0 items-center gap-1 rounded-md px-2 py-1 text-[11px] font-medium text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
            >
              <span>{sectionOpen ? "收起" : "展开查看"}</span>
              {sectionOpen ? (
                <ChevronUp className="h-3.5 w-3.5" />
              ) : (
                <ChevronDown className="h-3.5 w-3.5" />
              )}
            </button>
          </div>
        </div>

        {sectionOpen && (
          <>
            {!autoSmartFill && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-amber-200 bg-amber-50/75 px-3 py-2 text-xs text-amber-900 dark:border-amber-900/60 dark:bg-amber-950/40 dark:text-amber-200">
                <div className="flex items-center gap-2">
                  <AlertCircle className="h-3.5 w-3.5 shrink-0" />
                  <span>自动识别填写当前已关闭，导入时仅添加视频文件。</span>
                </div>
                <Button type="button" size="sm" variant="outline" onClick={onEnableAutoSmartFill}>
                  立即开启
                </Button>
              </div>
            )}

            <div className="grid gap-3 md:grid-cols-2">
              {/* Method 1: flat multi-file */}
              <div className="flex flex-col rounded-lg border border-border bg-card p-3.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-foreground">
                    <Files className="h-4 w-4 text-primary" />
                    <span>① 多个文件一起选</span>
                  </div>
                  <span className="text-[11px] text-muted-foreground">轻量快速</span>
                </div>
                <pre className="mt-2.5 overflow-x-auto rounded-md border border-border/70 bg-surface-subtle/70 px-3 py-2 font-mono text-[11px] leading-relaxed text-foreground">
{`环湖骑行 #骑行 #户外.mp4
环湖骑行.jpg
环湖骑行.txt`}
                </pre>
                <p className="mt-2.5 text-[11px] leading-relaxed text-muted-foreground">
                  弹窗内按住 <span className="font-mono text-foreground">⌘/Ctrl</span>{" "}
                  把视频、封面图、简介文件一起选中（或直接拖入窗口）。视频名自动拆出标题和{" "}
                  <span className="font-mono text-foreground">#标签</span>
                  ，封面和简介无需重复写{" "}
                  <span className="font-mono text-foreground">#标签</span>
                  ；只选视频也能直接导入。
                </p>
              </div>

              {/* Method 2: one folder per post */}
              <div className="flex flex-col rounded-lg border border-primary/25 bg-card p-3.5">
                <div className="flex items-center justify-between gap-2">
                  <div className="flex items-center gap-1.5 text-xs font-semibold text-foreground">
                    <FolderTree className="h-4 w-4 text-primary" />
                    <span>② 一稿一个文件夹</span>
                    <Badge variant="info" className="text-[10px]">
                      推荐
                    </Badge>
                  </div>
                  <span className="text-[11px] text-muted-foreground">多封面 / 整周排期</span>
                </div>
                <pre className="mt-2.5 overflow-x-auto rounded-md border border-border/70 bg-surface-subtle/70 px-3 py-2 font-mono text-[11px] leading-relaxed text-foreground">
{`本周投稿/
├── 01_环湖骑行 #骑行 #户外/
│   ├── 成片.mp4
│   ├── 封面_16x9.jpg
│   ├── 封面_3x4.jpg
│   └── 简介.txt
└── 02_周末露营 #露营/
    └── ...`}
                </pre>
                <p className="mt-2.5 text-[11px] leading-relaxed text-muted-foreground">
                  每篇稿件建一个子文件夹，点「导入文件夹」选中最外层目录（或直接拖入）即可递归导入。目录里只有
                  1 个视频时，用「成片 / 封面 / 简介」等通用名也能自动识别，标题和标签自动从文件夹名读取。
                </p>
              </div>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 pt-0.5 text-[11px] text-muted-foreground">
              <div className="flex items-center gap-1.5">
                <Sparkles className="h-3.5 w-3.5 shrink-0 text-primary" />
                <span>
                  支持自动识别标题、#标签、简介（.txt / .md）及 16:9、4:3、3:4
                  多比例封面；也可以用顶部「导入 Excel / CSV」按表格导入。
                </span>
              </div>
              <button
                type="button"
                onClick={() => setShowFullRules((prev) => !prev)}
                className="inline-flex shrink-0 items-center gap-1 font-medium text-primary hover:underline"
              >
                <span>{showFullRules ? "收起完整规则" : "查看完整命名规则与操作步骤"}</span>
                {showFullRules ? (
                  <ChevronUp className="h-3.5 w-3.5" />
                ) : (
                  <ChevronDown className="h-3.5 w-3.5" />
                )}
              </button>
            </div>

            {showFullRules && (
              <div className="space-y-3 border-t border-border/70 pt-3">
                <div className="overflow-x-auto rounded-lg border border-border bg-card">
                  <table className="w-full text-left text-[11px]">
                    <thead className="border-b border-border bg-surface-subtle text-muted-foreground">
                      <tr>
                        <th className="w-32 px-3 py-2 font-medium">素材类型</th>
                        <th className="px-3 py-2 font-medium">推荐命名</th>
                        <th className="px-3 py-2 font-medium">自动识别效果</th>
                      </tr>
                    </thead>
                    <tbody className="divide-y divide-border/60">
                      {RULES_ROWS.map((row) => (
                        <tr key={row.type}>
                          <td className="whitespace-nowrap px-3 py-2 font-medium text-foreground">
                            {row.type}
                          </td>
                          <td className="px-3 py-2 font-mono text-foreground">{row.example}</td>
                          <td className="px-3 py-2 text-muted-foreground">{row.effect}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>

                <div className="space-y-2">
                  <div className="text-[11px] font-semibold text-foreground">导入后接下来做什么</div>
                  <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
                    {WORKFLOW_STEPS.map((item) => (
                      <div
                        key={item.step}
                        className="rounded-lg border border-border bg-card px-3 py-2 text-[11px]"
                      >
                        <div className="flex items-center gap-1.5 font-medium text-foreground">
                          <span className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-primary/10 text-[10px] font-semibold text-primary">
                            {item.step}
                          </span>
                          <span>{item.title}</span>
                        </div>
                        <p className="mt-1 text-muted-foreground">{item.detail}</p>
                      </div>
                    ))}
                  </div>
                </div>
              </div>
            )}
          </>
        )}
      </CardContent>
    </Card>
  );
}
