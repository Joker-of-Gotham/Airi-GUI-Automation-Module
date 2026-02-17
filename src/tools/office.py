"""Office document creation tools (Word, Excel, PowerPoint).

Comprehensive structured-content API so the planner can produce complex
documents purely through tool calls.

=== create_docx content blocks ===
  {"type":"heading", "text":"...", "level":1}
  {"type":"paragraph", "text":"...", "bold":true, "italic":false,
   "font_size":12, "font_name":"Arial", "color":"#333333", "align":"center"}
  {"type":"table", "headers":["A","B"], "rows":[["a","b"]],
   "col_widths_cm":[5,8], "style":"Table Grid"}
  {"type":"list", "items":["a","b"], "ordered":false}
  {"type":"image", "path":"C:/x.png", "width_cm":15}
  {"type":"page_break"}

=== create_xlsx sheet dict ===
  { "name", "headers", "rows", "column_widths", "freeze_row",
    "formulas":{"C2":"=SUM(A2:B2)"},
    "styles":{"A1:B1":{"bold":true,"fill":"#4472C4","font_color":"#FFFFFF"}},
    "merge_cells":["A1:C1"],
    "auto_filter":"A1:D20",
    "data_validation":{"B2:B100":{"type":"list","values":["Yes","No"]}},
    "conditional_format":[{"range":"C2:C100","type":"cell","op":">","val":90,"fill":"#00B050"}],
    "charts":[{"type":"bar","title":"Chart","data":"B1:B10","cats":"A1:A10","position":"E2"}]
  }

=== create_pptx slide dict ===
  Simple: {"title":"...", "body":["p1","p2"]}
  Rich:   {"layout":"blank", "background":"#1F2937",
           "elements":[
             {"type":"textbox","text":"...","left":2,"top":1,"width":20,"height":3,
              "font_size":36,"bold":true,"color":"#FFFFFF","align":"center","font":"Arial"},
             {"type":"shape","shape":"rectangle","left":1,"top":5,"width":8,"height":4,
              "fill":"#4472C4","text":"Label","font_size":14,"color":"#FFFFFF"},
             {"type":"image","path":"C:/x.png","left":5,"top":3,"width":15},
             {"type":"table","headers":[...],"rows":[...],"left":1,"top":5,"width":22,"height":8}
           ]}
  (all position/size values in cm)
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import src.tools as registry

logger = logging.getLogger("localvision.tools.office")


def _norm_color(c: Any) -> str:
    """Normalize a color value to aRGB hex (8 chars, no #).

    Handles: '#4472C4' → 'FF4472C4', '#FFF' → 'FFFFFFFF',
             '4472C4' → 'FF4472C4', 'FF4472C4' → 'FF4472C4'
    """
    if not isinstance(c, str) or not c:
        return "FF000000"
    c = c.strip().lstrip("#")
    if len(c) == 3:
        c = "".join(ch * 2 for ch in c)  # FFF → FFFFFF
    if len(c) == 6:
        c = "FF" + c  # RRGGBB → FFRRGGBB
    if len(c) != 8:
        return "FF000000"
    return c.upper()


def _ensure_parent(path: str) -> Path:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _hex_to_rgb(hex_str: str) -> tuple[int, int, int]:
    """Convert '#RRGGBB' to (R, G, B) tuple."""
    h = hex_str.lstrip("#")
    if len(h) == 6:
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return 0, 0, 0


# ═════════════════════════════════════════════════════════════════════
#  WORD (python-docx)
# ═════════════════════════════════════════════════════════════════════

def _docx_apply_paragraph_format(para: Any, block: dict) -> None:
    """Apply font/alignment settings to a paragraph."""
    from docx.shared import Pt, RGBColor
    from docx.enum.text import WD_ALIGN_PARAGRAPH

    align_map = {
        "left": WD_ALIGN_PARAGRAPH.LEFT,
        "center": WD_ALIGN_PARAGRAPH.CENTER,
        "right": WD_ALIGN_PARAGRAPH.RIGHT,
        "justify": WD_ALIGN_PARAGRAPH.JUSTIFY,
    }
    align = block.get("align")
    if align and align in align_map:
        para.alignment = align_map[align]

    for run in para.runs:
        if block.get("bold") is not None:
            run.bold = bool(block["bold"])
        if block.get("italic") is not None:
            run.italic = bool(block["italic"])
        if block.get("underline"):
            run.underline = True
        if block.get("font_size"):
            run.font.size = Pt(float(block["font_size"]))
        if block.get("font_name"):
            run.font.name = block["font_name"]
        if block.get("color"):
            r, g, b = _hex_to_rgb(block["color"])
            run.font.color.rgb = RGBColor(r, g, b)


def _build_docx_table(doc: Any, block: dict) -> None:
    """Add a table to a Word document."""
    from docx.shared import Pt, Cm

    headers = block.get("headers") or []
    rows = block.get("rows") or []

    # Defensive: LLM sometimes passes an int (row count) instead of a list
    if not isinstance(headers, list):
        headers = []
    if not isinstance(rows, list):
        rows = []
    # Ensure every row is a list/tuple
    rows = [r for r in rows if isinstance(r, (list, tuple))]

    if not headers and not rows:
        return
    n_cols = len(headers) if headers else (len(rows[0]) if rows else 0)
    if n_cols == 0:
        return

    style = block.get("style", "Table Grid")
    all_rows = [headers] + rows if headers else rows
    table = doc.add_table(rows=len(all_rows), cols=n_cols, style=style)

    col_widths = block.get("col_widths_cm") or []
    if isinstance(col_widths, (int, float)):
        col_widths = []
    if col_widths:
        for ci, w in enumerate(col_widths):
            if ci < n_cols:
                table.columns[ci].width = Cm(float(w))

    for r_idx, row_data in enumerate(all_rows):
        if not isinstance(row_data, (list, tuple)):
            continue
        for c_idx in range(n_cols):
            cell = table.cell(r_idx, c_idx)
            val = row_data[c_idx] if c_idx < len(row_data) else ""
            cell.text = str(val)
            if r_idx == 0 and headers:
                for run in cell.paragraphs[0].runs:
                    run.bold = True
                    run.font.size = Pt(10)


def _build_docx(doc: Any, content: list[dict]) -> None:
    """Populate a Word document from structured content blocks."""
    from docx.shared import Cm

    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type", "paragraph")

        if btype in ("heading", "title"):
            level = int(block.get("level", 0 if btype == "title" else 1))
            para = doc.add_heading(str(block.get("text", "")), level=min(level, 9))
            _docx_apply_paragraph_format(para, block)

        elif btype == "paragraph":
            para = doc.add_paragraph(str(block.get("text", "")))
            _docx_apply_paragraph_format(para, block)

        elif btype == "table":
            _build_docx_table(doc, block)

        elif btype == "list":
            items = block.get("items") or []
            ordered = block.get("ordered", False)
            style = "List Number" if ordered else "List Bullet"
            for item in items:
                doc.add_paragraph(str(item), style=style)

        elif btype == "image":
            img_path = block.get("path", "")
            if img_path and Path(img_path).exists():
                kw: dict[str, Any] = {}
                if block.get("width_cm"):
                    kw["width"] = Cm(float(block["width_cm"]))
                doc.add_picture(img_path, **kw)
            else:
                doc.add_paragraph(f"[Image not found: {img_path}]")

        elif btype == "page_break":
            doc.add_page_break()

        else:
            doc.add_paragraph(str(block.get("text", "")))


# ═════════════════════════════════════════════════════════════════════
#  EXCEL (openpyxl)
# ═════════════════════════════════════════════════════════════════════

def _xl_parse_range(range_str: str) -> tuple[str, str]:
    """Split 'A1:B5' into ('A1', 'B5')."""
    parts = range_str.split(":")
    if len(parts) == 2:
        return parts[0].strip(), parts[1].strip()
    return parts[0].strip(), parts[0].strip()


def _xl_apply_styles(ws: Any, styles: dict) -> None:
    """Apply style dicts to cell ranges.

    styles: {"A1:B1": {"bold":true, "fill":"#4472C4", "font_color":"#FFF",
                        "font_size":12, "number_format":"#,##0.00",
                        "align":"center", "valign":"center", "wrap":true,
                        "border":true, "italic":true}}
    """
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

    thin_side = Side(style="thin")
    for rng, sty in styles.items():
        if not isinstance(sty, dict):
            continue
        start, end = _xl_parse_range(rng)
        for row in ws[start:end]:
            cells = row if hasattr(row, "__iter__") else [row]
            for cell in cells:
                if sty.get("bold") or sty.get("italic") or sty.get("font_color") or sty.get("font_size"):
                    kwargs: dict[str, Any] = {}
                    if sty.get("bold"):
                        kwargs["bold"] = True
                    if sty.get("italic"):
                        kwargs["italic"] = True
                    if sty.get("font_size"):
                        kwargs["size"] = float(sty["font_size"])
                    if sty.get("font_color"):
                        kwargs["color"] = _norm_color(sty["font_color"])
                    if sty.get("font_name"):
                        kwargs["name"] = sty["font_name"]
                    cell.font = Font(**kwargs)
                if sty.get("fill"):
                    fc = _norm_color(sty["fill"])
                    cell.fill = PatternFill(
                        start_color=fc, end_color=fc,
                        fill_type="solid")
                if sty.get("number_format"):
                    cell.number_format = sty["number_format"]
                if sty.get("align") or sty.get("valign") or sty.get("wrap"):
                    cell.alignment = Alignment(
                        horizontal=sty.get("align"),
                        vertical=sty.get("valign"),
                        wrap_text=bool(sty.get("wrap")))
                if sty.get("border"):
                    cell.border = Border(
                        left=thin_side, right=thin_side,
                        top=thin_side, bottom=thin_side)


def _xl_apply_formulas(ws: Any, formulas: dict) -> None:
    """Write formulas to cells. formulas: {"C2":"=SUM(A2:B2)", "C3":"=A3*B3"}"""
    for cell_ref, formula in formulas.items():
        ws[cell_ref] = str(formula)


def _xl_apply_merge(ws: Any, merges: list) -> None:
    """Merge cell ranges. merges: ["A1:C1", "D5:E5"]"""
    for rng in merges:
        ws.merge_cells(rng)


def _xl_apply_auto_filter(ws: Any, filter_range: str) -> None:
    """Enable auto-filter on a range like 'A1:D20'."""
    ws.auto_filter.ref = filter_range


def _xl_apply_data_validation(ws: Any, validations: dict) -> None:
    """Apply data validation rules.

    validations: {
      "B2:B100": {"type":"list", "values":["Yes","No"]},
      "C2:C100": {"type":"whole", "min":0, "max":100},
      "D2:D100": {"type":"decimal", "min":0.0, "max":1.0}
    }
    """
    from openpyxl.worksheet.datavalidation import DataValidation

    for rng, rule in validations.items():
        if not isinstance(rule, dict):
            continue
        vtype = rule.get("type", "list")

        if vtype == "list":
            values = rule.get("values", [])
            formula = '"' + ",".join(str(v) for v in values) + '"'
            dv = DataValidation(type="list", formula1=formula, allow_blank=True)
        elif vtype in ("whole", "integer"):
            dv = DataValidation(
                type="whole", operator="between",
                formula1=str(rule.get("min", 0)),
                formula2=str(rule.get("max", 100)),
                allow_blank=True)
        elif vtype in ("decimal", "float"):
            dv = DataValidation(
                type="decimal", operator="between",
                formula1=str(rule.get("min", 0)),
                formula2=str(rule.get("max", 100)),
                allow_blank=True)
        elif vtype == "date":
            dv = DataValidation(type="date", allow_blank=True)
        elif vtype == "text_length":
            dv = DataValidation(
                type="textLength", operator="between",
                formula1=str(rule.get("min", 0)),
                formula2=str(rule.get("max", 255)),
                allow_blank=True)
        else:
            continue

        prompt = rule.get("prompt")
        if prompt:
            dv.prompt = prompt
            dv.showInputMessage = True
        error_msg = rule.get("error")
        if error_msg:
            dv.error = error_msg
            dv.showErrorMessage = True

        dv.add(rng)
        ws.add_data_validation(dv)


def _xl_apply_conditional_format(ws: Any, rules: list) -> None:
    """Apply conditional formatting rules.

    rules: [
      {"range":"C2:C100","type":"cell","op":">","val":90,"fill":"#00B050"},
      {"range":"C2:C100","type":"cell","op":"<","val":60,"fill":"#FF0000","font_color":"#FFFFFF"},
      {"range":"B2:B100","type":"text","text":"Fail","fill":"#FF0000"},
      {"range":"D2:D100","type":"color_scale","min_color":"#FF0000","max_color":"#00B050"},
      {"range":"E2:E100","type":"data_bar","color":"#4472C4"},
      {"range":"A2:A100","type":"duplicate","fill":"#FFC000"}
    ]
    """
    from openpyxl.formatting.rule import (
        CellIsRule, FormulaRule, ColorScaleRule, DataBarRule,
    )
    from openpyxl.styles import PatternFill, Font

    for rule in rules:
        if not isinstance(rule, dict):
            continue
        rng = rule.get("range", "")
        rtype = rule.get("type", "cell")

        fill_kw: dict[str, Any] = {}
        font_kw: dict[str, Any] = {}
        if rule.get("fill"):
            c = _norm_color(rule["fill"])
            fill_kw = {"fill": PatternFill(start_color=c, end_color=c, fill_type="solid")}
        if rule.get("font_color"):
            font_kw = {"font": Font(color=_norm_color(rule["font_color"]))}

        if rtype == "cell":
            op_map = {
                ">": "greaterThan", ">=": "greaterThanOrEqual",
                "<": "lessThan", "<=": "lessThanOrEqual",
                "==": "equal", "!=": "notEqual",
                "between": "between",
            }
            op = op_map.get(rule.get("op", ">"), "greaterThan")
            val = rule.get("val", 0)
            val2 = rule.get("val2")
            cr_args: dict[str, Any] = {"operator": op, "formula": [str(val)]}
            if val2 is not None:
                cr_args["formula"] = [str(val), str(val2)]
            cr_args.update(fill_kw)
            cr_args.update(font_kw)
            ws.conditional_formatting.add(rng, CellIsRule(**cr_args))

        elif rtype == "text":
            text = rule.get("text", "")
            formula = f'NOT(ISERROR(SEARCH("{text}",{rng.split(":")[0]})))'
            fr_args: dict[str, Any] = {"formula": [formula]}
            fr_args.update(fill_kw)
            fr_args.update(font_kw)
            ws.conditional_formatting.add(rng, FormulaRule(**fr_args))

        elif rtype == "color_scale":
            min_c = _norm_color(rule.get("min_color", "FF0000"))
            max_c = _norm_color(rule.get("max_color", "00B050"))
            mid_c = rule.get("mid_color")
            cs_args: dict[str, Any] = {
                "start_type": "min", "start_color": min_c,
                "end_type": "max", "end_color": max_c,
            }
            if mid_c:
                cs_args["mid_type"] = "percentile"
                cs_args["mid_value"] = 50
                cs_args["mid_color"] = _norm_color(mid_c)
            ws.conditional_formatting.add(rng, ColorScaleRule(**cs_args))

        elif rtype == "data_bar":
            color = _norm_color(rule.get("color", "4472C4"))
            ws.conditional_formatting.add(rng, DataBarRule(
                start_type="min", end_type="max", color=color))

        elif rtype == "duplicate":
            formula = f"COUNTIF({rng},{rng.split(':')[0]})>1"
            fr_args2: dict[str, Any] = {"formula": [formula]}
            fr_args2.update(fill_kw)
            ws.conditional_formatting.add(rng, FormulaRule(**fr_args2))


def _xl_apply_charts(ws: Any, charts: list) -> None:
    """Add charts to the worksheet.

    charts: [
      {"type":"bar|line|pie|area|scatter","title":"Chart Title",
       "data":"B1:B10","cats":"A1:A10","position":"E2",
       "width":15,"height":10,"style":10,
       "series_names":["Series1"],"stacked":false}
    ]
    """
    from openpyxl.chart import (
        BarChart, LineChart, PieChart, AreaChart, ScatterChart, Reference,
    )

    chart_cls_map = {
        "bar": BarChart, "column": BarChart,
        "line": LineChart,
        "pie": PieChart,
        "area": AreaChart,
        "scatter": ScatterChart,
    }

    for spec in charts:
        if not isinstance(spec, dict):
            continue
        ctype = spec.get("type", "bar").lower()
        cls = chart_cls_map.get(ctype, BarChart)
        chart = cls()

        if spec.get("title"):
            chart.title = spec["title"]
        if spec.get("style"):
            chart.style = int(spec["style"])
        if spec.get("width"):
            chart.width = float(spec["width"])
        if spec.get("height"):
            chart.height = float(spec["height"])

        data_range = spec.get("data", "")
        cats_range = spec.get("cats", "")

        if data_range:
            start, end = _xl_parse_range(data_range)
            from openpyxl.utils.cell import coordinate_from_string
            from openpyxl.utils import column_index_from_string
            sc, sr = coordinate_from_string(start)
            ec, er = coordinate_from_string(end)
            data_ref = Reference(ws, min_col=column_index_from_string(sc),
                                 min_row=int(sr),
                                 max_col=column_index_from_string(ec),
                                 max_row=int(er))
            chart.add_data(data_ref, titles_from_data=True)

        if cats_range:
            start, end = _xl_parse_range(cats_range)
            from openpyxl.utils.cell import coordinate_from_string as _cfs
            from openpyxl.utils import column_index_from_string as _cis
            sc, sr = _cfs(start)
            ec, er = _cfs(end)
            cats_ref = Reference(ws, min_col=_cis(sc),
                                 min_row=int(sr),
                                 max_col=_cis(ec),
                                 max_row=int(er))
            chart.set_categories(cats_ref)

        if spec.get("stacked") and hasattr(chart, "grouping"):
            chart.grouping = "stacked"

        pos = spec.get("position", "E2")
        ws.add_chart(chart, pos)


def _build_xlsx_sheet(ws: Any, sheet: dict) -> None:
    """Populate a worksheet from a comprehensive sheet definition."""
    from openpyxl.styles import Font, Alignment
    from openpyxl.utils import get_column_letter

    headers = sheet.get("headers") or []
    rows = sheet.get("rows") or []
    col_widths = sheet.get("column_widths") or []
    freeze = sheet.get("freeze_row")

    # Defensive: LLM sometimes passes int counts instead of lists
    if not isinstance(headers, list):
        headers = []
    if not isinstance(rows, list):
        rows = []
    rows = [r for r in rows if isinstance(r, (list, tuple))]
    if not isinstance(col_widths, list):
        col_widths = []

    # ── Write headers ──
    start_row = 1
    if headers:
        for c_idx, h in enumerate(headers, start=1):
            cell = ws.cell(row=1, column=c_idx, value=str(h))
            cell.font = Font(bold=True)
            cell.alignment = Alignment(horizontal="center")
        start_row = 2

    # ── Write data rows ──
    for r_idx, row_data in enumerate(rows, start=start_row):
        values = row_data if isinstance(row_data, list) else [row_data]
        for c_idx, val in enumerate(values, start=1):
            ws.cell(row=r_idx, column=c_idx, value=val)

    # ── Column widths ──
    for i, w in enumerate(col_widths, start=1):
        ws.column_dimensions[get_column_letter(i)].width = w

    # ── Freeze panes ──
    if freeze and isinstance(freeze, int) and freeze > 0:
        ws.freeze_panes = ws.cell(row=freeze + 1, column=1)

    # ── Formulas ──
    formulas = sheet.get("formulas")
    if formulas and isinstance(formulas, dict):
        _xl_apply_formulas(ws, formulas)

    # ── Cell styles ──
    styles = sheet.get("styles")
    if styles and isinstance(styles, dict):
        _xl_apply_styles(ws, styles)

    # ── Merge cells ──
    merges = sheet.get("merge_cells")
    if merges and isinstance(merges, list):
        _xl_apply_merge(ws, merges)

    # ── Auto filter ──
    auto_filter = sheet.get("auto_filter")
    if auto_filter and isinstance(auto_filter, str):
        _xl_apply_auto_filter(ws, auto_filter)

    # ── Data validation ──
    validations = sheet.get("data_validation")
    if validations and isinstance(validations, dict):
        _xl_apply_data_validation(ws, validations)

    # ── Conditional formatting ──
    cond_fmt = sheet.get("conditional_format")
    if cond_fmt and isinstance(cond_fmt, list):
        _xl_apply_conditional_format(ws, cond_fmt)

    # ── Charts ──
    charts = sheet.get("charts")
    if charts and isinstance(charts, list):
        _xl_apply_charts(ws, charts)


# ═════════════════════════════════════════════════════════════════════
#  POWERPOINT (python-pptx)
# ═════════════════════════════════════════════════════════════════════

_LAYOUT_MAP: dict[str, int] = {
    "title": 0, "title_content": 1, "section": 2,
    "two_content": 3, "comparison": 4, "title_only": 5,
    "blank": 6,
}

_SHAPE_MAP: dict[str, int] = {}  # populated lazily


def _pptx_get_shape_type(name: str) -> int:
    """Map shape name to MSO auto-shape type id."""
    global _SHAPE_MAP
    if not _SHAPE_MAP:
        from pptx.enum.shapes import MSO_SHAPE
        for attr in dir(MSO_SHAPE):
            if not attr.startswith("_"):
                try:
                    _SHAPE_MAP[attr.lower()] = getattr(MSO_SHAPE, attr)
                except Exception:
                    pass
    aliases = {
        "rectangle": "rectangle", "rect": "rectangle",
        "rounded_rectangle": "rounded_rectangle", "rounded_rect": "rounded_rectangle",
        "circle": "oval", "oval": "oval", "ellipse": "oval",
        "triangle": "isosceles_triangle",
        "arrow_right": "right_arrow", "right_arrow": "right_arrow",
        "arrow_left": "left_arrow", "left_arrow": "left_arrow",
        "arrow_up": "up_arrow", "up_arrow": "up_arrow",
        "arrow_down": "down_arrow", "down_arrow": "down_arrow",
        "diamond": "diamond",
        "star": "star_5_point", "star5": "star_5_point",
        "pentagon": "pentagon", "hexagon": "hexagon",
        "callout": "rounded_rectangular_callout",
        "cloud": "cloud",
    }
    normalized = aliases.get(name.lower(), name.lower())
    return _SHAPE_MAP.get(normalized, _SHAPE_MAP.get("rectangle", 1))


def _pptx_apply_text_format(tf: Any, elem: dict) -> None:
    """Apply rich formatting to all paragraphs/runs in a text frame."""
    from pptx.util import Pt
    from pptx.dml.color import RGBColor
    from pptx.enum.text import PP_ALIGN

    align_map = {
        "left": PP_ALIGN.LEFT, "center": PP_ALIGN.CENTER,
        "right": PP_ALIGN.RIGHT, "justify": PP_ALIGN.JUSTIFY,
    }

    font_size = elem.get("font_size")
    bold = elem.get("bold")
    italic = elem.get("italic")
    underline = elem.get("underline")
    color = elem.get("color")
    font_name = elem.get("font") or elem.get("font_name")
    align = elem.get("align")
    line_spacing = elem.get("line_spacing")

    for para in tf.paragraphs:
        if align and align in align_map:
            para.alignment = align_map[align]
        if line_spacing:
            para.space_after = Pt(float(line_spacing))

        for run in para.runs:
            if font_size:
                run.font.size = Pt(float(font_size))
            if bold is not None:
                run.font.bold = bool(bold)
            if italic is not None:
                run.font.italic = bool(italic)
            if underline:
                run.font.underline = True
            if font_name:
                run.font.name = font_name
            if color:
                r, g, b = _hex_to_rgb(color)
                run.font.color.rgb = RGBColor(r, g, b)


def _pptx_add_textbox(slide: Any, elem: dict) -> None:
    """Add a positioned text box with rich formatting."""
    from pptx.util import Cm

    left = Cm(float(elem.get("left", 1)))
    top = Cm(float(elem.get("top", 1)))
    width = Cm(float(elem.get("width", 20)))
    height = Cm(float(elem.get("height", 3)))

    txBox = slide.shapes.add_textbox(left, top, width, height)
    tf = txBox.text_frame
    tf.word_wrap = True

    text = str(elem.get("text", ""))
    lines = text.split("\n")
    tf.text = lines[0]
    for line in lines[1:]:
        tf.add_paragraph().text = line

    _pptx_apply_text_format(tf, elem)


def _pptx_add_shape(slide: Any, elem: dict) -> None:
    """Add an auto-shape with optional text."""
    from pptx.util import Cm
    from pptx.dml.color import RGBColor

    shape_name = elem.get("shape", "rectangle")
    shape_id = _pptx_get_shape_type(shape_name)

    left = Cm(float(elem.get("left", 1)))
    top = Cm(float(elem.get("top", 1)))
    width = Cm(float(elem.get("width", 5)))
    height = Cm(float(elem.get("height", 3)))

    shape = slide.shapes.add_shape(shape_id, left, top, width, height)

    fill_color = elem.get("fill")
    if fill_color:
        shape.fill.solid()
        r, g, b = _hex_to_rgb(fill_color)
        shape.fill.fore_color.rgb = RGBColor(r, g, b)

    outline = elem.get("outline")
    if outline:
        r, g, b = _hex_to_rgb(outline)
        shape.line.color.rgb = RGBColor(r, g, b)
    elif outline is False or elem.get("no_outline"):
        shape.line.fill.background()

    text = elem.get("text")
    if text:
        shape.text_frame.word_wrap = True
        shape.text_frame.text = str(text)
        _pptx_apply_text_format(shape.text_frame, elem)


def _pptx_add_table(slide: Any, elem: dict) -> None:
    """Add a table to a slide with headers and data rows."""
    from pptx.util import Cm, Pt
    from pptx.dml.color import RGBColor

    headers = elem.get("headers") or []
    rows = elem.get("rows") or []
    all_rows = [headers] + rows if headers else rows
    n_rows = len(all_rows)
    n_cols = max((len(r) for r in all_rows), default=1)

    left = Cm(float(elem.get("left", 1)))
    top = Cm(float(elem.get("top", 5)))
    width = Cm(float(elem.get("width", 22)))
    height = Cm(float(elem.get("height", max(3, n_rows * 1.2))))

    tbl_shape = slide.shapes.add_table(n_rows, n_cols, left, top, width, height)
    tbl = tbl_shape.table

    for ri, row_data in enumerate(all_rows):
        for ci in range(n_cols):
            cell = tbl.cell(ri, ci)
            val = row_data[ci] if ci < len(row_data) else ""
            cell.text = str(val)
            for para in cell.text_frame.paragraphs:
                for run in para.runs:
                    run.font.size = Pt(int(elem.get("font_size", 11)))
            if ri == 0 and headers:
                for para in cell.text_frame.paragraphs:
                    for run in para.runs:
                        run.font.bold = True
                        if elem.get("header_color"):
                            r, g, b = _hex_to_rgb(elem["header_color"])
                            run.font.color.rgb = RGBColor(r, g, b)


def _pptx_add_image(slide: Any, elem: dict) -> None:
    """Add an image to a slide at a specific position."""
    from pptx.util import Cm

    img_path = elem.get("path", "")
    if not img_path or not Path(img_path).exists():
        return
    left = Cm(float(elem.get("left", 2)))
    top = Cm(float(elem.get("top", 3)))
    kw: dict[str, Any] = {}
    if elem.get("width"):
        kw["width"] = Cm(float(elem["width"]))
    if elem.get("height"):
        kw["height"] = Cm(float(elem["height"]))
    slide.shapes.add_picture(img_path, left, top, **kw)


def _pptx_add_chart(slide: Any, elem: dict) -> None:
    """Add a chart to a slide."""
    from pptx.util import Cm, Inches
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE

    chart_type_map = {
        "bar": XL_CHART_TYPE.COLUMN_CLUSTERED,
        "column": XL_CHART_TYPE.COLUMN_CLUSTERED,
        "bar_stacked": XL_CHART_TYPE.COLUMN_STACKED,
        "line": XL_CHART_TYPE.LINE,
        "line_marker": XL_CHART_TYPE.LINE_MARKERS,
        "pie": XL_CHART_TYPE.PIE,
        "area": XL_CHART_TYPE.AREA,
        "doughnut": XL_CHART_TYPE.DOUGHNUT,
    }

    ctype = chart_type_map.get(elem.get("chart_type", "bar"), XL_CHART_TYPE.COLUMN_CLUSTERED)
    left = Cm(float(elem.get("left", 2)))
    top = Cm(float(elem.get("top", 5)))
    width = Cm(float(elem.get("width", 20)))
    height = Cm(float(elem.get("height", 12)))

    chart_data = CategoryChartData()
    categories = elem.get("categories", [])
    chart_data.categories = categories

    series_list = elem.get("series", [])
    for s in series_list:
        if isinstance(s, dict):
            chart_data.add_series(str(s.get("name", "")), s.get("values", []))
        elif isinstance(s, list):
            chart_data.add_series("Series", s)

    chart_frame = slide.shapes.add_chart(ctype, left, top, width, height, chart_data)
    chart = chart_frame.chart
    if elem.get("title"):
        chart.has_title = True
        chart.chart_title.text_frame.text = str(elem["title"])
    if elem.get("has_legend") is False:
        chart.has_legend = False


def _pptx_build_slide(prs: Any, s: dict) -> None:
    """Build a single slide from a rich dict definition."""
    from pptx.util import Cm
    from pptx.dml.color import RGBColor

    # ── Determine layout ──
    layout_name = s.get("layout", "")

    # Rich element-based slide
    if "elements" in s:
        layout_idx = _LAYOUT_MAP.get(layout_name, 6)  # default: blank
        slide = prs.slides.add_slide(prs.slide_layouts[min(layout_idx, len(prs.slide_layouts) - 1)])

        # Background color
        bg_color = s.get("background")
        if bg_color:
            bg = slide.background
            fill = bg.fill
            fill.solid()
            r, g, b = _hex_to_rgb(bg_color)
            fill.fore_color.rgb = RGBColor(r, g, b)

        for elem in s["elements"]:
            if not isinstance(elem, dict):
                continue
            etype = elem.get("type", "textbox")
            if etype == "textbox":
                _pptx_add_textbox(slide, elem)
            elif etype == "shape":
                _pptx_add_shape(slide, elem)
            elif etype == "image":
                _pptx_add_image(slide, elem)
            elif etype == "table":
                _pptx_add_table(slide, elem)
            elif etype == "chart":
                _pptx_add_chart(slide, elem)
        return

    # ── Legacy simple format (table / image / title+body) ──
    if "table" in s:
        slide = prs.slides.add_slide(prs.slide_layouts[5])  # Blank
        if s.get("title"):
            _pptx_add_textbox(slide, {
                "text": s["title"], "left": 1.3, "top": 0.8, "width": 22, "height": 2,
                "font_size": 28, "bold": True})
        _pptx_add_table(slide, {"top": 4, **s["table"]})

    elif "image" in s:
        slide = prs.slides.add_slide(prs.slide_layouts[5])
        if s.get("title"):
            _pptx_add_textbox(slide, {
                "text": s["title"], "left": 1.3, "top": 0.8, "width": 22, "height": 2,
                "font_size": 28, "bold": True})
        _pptx_add_image(slide, {"path": s["image"], "left": 2.5, "top": 4, "width": 20})

    else:
        layout_idx = _LAYOUT_MAP.get(layout_name, 1)
        slide = prs.slides.add_slide(prs.slide_layouts[min(layout_idx, len(prs.slide_layouts) - 1)])
        if slide.shapes.title:
            slide.shapes.title.text = str(s.get("title", ""))
        body = s.get("body") or []
        if isinstance(body, str):
            body = [body]
        if len(slide.placeholders) > 1 and body:
            tf = slide.placeholders[1].text_frame
            tf.text = str(body[0]) if body else ""
            for item in body[1:]:
                tf.add_paragraph().text = str(item)


# ═════════════════════════════════════════════════════════════════════
#  TOOL REGISTRATION
# ═════════════════════════════════════════════════════════════════════

def register_tools() -> None:

    # ── Word ──

    def create_docx(path: str, content: list[dict] | str | None = None,
                    title: str = "", body: str = "", **_: Any) -> dict:
        """Create a Word document with rich structured content.

        content: list of block dicts — {"type":"heading|paragraph|table|list|image|page_break", ...}
        """
        from docx import Document
        p = _ensure_parent(path)
        doc = Document()
        if isinstance(content, list) and content:
            _build_docx(doc, content)
        elif isinstance(content, str) and content:
            doc.add_paragraph(content)
        else:
            if title:
                doc.add_heading(str(title), level=1)
            if body:
                doc.add_paragraph(str(body))
        doc.save(str(p))
        return {"ok": True, "path": str(p)}

    # ── Excel ──

    def create_xlsx(path: str, sheets: list[dict] | None = None, **_: Any) -> dict:
        """Create an Excel workbook with full feature support.

        Each sheet supports: headers, rows, formulas, styles, merge_cells,
        auto_filter, data_validation, conditional_format, charts,
        column_widths, freeze_row.
        """
        from openpyxl import Workbook
        p = _ensure_parent(path)
        wb = Workbook()
        if sheets and isinstance(sheets, list):
            first = True
            for idx, sheet in enumerate(sheets):
                if not isinstance(sheet, dict):
                    continue
                name = str(sheet.get("name") or f"Sheet{idx + 1}")[:31]
                if first:
                    ws = wb.active
                    ws.title = name
                    first = False
                else:
                    ws = wb.create_sheet(title=name)
                _build_xlsx_sheet(ws, sheet)
        wb.save(str(p))
        return {"ok": True, "path": str(p)}

    # ── PowerPoint ──

    def create_pptx(path: str, slides: list[dict] | None = None, **_: Any) -> dict:
        """Create a PowerPoint presentation with rich slide support.

        Simple slides: {"title":"...", "body":["..."]}
        Rich slides: {"layout":"blank", "background":"#hex",
                      "elements":[textbox/shape/image/table/chart dicts]}
        """
        from pptx import Presentation
        p = _ensure_parent(path)
        prs = Presentation()
        if not slides or not isinstance(slides, list):
            slides = [{"title": "Presentation"}]
        for s in slides:
            if isinstance(s, dict):
                _pptx_build_slide(prs, s)
        prs.save(str(p))
        return {"ok": True, "path": str(p)}

    # ── PDF conversion ──

    def docx_to_pdf(input_path: str, output_path: str = "", **_: Any) -> dict:
        """Convert Word to PDF (docx2pdf or COM fallback)."""
        inp = Path(input_path)
        if not inp.exists():
            return {"ok": False, "error": f"File not found: {input_path}"}
        if not output_path:
            output_path = str(inp.with_suffix(".pdf"))
        outp = _ensure_parent(output_path)
        try:
            from docx2pdf import convert
            convert(str(inp), str(outp))
            return {"ok": True, "path": str(outp)}
        except ImportError:
            pass
        try:
            import subprocess
            subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 f"$w=New-Object -ComObject Word.Application;"
                 f"$d=$w.Documents.Open('{inp.resolve()}');"
                 f"$d.SaveAs2('{outp.resolve()}',17);"
                 f"$d.Close();$w.Quit()"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=60)
            if outp.exists():
                return {"ok": True, "path": str(outp)}
            return {"ok": False, "error": "COM conversion produced no output"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def xlsx_to_pdf(input_path: str, output_path: str = "", **_: Any) -> dict:
        """Convert Excel to PDF via COM."""
        inp = Path(input_path)
        if not inp.exists():
            return {"ok": False, "error": f"File not found: {input_path}"}
        if not output_path:
            output_path = str(inp.with_suffix(".pdf"))
        outp = _ensure_parent(output_path)
        try:
            import subprocess
            subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 f"$x=New-Object -ComObject Excel.Application;"
                 f"$b=$x.Workbooks.Open('{inp.resolve()}');"
                 f"$b.ExportAsFixedFormat(0,'{outp.resolve()}');"
                 f"$b.Close($false);$x.Quit()"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=60)
            if outp.exists():
                return {"ok": True, "path": str(outp)}
            return {"ok": False, "error": "COM conversion produced no output"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    def pptx_to_pdf(input_path: str, output_path: str = "", **_: Any) -> dict:
        """Convert PowerPoint to PDF via COM."""
        inp = Path(input_path)
        if not inp.exists():
            return {"ok": False, "error": f"File not found: {input_path}"}
        if not output_path:
            output_path = str(inp.with_suffix(".pdf"))
        outp = _ensure_parent(output_path)
        try:
            import subprocess
            subprocess.run(
                ["powershell", "-NoProfile", "-Command",
                 f"$p=New-Object -ComObject PowerPoint.Application;"
                 f"$s=$p.Presentations.Open('{inp.resolve()}',$true,$false,$false);"
                 f"$s.SaveAs('{outp.resolve()}',32);"
                 f"$s.Close();$p.Quit()"],
                capture_output=True, text=True, encoding="utf-8",
                errors="replace", timeout=60)
            if outp.exists():
                return {"ok": True, "path": str(outp)}
            return {"ok": False, "error": "COM conversion produced no output"}
        except Exception as exc:
            return {"ok": False, "error": str(exc)}

    # ── Read Excel ──

    def read_xlsx(path: str, sheet_name: str = "", **_: Any) -> dict:
        """Read an existing Excel workbook and return its contents.

        Args:
            path: Absolute path to .xlsx file.
            sheet_name: Specific sheet to read (default: first sheet).

        Returns dict with keys: ok, sheets (list of sheet dicts),
        each sheet dict has: name, headers, rows, dimensions.
        """
        from openpyxl import load_workbook
        p = Path(path)
        if not p.exists():
            return {"ok": False, "error": f"File not found: {path}"}
        try:
            wb = load_workbook(str(p), data_only=True)
        except Exception as exc:
            return {"ok": False, "error": f"Cannot open: {exc}"}

        target_sheets = [sheet_name] if sheet_name else wb.sheetnames
        result_sheets: list[dict] = []
        for sn in target_sheets:
            if sn not in wb.sheetnames:
                continue
            ws = wb[sn]
            rows_data: list[list[Any]] = []
            headers: list[str] = []
            for r_idx, row in enumerate(ws.iter_rows(values_only=True), 1):
                vals = [v if v is not None else "" for v in row]
                if r_idx == 1:
                    headers = [str(v) for v in vals]
                else:
                    rows_data.append(vals)
            result_sheets.append({
                "name": sn,
                "headers": headers,
                "rows": rows_data,
                "dimensions": ws.dimensions or "",
                "max_row": ws.max_row,
                "max_column": ws.max_column,
            })
        wb.close()
        return {"ok": True, "sheets": result_sheets}

    # ── Modify Excel ──

    def modify_xlsx(path: str, operations: list[dict] | None = None,
                    sheet_name: str = "", **_: Any) -> dict:
        """Modify an existing Excel workbook with a list of operations.

        Args:
            path: Absolute path to .xlsx file.
            operations: List of operation dicts. Each dict has a "type" key.
            sheet_name: Target sheet name (default: active sheet).

        Supported operation types:
          set_cell:    {"type":"set_cell", "cell":"A1", "value":"Hello"}
          set_cells:   {"type":"set_cells", "cells":{"A1":"v1","B2":"v2"}}
          set_formula: {"type":"set_formula", "cell":"C2", "formula":"=SUM(A2:B2)"}
          set_formulas:{"type":"set_formulas","formulas":{"C2":"=SUM(A2:B2)"}}
          append_rows: {"type":"append_rows", "rows":[[1,2,3],[4,5,6]]}
          insert_rows: {"type":"insert_rows", "row":5, "count":2}
          delete_rows: {"type":"delete_rows", "row":5, "count":2}
          insert_cols: {"type":"insert_cols", "col":3, "count":1}
          delete_cols: {"type":"delete_cols", "col":3, "count":1}
          set_col_width: {"type":"set_col_width", "col":"A", "width":20}
          set_row_height: {"type":"set_row_height", "row":1, "height":30}
          set_style:   {"type":"set_style", "range":"A1:B5",
                        "bold":true, "fill":"#4472C4", "font_color":"#FFF",
                        "font_size":12, "align":"center", "border":true}
          merge:       {"type":"merge", "range":"A1:C1"}
          unmerge:     {"type":"unmerge", "range":"A1:C1"}
          auto_filter: {"type":"auto_filter", "range":"A1:D20"}
          add_chart:   {"type":"add_chart", "chart_type":"bar","title":"T",
                        "data":"B1:B10","cats":"A1:A10","position":"E2"}
          rename_sheet:{"type":"rename_sheet", "new_name":"Data"}
          add_sheet:   {"type":"add_sheet", "name":"Sheet2"}
          sort:        {"type":"sort", "range":"A2:D100", "col":1, "reverse":false}
        """
        from openpyxl import load_workbook
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
        from openpyxl.utils import get_column_letter
        p = Path(path)
        if not p.exists():
            return {"ok": False, "error": f"File not found: {path}"}
        if not operations:
            return {"ok": False, "error": "No operations provided"}
        try:
            wb = load_workbook(str(p))
        except Exception as exc:
            return {"ok": False, "error": f"Cannot open: {exc}"}

        ws = wb[sheet_name] if sheet_name and sheet_name in wb.sheetnames else wb.active
        thin = Side(style="thin")
        applied = 0

        for op in operations:
            if not isinstance(op, dict):
                continue
            otype = op.get("type", "")

            if otype == "set_cell":
                ws[op["cell"]] = op.get("value", "")
                applied += 1
            elif otype == "set_cells":
                for ref, val in (op.get("cells") or {}).items():
                    ws[ref] = val
                    applied += 1
            elif otype == "set_formula":
                ws[op["cell"]] = str(op.get("formula", ""))
                applied += 1
            elif otype == "set_formulas":
                for ref, f in (op.get("formulas") or {}).items():
                    ws[ref] = str(f)
                    applied += 1
            elif otype == "append_rows":
                for row in (op.get("rows") or []):
                    if isinstance(row, (list, tuple)):
                        ws.append(list(row))
                        applied += 1
            elif otype == "insert_rows":
                ws.insert_rows(int(op.get("row", 1)),
                               int(op.get("count", 1)))
                applied += 1
            elif otype == "delete_rows":
                ws.delete_rows(int(op.get("row", 1)),
                               int(op.get("count", 1)))
                applied += 1
            elif otype == "insert_cols":
                ws.insert_cols(int(op.get("col", 1)),
                               int(op.get("count", 1)))
                applied += 1
            elif otype == "delete_cols":
                ws.delete_cols(int(op.get("col", 1)),
                               int(op.get("count", 1)))
                applied += 1
            elif otype == "set_col_width":
                col_letter = op.get("col", "A")
                if isinstance(col_letter, int):
                    col_letter = get_column_letter(col_letter)
                ws.column_dimensions[col_letter].width = float(
                    op.get("width", 12))
                applied += 1
            elif otype == "set_row_height":
                ws.row_dimensions[int(op.get("row", 1))].height = float(
                    op.get("height", 15))
                applied += 1
            elif otype == "set_style":
                rng = op.get("range", "A1")
                start, end = _xl_parse_range(rng)
                for row in ws[start:end]:
                    cells = row if hasattr(row, "__iter__") else [row]
                    for cell in cells:
                        if op.get("bold") or op.get("italic") or op.get(
                                "font_color") or op.get("font_size"):
                            fkw: dict[str, Any] = {}
                            if op.get("bold"): fkw["bold"] = True
                            if op.get("italic"): fkw["italic"] = True
                            if op.get("font_size"):
                                fkw["size"] = float(op["font_size"])
                            if op.get("font_color"):
                                fkw["color"] = _norm_color(op["font_color"])
                            if op.get("font_name"):
                                fkw["name"] = op["font_name"]
                            cell.font = Font(**fkw)
                        if op.get("fill"):
                            fc = _norm_color(op["fill"])
                            cell.fill = PatternFill(
                                start_color=fc, end_color=fc,
                                fill_type="solid")
                        if op.get("number_format"):
                            cell.number_format = op["number_format"]
                        if op.get("align") or op.get("valign") or op.get(
                                "wrap"):
                            cell.alignment = Alignment(
                                horizontal=op.get("align"),
                                vertical=op.get("valign"),
                                wrap_text=bool(op.get("wrap")))
                        if op.get("border"):
                            cell.border = Border(
                                left=thin, right=thin,
                                top=thin, bottom=thin)
                applied += 1
            elif otype == "merge":
                ws.merge_cells(op.get("range", "A1:A1"))
                applied += 1
            elif otype == "unmerge":
                ws.unmerge_cells(op.get("range", "A1:A1"))
                applied += 1
            elif otype == "auto_filter":
                ws.auto_filter.ref = op.get("range", "")
                applied += 1
            elif otype == "add_chart":
                _xl_apply_charts(ws, [op])
                applied += 1
            elif otype == "rename_sheet":
                ws.title = str(op.get("new_name", "Sheet"))[:31]
                applied += 1
            elif otype == "add_sheet":
                new_name = str(op.get("name", f"Sheet{len(wb.sheetnames)+1}"))
                ws = wb.create_sheet(title=new_name[:31])
                applied += 1
            elif otype == "sort":
                pass  # openpyxl cannot sort; skip gracefully
            else:
                logger.warning("modify_xlsx: unknown op type '%s'", otype)

        wb.save(str(p))
        wb.close()
        return {"ok": True, "path": str(p), "applied": applied}

    # ── Read Word ──

    def read_docx(path: str, **_: Any) -> dict:
        """Read an existing Word document and return its text content.

        Returns dict with: ok, paragraphs (list of text strings),
        full_text (joined with newlines).
        """
        from docx import Document
        p = Path(path)
        if not p.exists():
            return {"ok": False, "error": f"File not found: {path}"}
        try:
            doc = Document(str(p))
        except Exception as exc:
            return {"ok": False, "error": f"Cannot open: {exc}"}
        paragraphs = [para.text for para in doc.paragraphs]
        return {
            "ok": True,
            "paragraphs": paragraphs,
            "full_text": "\n".join(paragraphs),
        }

    registry.register("create_docx", create_docx)
    registry.register("create_xlsx", create_xlsx)
    registry.register("create_pptx", create_pptx)
    registry.register("read_xlsx", read_xlsx)
    registry.register("modify_xlsx", modify_xlsx)
    registry.register("read_docx", read_docx)
    registry.register("docx_to_pdf", docx_to_pdf)
    registry.register("xlsx_to_pdf", xlsx_to_pdf)
    registry.register("pptx_to_pdf", pptx_to_pdf)
