"""Stage 15 tests: Specialized profession workflows (Dev, Data/Finance, Office/Docs, Design, SysAdmin)."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

from PIL import Image

from minevoice.agent.gemini_live import build_gemini_function_declarations
from minevoice.agent.prompts import build_system_prompt
from minevoice.config import PROFESSION_PROFILES, Settings, load_settings, save_settings
from minevoice.paths import AppPaths
from minevoice.safety import get_confirmation_coordinator
from minevoice.tools.catalog import build_default_registry
from minevoice.tools.data_tools import (
    analyze_csv_or_json,
    persian_calendar_convert,
    query_sqlite_readonly,
    spreadsheet_xlsx_tool,
)
from minevoice.tools.developer import (
    code_grep,
    git_project_op,
    http_api_request,
    inspect_ports_and_processes,
    project_run_checks,
)
from minevoice.tools.documents import (
    convert_text_encoding_or_format,
    docx_document_tool,
    generate_report_html_or_pdf,
)
from minevoice.tools.media_pro import image_process_tool, network_diagnostics
from minevoice.tools.registry import ToolContext
from minevoice.tools.system import set_profession_profile


def test_developer_git_grep_checks_and_ports(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "app.py").write_text("def greet():\n    return 'salam minevoice'\n", encoding="utf-8")
    (repo / "node_modules").mkdir()
    (repo / "node_modules" / "skip.py").write_text("salam minevoice\n", encoding="utf-8")

    grep_res = code_grep("salam", root=str(repo), file_glob="*.py")
    assert grep_res.ok is True
    assert "app.py:2" in grep_res.output
    assert "skip.py" not in grep_res.output

    subprocess.run(["git", "-C", str(repo), "init"], check=True, capture_output=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.email", "dev@example.com"], check=True)
    subprocess.run(["git", "-C", str(repo), "config", "user.name", "Dev"], check=True)

    coord = get_confirmation_coordinator()
    coord.set_handler(lambda _req: True)
    try:
        assert git_project_op(str(repo), "add_all").ok is True
        commit_ok = git_project_op(str(repo), "commit", "Initial commit")
        assert commit_ok.ok is True
    finally:
        coord.set_handler(None)

    coord.set_handler(lambda _req: False)
    try:
        assert git_project_op(str(repo), "commit", "Blocked commit").ok is False
    finally:
        coord.set_handler(None)

    log_res = git_project_op(str(repo), "log", "5")
    assert log_res.ok is True
    assert "Initial commit" in log_res.output
    assert git_project_op(str(repo), "status").ok is True
    assert git_project_op(str(repo), "branches").ok is True

    check_ok = project_run_checks(str(repo), "python -c \"print('checks_passed')\"")
    assert check_ok.ok is True
    assert "checks_passed" in check_ok.output

    check_blocked = project_run_checks(str(repo), "python -c '1' && echo pwn")
    assert check_blocked.ok is False

    ports_res = inspect_ports_and_processes(name_filter="python")
    assert ports_res.ok is True


def test_http_api_request_and_network_diagnostics() -> None:
    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            payload = json.dumps({"status": "ok", "service": "minevoice"}).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode("utf-8")
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"echo": body}).encode("utf-8"))

        def log_message(self, format: str, *args: object) -> None:
            del format, args

    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    coord = get_confirmation_coordinator()
    try:
        get_res = http_api_request(f"http://127.0.0.1:{port}/health", method="GET")
        assert get_res.ok is True
        assert '"status": "ok"' in get_res.output

        coord.set_handler(lambda _req: False)
        post_denied = http_api_request(
            f"http://127.0.0.1:{port}/items", method="POST", body_json='{"a":1}'
        )
        assert post_denied.ok is False

        coord.set_handler(lambda _req: True)
        post_ok = http_api_request(
            f"http://127.0.0.1:{port}/items", method="POST", body_json='{"a":1}'
        )
        assert post_ok.ok is True
        assert post_ok.data["status_code"] == 201

        net_res = network_diagnostics(target="127.0.0.1", port=port)
        assert net_res.ok is True
        assert net_res.data["tcp_ms"] is not None
    finally:
        coord.set_handler(None)
        server.shutdown()
        server.server_close()


def test_data_finance_sqlite_xlsx_and_jalali(tmp_path: Path) -> None:
    csv_path = tmp_path / "sales.csv"
    csv_path.write_text(
        "category,amount\nفروش,100\nفروش,200\nخدمات,150\n",
        encoding="utf-8-sig",
    )
    prof_res = analyze_csv_or_json(str(csv_path), group_by="category", value_col="amount")
    assert prof_res.ok is True
    assert prof_res.data["row_count"] == 3
    assert prof_res.data["profiles"]["amount"]["sum"] == 450.0
    assert prof_res.data["groups"][0]["group"] == "فروش"
    assert prof_res.data["groups"][0]["sum"] == 300.0

    db_file = tmp_path / "ledger.sqlite"
    conn = sqlite3.connect(db_file)
    conn.execute("CREATE TABLE invoices (id INTEGER PRIMARY KEY, client TEXT, total REAL);")
    conn.execute(
        "INSERT INTO invoices (client, total) VALUES ('شرکت الف', 500000), ('شرکت ب', 250000);"
    )
    conn.commit()
    conn.close()

    sql_ok = query_sqlite_readonly(
        str(db_file), "SELECT client, total FROM invoices ORDER BY total DESC;"
    )
    assert sql_ok.ok is True
    assert sql_ok.data["row_count"] == 2
    assert "شرکت الف" in sql_ok.output

    assert query_sqlite_readonly(str(db_file), "DROP TABLE invoices").ok is False
    assert query_sqlite_readonly(str(db_file), "SELECT 1; DELETE FROM invoices").ok is False

    xlsx_path = tmp_path / "report.xlsx"
    rows = [["نام کالا", "تعداد", "مبلغ"], ["لپ‌تاپ", 2, 85000000], ["ماوس", 5, 2500000]]
    make_res = spreadsheet_xlsx_tool(
        "create", str(xlsx_path), sheet_name="فروش", rows_json=json.dumps(rows)
    )
    assert make_res.ok is True
    sheets_res = spreadsheet_xlsx_tool("sheets", str(xlsx_path))
    assert sheets_res.ok is True
    assert "فروش" in sheets_res.data["sheets"]
    read_res = spreadsheet_xlsx_tool("read", str(xlsx_path), sheet_name="فروش")
    assert read_res.ok is True
    assert read_res.data["rows"][1][0] == "لپ‌تاپ"
    assert read_res.data["rows"][1][2] == "85000000"

    j_res = persian_calendar_convert("1403/01/01")
    assert j_res.ok is True
    assert j_res.data["gregorian"] == "2024-03-20"
    g_res = persian_calendar_convert("2025-03-21")
    assert g_res.ok is True
    assert g_res.data["jalali"] == "1404/01/01"
    leap_res = persian_calendar_convert("1399-12-30")
    assert leap_res.ok is True
    assert leap_res.data["gregorian"] == "2021-03-20"


def test_documents_and_image_tools(tmp_path: Path) -> None:
    docx_path = tmp_path / "letter.docx"
    mk_doc = docx_document_tool(
        "create",
        str(docx_path),
        title="نامه‌ی رسمی",
        content_markdown="## موضوع: همکاری فنی\n- بند اول قرارداد\nمتن پایانی نامه.",
    )
    assert mk_doc.ok is True
    rd_doc = docx_document_tool("read", str(docx_path))
    assert rd_doc.ok is True
    assert "نامه‌ی رسمی" in rd_doc.output
    assert "بند اول قرارداد" in rd_doc.output

    html_path = tmp_path / "summary.html"
    rep_res = generate_report_html_or_pdf(
        title="گزارش مالی سه‌ماهه",
        body_markdown="# خلاصه\n| بخش | مبلغ |\n| --- | --- |\n| فروش | **۱۰۰ میلیون** |",
        output_path=str(html_path),
        rtl=True,
    )
    assert rep_res.ok is True
    html_text = html_path.read_text(encoding="utf-8")
    assert 'dir="rtl"' in html_text
    assert "گزارش مالی سه‌ماهه" in html_text

    src_json = tmp_path / "items.json"
    src_json.write_text('[{"name": "سلام", "qty": 3}]', encoding="utf-8")
    dst_csv = tmp_path / "items.csv"
    assert convert_text_encoding_or_format(str(src_json), str(dst_csv), "json_to_csv").ok is True
    assert dst_csv.read_bytes().startswith(b"\xef\xbb\xbf")  # utf-8-sig BOM for Excel
    dst_xlsx = tmp_path / "items.xlsx"
    assert convert_text_encoding_or_format(str(dst_csv), str(dst_xlsx), "csv_to_xlsx").ok is True
    assert dst_xlsx.exists()

    img_src = tmp_path / "sample.png"
    Image.new("RGBA", (400, 200), (14, 165, 233, 255)).save(img_src)
    insp = image_process_tool(str(img_src), "inspect")
    assert insp.ok is True
    assert insp.data["width"] == 400 and insp.data["height"] == 200

    img_jpg = tmp_path / "resized.jpg"
    resz = image_process_tool(str(img_src), "resize", dst_path=str(img_jpg), width=200, quality=85)
    assert resz.ok is True
    assert resz.data["width"] == 200 and resz.data["height"] == 100
    assert img_jpg.exists()


def test_profession_profiles_registry_and_settings(isolated_paths: AppPaths) -> None:
    settings = Settings(profession_profile="developer")
    save_settings(settings, isolated_paths)
    reloaded = load_settings(isolated_paths)
    assert reloaded.profession_profile == "developer"

    prompt = build_system_prompt(profession_profile="developer")
    assert PROFESSION_PROFILES["developer"].label_fa in prompt
    assert "git_project_op" in prompt

    sw = set_profession_profile("حسابداری", ctx=ToolContext(settings=reloaded))
    assert sw.ok is True
    assert reloaded.profession_profile == "data_analyst"

    registry = build_default_registry()
    assert registry.validate_all_schemas() == []
    names = {spec.name for spec in registry.list_tools()}
    for expected in (
        "git_project_op",
        "code_grep",
        "project_run_checks",
        "http_api_request",
        "inspect_ports_and_processes",
        "analyze_csv_or_json",
        "query_sqlite_readonly",
        "spreadsheet_xlsx_tool",
        "persian_calendar_convert",
        "docx_document_tool",
        "generate_report_html_or_pdf",
        "convert_text_encoding_or_format",
        "image_process_tool",
        "network_diagnostics",
        "browser_extract_structured",
        "set_profession_profile",
    ):
        assert expected in names

    # Ensure every specialized tool schema converts cleanly for both OpenAI & Gemini Live
    assert len(registry.openai_tools()) == len(names)
    decls = build_gemini_function_declarations(registry)
    assert len(decls) == len(names)
