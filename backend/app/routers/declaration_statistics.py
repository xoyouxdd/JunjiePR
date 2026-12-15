"""Read-only, cross-circle statistics for registered disciplinary events."""
from __future__ import annotations

from datetime import date
from io import BytesIO
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.excel_export_utils import content_disposition, excel_row
from app.excel_export_utils import configure_sheet, fit_row_heights, display_width
from app.excel_presentation import present_detail, save_export_workbook
# Keep the existing query imports available to API callers during extraction.
from app.services.declaration_statistics import (
    MATERIAL_LABELS, STATUS_LABELS, UPGRADE_LABELS, checked_month, declaration_payload,
)
from app.v2_auth import V2User, can_correct_archived_scores, current_user, require_permissions
from app.database.connection import get_db
from app.services.audit import write_audit
from app.services.original_deduction_upgrade import can_upgrade_original
from app.services.warning_escalation import can_escalate_warning
from app.v2_watermark import watermark_workbook
from app.role_constants import LEADER_CODES
from app.http_utils import client_ip

router = APIRouter()


class DeclarationExportQuery(BaseModel):
    month: str | None = None
    attraction_id: int | None = None
    level_id: int | None = None
    type_id: int | None = None
    status: str = ""
    keyword: str = ""


@router.get("/declaration-statistics")
def get_declaration_statistics(
    month: str | None = None, attraction_id: int | None = None, level_id: int | None = None,
    type_id: int | None = None, status: str = "", keyword: str = "",
    db: Session = Depends(get_db), user: V2User = Depends(require_permissions("DECLARATION_STATS_VIEW")),
):
    formal_gsm = can_upgrade_original(db, user)
    return declaration_payload(
        db, month or date.today().strftime("%Y-%m"), attraction_id, level_id, type_id, status, keyword,
        lead_view=user.role.code in LEADER_CODES, include_upgrade_slots=True, allow_original_upgrade=formal_gsm,
        gsm_correction_operator_id=user.id if formal_gsm else None,
        date_correction_operator=user if can_correct_archived_scores(user) else None,
        allow_warning_escalation=can_escalate_warning(user),
    )


def build_declaration_workbook(data: dict) -> Workbook:
    wb = Workbook()
    summary = wb.active
    summary.title = "景点圈与等级汇总"
    summary.append(["声明登记统计", data["month"]])
    summary.append(["总记录数", data["total_records"], "涉及人数", data["employee_count"]])
    summary.append(["景点圈", "处分等级", "记录数", "涉及人数", "已生效", "待补材料", "审核中", "已作废"])
    for circle in data["circles"]:
        rows = [row for row in data["records"] if row["attraction_id"] == circle["attraction_id"]]
        for level in circle["levels"]:
            subset = [row for row in rows if row["level_id"] == level["id"]]
            summary.append(excel_row([circle["attraction_name"], level["name"], len(subset), len({row["employee_id"] for row in subset}), *[sum(row["business_status"] == state for row in subset) for state in ("已生效", "待补材料", "审核中", "已作废")]]))
    if "protected_counts" in data:
        for level in data["levels"]:
            if level["code"] in data["protected_counts"]:
                summary.append(["当前月份及景点圈", level["name"], data["protected_counts"][level["code"]]])
    detail = wb.create_sheet("逐条明细")
    detail.append(["员工", "工号", "原景点圈", "扣分生效日", "处分类型", "处分等级", "内容", "登记人", "登记时间", "材料状态", "审核或升级状态", "业务状态", "升级工单号", "材料入口", "原事件日期"])
    for row in (data["detail_records"] if "protected_counts" in data else data["records"]):
        detail.append(excel_row([row["employee_name"], row["employee_no"], row["attraction_name"], row["occurred_on"], row["type_name"], row["level_name"], row["description"], row["submitter_name"], row["submitted_at"], row["material_status"], row["upgrade_status"], row["business_status"], row["upgrade_request_id"] or "", "系统内查看" if row["document_url"] else "无可查看材料", row.get("incident_on") or row["occurred_on"]]))
    for ws in wb:
        ws.freeze_panes = "A4" if ws is summary else "A2"
        ws.auto_filter.ref = f"A{3 if ws is summary else 1}:{get_column_letter(ws.max_column)}{ws.max_row}"
        for cell in ws[3 if ws is summary else 1]:
            cell.fill = PatternFill("solid", fgColor="1F4E78")
            cell.font = Font(color="FFFFFF", bold=True)
        for col in ws.columns:
            letter = col[0].column_letter
            ws.column_dimensions[letter].width = min(45, max(13, max(display_width(cell.value) for cell in col) + 2))
            for cell in col:
                cell.alignment = Alignment(vertical="center", wrap_text=True)
        configure_sheet(ws, freeze="A4" if ws is summary else "C2", landscape=True)
        ws.print_title_rows = "1:3" if ws is summary else "1:1"
        fit_row_heights(ws)
    present_detail(detail)
    return wb


@router.get("/declaration-statistics/export")
def export_declaration_statistics_route(
    request: Request, query: Annotated[DeclarationExportQuery, Query()],
    db: Session = Depends(get_db), user: V2User = Depends(current_user),
):
    return export_declaration_statistics(**query.model_dump(), db=db, user=user, audit_ip=client_ip(request))


def require_declaration_export(user: V2User) -> None:
    if not {"DECLARATION_STATS_VIEW", "DECLARATION_STATS_EXPORT"}.issubset(user.permissions):
        raise HTTPException(403, "没有权限执行该操作")


def export_declaration_statistics(
    month: str | None = None, attraction_id: int | None = None,
    level_id: int | None = None, type_id: int | None = None, status: str = "", keyword: str = "",
    *, db: Session, user: V2User, audit_ip: str | None = None,
):
    require_declaration_export(user)
    data = declaration_payload(db, month or date.today().strftime("%Y-%m"), attraction_id, level_id, type_id, status, keyword,
                               lead_view=user.role.code in LEADER_CODES)
    workbook = build_declaration_workbook(data)
    watermark_workbook(workbook, user.employee.employee_no)
    output = BytesIO()
    save_export_workbook(workbook, output)
    output.seek(0)
    write_audit(db, user.employee, "导出声明登记统计", "declaration_statistics_export", data["month"], after={"attraction_id": attraction_id, "level_id": level_id, "type_id": type_id, "status": status, "keyword": keyword, "record_count": data["total_records"]}, ip_address=audit_ip)
    db.commit()
    return StreamingResponse(output, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": content_disposition(f"declaration_statistics_{data['month']}.xlsx", f"声明登记统计_{data['month']}.xlsx")})
