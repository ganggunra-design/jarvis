"""Specialized Office, Legal, Research & Long-Form Writing tools: RTL DOCX with tables/append, section editor, HTML/PDF reports, encoding & format conversion."""

from __future__ import annotations

import contextlib
import csv
import html
import io
import json
import re
import zipfile
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from xml.sax.saxutils import escape as xml_escape

from minevoice.safety import request_confirmation
from minevoice.tools.data_tools import write_xlsx_file
from minevoice.tools.files import classify_file_operation, resolve_user_path
from minevoice.tools.registry import ToolResult, tool

_W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
ET.register_namespace("w", _W_NS)


def _docx_paragraph_xml(
    text: str,
    *,
    rtl: bool = True,
    bold: bool = False,
    size_half_pt: int = 24,
    heading: bool = False,
) -> str:
    bidi_tag = "<w:bidi/>" if rtl else ""
    jc_val = "right" if rtl else "left"
    b_tag = "<w:b/>" if (bold or heading) else ""
    space_after = "180" if heading else "100"
    return (
        "<w:p>"
        "<w:pPr>"
        f"{bidi_tag}"
        f'<w:jc w:val="{jc_val}"/>'
        f'<w:spacing w:after="{space_after}"/>'
        "</w:pPr>"
        "<w:r>"
        "<w:rPr>"
        '<w:rFonts w:ascii="Tahoma" w:hAnsi="Tahoma" w:cs="Tahoma"/>'
        f"{b_tag}"
        f'<w:sz w:val="{size_half_pt}"/><w:szCs w:val="{size_half_pt}"/>'
        f"{'<w:rtl/>' if rtl else ''}"
        "</w:rPr>"
        f'<w:t xml:space="preserve">{xml_escape(text)}</w:t>'
        "</w:r>"
        "</w:p>"
    )


def _docx_table_xml(rows: list[list[str]], *, rtl: bool = True) -> str:
    tbl_rows: list[str] = []
    for r_idx, row in enumerate(rows):
        is_hdr = r_idx == 0
        cells_xml: list[str] = []
        for cell_txt in row:
            shd = '<w:shd w:val="clear" w:color="auto" w:fill="E0F2FE"/>' if is_hdr else ""
            p_xml = _docx_paragraph_xml(cell_txt, rtl=rtl, bold=is_hdr, size_half_pt=22)
            cells_xml.append(f"<w:tc><w:tcPr>{shd}</w:tcPr>{p_xml}</w:tc>")
        tbl_rows.append(f"<w:tr>{''.join(cells_xml)}</w:tr>")
    bidi_tbl = "<w:bidiVisual/>" if rtl else ""
    return (
        "<w:tbl>"
        "<w:tblPr>"
        f"{bidi_tbl}"
        '<w:tblW w:w="5000" w:type="pct"/>'
        "<w:tblBorders>"
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:left w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:right w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        "</w:tblBorders>"
        "</w:tblPr>"
        f"{''.join(tbl_rows)}"
        "</w:tbl>"
    )


def _markdown_to_docx_blocks(
    title: str, content_markdown: str, *, rtl: bool = True
) -> tuple[list[str], int]:
    blocks: list[str] = []
    count = 0
    if title.strip():
        blocks.append(_docx_paragraph_xml(title.strip(), rtl=rtl, size_half_pt=34, heading=True))
        count += 1

    table_buf: list[list[str]] = []

    def _flush_table() -> None:
        nonlocal count
        if table_buf:
            blocks.append(_docx_table_xml(table_buf, rtl=rtl))
            count += len(table_buf)
            table_buf.clear()

    for raw_line in content_markdown.splitlines():
        line = raw_line.strip()
        if line.startswith("|") and "|" in line[1:]:
            cells = [re.sub(r"\*\*(.+?)\*\*", r"\1", c.strip()) for c in line.strip("|").split("|")]
            if all(set(c) <= set("-: ") for c in cells):
                continue
            table_buf.append(cells)
            continue
        _flush_table()
        if not line:
            blocks.append("<w:p/>")
            continue
        if line.startswith("### "):
            blocks.append(
                _docx_paragraph_xml(line[4:].strip(), rtl=rtl, size_half_pt=26, heading=True)
            )
        elif line.startswith("## "):
            blocks.append(
                _docx_paragraph_xml(line[3:].strip(), rtl=rtl, size_half_pt=28, heading=True)
            )
        elif line.startswith("# "):
            blocks.append(
                _docx_paragraph_xml(line[2:].strip(), rtl=rtl, size_half_pt=32, heading=True)
            )
        elif line.startswith(("- ", "* ")):
            clean_item = re.sub(r"\*\*(.+?)\*\*", r"\1", line[2:].strip())
            blocks.append(_docx_paragraph_xml(f"• {clean_item}", rtl=rtl, size_half_pt=24))
        else:
            clean_line = re.sub(r"\*\*(.+?)\*\*", r"\1", line)
            blocks.append(_docx_paragraph_xml(clean_line, rtl=rtl, size_half_pt=24))
        count += 1
    _flush_table()
    return blocks, count


def _write_rtl_docx(out_path: Path, title: str, content_markdown: str, rtl: bool = True) -> int:
    """Create a clean OOXML .docx document with native RTL bidi paragraphs & Markdown tables."""
    blocks, count = _markdown_to_docx_blocks(title, content_markdown, rtl=rtl)

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
        "</Relationships>"
    )
    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        f'<w:document xmlns:w="{_W_NS}">'
        f"<w:body>{''.join(blocks)}<w:sectPr>{('<w:bidi/>' if rtl else '')}</w:sectPr></w:body>"
        "</w:document>"
    )

    out_path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(out_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("word/document.xml", doc_xml)
    return count


def _append_to_docx(doc_path: Path, title: str, content_markdown: str, rtl: bool = True) -> int:
    """Append new paragraphs/headings/tables to an existing .docx while keeping all prior content."""
    blocks, count = _markdown_to_docx_blocks(title, content_markdown, rtl=rtl)
    wrapper_xml = f'<w:root xmlns:w="{_W_NS}">{"".join(blocks)}</w:root>'
    new_elems = list(ET.fromstring(wrapper_xml))

    with zipfile.ZipFile(doc_path, "r") as zin:
        entries = {name: zin.read(name) for name in zin.namelist()}

    if "word/document.xml" not in entries:
        raise ValueError("ساختار فایل .docx معتبر نیست.")

    doc_root = ET.fromstring(entries["word/document.xml"])
    body = doc_root.find(f"{{{_W_NS}}}body")
    if body is None:
        raise ValueError("بدنه‌ی سند .docx پیدا نشد.")

    sect_idx = None
    for idx, child in enumerate(list(body)):
        if child.tag == f"{{{_W_NS}}}sectPr":
            sect_idx = idx
            break
    if sect_idx is None:
        for el in new_elems:
            body.append(el)
    else:
        for offset, el in enumerate(new_elems):
            body.insert(sect_idx + offset, el)

    entries["word/document.xml"] = ET.tostring(doc_root, encoding="utf-8", xml_declaration=True)
    with zipfile.ZipFile(doc_path, "w", compression=zipfile.ZIP_DEFLATED) as zout:
        for name, data in entries.items():
            zout.writestr(name, data)
    return count


@tool(
    name="docx_document_tool",
    description_fa="خواندن، ساخت یا افزودن بخش/جدول به فایل واقعی ورد (.docx) با پشتیبانی کامل از راست‌به‌چپ فارسی",
    description_en="Read, create, or append Markdown headings/paragraphs/tables into RTL-ready Word (.docx) documents.",
    risk="write",
    tags=("office", "documents", "writing"),
)
def docx_document_tool(
    action: str,
    path: str,
    title: str = "",
    content_markdown: str = "",
    rtl: bool = True,
) -> ToolResult:
    """Read, create, or append sections & tables inside a Microsoft Word .docx file."""
    act = action.strip().lower()
    target = resolve_user_path(path)

    if act == "read":
        if not target.exists() or not target.is_file():
            return ToolResult(ok=False, output="", error=f"فایل ورد پیدا نشد: {target}")
        with zipfile.ZipFile(target, "r") as zf:
            if "word/document.xml" not in zf.namelist():
                return ToolResult(ok=False, output="", error="ساختار فایل .docx معتبر نیست.")
            root = ET.fromstring(zf.read("word/document.xml"))
        paras: list[str] = []
        for p in root.iter():
            if p.tag.endswith("}p") or p.tag == "p":
                texts = [t.text or "" for t in p.iter() if t.tag.endswith("}t") or t.tag == "t"]
                joined = "".join(texts).strip()
                if joined:
                    paras.append(joined)
        output = "\n\n".join(paras)
        if len(output) > 15_000:
            output = output[:15_000] + "\n… [ادامه‌ی سند خلاصه شد]"
        return ToolResult(
            ok=True,
            output=output or "سند متنی ندارد.",
            data={"paragraphs": len(paras)},
        )

    if act == "append":
        if target.suffix.lower() != ".docx":
            target = target.with_suffix(".docx")
        if not target.exists():
            para_count = _write_rtl_docx(target, title, content_markdown, rtl=rtl)
            return ToolResult(
                ok=True,
                output=f"سند ورد جدید «{target.name}» با {para_count} بند ساخته شد.",
                data={"path": str(target), "paragraphs": para_count},
            )
        if not request_confirmation("افزودن متن جدید به فایل ورد", str(target), "write"):
            return ToolResult(ok=False, output="", error="افزودن به سند ورد لغو شد.")
        added = _append_to_docx(target, title, content_markdown, rtl=rtl)
        return ToolResult(
            ok=True,
            output=f"{added} بند/سطر جدید به انتهای «{target.name}» اضافه شد.",
            data={"path": str(target), "added_blocks": added},
        )

    if act == "create":
        if target.suffix.lower() != ".docx":
            target = target.with_suffix(".docx")
        allowed, needs_confirm, reason = classify_file_operation(target, "write")
        if not allowed:
            return ToolResult(ok=False, output="", error=reason)
        if needs_confirm and not request_confirmation("بازنویسی فایل ورد", str(target), "write"):
            return ToolResult(ok=False, output="", error="ساخت سند ورد لغو شد.")
        para_count = _write_rtl_docx(target, title, content_markdown, rtl=rtl)
        return ToolResult(
            ok=True,
            output=f"سند ورد «{target.name}» با {para_count} بند در {target} ساخته شد.",
            data={"path": str(target), "paragraphs": para_count},
        )

    return ToolResult(ok=False, output="", error=f"عملیات ورد ناشناخته: {action}")


@tool(
    name="text_document_edit",
    description_fa="نگارش و ویرایش متن‌های طولانی در فایل‌های متنی/Markdown/کد: append (افزودن به انتها)، prepend، replace_text، insert_under_heading و stats (آمار کلمات و ساختار)",
    description_en="Write/edit large text, Markdown, or code files section-by-section: append, prepend, replace_text, insert_under_heading, or stats.",
    risk="write",
    tags=("writing", "documents", "files"),
)
def text_document_edit(
    path: str,
    action: str = "append",
    content: str = "",
    search_text: str = "",
) -> ToolResult:
    """Edit large text or Markdown documents incrementally without rewriting whole files."""
    target = resolve_user_path(path)
    act = action.strip().lower()

    if act == "stats":
        if not target.exists() or not target.is_file():
            return ToolResult(ok=False, output="", error=f"فایل پیدا نشد: {target}")
        text = target.read_text(encoding="utf-8", errors="replace")
        lines = text.splitlines()
        words = len(re.findall(r"\S+", text))
        headings = [ln.strip() for ln in lines if ln.lstrip().startswith("#")][:30]
        summary = (
            f"آمار «{target.name}»: {len(text)} کاراکتر | {words} کلمه | "
            f"{len(lines)} خط | {len(headings)} تیتر"
        )
        if headings:
            summary += "\nتیترها:\n" + "\n".join(f"  • {h}" for h in headings)
        return ToolResult(
            ok=True,
            output=summary,
            data={"chars": len(text), "words": words, "lines": len(lines), "headings": headings},
        )

    allowed, _, reason = classify_file_operation(target, "write")
    if not allowed:
        return ToolResult(ok=False, output="", error=reason)

    target.parent.mkdir(parents=True, exist_ok=True)
    if act == "append":
        if target.exists() and not request_confirmation(
            "افزودن متن به فایل موجود", str(target), "write"
        ):
            return ToolResult(ok=False, output="", error="افزودن متن لغو شد.")
        existing = target.read_text(encoding="utf-8", errors="replace") if target.exists() else ""
        sep = "\n\n" if (existing and not existing.endswith("\n\n")) else ""
        if existing.endswith("\n") and not existing.endswith("\n\n"):
            sep = "\n"
        updated = f"{existing}{sep}{content}"
        target.write_text(updated, encoding="utf-8")
        return ToolResult(
            ok=True,
            output=f"بخش جدید ({len(content)} کاراکتر) به انتهای «{target.name}» اضافه شد.",
            data={"path": str(target), "total_chars": len(updated)},
        )

    if not target.exists() or not target.is_file():
        return ToolResult(ok=False, output="", error=f"فایل پیدا نشد: {target}")
    if not request_confirmation(f"ویرایش فایل متنی ({act})", str(target), "write"):
        return ToolResult(ok=False, output="", error="ویرایش فایل لغو شد.")

    existing = target.read_text(encoding="utf-8", errors="replace")
    if act == "prepend":
        updated = f"{content}\n\n{existing}" if existing else content
    elif act == "replace_text":
        if not search_text:
            return ToolResult(
                ok=False, output="", error="متن مبدأ برای جایگزینی (search_text) خالی است."
            )
        count = existing.count(search_text)
        if count == 0:
            return ToolResult(
                ok=False, output="", error=f"عبارت «{search_text[:60]}» در فایل پیدا نشد."
            )
        updated = existing.replace(search_text, content)
    elif act == "insert_under_heading":
        if not search_text.strip():
            return ToolResult(ok=False, output="", error="نام تیتر (search_text) مشخص نشده است.")
        lines = existing.splitlines()
        needle = search_text.strip().lower()
        hit_idx = next((i for i, ln in enumerate(lines) if needle in ln.lower()), -1)
        if hit_idx < 0:
            return ToolResult(ok=False, output="", error=f"تیتر «{search_text}» در فایل پیدا نشد.")
        lines.insert(hit_idx + 1, content)
        updated = "\n".join(lines) + ("\n" if existing.endswith("\n") else "")
    else:
        return ToolResult(ok=False, output="", error=f"عملیات متنی ناشناخته: {action}")

    target.write_text(updated, encoding="utf-8")
    return ToolResult(
        ok=True,
        output=f"ویرایش روی «{target.name}» انجام شد (طول کل: {len(updated)} کاراکتر).",
        data={"path": str(target), "total_chars": len(updated)},
    )


def _markdown_to_html_body(md: str) -> str:
    lines = md.splitlines()
    out: list[str] = []
    in_list = False
    in_table = False

    def _inline(txt: str) -> str:
        esc = html.escape(txt)
        esc = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", esc)
        esc = re.sub(r"`(.+?)`", r"<code>\1</code>", esc)
        return esc

    for raw in lines:
        s = raw.strip()
        if not s:
            if in_list:
                out.append("</ul>")
                in_list = False
            if in_table:
                out.append("</tbody></table>")
                in_table = False
            continue
        if s.startswith("|") and "|" in s[1:]:
            cells = [c.strip() for c in s.strip("|").split("|")]
            if all(set(c) <= set("-: ") for c in cells):
                continue
            if not in_table:
                out.append(
                    "<table><thead><tr>"
                    + "".join(f"<th>{_inline(c)}</th>" for c in cells)
                    + "</tr></thead><tbody>"
                )
                in_table = True
            else:
                out.append("<tr>" + "".join(f"<td>{_inline(c)}</td>" for c in cells) + "</tr>")
            continue
        if in_table:
            out.append("</tbody></table>")
            in_table = False
        if s.startswith(("- ", "* ")):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{_inline(s[2:].strip())}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if s.startswith("### "):
            out.append(f"<h3>{_inline(s[4:].strip())}</h3>")
        elif s.startswith("## "):
            out.append(f"<h2>{_inline(s[3:].strip())}</h2>")
        elif s.startswith("# "):
            out.append(f"<h1>{_inline(s[2:].strip())}</h1>")
        else:
            out.append(f"<p>{_inline(s)}</p>")
    if in_list:
        out.append("</ul>")
    if in_table:
        out.append("</tbody></table>")
    return "\n".join(out)


@tool(
    name="generate_report_html_or_pdf",
    description_fa="تولید گزارش حرفه‌ای راست‌به‌چپ فارسی در قالب HTML یا PDF با جدول و تیتر از متن Markdown",
    description_en="Generate a styled RTL/LTR HTML or PDF report from Markdown headings, lists, and tables.",
    risk="write",
    tags=("office", "documents", "research"),
)
def generate_report_html_or_pdf(
    title: str,
    body_markdown: str,
    output_path: str,
    rtl: bool = True,
) -> ToolResult:
    """Render Markdown content into a styled HTML report or printable PDF."""
    target = resolve_user_path(output_path)
    allowed, needs_confirm, reason = classify_file_operation(target, "write")
    if not allowed:
        return ToolResult(ok=False, output="", error=reason)
    if needs_confirm and not request_confirmation("بازنویسی فایل گزارش", str(target), "write"):
        return ToolResult(ok=False, output="", error="تولید گزارش لغو شد.")

    direction = "rtl" if rtl else "ltr"
    body_html = _markdown_to_html_body(body_markdown)
    full_html = f"""<!DOCTYPE html>
<html lang="{"fa" if rtl else "en"}" dir="{direction}">
<head>
<meta charset="utf-8" />
<title>{html.escape(title)}</title>
<style>
  body {{ font-family: Vazirmatn, Tahoma, Segoe UI, sans-serif; margin: 36px auto; max-width: 860px; color: #0f172a; line-height: 1.75; padding: 0 20px; }}
  h1 {{ color: #0f172a; border-bottom: 2px solid #0ea5e9; padding-bottom: 10px; font-size: 24px; }}
  h2 {{ color: #0369a1; margin-top: 26px; font-size: 19px; }}
  h3 {{ color: #334155; margin-top: 18px; font-size: 16px; }}
  table {{ width: 100%; border-collapse: collapse; margin: 16px 0; }}
  th, td {{ border: 1px solid #cbd5e1; padding: 8px 12px; text-align: {"right" if rtl else "left"}; }}
  th {{ background: #f1f5f9; font-weight: 700; }}
  code {{ background: #f1f5f9; padding: 2px 6px; border-radius: 4px; font-family: Consolas, monospace; }}
  footer {{ margin-top: 32px; font-size: 12px; color: #64748b; border-top: 1px solid #e2e8f0; padding-top: 10px; }}
</style>
</head>
<body>
  <h1>{html.escape(title)}</h1>
  {body_html}
  <footer>تهیه‌شده توسط ماین‌ویس</footer>
</body>
</html>
"""
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.suffix.lower() == ".pdf":
        try:
            from playwright.sync_api import sync_playwright

            with sync_playwright() as pw:
                browser = None
                for launch_kw in (
                    {"channel": "msedge", "headless": True},
                    {"channel": "chrome", "headless": True},
                    {"headless": True},
                ):
                    with contextlib.suppress(Exception):
                        browser = pw.chromium.launch(**launch_kw)
                        break
                if browser is None:
                    raise RuntimeError("مرورگر Chromium/Edge برای خروجی PDF پیدا نشد.")
                try:
                    page = browser.new_page()
                    page.set_content(full_html, wait_until="load")
                    page.pdf(path=str(target), format="A4", print_background=True)
                finally:
                    browser.close()
            return ToolResult(
                ok=True,
                output=f"گزارش PDF در {target} ساخته شد.",
                data={"path": str(target), "format": "pdf"},
            )
        except Exception as exc:
            html_fallback = target.with_suffix(".html")
            html_fallback.write_text(full_html, encoding="utf-8")
            return ToolResult(
                ok=False,
                output="",
                error=f"ساخت مستقیم PDF ممکن نشد ({exc})؛ نسخه‌ی HTML در {html_fallback} ذخیره شد.",
            )

    if target.suffix.lower() not in (".html", ".htm"):
        target = target.with_suffix(".html")
    target.write_text(full_html, encoding="utf-8")
    return ToolResult(
        ok=True,
        output=f"گزارش HTML در {target} ذخیره شد.",
        data={"path": str(target), "format": "html"},
    )


@tool(
    name="convert_text_encoding_or_format",
    description_fa="تبدیل کدگذاری متن و داده‌ها (utf8_bom برای باز شدن فارسی در اکسل، utf8، cp1256، json_to_csv، csv_to_json، csv_to_xlsx)",
    description_en="Convert text encoding (utf8_bom, utf8, cp1256) or tabular format (json_to_csv, csv_to_json, csv_to_xlsx).",
    risk="write",
    tags=("office", "data", "documents"),
)
def convert_text_encoding_or_format(
    src_path: str,
    dst_path: str,
    target_format: str = "utf8_bom",
) -> ToolResult:
    """Convert Persian/Unicode text encoding or convert between CSV, JSON, and XLSX."""
    src_p = resolve_user_path(src_path)
    dst_p = resolve_user_path(dst_path)
    if not src_p.exists() or not src_p.is_file():
        return ToolResult(ok=False, output="", error=f"فایل مبدأ پیدا نشد: {src_p}")
    allowed, needs_confirm, reason = classify_file_operation(dst_p, "write")
    if not allowed:
        return ToolResult(ok=False, output="", error=reason)
    if needs_confirm and not request_confirmation("بازنویسی فایل مقصد", str(dst_p), "write"):
        return ToolResult(ok=False, output="", error="تبدیل فایل لغو شد.")

    raw_bytes = src_p.read_bytes()
    decoded = ""
    for enc in ("utf-8-sig", "utf-8", "cp1256", "latin-1"):
        try:
            decoded = raw_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        decoded = raw_bytes.decode("utf-8", errors="replace")

    fmt = target_format.strip().lower()
    dst_p.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "utf8_bom":
        dst_p.write_text(decoded, encoding="utf-8-sig")
    elif fmt == "utf8":
        dst_p.write_text(decoded, encoding="utf-8")
    elif fmt == "cp1256":
        dst_p.write_bytes(decoded.encode("cp1256", errors="replace"))
    elif fmt == "json_to_csv":
        data: Any = json.loads(decoded)
        if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
            return ToolResult(ok=False, output="", error="فایل JSON باید آرایه‌ای از آبجکت‌ها باشد.")
        cols: list[str] = []
        seen: set[str] = set()
        for row in data:
            for k in row:
                ks = str(k)
                if ks not in seen:
                    seen.add(ks)
                    cols.append(ks)
        buf = io.StringIO()
        writer = csv.DictWriter(buf, fieldnames=cols)
        writer.writeheader()
        writer.writerows(data)
        dst_p.write_text(buf.getvalue(), encoding="utf-8-sig")
    elif fmt == "csv_to_json":
        reader = csv.DictReader(io.StringIO(decoded))
        rows = [dict(r) for r in reader]
        dst_p.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    elif fmt == "csv_to_xlsx":
        reader = csv.reader(io.StringIO(decoded))
        rows_2d = [list(r) for r in reader]
        if dst_p.suffix.lower() != ".xlsx":
            dst_p = dst_p.with_suffix(".xlsx")
        write_xlsx_file(dst_p, "Data", rows_2d)
    else:
        return ToolResult(ok=False, output="", error=f"فرمت مقصد پشتیبانی نمی‌شود: {target_format}")

    return ToolResult(
        ok=True,
        output=f"تبدیل به «{fmt}» در {dst_p} انجام شد.",
        data={"path": str(dst_p), "format": fmt},
    )
