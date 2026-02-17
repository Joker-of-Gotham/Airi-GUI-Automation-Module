"""Automated test suite for tool dispatch, smart-map, and office tools.

Run:  cd F:\local-gui && python -m tests.test_tools
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import traceback
from pathlib import Path

# ── Bootstrap ──────────────────────────────────────────────────────
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from src.tools import register_all, call, _smart_map, _SIG_CACHE

register_all()

DESKTOP = Path(os.path.expanduser("~/Desktop"))
TEST_DIR = DESKTOP / "LV_Test_AUTO"
PASS = 0
FAIL = 0
ERRORS: list[str] = []


def ok(name: str):
    global PASS
    PASS += 1
    print(f"  [OK]   {name}")


def fail(name: str, detail: str = ""):
    global FAIL
    FAIL += 1
    msg = f"  [FAIL] {name}"
    if detail:
        msg += f"  →  {detail}"
    print(msg)
    ERRORS.append(msg)


# ═══════════════════════════════════════════════════════════════════
#  Section 1:  _smart_map — arg name mapping for EVERY tool
# ═══════════════════════════════════════════════════════════════════
def test_smart_map():
    print("\n=== 1. Smart-map arg name mapping ===")

    cases: list[tuple[str, dict, dict]] = [
        # (tool_name, llm_args, expected_subset)

        # ── Office create ──
        ("create_docx", {"output_path": "a.docx", "content": [{"type": "heading"}]},
         {"path": "a.docx", "content": [{"type": "heading"}]}),
        ("create_docx", {"file_path": "b.docx", "title": "T"},
         {"path": "b.docx", "title": "T"}),
        ("create_docx", {"save_path": "c.docx", "body": "hello"},
         {"path": "c.docx", "body": "hello"}),
        ("create_xlsx", {"destination": "d.xlsx", "sheets": [{}]},
         {"path": "d.xlsx", "sheets": [{}]}),
        ("create_pptx", {"target": "e.pptx", "slides": [{}]},
         {"path": "e.pptx", "slides": [{}]}),

        # ── Office convert ──
        ("docx_to_pdf", {"source": "a.docx", "destination": "a.pdf"},
         {"input_path": "a.docx", "output_path": "a.pdf"}),
        ("docx_to_pdf", {"path": "b.docx", "output": "b.pdf"},
         {"input_path": "b.docx", "output_path": "b.pdf"}),
        ("docx_to_pdf", {"src": "c.docx", "dest": "c.pdf"},
         {"input_path": "c.docx", "output_path": "c.pdf"}),
        ("docx_to_pdf", {"input": "d.docx", "target": "d.pdf"},
         {"input_path": "d.docx", "output_path": "d.pdf"}),
        ("xlsx_to_pdf", {"source_path": "x.xlsx", "result_path": "x.pdf"},
         {"input_path": "x.xlsx", "output_path": "x.pdf"}),
        ("pptx_to_pdf", {"source": "p.pptx", "dest": "p.pdf"},
         {"input_path": "p.pptx", "output_path": "p.pdf"}),

        # ── Hotkey / clipboard ──
        ("inject_hotkey", {"keys": "F"}, {"key": "F"}),
        ("inject_hotkey", {"hotkey": "ENTER"}, {"key": "ENTER"}),
        ("inject_type", {"text": "hello"}, {"content": "hello"}),
        ("inject_type", {"data": "world"}, {"content": "world"}),

        # ── File system ──
        ("write_file", {"file_path": "/tmp/x", "data": "abc"},
         {"path": "/tmp/x", "content": "abc"}),
        ("read_file", {"file": "/tmp/x"}, {"path": "/tmp/x"}),
        ("ensure_dir", {"file_path": "/tmp/d"}, {"path": "/tmp/d"}),
        ("file_exists", {"file": "/tmp/x"}, {"path": "/tmp/x"}),
        ("move_file", {"source": "a", "destination": "b"},
         {"src": "a", "dst": "b"}),
        ("copy_file", {"source": "a", "target": "b"},
         {"src": "a", "dst": "b"}),

        # ── Shell ──
        ("run_command", {"cmd": "echo hi"}, {"command": "echo hi"}),

        # ── Web ──
        ("web_search", {"keyword": "test"}, {"query": "test"}),
        ("web_fetch_content", {"link": "http://x"}, {"url": "http://x"}),
        ("web_download_file", {"link": "http://x", "destination": "f"},
         {"url": "http://x", "save_path": "f"}),
        ("web_screenshot", {"address": "http://x", "destination": "f"},
         {"url": "http://x", "save_path": "f"}),

        # ── Internal args pass-through ──
        ("web_search", {"query": "q", "_query_context": "ctx"},
         {"query": "q", "_query_context": "ctx"}),
    ]

    for tool, inp, expected in cases:
        label = f"smart_map({tool}, {list(inp.keys())})"
        try:
            result = _smart_map(tool, inp)
            for k, v in expected.items():
                if result.get(k) != v:
                    fail(label, f"expected {k}={v!r}, got {result.get(k)!r}")
                    break
            else:
                ok(label)
        except Exception as e:
            fail(label, f"EXCEPTION: {e}")


# ═══════════════════════════════════════════════════════════════════
#  Section 2:  Actual tool execution (file + office)
# ═══════════════════════════════════════════════════════════════════
def test_tool_execution():
    print("\n=== 2. Tool execution ===")
    td = str(TEST_DIR)

    # Ensure test dir
    r = call("ensure_dir", path=td)
    _err = r.get("error", "") if isinstance(r, dict) else ""
    if not _err and Path(td).is_dir():
        ok("ensure_dir")
    else:
        fail("ensure_dir", str(r))
        return

    # ── fs.write_file ──
    p = f"{td}/test.txt"
    r = call("write_file", path=p, content="hello world")
    if Path(p).exists() and "hello world" in Path(p).read_text():
        ok("write_file")
    else:
        fail("write_file", str(r))

    # ── fs.read_file ──
    r = call("read_file", path=p)
    if isinstance(r, str) and "hello" in r:
        ok("read_file")
    elif isinstance(r, dict) and "hello" in str(r):
        ok("read_file")
    else:
        fail("read_file", str(r)[:100])

    # ── fs.file_exists ──
    r = call("file_exists", path=p)
    if r is True or (isinstance(r, dict) and r.get("exists")):
        ok("file_exists (true)")
    else:
        fail("file_exists (true)", str(r))

    r = call("file_exists", path=f"{td}/nonexistent_42")
    if r is False or (isinstance(r, dict) and not r.get("exists", True)):
        ok("file_exists (false)")
    else:
        fail("file_exists (false)", str(r))

    # ── fs.list_dir ──
    r = call("list_dir", path=td)
    if isinstance(r, list) and len(r) > 0:
        ok("list_dir")
    elif isinstance(r, dict) and r.get("items"):
        ok("list_dir")
    else:
        fail("list_dir", str(r)[:100])

    # ── fs.copy_file ──
    p2 = f"{td}/test_copy.txt"
    r = call("copy_file", src=p, dst=p2)
    if Path(p2).exists():
        ok("copy_file")
    else:
        fail("copy_file", str(r))

    # ── fs.move_file ──
    p3 = f"{td}/test_moved.txt"
    r = call("move_file", src=p2, dst=p3)
    if Path(p3).exists() and not Path(p2).exists():
        ok("move_file")
    else:
        fail("move_file", str(r))

    # ── office.create_docx (with title type) ──
    docx_path = f"{td}/test.docx"
    r = call("create_docx", path=docx_path, content=[
        {"type": "title", "text": "Test Title"},
        {"type": "heading", "text": "Section 1", "level": 2},
        {"type": "paragraph", "text": "Body text here."},
        {"type": "table", "headers": ["A", "B"],
         "rows": [["a1", "b1"], ["a2", "b2"]]},
        {"type": "table", "headers": ["X"], "rows": 3},  # rows=int (defensive)
        {"type": "list", "items": ["one", "two"], "ordered": True},
    ])
    if r.get("ok") and Path(docx_path).exists():
        ok("create_docx (rich content)")
    else:
        fail("create_docx", str(r))

    # ── office.create_docx with title/body shorthand ──
    docx2 = f"{td}/test2.docx"
    r = call("create_docx", path=docx2, title="Title Only", body="Some body")
    if r.get("ok") and Path(docx2).exists():
        ok("create_docx (title+body)")
    else:
        fail("create_docx (title+body)", str(r))

    # ── office.docx_to_pdf (with standard args) ──
    pdf_path = f"{td}/test.pdf"
    r = call("docx_to_pdf", input_path=docx_path, output_path=pdf_path)
    if r.get("ok") and Path(pdf_path).exists():
        ok("docx_to_pdf (standard args)")
    else:
        fail("docx_to_pdf (standard args)", str(r))

    # ── office.docx_to_pdf (with smart-mapped args) ──
    # Small delay to let Word COM release from previous conversion
    import time; time.sleep(2)
    pdf2 = f"{td}/test2.pdf"
    r = call("docx_to_pdf", source=docx2, destination=pdf2)
    if r.get("ok") and Path(pdf2).exists():
        ok("docx_to_pdf (source/destination)")
    else:
        fail("docx_to_pdf (source/destination)", str(r))

    # ── office.create_xlsx ──
    xlsx_path = f"{td}/test.xlsx"
    r = call("create_xlsx", path=xlsx_path, sheets=[{
        "name": "Sheet1",
        "headers": ["Date", "Category", "Amount"],
        "rows": [
            ["2025-01-01", "Food", 50],
            ["2025-01-02", "Transport", 20],
            ["2025-01-03", "Food", 35],
        ],
        "formulas": {"C5": "=SUM(C2:C4)"},
        "freeze_row": 1,
    }])
    if r.get("ok") and Path(xlsx_path).exists():
        ok("create_xlsx")
    else:
        fail("create_xlsx", str(r))

    # ── office.create_pptx ──
    pptx_path = f"{td}/test.pptx"
    r = call("create_pptx", path=pptx_path, slides=[
        {"title": "Page 1", "body": ["First slide"]},
        {"title": "Page 2", "body": ["Item A", "Item B", "Item C"]},
        {"title": "Page 3", "body": ["Summary"]},
    ])
    if r.get("ok") and Path(pptx_path).exists():
        ok("create_pptx (3 slides)")
    else:
        fail("create_pptx", str(r))

    # ── shell.run_command ──
    r = call("run_command", command='echo "hello from shell"', shell="powershell")
    out = r.get("stdout", "") if isinstance(r, dict) else ""
    if "hello" in out.lower():
        ok("run_command")
    else:
        fail("run_command", str(r)[:100])

    # ── Verify smart-mapped tool calls work end-to-end ──
    import time; time.sleep(3)
    docx3 = f"{td}/smart_test.docx"
    r = call("create_docx",
             save_path=docx3,  # non-standard arg name
             content=[{"type": "paragraph", "text": "Smart map test"}])
    if r.get("ok") and Path(docx3).exists():
        ok("create_docx (save_path → path)")
    else:
        fail("create_docx (save_path)", str(r))

    pdf3 = f"{td}/smart_test.pdf"
    r = call("docx_to_pdf",
             source=docx3, destination=pdf3)  # non-standard
    if r.get("ok") and Path(pdf3).exists():
        ok("docx_to_pdf (source → input_path)")
    else:
        fail("docx_to_pdf (source → input_path)", str(r))


# ═══════════════════════════════════════════════════════════════════
#  Section 3:  Signature cache completeness
# ═══════════════════════════════════════════════════════════════════
def test_sig_cache():
    print("\n=== 3. Signature cache ===")
    from src.tools import _TOOLS
    for name in _TOOLS:
        if name in _SIG_CACHE:
            ok(f"sig_cache({name})")
        else:
            fail(f"sig_cache({name})", "missing signature")


# ═══════════════════════════════════════════════════════════════════
#  Section 4:  Planner detection rules
# ═══════════════════════════════════════════════════════════════════
def test_planner_detection():
    print("\n=== 4. Planner issue detection ===")
    from src.planner import Planner
    known = Planner._known_tools()

    # 4a: missing_create_before_convert
    phases = [{"name": "P", "steps": [{"name": "S", "actions": [
        {"tool": "office.docx_to_pdf", "args": {"source": "a.docx"}}
    ]}]}]
    issues = Planner._detect_issues(phases, known)
    types = {i["type"] for i in issues}
    if "missing_create_before_convert" in types:
        ok("detect: missing_create_before_convert")
    else:
        fail("detect: missing_create_before_convert", str(types))

    # 4b: duplicate actions
    phases2 = [{"name": "P", "steps": [{"name": "S", "actions": [
        {"tool": "fs.ensure_dir", "args": {"path": "x"}},
        {"tool": "fs.ensure_dir", "args": {"path": "x"}},
    ]}]}]
    issues2 = Planner._detect_issues(phases2, known)
    types2 = {i["type"] for i in issues2}
    if "duplicate_action" in types2:
        ok("detect: duplicate_action")
    else:
        fail("detect: duplicate_action", str(types2))

    # 4c: write_file_for_office
    phases3 = [{"name": "P", "steps": [{"name": "S", "actions": [
        {"tool": "fs.write_file", "args": {"path": "test.docx", "content": "hi"}}
    ]}]}]
    issues3 = Planner._detect_issues(phases3, known)
    types3 = {i["type"] for i in issues3}
    if "write_file_for_office" in types3:
        ok("detect: write_file_for_office")
    else:
        fail("detect: write_file_for_office", str(types3))

    # 4d: missing_artifact_tool
    phases4 = [{"name": "P", "steps": [{"name": "S", "actions": [
        {"tool": "office.docx_to_pdf", "args": {"source": "a.docx"}}
    ]}]}]
    task_spec = {"artifacts": [{"final_path": "C:/test/demo.pptx", "type": "file"}]}
    issues4 = Planner._detect_issues(phases4, known, task_spec=task_spec)
    types4 = {i["type"] for i in issues4}
    if "missing_artifact_tool" in types4:
        ok("detect: missing_artifact_tool (pptx)")
    else:
        fail("detect: missing_artifact_tool", str(types4))

    # 4e: browser_via_process
    phases5 = [{"name": "P", "steps": [{"name": "S", "actions": [
        {"tool": "os.start_process",
         "args": {"executable": "chrome.exe",
                  "args": ["https://google.com"]}}
    ]}]}]
    issues5 = Planner._detect_issues(phases5, known)
    types5 = {i["type"] for i in issues5}
    if "browser_via_process" in types5:
        ok("detect: browser_via_process")
    else:
        fail("detect: browser_via_process", str(types5))

    # 4f: auto_fix for duplicate + write_file_for_office
    phases6 = [{"name": "P", "steps": [{"name": "S", "actions": [
        {"tool": "fs.write_file", "args": {"path": "test.pptx", "content": "hi"}},
        {"tool": "fs.ensure_dir", "args": {"path": "x"}},
        {"tool": "fs.ensure_dir", "args": {"path": "x"}},
    ]}]}]
    issues6 = Planner._detect_issues(phases6, known)
    fixed_phases, fixed_ids = Planner._auto_fix(phases6, issues6, known)
    acts = fixed_phases[0]["steps"][0]["actions"]
    # write_file_for_office should be replaced with create_pptx
    if acts[0]["tool"] == "office.create_pptx":
        ok("auto_fix: write_file → create_pptx")
    else:
        fail("auto_fix: write_file → create_pptx", acts[0]["tool"])
    # duplicate should be removed
    if len(acts) == 2:
        ok("auto_fix: duplicate removed")
    else:
        fail("auto_fix: duplicate removed", f"len={len(acts)}")


# ═══════════════════════════════════════════════════════════════════
#  Section 5:  SKILL_MAP completeness
# ═══════════════════════════════════════════════════════════════════
def test_skill_map():
    print("\n=== 5. SKILL_MAP completeness ===")
    from src.executor import SKILL_MAP
    from src.tools import _TOOLS

    for skill, tool_name in SKILL_MAP.items():
        if tool_name in _TOOLS:
            ok(f"SKILL_MAP({skill} → {tool_name})")
        else:
            fail(f"SKILL_MAP({skill} → {tool_name})", "tool not registered")


# ═══════════════════════════════════════════════════════════════════
#  Cleanup + summary
# ═══════════════════════════════════════════════════════════════════
def cleanup():
    if TEST_DIR.exists():
        shutil.rmtree(TEST_DIR, ignore_errors=True)


def main():
    global PASS, FAIL
    print("=" * 60)
    print("  LocalVision Automated Tool Tests")
    print("=" * 60)

    cleanup()

    try:
        test_smart_map()
        test_tool_execution()
        test_sig_cache()
        test_planner_detection()
        test_skill_map()
    except Exception:
        traceback.print_exc()
        FAIL += 1
        ERRORS.append(f"UNHANDLED EXCEPTION: {traceback.format_exc()}")

    cleanup()

    print("\n" + "=" * 60)
    print(f"  Results:  {PASS} passed,  {FAIL} failed")
    print("=" * 60)
    if ERRORS:
        print("\n  Failures:")
        for e in ERRORS:
            print(f"  {e}")
    print()
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
