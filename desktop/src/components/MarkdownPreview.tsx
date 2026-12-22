import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export type ArticleTheme =
  | "modern"
  | "grace"
  | "simple"
  | "plain"
  | "editorial"
  | "finance"
  | "jade";

export const ARTICLE_THEMES: Array<{
  key: ArticleTheme;
  label: string;
  hint: string;
  contributorOnly?: boolean;
}> = [
  { key: "modern", label: "现代", hint: "醒目标题与色块引用" },
  { key: "grace", label: "优雅", hint: "衬线感阅读排版" },
  { key: "simple", label: "简约", hint: "克制留白与细分割线" },
  { key: "plain", label: "素雅", hint: "接近原生纯文稿" },
  { key: "editorial", label: "杂志", hint: "共建者专属 · 极简报刊与深红强调", contributorOnly: true },
  { key: "finance", label: "研报", hint: "共建者专属 · 财经深蓝数据排版", contributorOnly: true },
  { key: "jade", label: "青豆", hint: "共建者专属 · 翡翠清透科技风", contributorOnly: true },
];

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const parts: ReactNode[] = [];
  const pattern = /(\*\*[^*]+\*\*|`[^`]+`|\*[^*]+\*|\[([^\]]+)\]\((https?:\/\/[^\s)]+)\))/g;
  let lastIndex = 0;
  let match: RegExpExecArray | null;
  let idx = 0;

  while ((match = pattern.exec(text)) !== null) {
    if (match.index > lastIndex) {
      parts.push(text.slice(lastIndex, match.index));
    }
    const token = match[0];
    if (token.startsWith("**") && token.endsWith("**")) {
      parts.push(
        <strong key={`${keyPrefix}-b-${idx++}`} className="font-semibold text-foreground">
          {token.slice(2, -2)}
        </strong>,
      );
    } else if (token.startsWith("`") && token.endsWith("`")) {
      parts.push(
        <code
          key={`${keyPrefix}-c-${idx++}`}
          className="rounded bg-muted px-1 py-0.5 font-mono text-[0.88em]"
        >
          {token.slice(1, -1)}
        </code>,
      );
    } else if (token.startsWith("*") && token.endsWith("*")) {
      parts.push(
        <em key={`${keyPrefix}-i-${idx++}`} className="italic">
          {token.slice(1, -1)}
        </em>,
      );
    } else if (match[2] && match[3]) {
      parts.push(
        <a
          key={`${keyPrefix}-a-${idx++}`}
          href={match[3]}
          target="_blank"
          rel="noreferrer"
          className="text-sky-600 underline underline-offset-2 dark:text-sky-400"
        >
          {match[2]}
        </a>,
      );
    } else {
      parts.push(token);
    }
    lastIndex = pattern.lastIndex;
  }
  if (lastIndex < text.length) {
    parts.push(text.slice(lastIndex));
  }
  return parts;
}

export function MarkdownPreview({
  content,
  theme = "modern",
  title,
}: {
  content: string;
  theme?: ArticleTheme;
  title?: string;
}) {
  const isHtml = /^\s*<!doctype|^\s*<html|^\s*<div|^\s*<p|^\s*<article/i.test(content);
  const rawLines = content.replace(/\r\n/g, "\n").split("\n");

  const themeWrapper = cn(
    "space-y-3 rounded-lg border border-border bg-card p-5 text-sm leading-7",
    theme === "grace" && "font-serif tracking-[0.01em]",
    theme === "simple" && "space-y-2.5 leading-6",
    theme === "plain" && "space-y-2 bg-surface-subtle/40 leading-6",
    theme === "editorial" && "font-serif tracking-[0.015em] leading-8 border-t-2 border-t-rose-900/80 dark:border-t-rose-400/70",
    theme === "finance" && "tabular-nums leading-7 border-t-2 border-t-blue-900 dark:border-t-blue-400",
    theme === "jade" && "leading-7 border-t-2 border-t-emerald-600 dark:border-t-emerald-400",
  );

  const headingAccent =
    theme === "modern"
      ? "border-l-4 border-[var(--brand)] pl-3"
      : theme === "grace"
        ? "border-b border-border/80 pb-1.5"
        : theme === "simple"
          ? "border-b border-dashed border-border pb-1"
          : theme === "editorial"
            ? "border-b border-border pb-1.5 text-rose-950 dark:text-rose-200"
            : theme === "finance"
              ? "border-l-4 border-blue-900 pl-3 text-blue-950 dark:border-blue-400 dark:text-blue-200"
              : theme === "jade"
                ? "border-l-4 border-emerald-600 pl-3 text-emerald-950 dark:border-emerald-400 dark:text-emerald-200"
                : "";

  const quoteStyle =
    theme === "modern"
      ? "border-l-4 border-[var(--brand)]/70 bg-[var(--brand)]/5 px-3.5 py-2 text-muted-foreground rounded-r-md"
      : theme === "grace"
        ? "border-l-2 border-amber-500/70 bg-amber-50/40 px-3.5 py-2 italic text-muted-foreground dark:bg-amber-950/20"
        : theme === "editorial"
          ? "border-l-3 border-rose-800/80 bg-rose-50/60 px-3.5 py-2 italic text-rose-950/80 dark:border-rose-400/70 dark:bg-rose-950/25 dark:text-rose-100/90"
          : theme === "finance"
            ? "border-l-3 border-slate-700 bg-slate-100/80 px-3.5 py-2 text-slate-800 rounded-r-sm dark:border-blue-400 dark:bg-slate-900/60 dark:text-slate-200"
            : theme === "jade"
              ? "border-l-3 border-emerald-500 bg-emerald-50/70 px-3.5 py-2 text-emerald-950 rounded-r-md dark:border-emerald-400 dark:bg-emerald-950/30 dark:text-emerald-100"
              : "border-l-2 border-border pl-3 text-muted-foreground";

  if (!content.trim() && !title?.trim()) {
    return (
      <div className={cn(themeWrapper, "flex min-h-[220px] items-center justify-center text-xs text-muted-foreground")}>
        在左侧输入 Markdown 正文或拖入 .md / .html 文件后，这里会实时展示排版效果
      </div>
    );
  }

  if (isHtml) {
    return (
      <div className={themeWrapper}>
        {title && <h1 className={cn("text-xl font-semibold tracking-tight", headingAccent)}>{title}</h1>}
        <div className="rounded-md border border-dashed border-border bg-muted/40 px-3 py-2 text-xs text-muted-foreground">
          检测到 HTML 文章源码（共 {content.length} 字符），发布时将保留原排版。
        </div>
        <pre className="max-h-64 overflow-auto whitespace-pre-wrap break-words rounded-md bg-muted/50 p-3 font-mono text-[11px] leading-relaxed">
          {content.slice(0, 4000)}
        </pre>
      </div>
    );
  }

  const blocks: ReactNode[] = [];
  let listItems: string[] = [];
  let orderedItems: string[] = [];
  let codeLines: string[] = [];
  let inCode = false;

  const flushLists = (key: string) => {
    if (listItems.length > 0) {
      blocks.push(
        <ul key={`${key}-ul`} className="list-disc space-y-1 pl-5">
          {listItems.map((item, i) => (
            <li key={i}>{renderInline(item, `${key}-ul-${i}`)}</li>
          ))}
        </ul>,
      );
      listItems = [];
    }
    if (orderedItems.length > 0) {
      blocks.push(
        <ol key={`${key}-ol`} className="list-decimal space-y-1 pl-5">
          {orderedItems.map((item, i) => (
            <li key={i}>{renderInline(item, `${key}-ol-${i}`)}</li>
          ))}
        </ol>,
      );
      orderedItems = [];
    }
  };

  rawLines.forEach((line, idx) => {
    const trimmed = line.trim();
    if (trimmed.startsWith("```")) {
      if (inCode) {
        blocks.push(
          <pre
            key={`code-${idx}`}
            className="overflow-x-auto rounded-lg border border-border bg-muted/70 p-3 font-mono text-xs leading-relaxed"
          >
            <code>{codeLines.join("\n")}</code>
          </pre>,
        );
        codeLines = [];
        inCode = false;
      } else {
        flushLists(`pre-${idx}`);
        inCode = true;
      }
      return;
    }
    if (inCode) {
      codeLines.push(line);
      return;
    }
    if (!trimmed) {
      flushLists(`sp-${idx}`);
      return;
    }
    if (trimmed.startsWith("### ")) {
      flushLists(`h3-${idx}`);
      blocks.push(
        <h3 key={`h3-${idx}`} className="pt-1 text-base font-semibold">
          {renderInline(trimmed.slice(4), `h3-${idx}`)}
        </h3>,
      );
    } else if (trimmed.startsWith("## ")) {
      flushLists(`h2-${idx}`);
      blocks.push(
        <h2 key={`h2-${idx}`} className={cn("pt-1 text-lg font-semibold", headingAccent)}>
          {renderInline(trimmed.slice(3), `h2-${idx}`)}
        </h2>,
      );
    } else if (trimmed.startsWith("# ")) {
      flushLists(`h1-${idx}`);
      blocks.push(
        <h1 key={`h1-${idx}`} className={cn("text-xl font-bold tracking-tight", headingAccent)}>
          {renderInline(trimmed.slice(2), `h1-${idx}`)}
        </h1>,
      );
    } else if (trimmed.startsWith("> ")) {
      flushLists(`bq-${idx}`);
      blocks.push(
        <blockquote key={`bq-${idx}`} className={quoteStyle}>
          {renderInline(trimmed.slice(2), `bq-${idx}`)}
        </blockquote>,
      );
    } else if (/^[-*+]\s+/.test(trimmed)) {
      if (orderedItems.length > 0) flushLists(`sw-${idx}`);
      listItems.push(trimmed.replace(/^[-*+]\s+/, ""));
    } else if (/^\d+\.\s+/.test(trimmed)) {
      if (listItems.length > 0) flushLists(`sw-${idx}`);
      orderedItems.push(trimmed.replace(/^\d+\.\s+/, ""));
    } else if (/^---+$/.test(trimmed)) {
      flushLists(`hr-${idx}`);
      blocks.push(<hr key={`hr-${idx}`} className="border-border" />);
    } else {
      flushLists(`p-${idx}`);
      blocks.push(
        <p key={`p-${idx}`} className="text-foreground/90">
          {renderInline(trimmed, `p-${idx}`)}
        </p>,
      );
    }
  });
  flushLists("end");
  if (inCode && codeLines.length > 0) {
    blocks.push(
      <pre
        key="code-end"
        className="overflow-x-auto rounded-lg border border-border bg-muted/70 p-3 font-mono text-xs leading-relaxed"
      >
        <code>{codeLines.join("\n")}</code>
      </pre>,
    );
  }

  return (
    <div className={themeWrapper}>
      {title && <h1 className={cn("text-xl font-bold tracking-tight", headingAccent)}>{title}</h1>}
      {blocks}
    </div>
  );
}
