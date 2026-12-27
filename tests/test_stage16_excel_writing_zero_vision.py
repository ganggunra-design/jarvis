"""Stage 16 tests: Advanced multi-sheet formula Excel, long-form writing, and zero-vision unknown UI navigation."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path
from typing import Any

from minevoice.agent.computer_use import ComputerUseRunner
from minevoice.agent.gemini_live import build_gemini_function_declarations
from minevoice.agent.llm import LLMResponse
from minevoice.agent.prompts import build_system_prompt
from minevoice.config import Settings
from minevoice.safety import get_confirmation_coordinator
from minevoice.tools.catalog import build_default_registry
from minevoice.tools.computer import type_unicode_with_clipboard_restore
from minevoice.tools.data_tools import excel_summary_pivot, spreadsheet_xlsx_tool
from minevoice.tools.documents import docx_document_tool, text_document_edit
from minevoice.tools.registry import ToolContext
from minevoice.tools.screen import build_zero_vision_screen_report, describe_screen


def test_advanced_multisheet_formula_excel_and_pivot(tmp_path: Path) -> None:
    xlsx = tmp_path / "accounting.xlsx"
    sales_rows = [
        ["گروه", "کالا", "تعداد", "قیمت", "جمع"],
        ["لوازم", "کیبورد", 2, 1500, "=C2*D2"],
        ["لوازم", "ماوس", 3, 800, "=C3*D3"],
        ["نمایشگر", "مانیتور", 1, 12000, "=C4*D4"],
        ["جمع کل", "", "=SUM(C2:C4)", "", "=SUM(E2:E4)"],
    ]

    coord = get_confirmation_coordinator()
    coord.set_handler(lambda _req: True)
    try:
        mk = spreadsheet_xlsx_tool(
            "create",
            str(xlsx),
            sheet_name="فروش",
            rows_json=json.dumps(sales_rows, ensure_ascii=False),
            rtl=True,
        )
        assert mk.ok is True

        # Verify RTL attribute & real <f> formula XML exist in worksheet
        with zipfile.ZipFile(xlsx, "r") as zf:
            ws_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
            assert 'rightToLeft="1"' in ws_xml
            assert "<f>C2*D2</f>" in ws_xml
            assert "<f>SUM(E2:E4)</f>" in ws_xml

        # Add second sheet without losing Sheet 1
        add_res = spreadsheet_xlsx_tool(
            "add_sheet",
            str(xlsx),
            sheet_name="هزینه‌ها",
            rows_json=json.dumps([["شرح", "مبلغ"], ["حمل", 400], ["بسته‌بندی", 250]]),
        )
        assert add_res.ok is True
        sheets_res = spreadsheet_xlsx_tool("sheets", str(xlsx))
        assert sheets_res.ok is True
        assert sheets_res.data["sheets"] == ["فروش", "هزینه‌ها"]

        # Append row and update cell on existing sheet while preserving formula
        app_res = spreadsheet_xlsx_tool(
            "append_rows",
            str(xlsx),
            sheet_name="هزینه‌ها",
            rows_json=json.dumps([["اینترنت", 300]]),
        )
        assert app_res.ok is True

        upd_res = spreadsheet_xlsx_tool(
            "update_cells",
            str(xlsx),
            sheet_name="هزینه‌ها",
            rows_json=json.dumps({"A5": "جمع", "B5": "=SUM(B2:B4)"}),
        )
        assert upd_res.ok is True

        # Filter rows on فروش
        flt_res = spreadsheet_xlsx_tool(
            "filter_rows",
            str(xlsx),
            sheet_name="فروش",
            cell_range="گروه=لوازم",
        )
        assert flt_res.ok is True
        assert flt_res.data["row_count"] == 2

        # Pivot summary sheet with real formulas on a clean detail sheet
        detail_rows = [
            ["گروه", "مبلغ"],
            ["لوازم", 3000],
            ["لوازم", 2400],
            ["نمایشگر", 12000],
        ]
        assert (
            spreadsheet_xlsx_tool(
                "add_sheet",
                str(xlsx),
                sheet_name="جزئیات",
                rows_json=json.dumps(detail_rows),
            ).ok
            is True
        )
        piv = excel_summary_pivot(
            str(xlsx),
            group_by="گروه",
            value_col="مبلغ",
            source_sheet="جزئیات",
            output_sheet="خلاصه_فروش",
            save_to_workbook=True,
        )
        assert piv.ok is True
        assert piv.data["group_count"] == 2
        assert "خلاصه_فروش" in spreadsheet_xlsx_tool("sheets", str(xlsx)).data["sheets"]
    finally:
        coord.set_handler(None)


def test_long_form_docx_tables_append_text_edit_and_chunked_dictation(tmp_path: Path) -> None:
    doc_path = tmp_path / "proposal.docx"
    coord = get_confirmation_coordinator()
    coord.set_handler(lambda _req: True)
    try:
        mk = docx_document_tool(
            "create",
            str(doc_path),
            title="طرح فنی پروژه",
            content_markdown="# بخش اول\nتوضیح اولیه.\n| ردیف | عنوان |\n| --- | --- |\n| 1 | تحلیل |",
        )
        assert mk.ok is True
        with zipfile.ZipFile(doc_path, "r") as zf:
            xml_txt = zf.read("word/document.xml").decode("utf-8")
            assert "<w:tbl>" in xml_txt
            assert "<w:bidiVisual/>" in xml_txt

        app = docx_document_tool(
            "append",
            str(doc_path),
            content_markdown="## بخش دوم\nمتن تکمیلی پروژه با جزئیات کامل.",
        )
        assert app.ok is True
        rd = docx_document_tool("read", str(doc_path))
        assert rd.ok is True
        assert "بخش اول" in rd.output
        assert "تحلیل" in rd.output
        assert "متن تکمیلی پروژه" in rd.output
    finally:
        coord.set_handler(None)

    # Incremental long-form Markdown editing
    md_file = tmp_path / "article.md"
    coord.set_handler(lambda _req: True)
    try:
        assert text_document_edit(str(md_file), "append", "# فصل اول\nمقدمه مقاله").ok is True
        assert text_document_edit(str(md_file), "append", "## نتیجه‌گیری\nجمع‌بندی").ok is True
        assert (
            text_document_edit(
                str(md_file),
                "insert_under_heading",
                content="- نکته‌ی کلیدی پژوهش",
                search_text="فصل اول",
            ).ok
            is True
        )
        assert (
            text_document_edit(
                str(md_file),
                "replace_text",
                content="جمع‌بندی نهایی",
                search_text="جمع‌بندی",
            ).ok
            is True
        )
        st = text_document_edit(str(md_file), "stats")
        assert st.ok is True
        assert st.data["words"] >= 8
        assert "# فصل اول" in md_file.read_text(encoding="utf-8")
        assert "جمع‌بندی نهایی" in md_file.read_text(encoding="utf-8")
    finally:
        coord.set_handler(None)

    # Chunked long dictation preserves clipboard & delivers full 9000+ chars in order
    long_persian = ("این یک متن طولانی فارسی برای آزمایش دیکته است.\n" * 200).strip()
    assert len(long_persian) > 7000
    state = {"cb": "متن قبلی کاربر"}
    delivered: list[str] = []

    mode = type_unicode_with_clipboard_restore(
        long_persian,
        get_cb=lambda: state["cb"],
        set_cb=lambda v: state.__setitem__("cb", v) is None or True,
        paste_fn=lambda: delivered.append(state["cb"]),
    )
    assert mode == "clipboard"
    assert len(delivered) >= 2
    assert "".join(delivered) == long_persian
    assert state["cb"] == "متن قبلی کاربر"


def test_zero_vision_describe_screen_and_computer_use_without_vision_api() -> None:
    # 1) describe_screen works with ZERO Vision LLM configured (Ollama text-only / None llm)
    res_no_llm = describe_screen(mode="auto", ctx=ToolContext(settings=Settings(provider="ollama")))
    assert res_no_llm.ok is True
    assert res_no_llm.data["mode"] == "zero_vision_structure"

    # 2) describe_screen seamlessly falls back to structure when Vision API throws an error
    class _BrokenVisionLLM:
        def describe_image(self, image_base64_png: str, prompt: str) -> str:
            del image_base64_png, prompt
            raise RuntimeError("Vision endpoint blocked")

    res_fallback = describe_screen(
        ctx=ToolContext(
            settings=Settings(provider="openai", model_name="gpt-4o-mini"),
            llm=_BrokenVisionLLM(),
        )
    )
    assert res_fallback.ok is True
    assert res_fallback.data["mode"] == "zero_vision_fallback"

    # 3) Zero-vision report combines UIA + Browser context cleanly
    rep = build_zero_vision_screen_report(
        snapshot={
            "active_window": {"title": "نرم‌افزار حسابداری جدید", "process": "acc.exe"},
            "open_windows": [],
            "managed_browser": None,
            "system": "CPU 10%",
        },
        uia_map="[@w1] [Button] 'ثبت فاکتور' @(300,200)",
        browser_map='[@e1] [button] "تایید"',
    )
    assert "@w1" in rep and "@e1" in rep and "حسابداری" in rep

    # 4) ComputerUseRunner must solve an unknown screen WITHOUT ever invoking Vision describe_image
    calls: list[list[dict[str, Any]]] = []

    class _TextOnlyLLM:
        def complete(self, messages: list[dict[str, Any]], **_kw: Any) -> LLMResponse:
            calls.append(messages)
            if len(calls) == 1:
                return LLMResponse(
                    content=json.dumps(
                        {
                            "thought": "دکمه‌ی ثبت با کلید اینتر یا صبر روی فرم ناشناخته",
                            "action": "wait",
                            "args": {"ms": 50},
                        }
                    )
                )
            return LLMResponse(
                content=json.dumps(
                    {
                        "thought": "عملیات بدون مدل تصویر انجام شد",
                        "action": "done",
                        "summary": "در برنامه‌ی ناشناخته بدون Vision API انجام شد.",
                    }
                )
            )

        def describe_image(self, _img: str, _prompt: str) -> str:
            raise AssertionError(
                "Vision API must NOT be called when zero-vision UIA/DOM structure exists!"
            )

    runner = ComputerUseRunner(
        settings=Settings(provider="openai", model_name="gpt-4o-mini"),
        max_steps=5,
        screenshot_fn=lambda: {"image_base64": "ZmFrZQ=="},
        uia_inspect_fn=lambda _w: "[@w1] [Button] 'ثبت نهایی' id='btnSubmit' @(500,320)",
    )
    out = runner.run("روی ثبت نهایی در برنامه‌ی ناشناخته بزن", llm=_TextOnlyLLM())
    assert out.ok is True
    assert len(calls) == 2
    assert "@w1" in calls[0][1]["content"]


def test_stage16_tools_registered_and_prompts_updated() -> None:
    registry = build_default_registry()
    assert registry.validate_all_schemas() == []
    assert len(build_gemini_function_declarations(registry)) == len(registry.list_tools())
    names = {spec.name for spec in registry.list_tools()}
    for tool_name in (
        "excel_summary_pivot",
        "text_document_edit",
        "browser_map_screen",
        "browser_select_option",
        "browser_scroll_page",
        "uia_map_screen",
    ):
        assert tool_name in names

    prompt = build_system_prompt()
    assert "browser_map_screen" in prompt
    assert "uia_map_screen" in prompt
    assert "text_document_edit" in prompt
    assert "excel_summary_pivot" in prompt
