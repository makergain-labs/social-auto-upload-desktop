"""共用文章输入及 Markdown 主题渲染；内置纯 Python 降级，无需系统安装 Node.js。"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from html import escape
from pathlib import Path

from utils.article_content import ArticleDocument


def _windows_no_window_kwargs() -> dict[str, int]:
    """Suppress console window flashes for background Node/npm calls on Windows."""
    if os.name == "nt":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {}


ARTICLE_THEMES = {
    "plain": "原生：仅转换正文结构，不添加主题样式",
    "default": "经典：居中标题与强调色",
    "grace": "优雅：圆角引用与柔和装饰",
    "simple": "简洁：清晰留白与轻量装饰",
    "modern": "现代：暖色、圆角与宽松行距",
    "editorial": "杂志：极简报刊衬线与克制深红强调（共建者专属）",
    "finance": "研报：财经专业排版与深蓝数据感（共建者专属）",
    "jade": "青豆：翡翠清透科技风（共建者专属）",
}
_BAOYU_SUPPORTED_THEMES = frozenset({"plain", "default", "grace", "simple", "modern"})
ARTICLE_MARKDOWN_EXTENSIONS = {".md", ".markdown"}
ARTICLE_HTML_EXTENSIONS = {".html", ".htm"}
ARTICLE_RENDERER_DIR = Path(__file__).with_name("article_renderer")

_THEME_STYLES: dict[str, dict[str, str]] = {
    "plain": {"wrap": "", "h": "", "p": "", "bq": "", "pre": "", "code": "", "li": "", "img": ""},
    "default": {
        "wrap": "font-family:-apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif;line-height:1.75;color:#222;",
        "h": "font-weight:700;margin:1.2em 0 0.6em;color:#111;",
        "p": "margin:0.8em 0;",
        "bq": "border-left:4px solid #3b82f6;padding:0.4em 0.9em;margin:0.9em 0;color:#475569;background:#f8fafc;",
        "pre": "background:#f1f5f9;padding:0.85em 1em;border-radius:6px;overflow-x:auto;",
        "code": "background:#f1f5f9;padding:0.15em 0.35em;border-radius:4px;font-size:0.9em;",
        "li": "margin:0.3em 0;",
        "img": "max-width:100%;height:auto;border-radius:4px;",
    },
    "grace": {
        "wrap": "font-family:-apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif;line-height:1.85;color:#2c2c2c;",
        "h": "font-weight:600;margin:1.3em 0 0.6em;color:#3730a3;",
        "p": "margin:0.85em 0;",
        "bq": "border-left:3px solid #6366f1;padding:0.6em 1em;margin:1em 0;color:#4338ca;background:#eef2ff;border-radius:6px;",
        "pre": "background:#f8fafc;padding:0.9em 1em;border-radius:8px;overflow-x:auto;",
        "code": "background:#eef2ff;padding:0.15em 0.35em;border-radius:4px;font-size:0.9em;",
        "li": "margin:0.35em 0;",
        "img": "max-width:100%;height:auto;border-radius:8px;",
    },
    "simple": {
        "wrap": "font-family:-apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif;line-height:1.7;color:#1f2937;",
        "h": "font-weight:600;margin:1.1em 0 0.5em;color:#111827;",
        "p": "margin:0.75em 0;",
        "bq": "border-left:3px solid #9ca3af;padding:0.3em 0.85em;margin:0.8em 0;color:#4b5563;",
        "pre": "background:#f9fafb;padding:0.8em 1em;border-radius:4px;overflow-x:auto;",
        "code": "background:#f3f4f6;padding:0.1em 0.3em;border-radius:3px;font-size:0.9em;",
        "li": "margin:0.25em 0;",
        "img": "max-width:100%;height:auto;",
    },
    "modern": {
        "wrap": "font-family:-apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif;line-height:1.85;color:#1c1917;",
        "h": "font-weight:700;margin:1.3em 0 0.6em;color:#b45309;",
        "p": "margin:0.9em 0;",
        "bq": "border-left:4px solid #f59e0b;padding:0.6em 1em;margin:1em 0;color:#78350f;background:#fffbeb;border-radius:8px;",
        "pre": "background:#fafaf9;padding:0.9em 1em;border-radius:8px;overflow-x:auto;",
        "code": "background:#fef3c7;padding:0.15em 0.35em;border-radius:4px;font-size:0.9em;",
        "li": "margin:0.35em 0;",
        "img": "max-width:100%;height:auto;border-radius:8px;",
    },
    "editorial": {
        "wrap": "font-family:Georgia,'Noto Serif SC','Songti SC',serif;line-height:1.95;color:#1f2428;letter-spacing:0.015em;",
        "h": "font-weight:700;margin:1.5em 0 0.65em;padding-bottom:0.35em;border-bottom:1px solid #d1d5db;color:#7f1d1d;",
        "p": "margin:0.95em 0;",
        "bq": "border-left:3px solid #991b1b;padding:0.65em 1.1em;margin:1.1em 0;color:#4b5563;background:#fef2f2;font-style:italic;",
        "pre": "background:#f8fafc;border:1px solid #e5e7eb;padding:0.9em 1em;border-radius:4px;overflow-x:auto;",
        "code": "background:#fee2e2;color:#7f1d1d;padding:0.12em 0.35em;border-radius:3px;font-size:0.88em;",
        "li": "margin:0.4em 0;",
        "img": "max-width:100%;height:auto;border-radius:2px;",
    },
    "finance": {
        "wrap": "font-family:-apple-system,BlinkMacSystemFont,'PingFang SC','SF Pro Text',sans-serif;line-height:1.78;color:#0f172a;font-variant-numeric:tabular-nums;",
        "h": "font-weight:700;margin:1.35em 0 0.6em;padding-left:0.65em;border-left:4px solid #1e3a8a;color:#1e3a8a;",
        "p": "margin:0.85em 0;",
        "bq": "border-left:3px solid #334155;padding:0.6em 1em;margin:1em 0;color:#1e293b;background:#f1f5f9;border-radius:4px;",
        "pre": "background:#f8fafc;border:1px solid #cbd5e1;padding:0.9em 1em;border-radius:6px;overflow-x:auto;",
        "code": "background:#dbeafe;color:#1e3a8a;padding:0.14em 0.35em;border-radius:3px;font-size:0.88em;",
        "li": "margin:0.35em 0;",
        "img": "max-width:100%;height:auto;border:1px solid #e2e8f0;border-radius:6px;",
    },
    "jade": {
        "wrap": "font-family:-apple-system,BlinkMacSystemFont,'PingFang SC',sans-serif;line-height:1.85;color:#111827;",
        "h": "font-weight:700;margin:1.35em 0 0.6em;padding-left:0.65em;border-left:4px solid #059669;color:#065f46;",
        "p": "margin:0.9em 0;",
        "bq": "border-left:3px solid #10b981;padding:0.6em 1em;margin:1em 0;color:#065f46;background:#ecfdf5;border-radius:8px;",
        "pre": "background:#f0fdf4;border:1px solid #bbf7d0;padding:0.9em 1em;border-radius:8px;overflow-x:auto;",
        "code": "background:#d1fae5;color:#065f46;padding:0.15em 0.35em;border-radius:4px;font-size:0.88em;",
        "li": "margin:0.35em 0;",
        "img": "max-width:100%;height:auto;border-radius:8px;",
    },
}

_INLINE_TOKEN_RE = re.compile(
    r"(!\[(?P<img_alt>[^\]]*)\]\((?P<img_src>[^)\s]+)(?:\s+[\"'][^\"']*[\"'])?\))"
    r"|(\[(?P<link_text>[^\]]+)\]\((?P<link_url>[^)\s]+)\))"
    r"|(`(?P<code>[^`]+)`)"
    r"|(\*\*(?P<bold>[^*]+)\*\*)"
    r"|(\*(?P<italic>[^*\n]+)\*)"
)


def _style_attr(css: str) -> str:
    return f' style="{css}"' if css else ""


def _find_node_binary() -> str | None:
    """Locate Node.js from PATH or fallback to patchright's bundled driver/node."""
    found = shutil.which("node")
    if found:
        return found
    try:
        import patchright

        driver_dir = Path(patchright.__file__).resolve().parent / "driver"
        candidate = driver_dir / ("node.exe" if os.name == "nt" else "node")
        if candidate.is_file():
            return str(candidate)
    except Exception:
        pass
    return None


def _extract_frontmatter(source: str) -> tuple[str, dict[str, str]]:
    text = source.replace("\r\n", "\n").replace("\r", "\n")
    metadata: dict[str, str] = {}
    if not text.startswith("---\n"):
        return text, metadata
    end_idx = text.find("\n---", 4)
    if end_idx == -1:
        return text, metadata
    after = end_idx + 4
    if after < len(text) and text[after] != "\n":
        return text, metadata
    fm_block = text[4:end_idx]
    for line in fm_block.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            metadata[k.strip()] = v.strip().strip('"').strip("'")
    return text[after:].lstrip("\n"), metadata


def _render_inline(text: str, styles: dict[str, str]) -> str:
    parts: list[str] = []
    pos = 0
    for match in _INLINE_TOKEN_RE.finditer(text):
        if match.start() > pos:
            parts.append(escape(text[pos : match.start()]))
        if match.group("img_src") is not None:
            alt = escape(match.group("img_alt") or "", quote=True)
            src = escape(match.group("img_src").strip(), quote=True)
            parts.append(f'<img src="{src}" alt="{alt}"{_style_attr(styles["img"])}>')
        elif match.group("link_url") is not None:
            label = escape(match.group("link_text") or "")
            url = escape(match.group("link_url").strip(), quote=True)
            parts.append(f'<a href="{url}">{label}</a>')
        elif match.group("code") is not None:
            parts.append(f'<code{_style_attr(styles["code"])}>{escape(match.group("code"))}</code>')
        elif match.group("bold") is not None:
            parts.append(f"<strong>{escape(match.group('bold'))}</strong>")
        elif match.group("italic") is not None:
            parts.append(f"<em>{escape(match.group('italic'))}</em>")
        pos = match.end()
    if pos < len(text):
        parts.append(escape(text[pos:]))
    return "".join(parts)


def _render_markdown_python(source: str, theme: str = "default") -> tuple[str, dict[str, str]]:
    """Zero-Node pure-Python Markdown renderer preserving relative/local image paths."""
    body, metadata = _extract_frontmatter(source)
    styles = _THEME_STYLES.get(theme, _THEME_STYLES["default"])
    lines = body.split("\n")
    out: list[str] = []
    in_code = False
    code_buf: list[str] = []
    list_kind: str | None = None
    para_buf: list[str] = []

    def flush_para() -> None:
        if para_buf:
            joined = " ".join(p.strip() for p in para_buf if p.strip())
            if joined:
                out.append(f"<p{_style_attr(styles['p'])}>{_render_inline(joined, styles)}</p>")
            para_buf.clear()

    def close_list() -> None:
        nonlocal list_kind
        if list_kind is not None:
            out.append(f"</{list_kind}>")
            list_kind = None

    for raw in lines:
        if raw.strip().startswith("```"):
            flush_para()
            close_list()
            if in_code:
                out.append(f"<pre{_style_attr(styles['pre'])}><code>{escape(chr(10).join(code_buf))}</code></pre>")
                code_buf.clear()
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            code_buf.append(raw)
            continue

        stripped = raw.strip()
        if not stripped:
            flush_para()
            close_list()
            continue

        heading_match = re.match(r"^(#{1,6})\s+(.+)$", stripped)
        if heading_match:
            flush_para()
            close_list()
            level = len(heading_match.group(1))
            htext = heading_match.group(2).strip()
            if level == 1 and "title" not in metadata:
                metadata["title"] = htext
            out.append(f"<h{level}{_style_attr(styles['h'])}>{_render_inline(htext, styles)}</h{level}>")
            continue

        if re.match(r"^[-*_]{3,}$", stripped):
            flush_para()
            close_list()
            out.append("<hr>")
            continue

        if stripped.startswith(">"):
            flush_para()
            close_list()
            qtext = stripped[1:].strip()
            out.append(f"<blockquote{_style_attr(styles['bq'])}>{_render_inline(qtext, styles)}</blockquote>")
            continue

        ul_match = re.match(r"^[-*+]\s+(.+)$", stripped)
        if ul_match:
            flush_para()
            if list_kind != "ul":
                close_list()
                out.append("<ul>")
                list_kind = "ul"
            out.append(f"<li{_style_attr(styles['li'])}>{_render_inline(ul_match.group(1), styles)}</li>")
            continue

        ol_match = re.match(r"^\d+[.)]\s+(.+)$", stripped)
        if ol_match:
            flush_para()
            if list_kind != "ol":
                close_list()
                out.append("<ol>")
                list_kind = "ol"
            out.append(f"<li{_style_attr(styles['li'])}>{_render_inline(ol_match.group(1), styles)}</li>")
            continue

        close_list()
        para_buf.append(stripped)

    if in_code and code_buf:
        out.append(f"<pre{_style_attr(styles['pre'])}><code>{escape(chr(10).join(code_buf))}</code></pre>")
    flush_para()
    close_list()

    inner = "\n".join(out)
    html = f'<div{_style_attr(styles["wrap"])}>{inner}</div>' if styles["wrap"] else inner
    return html, metadata


def load_article(content_file: str | Path, theme: str | None = None) -> ArticleDocument:
    """从原稿所在目录解析资源；优先使用 Node 主题渲染，缺失时自动降级内置纯 Python 渲染。"""
    path = Path(content_file).expanduser().resolve()
    source = path.read_text(encoding="utf-8-sig")
    suffix = path.suffix.lower()
    metadata: dict = {}
    if suffix in ARTICLE_MARKDOWN_EXTENSIONS:
        theme = theme or "default"
        if theme not in ARTICLE_THEMES:
            raise ValueError(f"主题必须为: {', '.join(ARTICLE_THEMES)}")
        node = _find_node_binary()
        if (
            theme in _BAOYU_SUPPORTED_THEMES
            and node
            and (ARTICLE_RENDERER_DIR / "node_modules/baoyu-md").is_dir()
        ):
            completed = subprocess.run(
                [node, str(ARTICLE_RENDERER_DIR / "render.mjs")],
                input=json.dumps({"content": source, "theme": theme}, ensure_ascii=False),
                capture_output=True, text=True, encoding="utf-8", timeout=60,
                **_windows_no_window_kwargs(),
            )
            if completed.returncode:
                raise RuntimeError(f"Markdown 渲染失败: {completed.stderr.strip()}")
            payload = json.loads(completed.stdout)
            source, metadata = payload["html"], payload["metadata"]
        else:
            source, metadata = _render_markdown_python(source, theme)
    elif suffix in ARTICLE_HTML_EXTENSIONS | {".txt"}:
        if theme is not None:
            raise ValueError("--theme 仅适用于 Markdown；HTML 和 TXT 不重新套用主题")
        if suffix == ".txt":
            source = "".join(f"<p>{escape(line) if line else '<br>'}</p>" for line in source.splitlines())
    else:
        raise ValueError("正文文件支持 .html/.htm、.md/.markdown，以及兼容的 .txt")
    document = ArticleDocument(source, path.parent)
    document.source_format = "markdown" if suffix in ARTICLE_MARKDOWN_EXTENSIONS else ("text" if suffix == ".txt" else "html")
    document.theme = theme
    document.metadata = metadata
    return document


def render_article_file(content_file: str | Path, output: str | Path,
                        theme: str | None = None, overwrite: bool = False) -> dict:
    """保存可独立预览的 HTML；输出路径改变时仍能找到原稿中的本地图片。"""
    source = Path(content_file).expanduser().resolve()
    target = Path(output).expanduser().resolve()
    if target == source:
        raise ValueError("输出文件不能覆盖输入原稿")
    if target.suffix.lower() not in ARTICLE_HTML_EXTENSIONS:
        raise ValueError("--output 必须为 .html 或 .htm 文件")
    if target.exists() and not overwrite:
        raise FileExistsError(f"输出文件已存在；使用 --overwrite 明确覆盖: {target}")
    document = load_article(source, theme)
    title = escape(document.metadata.get("title", source.stem))
    html = ('<!doctype html><html><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width, initial-scale=1">'
            f'<title>{title}</title></head><body>{document.content_html}</body></html>')
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(html, encoding="utf-8")
    return {"output": str(target), "format": document.source_format,
            "theme": document.theme, "image_count": len(document.images)}


def setup_article_renderer() -> None:
    """按锁文件安装可选的高级渲染依赖；缺失时会自动使用内置纯 Python 渲染器。"""
    node = _find_node_binary()
    npm = shutil.which("npm.cmd" if os.name == "nt" else "npm")
    if not node or not npm:
        raise RuntimeError("请先安装 Node.js 22+（含 npm），再执行 sau article setup；平时已内置纯 Python 渲染器可直接使用")
    version = subprocess.check_output(
        [node, "--version"], text=True, **_windows_no_window_kwargs()
    ).strip()
    if int(version.lstrip("v").split(".")[0]) < 22:
        raise RuntimeError(f"高级文章渲染需要 Node.js 22+，当前为 {version}")
    subprocess.run([npm, "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
                   cwd=ARTICLE_RENDERER_DIR, check=True, timeout=180,
                   **_windows_no_window_kwargs())
