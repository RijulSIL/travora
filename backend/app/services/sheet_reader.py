"""Reads a spreadsheet of ticket options a travel agent uploads (Excel .xlsx / .xlsm, or .csv) into
rows of cell texts. The agent's page then matches the columns exactly as it does for a pasted table
(frontend utils/parseOptionsTable.js), so an uploaded sheet and a paste are read the same way, and
a layout it can't read goes to Gemini as text. Stores nothing.

Uploaded files are untrusted: size-capped, the workbook's unpacked size is checked before it's
opened (no zip bombs), and openpyxl parses its XML through defusedxml. Only cell values are read —
never formulas run or macros (an .xlsm's macros are ignored)."""

from __future__ import annotations

import csv
import io
import zipfile
from datetime import date, datetime, time, timedelta
from itertools import islice
from pathlib import Path

from fastapi import HTTPException

SHEET_EXTENSIONS = {".xlsx", ".xlsm", ".csv"}
MAX_SHEET_BYTES = 5 * 1024 * 1024
MAX_UNPACKED_BYTES = 50 * 1024 * 1024
MAX_ROWS = 300
MAX_COLUMNS = 30
UNREADABLE = "Couldn't open that spreadsheet — save it as .xlsx or .csv, or paste the table instead"


def cell_text(value) -> str:
    """A cell as text the page's table reader understands: dates YYYY-MM-DD, times HH:MM, a whole
    number without '.0', other numbers to 2 decimals (fares)."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.strftime("%Y-%m-%d") if value.time() == time(0, 0) else value.strftime("%Y-%m-%d %H:%M")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, time):
        return value.strftime("%H:%M")
    if isinstance(value, timedelta):
        minutes = int(value.total_seconds() // 60)
        return f"{minutes // 60:02d}:{minutes % 60:02d}"
    if isinstance(value, bool):
        return "Yes" if value else "No"
    if isinstance(value, float):
        return str(int(value)) if value.is_integer() else f"{value:.2f}"
    return " ".join(str(value).split())


def _trim(rows: list[list[str]]) -> list[list[str]]:
    """Drops empty rows and the empty columns on the right."""
    rows = [r[:MAX_COLUMNS] for r in rows if any(r)]
    width = max((max((i + 1 for i, c in enumerate(r) if c), default=0) for r in rows), default=0)
    return [r[:width] + [""] * (width - len(r[:width])) for r in rows]


def rows_from_xlsx(content: bytes) -> tuple[list[list[str]], str, int]:
    """(rows of the first sheet with options on it, that sheet's name, how many sheets there are)."""
    import openpyxl

    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            if sum(info.file_size for info in archive.infolist()) > MAX_UNPACKED_BYTES:
                raise HTTPException(status_code=413, detail="That spreadsheet is too big — send just the options")
    except zipfile.BadZipFile as exc:
        raise HTTPException(status_code=422, detail=UNREADABLE) from exc
    try:
        book = openpyxl.load_workbook(io.BytesIO(content), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001 — any malformed workbook is just "can't open it"
        raise HTTPException(status_code=422, detail=UNREADABLE) from exc
    try:
        sheets = book.worksheets
        for sheet in sheets:
            rows = []
            for values in sheet.iter_rows(max_row=MAX_ROWS, max_col=MAX_COLUMNS, values_only=True):
                rows.append([cell_text(v) for v in values])
            rows = _trim(rows)
            if len(rows) >= 2:  # a heading and at least one option
                return rows, sheet.title, len(sheets)
        return [], "", len(sheets)
    finally:
        book.close()


def rows_from_csv(content: bytes) -> list[list[str]]:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = content.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    else:
        raise HTTPException(status_code=422, detail=UNREADABLE)
    try:
        dialect = csv.Sniffer().sniff(text[:4096], delimiters=",;\t")
    except csv.Error:
        dialect = csv.excel
    reader = csv.reader(io.StringIO(text), dialect)
    rows = [[" ".join(c.split()) for c in row] for row in islice(reader, MAX_ROWS)]
    return _trim(rows)


def read_sheet(filename: str, content: bytes) -> dict:
    """{"rows", "sheet", "sheets"} for an uploaded spreadsheet; 4xx for anything else."""
    suffix = Path(filename or "").suffix.lower()
    if suffix == ".xls":
        raise HTTPException(
            status_code=415, detail="That's an old Excel file (.xls) — save it as .xlsx (File → Save As) and upload that"
        )
    if suffix not in SHEET_EXTENSIONS:
        raise HTTPException(status_code=415, detail="Upload an Excel (.xlsx) or .csv file")
    if not content:
        raise HTTPException(status_code=422, detail="That file is empty")
    if len(content) > MAX_SHEET_BYTES:
        raise HTTPException(status_code=413, detail="That spreadsheet is over 5 MB — send just the options")
    if suffix == ".csv":
        rows, sheet, sheets = rows_from_csv(content), "", 1
    else:
        rows, sheet, sheets = rows_from_xlsx(content)
    if not rows:
        raise HTTPException(status_code=422, detail="That spreadsheet has no table in it")
    return {"rows": rows, "sheet": sheet, "sheets": sheets}
