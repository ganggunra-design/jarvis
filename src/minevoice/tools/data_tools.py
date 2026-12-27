"""Specialized Data Analysis, Finance & Accounting tools: CSV/JSON profiler, read-only SQLite, multi-sheet formula XLSX, Jalali calendar."""

from __future__ import annotations

import csv
import datetime as dt
import io
import json
import re
import sqlite3
import statistics
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

from minevoice.safety import request_confirmation
from minevoice.tools.files import classify_file_operation, resolve_user_path
from minevoice.tools.registry import ToolResult, tool

_PERSIAN_DIGITS = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
_PERSIAN_WEEKDAYS = ("دوشنبه", "سه‌شنبه", "چهارشنبه", "پنج‌شنبه", "جمعه", "شنبه", "یک‌شنبه")
_JALALI_MONTHS = (
    "فروردین",
    "اردیبهشت",
    "خرداد",
    "تیر",
    "مرداد",
    "شهریور",
    "مهر",
    "آبان",
    "آذر",
    "دی",
    "بهمن",
    "اسفند",
)

_FORBIDDEN_SQL_RE = re.compile(
    r"\b(insert|update|delete|drop|alter|create|replace|attach|detach|vacuum|reindex|truncate)\b",
    re.I,
)


def _read_text_auto_encoding(path: Path) -> str:
    raw = path.read_bytes()
    for enc in ("utf-8-sig", "utf-8", "cp1256", "latin-1"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")


def _try_float(val: Any) -> float | None:
    if isinstance(val, bool) or val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    text = str(val).strip().translate(_PERSIAN_DIGITS).replace(",", "")
    if not text:
        return None
    try:
        return float(text)
    except ValueError:
        return None


def _coerce_excel_input(val: Any) -> Any:
    """Preserve formulas, ints, floats, booleans cleanly for Excel writes."""
    if val is None or isinstance(val, (bool, int, float)):
        return val
    s = str(val)
    if s.startswith("=") and len(s) > 1:
        return s
    return s


def _load_tabular_rows(path: Path) -> tuple[list[str], list[dict[str, Any]]]:
    ext = path.suffix.lower()
    raw_text = _read_text_auto_encoding(path)
    if ext in (".json", ".jsonl", ".ndjson"):
        if ext == ".json":
            parsed = json.loads(raw_text)
            if isinstance(parsed, dict):
                for val in parsed.values():
                    if isinstance(val, list) and (not val or isinstance(val[0], dict)):
                        parsed = val
                        break
                else:
                    parsed = [parsed]
            if not isinstance(parsed, list):
                raise ValueError("فایل JSON باید آرایه‌ای از رکوردها باشد.")
            rows = [r if isinstance(r, dict) else {"value": r} for r in parsed]
        else:
            rows = []
            for line in raw_text.splitlines():
                line = line.strip()
                if not line:
                    continue
                obj = json.loads(line)
                rows.append(obj if isinstance(obj, dict) else {"value": obj})
        cols: list[str] = []
        seen: set[str] = set()
        for r in rows[:200]:
            for k in r:
                ks = str(k)
                if ks not in seen:
                    seen.add(ks)
                    cols.append(ks)
        return cols, rows

    delimiter = "\t" if ext == ".tsv" else ","
    sample = raw_text[:4096]
    if ext not in (".tsv",) and ";" in sample and "," not in sample:
        delimiter = ";"
    reader = csv.DictReader(io.StringIO(raw_text), delimiter=delimiter)
    cols = [str(c) for c in (reader.fieldnames or [])]
    rows = [dict(r) for r in reader]
    return cols, rows


@tool(
    name="analyze_csv_or_json",
    description_fa="تحلیل آماری و مالی فایل‌های CSV، TSV یا JSON (تعداد ردیف، میانگین، میانه، بیشینه، کمینه، مجموع و گروه‌بندی)",
    description_en="Profile and aggregate CSV/TSV/JSON/JSONL datasets with numeric statistics and optional group-by sums/means.",
    risk="read",
    tags=("data", "finance"),
)
def analyze_csv_or_json(
    path: str,
    group_by: str = "",
    value_col: str = "",
    max_groups: int = 20,
) -> ToolResult:
    """Compute column profiles, summary statistics, and optional group-by aggregations."""
    target = resolve_user_path(path)
    if not target.exists() or not target.is_file():
        return ToolResult(ok=False, output="", error=f"فایل داده پیدا نشد: {target}")
    if target.stat().st_size > 25 * 1024 * 1024:
        return ToolResult(ok=False, output="", error="حجم فایل بیش از ۲۵ مگابایت است.")

    try:
        cols, rows = _load_tabular_rows(target)
    except Exception as exc:
        return ToolResult(ok=False, output="", error=f"خطا در خواندن فایل داده: {exc}")

    if not cols or not rows:
        return ToolResult(ok=True, output="فایل خالی است یا ستون معتبری ندارد.", data={"rows": 0})

    profiles: dict[str, dict[str, Any]] = {}
    lines: list[str] = [
        f"فایل: {target.name} | تعداد ردیف: {len(rows)} | ستون‌ها ({len(cols)}): {', '.join(cols)}"
    ]
    for col in cols[:30]:
        nums: list[float] = []
        nulls = 0
        for row in rows:
            val = row.get(col)
            if val is None or str(val).strip() == "":
                nulls += 1
                continue
            fval = _try_float(val)
            if fval is not None:
                nums.append(fval)
        non_null = len(rows) - nulls
        if nums and len(nums) >= max(1, int(non_null * 0.7)):
            stats_entry = {
                "type": "number",
                "nulls": nulls,
                "min": round(min(nums), 4),
                "max": round(max(nums), 4),
                "mean": round(statistics.mean(nums), 4),
                "median": round(statistics.median(nums), 4),
                "sum": round(sum(nums), 4),
            }
            lines.append(
                f"- {col} [عددی]: مجموع={stats_entry['sum']:g} | میانگین={stats_entry['mean']:g} "
                f"| میانه={stats_entry['median']:g} | بازه=[{stats_entry['min']:g}, {stats_entry['max']:g}] | تهی={nulls}"
            )
        else:
            unique_sample = len(
                {str(r.get(col, "")).strip() for r in rows[:2000] if str(r.get(col, "")).strip()}
            )
            stats_entry = {"type": "text", "nulls": nulls, "unique_sample": unique_sample}
            lines.append(f"- {col} [متنی]: مقادیر یکتا≈{unique_sample} | تهی={nulls}")
        profiles[col] = stats_entry

    groups_data: list[dict[str, Any]] = []
    gb_col = group_by.strip()
    val_col = value_col.strip()
    if gb_col:
        if gb_col not in cols:
            return ToolResult(ok=False, output="", error=f"ستون گروه‌بندی «{gb_col}» در فایل نیست.")
        buckets: dict[str, list[float]] = {}
        counts: dict[str, int] = {}
        for row in rows:
            key = str(row.get(gb_col) or "(خالی)").strip() or "(خالی)"
            counts[key] = counts.get(key, 0) + 1
            if val_col:
                num = _try_float(row.get(val_col))
                if num is not None:
                    buckets.setdefault(key, []).append(num)
        sorted_keys = sorted(
            counts.keys(),
            key=lambda k: sum(buckets.get(k, [])) if val_col else counts[k],
            reverse=True,
        )[: max(1, min(100, int(max_groups)))]
        lines.append(f"\nگروه‌بندی بر اساس «{gb_col}»:")
        for key in sorted_keys:
            vals = buckets.get(key, [])
            if val_col and vals:
                total = round(sum(vals), 4)
                avg = round(statistics.mean(vals), 4)
                groups_data.append({"group": key, "count": counts[key], "sum": total, "mean": avg})
                lines.append(
                    f"  • {key}: تعداد={counts[key]} | مجموع {val_col}={total:g} | میانگین={avg:g}"
                )
            else:
                groups_data.append({"group": key, "count": counts[key]})
                lines.append(f"  • {key}: تعداد={counts[key]}")

    return ToolResult(
        ok=True,
        output="\n".join(lines),
        data={"row_count": len(rows), "columns": cols, "profiles": profiles, "groups": groups_data},
    )


@tool(
    name="query_sqlite_readonly",
    description_fa="اجرای پرس‌وجوی فقط-خواندنی SQL (SELECT/WITH/PRAGMA) روی پایگاه داده‌ی SQLite بدون تغییر داده",
    description_en="Execute a strict read-only SQLite query (SELECT, WITH, or read-only PRAGMA).",
    risk="read",
    tags=("data", "database"),
)
def query_sqlite_readonly(db_path: str, sql: str, max_rows: int = 50) -> ToolResult:
    """Query a local SQLite database safely in read-only URI mode."""
    target = resolve_user_path(db_path)
    if not target.exists() or not target.is_file():
        return ToolResult(ok=False, output="", error=f"فایل پایگاه داده پیدا نشد: {target}")

    cleaned_sql = sql.strip()
    if not cleaned_sql:
        return ToolResult(ok=False, output="", error="عبارت SQL خالی است.")
    no_trail = cleaned_sql.rstrip("; \t\r\n")
    if ";" in no_trail:
        return ToolResult(ok=False, output="", error="اجرای چند دستور SQL هم‌زمان مجاز نیست.")
    lowered = no_trail.lstrip().lower()
    if not lowered.startswith(("select ", "select\n", "with ", "with\n", "pragma ")):
        return ToolResult(
            ok=False,
            output="",
            error="فقط پرس‌وجوهای فقط-خواندنی SELECT، WITH یا PRAGMA مجاز هستند.",
        )
    if lowered.startswith("pragma ") and "=" in lowered:
        return ToolResult(ok=False, output="", error="تغییر تنظیمات با PRAGMA مجاز نیست.")
    if _FORBIDDEN_SQL_RE.search(no_trail):
        return ToolResult(
            ok=False,
            output="",
            error="کلمات کلیدی تغییردهنده در حالت فقط-خواندنی مجاز نیستند.",
        )

    cap = max(1, min(500, int(max_rows)))
    uri = target.as_uri() + "?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=5.0)
        try:
            conn.execute("PRAGMA query_only = ON;")
            cur = conn.execute(no_trail)
            cols = [desc[0] for desc in (cur.description or [])]
            fetched = cur.fetchmany(cap)
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return ToolResult(ok=False, output="", error=f"خطای SQLite: {exc}")

    rows_list = [list(r) for r in fetched]
    if not cols:
        return ToolResult(
            ok=True, output="پرس‌وجو بدون ستون خروجی اجرا شد.", data={"columns": [], "rows": []}
        )

    header = " | ".join(str(c) for c in cols)
    sep = " | ".join("---" for _ in cols)
    body = [" | ".join(str(v if v is not None else "") for v in r) for r in rows_list]
    table_md = "\n".join([header, sep, *body]) if body else f"{header}\n(بدون ردیف)"
    return ToolResult(
        ok=True,
        output=table_md,
        data={"columns": cols, "rows": rows_list, "row_count": len(rows_list)},
    )


def _col_idx_to_letters(idx: int) -> str:
    """Convert 0-based column index to Excel column letters (0->A, 25->Z, 26->AA)."""
    out = []
    n = idx + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        out.append(chr(65 + rem))
    return "".join(reversed(out))


def _col_letters_to_idx(ref: str) -> int:
    col_str = "".join(ch for ch in ref if ch.isalpha()).upper()
    idx = 0
    for ch in col_str:
        idx = idx * 26 + (ord(ch) - 64)
    return max(0, idx - 1)


def _parse_cell_ref(ref: str) -> tuple[int, int]:
    """Convert 'B5' -> (row_idx_0=4, col_idx_0=1)."""
    m = re.match(r"^\$?([A-Za-z]{1,3})\$?(\d+)$", ref.strip())
    if not m:
        raise ValueError(f"نشانی سلول اکسل نامعتبر است: {ref}")
    col_idx = _col_letters_to_idx(m.group(1))
    row_idx = max(0, int(m.group(2)) - 1)
    return row_idx, col_idx


def _parse_cell_range(range_str: str) -> tuple[int, int, int, int]:
    """Parse 'A1:D20' into 0-based (r1, c1, r2, c2)."""
    parts = [p.strip() for p in range_str.split(":")]
    if len(parts) == 1:
        r1, c1 = _parse_cell_ref(parts[0])
        return r1, c1, r1, c1
    if len(parts) == 2:
        r1, c1 = _parse_cell_ref(parts[0])
        r2, c2 = _parse_cell_ref(parts[1])
        return min(r1, r2), min(c1, c2), max(r1, r2), max(c1, c2)
    raise ValueError(f"محدوده‌ی سلول نامعتبر است: {range_str}")


def _build_worksheet_xml(
    rows: list[list[Any]],
    *,
    rtl: bool = True,
    freeze_header: bool = True,
    style_header: bool = True,
) -> str:
    col_widths: dict[int, int] = {}
    sheet_rows_xml: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        cells_xml: list[str] = []
        is_header_row = style_header and r_idx == 1 and len(rows) > 0
        for c_idx, raw_val in enumerate(row):
            val = _coerce_excel_input(raw_val)
            coord = f"{_col_idx_to_letters(c_idx)}{r_idx}"
            if val is None or val == "":
                continue
            text_len = min(46, len(str(val)))
            col_widths[c_idx] = max(col_widths.get(c_idx, 10), text_len + 4)
            style_attr = (
                ' s="1"'
                if is_header_row
                else ' s="2"'
                if isinstance(val, (int, float)) and not isinstance(val, bool)
                else ""
            )
            if isinstance(val, bool):
                cells_xml.append(f'<c r="{coord}"{style_attr} t="b"><v>{1 if val else 0}</v></c>')
            elif isinstance(val, (int, float)):
                cells_xml.append(f'<c r="{coord}"{style_attr}><v>{val}</v></c>')
            elif isinstance(val, str) and val.startswith("=") and len(val) > 1:
                formula = xml_escape(val[1:])
                formula_style = ' s="1"' if is_header_row else ' s="2"'
                cells_xml.append(f'<c r="{coord}"{formula_style}><f>{formula}</f></c>')
            else:
                escaped = xml_escape(str(val))
                cells_xml.append(
                    f'<c r="{coord}"{style_attr} t="inlineStr"><is><t>{escaped}</t></is></c>'
                )
        sheet_rows_xml.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

    cols_xml = ""
    if col_widths:
        col_items = [
            f'<col min="{idx + 1}" max="{idx + 1}" width="{min(50, w)}" customWidth="1"/>'
            for idx, w in sorted(col_widths.items())
        ]
        cols_xml = f"<cols>{''.join(col_items)}</cols>"

    rtl_attr = ' rightToLeft="1"' if rtl else ""
    pane_xml = (
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        if (freeze_header and len(rows) > 1)
        else ""
    )
    views_xml = (
        f'<sheetViews><sheetView workbookViewId="0"{rtl_attr}>{pane_xml}</sheetView></sheetViews>'
    )
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        f"{views_xml}"
        f"{cols_xml}"
        f"<sheetData>{''.join(sheet_rows_xml)}</sheetData>"
        "</worksheet>"
    )


def write_xlsx_workbook(
    out_path: Path,
    sheets: dict[str, list[list[Any]]],
    *,
    rtl: bool = True,
    freeze_header: bool = True,
    style_header: bool = True,
) -> None:
    """Write a styled, RTL-aware, multi-sheet, formula-capable pure-Python OOXML .xlsx file."""
    cleaned_sheets: list[tuple[str, list[list[Any]]]] = []
    used_names: set[str] = set()
    for raw_name, sheet_rows in sheets.items():
        base = re.sub(r"[\\/*?:\[\]]", "_", str(raw_name).strip() or "Sheet")[:28]
        cand = base
        suffix = 2
        while cand.lower() in used_names:
            cand = f"{base[:25]}_{suffix}"
            suffix += 1
        used_names.add(cand.lower())
        cleaned_sheets.append((cand, sheet_rows))
    if not cleaned_sheets:
        cleaned_sheets.append(("Sheet1", []))

    overrides: list[str] = [
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>',
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>',
    ]
    wb_sheet_tags: list[str] = []
    wb_rels: list[str] = []
    sheet_files: list[tuple[str, str]] = []

    for i, (name, rows) in enumerate(cleaned_sheets, start=1):
        overrides.append(
            f'<Override PartName="/xl/worksheets/sheet{i}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        )
        wb_sheet_tags.append(f'<sheet name="{xml_escape(name)}" sheetId="{i}" r:id="rId{i}"/>')
        wb_rels.append(
            f'<Relationship Id="rId{i}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{i}.xml"/>'
        )
        sheet_files.append(
            (
                f"xl/worksheets/sheet{i}.xml",
                _build_worksheet_xml(
                    rows,
                    rtl=rtl,
                    freeze_header=freeze_header,
                    style_header=style_header,
                ),
            )
        )

    styles_rid = f"rId{len(cleaned_sheets) + 1}"
    wb_rels.append(
        f'<Relationship Id="{styles_rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
    )

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        f"{''.join(overrides)}"
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        "</Relationships>"
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f"<sheets>{''.join(wb_sheet_tags)}</sheets>"
        "</workbook>"
    )
    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f"{''.join(wb_rels)}"
        "</Relationships>"
    )
    # xf 0 = normal, xf 1 = header (bold + soft blue fill + thin border), xf 2 = grouped numeric (#,##0.##)
    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Tahoma"/></font>'
        '<font><b/><sz val="11"/><color rgb="FF0F172A"/><name val="Tahoma"/></font>'
        "</fonts>"
        '<fills count="3">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFE0F2FE"/><bgColor indexed="64"/></patternFill></fill>'
        "</fills>"
        '<borders count="2">'
        "<border><left/><right/><top/><bottom/><diagonal/></border>"
        '<border><left style="thin"><color rgb="FFCBD5E1"/></left><right style="thin"><color rgb="FFCBD5E1"/></right>'
        '<top style="thin"><color rgb="FFCBD5E1"/></top><bottom style="medium"><color rgb="FF0284C7"/></bottom><diagonal/></border>'
        "</borders>"
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="3">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1"/>'
        '<xf numFmtId="4" fontId="0" fillId="0" borderId="0" xfId="0" applyNumberFormat="1"/>'
        "</cellXfs>"
        "</styleSheet>"
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
        zf.writestr("xl/styles.xml", styles_xml)
        for member_path, member_xml in sheet_files:
            zf.writestr(member_path, member_xml)


def write_xlsx_file(out_path: Path, sheet_name: str, rows: list[list[Any]]) -> None:
    """Write a single-sheet OOXML .xlsx workbook (backwards-compatible wrapper)."""
    write_xlsx_workbook(out_path, {sheet_name or "Sheet1": rows})


def _list_xlsx_sheets(zf: zipfile.ZipFile) -> list[tuple[str, str]]:
    wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
    rel_map: dict[str, str] = {}
    if "xl/_rels/workbook.xml.rels" in zf.namelist():
        rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
        for rel in rels_root:
            rid = rel.attrib.get("Id", "")
            target = rel.attrib.get("Target", "").lstrip("/")
            if not target.startswith("xl/"):
                target = f"xl/{target}"
            rel_map[rid] = target

    sheets: list[tuple[str, str]] = []
    for elem in wb_root.iter():
        if elem.tag.endswith("}sheet") or elem.tag == "sheet":
            name = elem.attrib.get("name", "Sheet1")
            rid = next(
                (v for k, v in elem.attrib.items() if k == "r:id" or k.endswith("}id")),
                "",
            )
            target = rel_map.get(rid, f"xl/worksheets/sheet{len(sheets) + 1}.xml")
            sheets.append((name, target))
    return sheets


def _load_shared_strings(zf: zipfile.ZipFile) -> list[str]:
    shared: list[str] = []
    if "xl/sharedStrings.xml" in zf.namelist():
        ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
        for si in ss_root:
            texts = [t.text or "" for t in si.iter() if t.tag.endswith("}t") or t.tag == "t"]
            shared.append("".join(texts))
    return shared


def _parse_numeric_str(text: str) -> int | float | str:
    try:
        return (
            int(text)
            if text.isdigit() or (text.startswith("-") and text[1:].isdigit())
            else float(text)
        )
    except ValueError:
        return text


def _read_xlsx_sheet_typed(
    zf: zipfile.ZipFile,
    target_xml: str,
    *,
    shared: list[str] | None = None,
    prefer_formulas: bool = False,
    max_rows: int = 5000,
) -> list[list[Any]]:
    ss = shared if shared is not None else _load_shared_strings(zf)
    ws_root = ET.fromstring(zf.read(target_xml))
    rows: list[list[Any]] = []
    for row_el in ws_root.iter():
        if not (row_el.tag.endswith("}row") or row_el.tag == "row"):
            continue
        row_cells: dict[int, Any] = {}
        max_col = -1
        for cell in row_el:
            if not (cell.tag.endswith("}c") or cell.tag == "c"):
                continue
            ref = cell.attrib.get("r", "")
            col_idx = _col_letters_to_idx(ref) if ref else (max_col + 1)
            max_col = max(max_col, col_idx)
            ctype = cell.attrib.get("t", "")
            f_el = next((ch for ch in cell if ch.tag.endswith("}f") or ch.tag == "f"), None)
            v_el = next((ch for ch in cell if ch.tag.endswith("}v") or ch.tag == "v"), None)

            if prefer_formulas and f_el is not None and f_el.text:
                row_cells[col_idx] = "=" + f_el.text
                continue

            if ctype == "inlineStr":
                row_cells[col_idx] = "".join(
                    t.text or "" for t in cell.iter() if t.tag.endswith("}t") or t.tag == "t"
                )
            elif v_el is not None and v_el.text is not None:
                if ctype == "s":
                    idx = int(v_el.text)
                    row_cells[col_idx] = ss[idx] if 0 <= idx < len(ss) else v_el.text
                elif ctype == "b":
                    row_cells[col_idx] = v_el.text == "1"
                elif ctype == "str":
                    row_cells[col_idx] = v_el.text
                else:
                    row_cells[col_idx] = _parse_numeric_str(v_el.text)
            elif f_el is not None and f_el.text:
                row_cells[col_idx] = "=" + f_el.text
            else:
                row_cells[col_idx] = ""
        if max_col >= 0:
            rows.append([row_cells.get(i, "") for i in range(max_col + 1)])
        if len(rows) >= max_rows:
            break
    return rows


def _read_xlsx_sheet(zf: zipfile.ZipFile, target_xml: str, max_rows: int = 200) -> list[list[str]]:
    typed = _read_xlsx_sheet_typed(zf, target_xml, prefer_formulas=False, max_rows=max_rows)
    return [[str(c) if c is not None else "" for c in row] for row in typed]


def _load_full_workbook_preserving_formulas(path: Path) -> dict[str, list[list[Any]]]:
    with zipfile.ZipFile(path, "r") as zf:
        ss = _load_shared_strings(zf)
        sheets = _list_xlsx_sheets(zf)
        return {
            s_name: _read_xlsx_sheet_typed(zf, s_path, shared=ss, prefer_formulas=True)
            for s_name, s_path in sheets
        }


def _resolve_sheet_key(workbook: dict[str, list[list[Any]]], sheet_name: str) -> str:
    if not workbook:
        return sheet_name or "Sheet1"
    if not sheet_name.strip():
        return next(iter(workbook))
    for k in workbook:
        if k.lower() == sheet_name.strip().lower():
            return k
    return sheet_name.strip()


@tool(
    name="spreadsheet_xlsx_tool",
    description_fa=(
        "ابزار کامل اکسل (.xlsx): فهرست شیت‌ها (sheets)، خواندن (read)، ساخت تک‌شیت یا چندشیت با فرمول و راست‌به‌چپ (create)، "
        "افزودن/جایگزینی شیت (add_sheet)، افزودن ردیف (append_rows)، ویرایش سلول‌ها و فرمول (update_cells) و فیلتر ردیف‌ها (filter_rows)"
    ),
    description_en="Full Excel (.xlsx) workbook engine: sheets, read (with optional cell_range), create (single/multi-sheet & Excel formulas like =SUM(B2:B5)), add_sheet, append_rows, update_cells, and filter_rows.",
    risk="write",
    tags=("data", "finance", "office"),
)
def spreadsheet_xlsx_tool(
    action: str,
    path: str,
    sheet_name: str = "Sheet1",
    rows_json: str = "",
    rtl: bool = True,
    cell_range: str = "",
) -> ToolResult:
    """Comprehensive pure-Python Excel (.xlsx) manager supporting formulas, multi-sheet edits, RTL, and filtering."""
    act = action.strip().lower()
    target = resolve_user_path(path)

    if act in ("sheets", "read", "filter_rows"):
        if not target.exists() or not target.is_file():
            return ToolResult(ok=False, output="", error=f"فایل اکسل پیدا نشد: {target}")
        with zipfile.ZipFile(target, "r") as zf:
            sheets = _list_xlsx_sheets(zf)
            if act == "sheets":
                ss = _load_shared_strings(zf)
                info = []
                names = []
                for s_name, s_path in sheets:
                    s_rows = _read_xlsx_sheet_typed(zf, s_path, shared=ss, max_rows=5000)
                    names.append(s_name)
                    info.append(f"{s_name} ({len(s_rows)} ردیف)")
                return ToolResult(
                    ok=True,
                    output="شیت‌ها: " + "، ".join(info),
                    data={"sheets": names},
                )
            chosen_target = sheets[0][1] if sheets else "xl/worksheets/sheet1.xml"
            if sheet_name.strip():
                for s_name, s_path in sheets:
                    if s_name.lower() == sheet_name.strip().lower():
                        chosen_target = s_path
                        break
            rows = _read_xlsx_sheet(zf, chosen_target, max_rows=5000)

        if act == "filter_rows":
            expr = (cell_range or rows_json).strip()
            if not expr:
                return ToolResult(
                    ok=False,
                    output="",
                    error="عبارت فیلتر (مثلاً «وضعیت=پرداخت» یا یک کلمه) وارد نشده است.",
                )
            if not rows:
                return ToolResult(
                    ok=True, output="شیت خالی است.", data={"rows": [], "row_count": 0}
                )
            header = rows[0]
            data_rows = rows[1:]
            matched: list[list[str]] = [header]
            if "=" in expr:
                col_q, val_q = [p.strip().lower() for p in expr.split("=", 1)]
                col_idx = next((i for i, h in enumerate(header) if col_q in h.lower()), -1)
                if col_idx < 0:
                    return ToolResult(ok=False, output="", error=f"ستون «{col_q}» در شیت پیدا نشد.")
                for r in data_rows:
                    cell_v = r[col_idx].lower() if col_idx < len(r) else ""
                    if val_q in cell_v:
                        matched.append(r)
            else:
                q_low = expr.lower()
                for r in data_rows:
                    if any(q_low in c.lower() for c in r):
                        matched.append(r)
            lines = [" | ".join(r) for r in matched[:60]]
            return ToolResult(
                ok=True,
                output="\n".join(lines) if len(matched) > 1 else "ردیفی مطابق فیلتر پیدا نشد.",
                data={"rows": matched, "row_count": len(matched) - 1},
            )

        if cell_range.strip():
            try:
                r1, c1, r2, c2 = _parse_cell_range(cell_range)
                sliced = [
                    [r[c] if c < len(r) else "" for c in range(c1, c2 + 1)]
                    for r in rows[r1 : r2 + 1]
                ]
                rows = sliced
            except ValueError as exc:
                return ToolResult(ok=False, output="", error=str(exc))

        lines = [" | ".join(r) for r in rows[:50]]
        return ToolResult(
            ok=True,
            output="\n".join(lines) if lines else "شیت خالی است.",
            data={"rows": rows, "row_count": len(rows)},
        )

    if act == "create":
        allowed, needs_confirm, reason = classify_file_operation(target, "write")
        if not allowed:
            return ToolResult(ok=False, output="", error=reason)
        if needs_confirm and not request_confirmation("بازنویسی فایل اکسل", str(target), "write"):
            return ToolResult(ok=False, output="", error="ساخت فایل اکسل لغو شد.")
        try:
            parsed = json.loads(rows_json) if rows_json.strip() else []
        except json.JSONDecodeError as exc:
            return ToolResult(ok=False, output="", error=f"خطا در JSON ردیف‌ها: {exc}")

        if isinstance(parsed, dict):
            sheets_map = {
                str(k): [list(r) if isinstance(r, list) else [r] for r in v]
                for k, v in parsed.items()
                if isinstance(v, list)
            }
        elif isinstance(parsed, list):
            sheets_map = {
                sheet_name or "Sheet1": [list(r) if isinstance(r, list) else [r] for r in parsed]
            }
        else:
            return ToolResult(
                ok=False, output="", error="rows_json باید آرایه دوبعدی یا دیکشنری شیت‌ها باشد."
            )

        if target.suffix.lower() != ".xlsx":
            target = target.with_suffix(".xlsx")
        write_xlsx_workbook(target, sheets_map, rtl=rtl)
        total_rows = sum(len(v) for v in sheets_map.values())
        return ToolResult(
            ok=True,
            output=f"فایل اکسل «{target.name}» با {len(sheets_map)} شیت و {total_rows} ردیف ساخته شد.",
            data={"path": str(target), "sheets": list(sheets_map.keys()), "row_count": total_rows},
        )

    if act in ("add_sheet", "append_rows", "update_cells"):
        if not target.exists() or not target.is_file():
            return ToolResult(
                ok=False, output="", error=f"فایل اکسل برای ویرایش پیدا نشد: {target}"
            )
        if not request_confirmation(f"ویرایش فایل اکسل ({act})", str(target), "write"):
            return ToolResult(ok=False, output="", error="ویرایش فایل اکسل لغو شد.")
        try:
            parsed = (
                json.loads(rows_json)
                if rows_json.strip()
                else ([] if act != "update_cells" else {})
            )
        except json.JSONDecodeError as exc:
            return ToolResult(ok=False, output="", error=f"خطا در JSON ورودی: {exc}")

        workbook = _load_full_workbook_preserving_formulas(target)

        if act == "add_sheet":
            if not isinstance(parsed, list):
                return ToolResult(
                    ok=False,
                    output="",
                    error="برای add_sheet، ردیف‌ها باید آرایه‌ی دوبعدی JSON باشند.",
                )
            new_name = sheet_name.strip() or f"Sheet{len(workbook) + 1}"
            workbook[new_name] = [list(r) if isinstance(r, list) else [r] for r in parsed]
            msg = f"شیت «{new_name}» با {len(workbook[new_name])} ردیف به {target.name} اضافه/بروزرسانی شد."
        elif act == "append_rows":
            if not isinstance(parsed, list):
                return ToolResult(
                    ok=False,
                    output="",
                    error="برای append_rows، ردیف‌ها باید آرایه‌ی دوبعدی JSON باشند.",
                )
            key = _resolve_sheet_key(workbook, sheet_name)
            existing = workbook.setdefault(key, [])
            added = [list(r) if isinstance(r, list) else [r] for r in parsed]
            existing.extend(added)
            msg = f"{len(added)} ردیف به شیت «{key}» اضافه شد (جمع ردیف‌ها: {len(existing)})."
        else:  # update_cells
            if not isinstance(parsed, dict):
                return ToolResult(
                    ok=False,
                    output="",
                    error='برای update_cells، rows_json باید آبجکتی مثل {"B5": 1200, "C5": "=B5*2"} باشد.',
                )
            key = _resolve_sheet_key(workbook, sheet_name)
            grid = workbook.setdefault(key, [])
            updated_count = 0
            for ref, val in parsed.items():
                r_idx, c_idx = _parse_cell_ref(str(ref))
                while len(grid) <= r_idx:
                    grid.append([])
                while len(grid[r_idx]) <= c_idx:
                    grid[r_idx].append("")
                grid[r_idx][c_idx] = val
                updated_count += 1
            msg = f"{updated_count} سلول در شیت «{key}» از {target.name} ویرایش شد."

        write_xlsx_workbook(target, workbook, rtl=rtl)
        return ToolResult(
            ok=True, output=msg, data={"path": str(target), "sheets": list(workbook.keys())}
        )

    return ToolResult(ok=False, output="", error=f"عملیات اکسل ناشناخته: {action}")


@tool(
    name="excel_summary_pivot",
    description_fa="گزارش خلاصه‌ی اکسل (Pivot Table): گروه‌بندی داده‌های شیت و محاسبه‌ی جمع/میانگین/تعداد به همراه ردیف جمع کل با فرمول واقعی در شیت جدید",
    description_en="Summarize an Excel sheet by grouping a column, aggregating numeric totals/means/counts, and optionally saving a Pivot sheet with Excel formulas.",
    risk="write",
    tags=("data", "finance", "office"),
)
def excel_summary_pivot(
    path: str,
    group_by: str,
    value_col: str,
    source_sheet: str = "",
    output_sheet: str = "خلاصه_گزارش",
    save_to_workbook: bool = True,
) -> ToolResult:
    """Create a Pivot-like grouped summary from an Excel worksheet and write it back with SUM formulas."""
    target = resolve_user_path(path)
    if not target.exists() or not target.is_file():
        return ToolResult(ok=False, output="", error=f"فایل اکسل پیدا نشد: {target}")

    workbook = _load_full_workbook_preserving_formulas(target)
    if not workbook:
        return ToolResult(ok=False, output="", error="فایل اکسل هیچ شیتی ندارد.")
    src_key = _resolve_sheet_key(workbook, source_sheet)
    rows = workbook.get(src_key) or []
    if len(rows) < 2:
        return ToolResult(
            ok=False, output="", error=f"شیت «{src_key}» داده‌ی کافی برای خلاصه‌سازی ندارد."
        )

    headers = [str(h).strip() for h in rows[0]]
    gb_idx = next((i for i, h in enumerate(headers) if h.lower() == group_by.strip().lower()), -1)
    if gb_idx < 0:
        gb_idx = next(
            (i for i, h in enumerate(headers) if group_by.strip().lower() in h.lower()), -1
        )
    val_idx = next((i for i, h in enumerate(headers) if h.lower() == value_col.strip().lower()), -1)
    if val_idx < 0:
        val_idx = next(
            (i for i, h in enumerate(headers) if value_col.strip().lower() in h.lower()), -1
        )

    if gb_idx < 0 or val_idx < 0:
        return ToolResult(
            ok=False,
            output="",
            error=f"ستون «{group_by}» یا «{value_col}» در سرستون‌ها ({', '.join(headers)}) پیدا نشد.",
        )

    groups: dict[str, list[float]] = {}
    counts: dict[str, int] = {}
    for row in rows[1:]:
        gval = str(row[gb_idx] if gb_idx < len(row) else "").strip() or "(خالی)"
        counts[gval] = counts.get(gval, 0) + 1
        num = _try_float(row[val_idx] if val_idx < len(row) else None)
        if num is not None:
            groups.setdefault(gval, []).append(num)

    summary_rows: list[list[Any]] = [
        [
            headers[gb_idx],
            "تعداد",
            f"مجموع {headers[val_idx]}",
            f"میانگین {headers[val_idx]}",
            "کمینه",
            "بیشینه",
        ]
    ]
    sorted_keys = sorted(counts.keys(), key=lambda k: sum(groups.get(k, [])), reverse=True)
    for key in sorted_keys:
        vals = groups.get(key, [])
        if vals:
            summary_rows.append(
                [
                    key,
                    counts[key],
                    round(sum(vals), 4),
                    round(statistics.mean(vals), 4),
                    round(min(vals), 4),
                    round(max(vals), 4),
                ]
            )
        else:
            summary_rows.append([key, counts[key], 0, 0, 0, 0])

    last_data_row = len(summary_rows)
    if last_data_row >= 2:
        summary_rows.append(
            [
                "جمع کل",
                f"=SUM(B2:B{last_data_row})",
                f"=SUM(C2:C{last_data_row})",
                f"=AVERAGE(D2:D{last_data_row})",
                f"=MIN(E2:E{last_data_row})",
                f"=MAX(F2:F{last_data_row})",
            ]
        )

    if save_to_workbook:
        if not request_confirmation(
            f"افزودن شیت خلاصه «{output_sheet}» به اکسل", str(target), "write"
        ):
            return ToolResult(ok=False, output="", error="ذخیره‌ی شیت خلاصه لغو شد.")
        out_name = output_sheet.strip() or "خلاصه_گزارش"
        workbook[out_name] = summary_rows
        write_xlsx_workbook(target, workbook, rtl=True)

    lines = [" | ".join(str(c) for c in r) for r in summary_rows]
    return ToolResult(
        ok=True,
        output="\n".join(lines),
        data={"path": str(target), "summary_rows": summary_rows, "group_count": len(sorted_keys)},
    )


def gregorian_to_jalali(gy: int, gm: int, gd: int) -> tuple[int, int, int]:
    """Convert Gregorian date to exact Solar Hijri (Jalali) (jy, jm, jd)."""
    g_d_m = [0, 31, 59, 90, 120, 151, 181, 212, 243, 273, 304, 334]
    gy2 = gy + 1 if gm > 2 else gy
    days = (
        355666
        + (365 * gy)
        + ((gy2 + 3) // 4)
        - ((gy2 + 99) // 100)
        + ((gy2 + 399) // 400)
        + gd
        + g_d_m[gm - 1]
    )
    jy = -1595 + (33 * (days // 12053))
    days %= 12053
    jy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        jy += (days - 1) // 365
        days = (days - 1) % 365
    if days < 186:
        jm = 1 + (days // 31)
        jd = 1 + (days % 31)
    else:
        jm = 7 + ((days - 186) // 30)
        jd = 1 + ((days - 186) % 30)
    return jy, jm, jd


def jalali_to_gregorian(jy: int, jm: int, jd: int) -> tuple[int, int, int]:
    """Convert Solar Hijri (Jalali) date to Gregorian (gy, gm, gd)."""
    jy += 1595
    days = -355668 + (365 * jy) + ((jy // 33) * 8) + (((jy % 33) + 3) // 4) + jd
    if jm < 7:
        days += (jm - 1) * 31
    else:
        days += ((jm - 7) * 30) + 186
    gy = 400 * (days // 146097)
    days %= 146097
    if days > 36524:
        days -= 1
        gy += 100 * (days // 36524)
        days %= 36524
        if days >= 365:
            days += 1
    gy += 4 * (days // 1461)
    days %= 1461
    if days > 365:
        gy += (days - 1) // 365
        days = (days - 1) % 365
    gd = days + 1
    sal_a = [
        0,
        31,
        29 if (gy % 4 == 0 and gy % 100 != 0) or (gy % 400 == 0) else 28,
        31,
        30,
        31,
        30,
        31,
        31,
        30,
        31,
        30,
        31,
    ]
    gm = 0
    while gm < 13 and gd > sal_a[gm]:
        gd -= sal_a[gm]
        gm += 1
    return gy, gm, gd


@tool(
    name="persian_calendar_convert",
    description_fa="تبدیل دقیق تاریخ شمسی (جلالی) و میلادی به یکدیگر و دریافت تاریخ امروز با نام روز هفته",
    description_en="Convert seamlessly between Solar Hijri (Jalali) and Gregorian dates or get today's Persian date.",
    risk="read",
    tags=("data", "finance", "office"),
)
def persian_calendar_convert(date_str: str = "") -> ToolResult:
    """Convert a Jalali or Gregorian date string (YYYY-MM-DD / YYYY/MM/DD) or return today's date."""
    cleaned = date_str.strip().translate(_PERSIAN_DIGITS)
    if not cleaned or cleaned.lower() in ("now", "today", "امروز"):
        today = dt.date.today()
        jy, jm, jd = gregorian_to_jalali(today.year, today.month, today.day)
        g_date = today
    else:
        match = re.match(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$", cleaned)
        if not match:
            return ToolResult(
                ok=False,
                output="",
                error="قالب تاریخ باید YYYY-MM-DD یا YYYY/MM/DD باشد (مثلاً 1403/01/01 یا 2024-03-20).",
            )
        y, m, d = int(match.group(1)), int(match.group(2)), int(match.group(3))
        try:
            if y < 1700:
                jy, jm, jd = y, m, d
                gy, gm, gd = jalali_to_gregorian(jy, jm, jd)
                g_date = dt.date(gy, gm, gd)
            else:
                g_date = dt.date(y, m, d)
                jy, jm, jd = gregorian_to_jalali(y, m, d)
        except ValueError as exc:
            return ToolResult(ok=False, output="", error=f"تاریخ نامعتبر است: {exc}")

    weekday_fa = _PERSIAN_WEEKDAYS[g_date.weekday()]
    month_fa = _JALALI_MONTHS[jm - 1] if 1 <= jm <= 12 else str(jm)
    jalali_iso = f"{jy:04d}/{jm:02d}/{jd:02d}"
    greg_iso = g_date.isoformat()
    return ToolResult(
        ok=True,
        output=f"{weekday_fa} {jd} {month_fa} {jy} ({jalali_iso}) | میلادی: {greg_iso}",
        data={
            "jalali": jalali_iso,
            "gregorian": greg_iso,
            "weekday_fa": weekday_fa,
            "jalali_tuple": [jy, jm, jd],
        },
    )
