from decimal import Decimal, InvalidOperation
from io import BytesIO
from zipfile import ZipFile
import re

from fastapi import HTTPException
from openpyxl import load_workbook
import xlrd

from app.employee_numbers import employee_number_cell


FILE_LIMIT_MB = 30
FILE_LIMIT = FILE_LIMIT_MB * 1024 * 1024
XLSX_EXPANDED_LIMIT = 80 * 1024 * 1024
ROW_LIMIT = 2000
HEADERS = ("员工号", "姓名", "分数")


def _xlsx_rows(content):
    with ZipFile(BytesIO(content)) as archive:
        entries = archive.infolist()
        if len(entries) > 100 or sum(item.file_size for item in entries) > XLSX_EXPANDED_LIMIT:
            raise ValueError("Workbook exceeds import size")
    book = load_workbook(BytesIO(content), read_only=True, data_only=False, keep_links=False)
    try:
        sheet = book.worksheets[0]
        sheet.reset_dimensions()
        for cells in sheet.iter_rows(max_col=3):
            values = tuple(cell.value for cell in cells)
            if any(cell.data_type in {"f", "e"} for cell in cells):
                values = (*values, "公式或错误单元格")
            yield values
    finally:
        book.close()


def _xls_rows(content):
    book = xlrd.open_workbook(file_contents=content, on_demand=True)
    try:
        sheet = book.sheet_by_index(0)
        if sheet.nrows > ROW_LIMIT + 1:
            raise HTTPException(400, f"文件最多包含 {ROW_LIMIT} 行数据。")
        for index in range(sheet.nrows):
            cells = sheet.row(index)[:3]
            values = tuple(cell.value for cell in cells)
            values += (None,) * (3 - len(values))
            if any(cell.ctype == xlrd.XL_CELL_ERROR for cell in cells):
                values = (*values, "错误单元格")
            yield values
    finally:
        book.release_resources()


def read_workbook(content: bytes, extension: str) -> list[dict]:
    if not content or len(content) > FILE_LIMIT or extension not in {"xls", "xlsx"}:
        raise HTTPException(400, f"请选择不超过 {FILE_LIMIT_MB} MB 的 .xls 或 .xlsx 文件。")
    stream = _xlsx_rows(content) if extension == "xlsx" else _xls_rows(content)
    records = []
    try:
        columns = tuple(str(value or "").strip() for value in next(stream, ()))
        if len(columns) != len(HEADERS) or set(columns) != set(HEADERS):
            raise HTTPException(400, "首行请填写「员工号、姓名、分数」三列表头。")
        for line, values in enumerate(stream, start=2):
            if line > ROW_LIMIT + 1:
                raise HTTPException(400, f"文件最多包含 {ROW_LIMIT} 行数据。")
            if not any(value is not None and str(value).strip() for value in values):
                continue
            values_by_column = dict(zip(columns, values))
            employee_cell = values_by_column["员工号"]
            number = str(int(employee_cell) if isinstance(employee_cell, float) and employee_cell.is_integer() else employee_cell or "").strip()
            name = str(values_by_column["姓名"] or "").strip()
            if len(values) != 3 or not re.fullmatch(r"[0-9]{7,8}", number) or not name or len(name) > 100:
                raise HTTPException(400, f"第 {line} 行请填写有效的 7 或 8 位员工号及姓名，并使用普通值。")
            try:
                score = Decimal(str(values_by_column["分数"]).strip())
                if not score.is_finite() or not 0 <= score <= Decimal("99999999") or score * 2 != int(score * 2):
                    raise InvalidOperation
            except InvalidOperation as error:
                raise HTTPException(400, f"第 {line} 行分数须为非负整数或以 0.5 为单位的分值。") from error
            records.append({"line": line, "number": number, "canonical": employee_number_cell(number), "name": name, "points": int(score * 2)})
    except HTTPException:
        raise
    except Exception as error:
        raise HTTPException(400, "无法读取 Excel 文件，请检查文件格式或重新另存后导入。") from error
    finally:
        stream.close()
    return records
