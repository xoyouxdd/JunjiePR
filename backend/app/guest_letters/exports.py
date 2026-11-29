"""Permission-scoped Excel ledger and immutable receipt PDF downloads."""
from __future__ import annotations

from io import BytesIO

import fitz
from fastapi import APIRouter, Depends, Query, Request, Response
from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from sqlalchemy.orm import Session

from app.announcement_exports import wrap_lines
from app.database.connection import get_db
from app.excel_export_utils import content_disposition, excel_safe_value, style_sheet
from app.excel_presentation import save_export_workbook
from app.guest_letters.access import require_manager
from app.guest_letters.service import ledger_rows, receipt_data
from app.http_utils import client_ip
from app.services.audit import write_audit
from app.v2_auth import V2User, current_user
from app.v2_watermark import watermark_workbook


router = APIRouter(prefix="/guest-letters/admin", tags=["guest-letters"])
XLSX = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
STATUS_LABELS = {
    "waiting_stock": "待补货", "ready": "待抽奖", "drawn": "待领取",
    "issued": "已核销出库", "cancelled": "已取消",
}
COLUMNS = (
    ("receipt_no", "领取单号"), ("employee_no", "员工号"), ("employee_name", "姓名"),
    ("title", "关联来信"), ("prize_name", "奖品"), ("quantity", "数量"), ("status", "状态"),
    ("created_at", "奖励登记时间"), ("issued_at", "核销时间"), ("operator_name", "经办人"), ("cancelled_at", "取消时间"),
    ("cancel_reason", "取消原因"),
)


def _excel_value(value):
    return excel_safe_value(ILLEGAL_CHARACTERS_RE.sub("", value)) if isinstance(value, str) else value


def _local_stamp(value):
    return value.replace("T", " ").removesuffix("+08:00") if isinstance(value, str) else value


def _download(content: bytes, media_type: str, ascii_name: str, name: str) -> Response:
    return Response(content, media_type=media_type, headers={
        "Content-Disposition": content_disposition(ascii_name, name),
        "Cache-Control": "private, no-store", "Vary": "Cookie", "X-Content-Type-Options": "nosniff",
    })


def ledger_workbook(rows: list[dict], employee_no: str) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "领取台账"
    sheet.append([heading for _, heading in COLUMNS])
    for row in rows:
        values = {**row, "status": STATUS_LABELS.get(row.get("status"), row.get("status"))}
        for field in ("created_at", "issued_at", "cancelled_at"):
            values[field] = _local_stamp(values.get(field))
        sheet.append([_excel_value(values.get(key)) for key, _ in COLUMNS])
    style_sheet(sheet, landscape=True)
    watermark_workbook(workbook, employee_no)
    output = BytesIO()
    save_export_workbook(workbook, output)
    return output.getvalue()


def receipt_pdf(receipt: dict, user: V2User) -> bytes:
    ink = (0.09, 0.17, 0.29)
    muted = (0.30, 0.39, 0.49)
    with fitz.open() as document:
        page = document.new_page(width=595, height=842)
        page.insert_text((42, 51), "FZ 团队工作台", fontname="china-s", fontsize=13, color=muted)
        page.insert_text((42, 87), "游客来信奖品领取凭据", fontname="china-s", fontsize=23, color=ink)
        page.draw_line((42, 106), (553, 106), color=(0.82, 0.87, 0.93), width=1)
        fields = (
            ("领取单号", receipt.get("receipt_no")), ("领取人", receipt.get("employee_name")),
            ("员工号", receipt.get("employee_no")), ("关联来信", receipt.get("title")),
            ("奖品", receipt.get("prize_name")), ("数量", receipt.get("quantity")),
            ("状态", "已核销出库"), ("核销时间", _local_stamp(receipt.get("issued_at"))), ("核销人", receipt.get("operator_name")),
        )
        y = 135
        for label, value in fields:
            page.insert_text((42, y), label, fontname="china-s", fontsize=11, color=muted)
            printable = " ".join(ILLEGAL_CHARACTERS_RE.sub("", str(value if value is not None else "—")).split())
            lines = wrap_lines(printable, 390, 12)
            for index, line in enumerate(lines):
                page.insert_text((155, y + index * 18), line, fontname="china-s", fontsize=12, color=ink)
            y += max(29, len(lines) * 18 + 10)
        page.draw_line((42, y - 8), (553, y - 8), color=(0.82, 0.87, 0.93), width=1)
        page.insert_text((42, y + 13), f"导出账号 {user.employee.employee_no}", fontname="china-s", fontsize=10, color=muted)
        return document.tobytes(garbage=3, deflate=True)


@router.get("/ledger.xlsx")
def export_ledger(
    request: Request, q: str = Query("", max_length=120), status: str = Query("", max_length=30),
    date: str = Query("", max_length=10), db: Session = Depends(get_db), user: V2User = Depends(current_user),
):
    require_manager(db, user)
    rows = ledger_rows(db, q=q, status=status, date=date)
    output = ledger_workbook(rows, user.employee.employee_no)
    write_audit(db, user.employee, "导出游客来信领取台账", "guest_letter_ledger", after={
        "records": len(rows), "status": status, "date": date,
    }, ip_address=client_ip(request))
    db.commit()
    return _download(output, XLSX, "guest_letter_ledger.xlsx", "游客来信领取台账.xlsx")


@router.get("/receipts/{receipt_id}.pdf")
def export_receipt(
    receipt_id: int, request: Request, db: Session = Depends(get_db), user: V2User = Depends(current_user),
):
    require_manager(db, user)
    receipt = receipt_data(db, receipt_id)
    output = receipt_pdf(receipt, user)
    write_audit(db, user.employee, "导出游客来信奖品领取凭据", "guest_letter_receipt", receipt_id,
                ip_address=client_ip(request))
    db.commit()
    return _download(output, "application/pdf", f"guest_letter_receipt_{receipt_id}.pdf", "游客来信奖品领取凭据.pdf")
