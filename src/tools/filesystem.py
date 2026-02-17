"""Filesystem tools — create dirs, read/write files."""
from __future__ import annotations

import ast
import json
from pathlib import Path
from typing import Any

import src.tools as registry


def _parse_content(content: str) -> list[dict] | str:
    """Try to parse content as structured data (list of dicts).

    Returns the parsed list if successful, otherwise the original string.
    """
    if not isinstance(content, str):
        return str(content) if content is not None else ""

    stripped = content.strip()
    if not stripped:
        return ""

    # Try JSON first, then Python literal
    for parser in (json.loads, ast.literal_eval):
        try:
            parsed = parser(stripped)
            if isinstance(parsed, list) and parsed and isinstance(parsed[0], dict):
                return parsed
        except Exception:
            continue
    return content


def _write_as_docx(path: str, content: str) -> str:
    """Create a valid .docx file from content (structured or plain text)."""
    try:
        from docx import Document
    except ImportError:
        # Fallback: write as plain text .docx won't be valid but at least
        # we don't crash.  User can install python-docx.
        Path(path).write_text(str(content), encoding="utf-8")
        return f"written (plain, python-docx not installed): {path}"

    doc = Document()
    parsed = _parse_content(content)

    if isinstance(parsed, list):
        for block in parsed:
            if not isinstance(block, dict):
                continue
            btype = block.get("type", "paragraph")
            text = str(block.get("text", block.get("content", "")))
            if btype == "heading":
                level = int(block.get("level", 1))
                doc.add_heading(text, level=level)
            elif btype == "table":
                rows = block.get("rows", [])
                if rows:
                    t = doc.add_table(rows=len(rows), cols=len(rows[0]))
                    for ri, row in enumerate(rows):
                        for ci, cell in enumerate(row):
                            t.cell(ri, ci).text = str(cell)
            else:
                doc.add_paragraph(text)
    else:
        # Plain text: try to split title from body intelligently
        text = str(parsed)
        lines = text.split("\n", 1)
        if len(lines) == 2 and len(lines[0]) < 100:
            doc.add_heading(lines[0].strip("# "), level=1)
            doc.add_paragraph(lines[1].strip())
        else:
            doc.add_paragraph(text)

    doc.save(path)
    return f"written: {path} (docx)"


def _write_as_xlsx(path: str, content: str) -> str:
    """Create a valid .xlsx file from content."""
    try:
        from openpyxl import Workbook
    except ImportError:
        Path(path).write_text(str(content), encoding="utf-8")
        return f"written (plain, openpyxl not installed): {path}"

    wb = Workbook()
    ws = wb.active
    parsed = _parse_content(content)

    if isinstance(parsed, list):
        for row in parsed:
            if isinstance(row, dict):
                ws.append(list(row.values()))
            elif isinstance(row, (list, tuple)):
                ws.append(list(row))
            else:
                ws.append([str(row)])
    else:
        for line in str(parsed).split("\n"):
            ws.append([line])

    wb.save(path)
    return f"written: {path} (xlsx)"


def register_tools() -> None:

    def write_file(path: str, content: str = "", encoding: str = "utf-8", **_: Any) -> str:
        """Write content to a file. Creates parent directories automatically.

        For structured document formats (.docx, .xlsx, .pptx), delegates to
        the appropriate office creation function to produce valid files.
        For all other formats, writes as plain text.
        """
        p = Path(path)
        suffix = p.suffix.lower()
        p.parent.mkdir(parents=True, exist_ok=True)

        # Structured document formats need specialised writers
        if suffix == ".docx":
            return _write_as_docx(str(p), content)
        if suffix == ".xlsx":
            return _write_as_xlsx(str(p), content)

        # Default: plain text
        if not isinstance(content, str):
            content = str(content) if content is not None else ""
        p.write_text(content, encoding=encoding)
        return f"written: {path} ({len(content)} chars)"

    def read_file(path: str, encoding: str = "utf-8", **_: Any) -> str:
        """Read a text file."""
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"File not found: {path}")
        return p.read_text(encoding=encoding)

    def ensure_dir(path: str, **_: Any) -> str:
        """Create directory (and parents) if it doesn't exist."""
        Path(path).mkdir(parents=True, exist_ok=True)
        return f"ensured: {path}"

    def list_dir(path: str = ".", max_items: int = 100, **_: Any) -> list[dict]:
        """List directory contents."""
        p = Path(path)
        if not p.is_dir():
            raise NotADirectoryError(f"Not a directory: {path}")
        items = []
        for entry in sorted(p.iterdir()):
            if len(items) >= max_items:
                break
            item: dict[str, Any] = {"name": entry.name, "type": "dir" if entry.is_dir() else "file"}
            if entry.is_file():
                item["size"] = entry.stat().st_size
            items.append(item)
        return items

    def file_exists(path: str, **_: Any) -> bool:
        """Check if a file or directory exists."""
        return Path(path).exists()

    def move_file(src: str, dst: str, **_: Any) -> str:
        """Move or rename a file/directory. Creates destination parent dirs."""
        import shutil
        s, d = Path(src), Path(dst)
        if not s.exists():
            raise FileNotFoundError(f"Source not found: {src}")
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(s), str(d))
        return f"moved: {src} -> {dst}"

    def copy_file(src: str, dst: str, **_: Any) -> str:
        """Copy a file. Creates destination parent dirs."""
        import shutil
        s, d = Path(src), Path(dst)
        if not s.exists():
            raise FileNotFoundError(f"Source not found: {src}")
        d.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(str(s), str(d))
        return f"copied: {src} -> {dst}"

    registry.register("write_file", write_file)
    registry.register("read_file", read_file)
    registry.register("ensure_dir", ensure_dir)
    registry.register("list_dir", list_dir)
    registry.register("file_exists", file_exists)
    registry.register("move_file", move_file)
    registry.register("copy_file", copy_file)
