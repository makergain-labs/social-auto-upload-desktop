"""Pure-stdlib spreadsheet parser (.csv and .xlsx) for batch publish plans."""

from __future__ import annotations

import csv
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from typing import Any

_CELL_REF_RE = re.compile(r"^([A-Za-z]+)(\d+)$")
_NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return max(0, idx - 1)


def _strip_ns(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _format_cell_value(raw: str, cell_type: str | None) -> str:
    if raw is None:
        return ""
    if cell_type in ("s", "inlineStr", "str"):
        return str(raw)
    if cell_type == "b":
        return "true" if str(raw).strip() == "1" else "false"
    text = str(raw).strip()
    if not text:
        return ""
    # Strip trailing ".0" from integer-like numeric cells (e.g. IDs, counts)
    if re.fullmatch(r"-?\d+\.0+", text):
        return text.split(".", 1)[0]
    return text


def _excel_serial_to_iso_hint(serial: float) -> str | None:
    if not (20000 <= serial <= 80000):
        return None
    base = datetime(1899, 12, 30, tzinfo=timezone(timedelta(hours=8)))
    dt = base + timedelta(days=serial)
    if abs(serial - round(serial)) < 1e-6:
        return dt.strftime("%Y-%m-%d")
    return dt.strftime("%Y-%m-%d %H:%M")


def _load_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
    items: list[str] = []
    for si in root.iter():
        if _strip_ns(si.tag) != "si":
            continue
        parts: list[str] = []
        for node in si.iter():
            if _strip_ns(node.tag) == "t" and node.text is not None:
                parts.append(node.text)
        items.append("".join(parts))
    return items


def _find_first_sheet_path(zf: zipfile.ZipFile) -> str:
    names = zf.namelist()
    if "xl/worksheets/sheet1.xml" in names:
        return "xl/worksheets/sheet1.xml"
    candidates = sorted(
        n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)
    )
    if candidates:
        return candidates[0]
    raise ValueError("Excel 文件中未找到工作表（sheet*.xml）")


def _load_date_style_indices(zf: zipfile.ZipFile) -> set[int]:
    """Best-effort detection of cellXfs indices that represent Excel dates."""
    if "xl/styles.xml" not in zf.namelist():
        return set()
    builtin_date_ids = {14, 15, 16, 17, 18, 19, 20, 21, 22, 27, 28, 29, 30, 31, 36, 45, 46, 47, 50, 51, 52, 53, 54, 55, 56, 57, 58}
    try:
        root = ET.fromstring(zf.read("xl/styles.xml"))
    except ET.ParseError:
        return set()
    custom_date_ids: set[int] = set()
    for node in root.iter():
        if _strip_ns(node.tag) == "numFmt":
            nid_raw = node.attrib.get("numFmtId")
            code = (node.attrib.get("formatCode") or "").lower()
            if nid_raw and nid_raw.isdigit():
                cleaned = re.sub(r'"[^"]*"', "", code)
                cleaned = re.sub(r"\[[^\]]*\]", "", cleaned)
                if any(tok in cleaned for tok in ("y", "m", "d", "h", "s")):
                    custom_date_ids.add(int(nid_raw))
    date_xf_indices: set[int] = set()
    for parent in root.iter():
        if _strip_ns(parent.tag) == "cellXfs":
            for xf_idx, xf in enumerate(list(parent)):
                if _strip_ns(xf.tag) != "xf":
                    continue
                nid_raw = xf.attrib.get("numFmtId")
                if nid_raw and nid_raw.isdigit():
                    nid = int(nid_raw)
                    if nid in builtin_date_ids or nid in custom_date_ids:
                        date_xf_indices.add(xf_idx)
            break
    return date_xf_indices


def _parse_xlsx_bytes(content: bytes) -> list[list[str]]:
    try:
        zf = zipfile.ZipFile(io.BytesIO(content))
    except zipfile.BadZipFile as exc:
        raise ValueError("无法解析 Excel 文件（请确认是有效的 .xlsx 格式）") from exc
    with zf:
        shared_strings = _load_shared_strings(zf)
        date_styles = _load_date_style_indices(zf)
        sheet_path = _find_first_sheet_path(zf)
        root = ET.fromstring(zf.read(sheet_path))
        matrix: list[list[str]] = []
        for row_el in root.iter():
            if _strip_ns(row_el.tag) != "row":
                continue
            row_map: dict[int, str] = {}
            max_col = -1
            fallback_col = 0
            for cell_el in list(row_el):
                if _strip_ns(cell_el.tag) != "c":
                    continue
                ref = cell_el.attrib.get("r", "")
                match = _CELL_REF_RE.match(ref)
                col_idx = _col_letters_to_index(match.group(1)) if match else fallback_col
                fallback_col = col_idx + 1
                cell_type = cell_el.attrib.get("t")
                style_raw = cell_el.attrib.get("s")
                style_idx = int(style_raw) if style_raw and style_raw.isdigit() else None

                raw_val = ""
                if cell_type == "inlineStr":
                    parts: list[str] = []
                    for sub in cell_el.iter():
                        if _strip_ns(sub.tag) == "t" and sub.text is not None:
                            parts.append(sub.text)
                    raw_val = "".join(parts)
                else:
                    v_el = next((sub for sub in list(cell_el) if _strip_ns(sub.tag) == "v"), None)
                    if v_el is not None and v_el.text is not None:
                        if cell_type == "s" and v_el.text.strip().isdigit():
                            s_idx = int(v_el.text.strip())
                            raw_val = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else ""
                        else:
                            raw_val = v_el.text

                val: str
                if (
                    cell_type in (None, "n")
                    and style_idx is not None
                    and style_idx in date_styles
                    and raw_val.strip()
                ):
                    try:
                        converted = _excel_serial_to_iso_hint(float(raw_val.strip()))
                        val = converted if converted is not None else _format_cell_value(raw_val, cell_type)
                    except ValueError:
                        val = _format_cell_value(raw_val, cell_type)
                else:
                    val = _format_cell_value(raw_val, cell_type)

                if col_idx > max_col:
                    max_col = col_idx
                row_map[col_idx] = val

            if max_col < 0:
                continue
            row_vals = [row_map.get(i, "") for i in range(max_col + 1)]
            if any(v.strip() for v in row_vals):
                matrix.append(row_vals)
        return matrix


def _parse_csv_bytes(content: bytes) -> list[list[str]]:
    text: str | None = None
    for encoding in ("utf-8-sig", "utf-8", "gb18030", "gbk"):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise ValueError("无法识别 CSV 文件编码，请使用 UTF-8 或 GBK 保存")
    reader = csv.reader(io.StringIO(text))
    return [row for row in reader if any(cell.strip() for cell in row)]


def parse_spreadsheet_bytes(filename: str, content: bytes) -> dict[str, Any]:
    """Parse an uploaded .csv or .xlsx file into headers, rows, and normalized CSV text."""
    clean_name = (filename or "plan.csv").strip()
    lower = clean_name.lower()
    if lower.endswith(".xlsx"):
        matrix = _parse_xlsx_bytes(content)
    elif lower.endswith(".csv"):
        matrix = _parse_csv_bytes(content)
    else:
        raise ValueError("仅支持上传 .xlsx 或 .csv 格式的表格文件")

    if not matrix:
        raise ValueError("表格内容为空")

    headers = [cell.strip() for cell in matrix[0]]
    width = len(headers)
    rows: list[list[str]] = []
    for raw_row in matrix[1:]:
        padded = list(raw_row[:width]) + [""] * max(0, width - len(raw_row))
        rows.append([str(c) for c in padded])

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n")
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)

    return {
        "filename": clean_name,
        "headers": headers,
        "rows": rows,
        "row_count": len(rows),
        "csv_text": buf.getvalue().rstrip("\n"),
    }
