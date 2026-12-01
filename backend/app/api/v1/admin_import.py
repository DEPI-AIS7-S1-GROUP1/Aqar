"""S2-M3-03: POST /api/v1/admin/listings/import

A brokerage uploads an .xlsx or .csv file with the same columns as our sheet.
Good rows are imported, bad rows are listed in the report (import_rows does that).

Auth: none yet. Member 2's require_role("broker") is added at integration.
"""

import csv
import io

from fastapi import APIRouter, HTTPException, UploadFile
from openpyxl import load_workbook

from zipfile import BadZipFile

from openpyxl.utils.exceptions import InvalidFileException

from app.contracts import ImportReport
from app.db.importer import import_rows

router = APIRouter()

MAX_FILE_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_ROWS = 500


def rows_from_cells(all_rows) -> list[dict]:
    """The header is the first row that has a "source_url" cell (so our own sheet,
    with instruction rows on top, works too). Rows under it become
    {column: value, "row_number": n}. Blank rows are skipped."""
    header = None
    rows = []
    for row_number, cells in enumerate(all_rows, start=1):
        if header is None:
            names = [str(c).strip() if c is not None else None for c in cells]
            if "source_url" in names:
                header = names
            continue
        if all(c is None or str(c).strip() == "" for c in cells):
            continue
        row = {name: value for name, value in zip(header, cells) if name}
        row["row_number"] = row_number
        rows.append(row)
    if header is None:
        raise HTTPException(400, "No header row with a 'source_url' column")
    return rows


def read_csv(content: bytes) -> list[dict]:
    # utf-8-sig removes the hidden BOM Excel puts at the start of CSV files.
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(400, "CSV file must be saved as UTF-8") from None
    return rows_from_cells(csv.reader(io.StringIO(text)))


def read_xlsx(content: bytes) -> list[dict]:
    try:
        workbook = load_workbook(io.BytesIO(content), data_only=True, read_only=True)
    except(BadZipFile, InvalidFileException, KeyError, ValueError):  # not a real .xlsx:  # openpyxl raises several kinds of errors for a broken file
        raise HTTPException(400, "Could not read the .xlsx file") from None
    sheet = workbook.worksheets[0]  # the first sheet
    rows = rows_from_cells(sheet.iter_rows(values_only=True))
    workbook.close()
    return rows


@router.post("/import", response_model=ImportReport)
async def import_listings(file: UploadFile) -> ImportReport:
    filename = (file.filename or "").lower()
    if not filename.endswith((".xlsx", ".csv")):
        raise HTTPException(400, "Only .xlsx or .csv files are accepted")

    # Read one byte more than the limit, so we know if the file is too big
    # without loading a huge file into memory.
    content = await file.read(MAX_FILE_BYTES + 1)
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(400, "File is larger than 5 MB")

    if filename.endswith(".csv"):
        rows = read_csv(content)
    else:
        rows = read_xlsx(content)

    if len(rows) == 0:
        raise HTTPException(400, "The file has no data rows")
    if len(rows) > MAX_ROWS:
        raise HTTPException(400, f"The file has {len(rows)} rows, the limit is {MAX_ROWS}")

    return import_rows(rows)