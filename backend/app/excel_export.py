"""Workbook builders for ranking, statistics and HR import templates.

Routes in routers.v2 fetch data, call these builders, then watermark and return.
"""
from __future__ import annotations

from calendar import monthrange
from datetime import date, datetime

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy.orm import Session

from app.excel_export_utils import (
    BODY_ALIGNMENT,
    THIN_BORDER,
    TITLE_FILL,
    add_banded_table,
    apply_date_format,
    apply_score_format,
    configure_sheet,
    excel_row,
    excel_safe_value,
    fit_row_heights,
    style_sheet,
    write_kpi_block,
    write_label_value_pairs,
    write_merged_title,
)
from app.v2_models import Attraction, Employee, EmployeeNumberHistory, Role
from app.services.identity import base_roles_at
from app.services.employment import employment_history
from app.excel_presentation import add_personnel_groups, append_export_context, finalize_statistics_workbook, present_detail


def ordered_statistics_score_rows(data: dict) -> list[dict]:
    """Return score rows in the same order as the on-screen organization tree."""
    score_by_employee_id = {int(row["employee_id"]): row for row in data["scores"]}
    ordered_ids = [
        int(node["employee_id"])
        for node in data.get("hierarchy", [])
        if node.get("node_type") == "employee" and node.get("employee_id") is not None
    ]
    ordered = [score_by_employee_id.pop(employee_id) for employee_id in ordered_ids if employee_id in score_by_employee_id]
    # Keep a deterministic fallback for any historical row which no longer has a
    # current organization membership. It must remain exportable rather than vanish.
    ordered.extend(sorted(score_by_employee_id.values(), key=lambda row: (str(row.get("attraction_name") or ""), str(row.get("employee_name") or ""), str(row.get("employee_no") or ""))))
    return ordered


def employee_number_history_context(db: Session, employee_ids: list[int]) -> dict[int, list[EmployeeNumberHistory]]:
    if not employee_ids:
        return {}
    rows = (
        db.query(EmployeeNumberHistory)
        .filter(EmployeeNumberHistory.employee_id.in_(employee_ids))
        .order_by(EmployeeNumberHistory.employee_id, EmployeeNumberHistory.effective_on, EmployeeNumberHistory.id)
        .all()
    )
    result: dict[int, list[EmployeeNumberHistory]] = {}
    for row in rows:
        result.setdefault(row.employee_id, []).append(row)
    return result


def employee_number_status(employee_no: str, history: list[EmployeeNumberHistory] | None) -> str:
    if not history:
        return "当前工号"
    old_values = "、".join(dict.fromkeys(row.old_employee_no for row in history))
    return f"已变更：{old_values} → {employee_no}"


def employee_number_at_date(current_no: str, history: list[EmployeeNumberHistory] | None, occurred_on: str | None) -> str:
    """Resolve a visible historical number for exports; identity remains employee_id."""
    if not history or not occurred_on:
        return current_no
    value = str(occurred_on)[:10]
    number = current_no
    for change in reversed(history):
        if value < change.effective_on:
            number = change.old_employee_no
        else:
            break
    return number


def write_employee_number_history_sheet(wb: Workbook, db: Session, employee_ids: list[int]) -> None:
    """Add a review-only mapping sheet without exposing HR-only change reasons."""
    ws = wb.create_sheet("员工号变更对照")
    ws.append(["当前员工号", "历史员工号", "姓名", "生效日期", "变更状态", "说明"])
    histories = employee_number_history_context(db, employee_ids)
    employees = {row.id: row for row in db.query(Employee).filter(Employee.id.in_(list(histories))).all()} if histories else {}
    for employee_id, changes in histories.items():
        employee = employees.get(employee_id)
        if not employee:
            continue
        for change in changes:
            ws.append(excel_row([employee.employee_no, change.old_employee_no, employee.name, change.effective_on, "已变更", "历史记录与当前档案为同一员工"]))
    if ws.max_row == 1:
        ws.append(["", "", "", "", "无", "本次导出范围内无员工号变更记录"])
    style_sheet(ws, landscape=True)

    candidates = db.query(Employee).filter(Employee.id.in_(employee_ids)).order_by(Employee.employee_no).all() if employee_ids else []
    archived = [employee for employee in candidates if employee.account_deleted_at or employment_history(employee)]
    if archived:
        archive_sheet = wb.create_sheet("员工留档标记")
        archive_sheet.append(["员工号", "姓名", "人员状态", "删除时间", "说明", "重新入职日期"])
        for employee in archived:
            periods = employment_history(employee)
            if not periods:
                periods = [{"deleted_at": employee.account_deleted_at.isoformat()}]
            for period in periods:
                archive_sheet.append(excel_row([employee.employee_no, employee.name,
                    "已删除·留档" if employee.account_deleted_at else "曾删除·已重新注册",
                    period.get("deleted_at", "").replace("T", " "),
                    "原始业务记录保留，按原权限及统计月份导出", period.get("rehired_on", "")]))
        style_sheet(archive_sheet, landscape=True)


ARCHIVE_STATISTICS_STATUS = "停用后已删除，不计分"
ARCHIVE_STATISTICS_FILL = PatternFill("solid", fgColor="E5E7EB")


def write_monthly_score_row(ws, row: dict, role, status: str = "在职") -> int:
    participating = not status.startswith("LOA")
    disabled_on = row.get("archive_disabled_on")
    if disabled_on:
        status = f"{ARCHIVE_STATISTICS_STATUS}（{disabled_on} 停用）"
    elif row.get("account_deleted_at"):
        status = "已删除·留档"
    ws.append(excel_row([
        row["employee_no"],
        row["employee_name"],
        role.code if role else "",
        row.get("attraction_name") or "",
        row.get("recognition_score") if participating else "",
        row.get("attendance_score") if participating else "",
        row.get("deduction_score") if participating else "",
        row.get("total_score") if participating else "",
        status,
        row.get("employee_number_status", "当前工号"),
        row.get("acting_note") or "",
    ]))
    if disabled_on:
        for cell in ws[ws.max_row]:
            cell.fill = ARCHIVE_STATISTICS_FILL
    return ws.max_row


def write_organization_score_sheet(ws, data: dict, export_roles: dict[int, Role], loa_roles: dict[int, Role]) -> None:
    """Write the monthly score view as a collapsible Excel organization tree."""
    ws.append(["组织 / 员工", "员工号", "Title", "景点圈", "签卡加分", "全勤分", "扣分", "综合分", "人员状态", "工号状态", "备注"])
    header_fill = PatternFill("solid", fgColor="D9EAF7")
    attraction_fill = PatternFill("solid", fgColor="EAF3FE")
    gsm_fill = PatternFill("solid", fgColor="F0F5FA")
    supervisor_fill = PatternFill("solid", fgColor="EBF8F0")
    employee_fill = PatternFill("solid", fgColor="FFF9E6")
    loa_fill = PatternFill("solid", fgColor="F5F5F5")
    score_by_employee_id = {int(row["employee_id"]): row for row in [*data["scores"], *data.get("archive_rows", [])]}
    attraction_names = {str(node["node_id"]): node["name"] for node in data.get("hierarchy", []) if node.get("node_type") == "attraction"}
    supervisor_rows: list[tuple[int, list[int]]] = []
    current_supervisor_row: int | None = None
    current_employee_rows: list[int] = []

    def finish_supervisor() -> None:
        nonlocal current_supervisor_row, current_employee_rows
        if current_supervisor_row and current_employee_rows:
            ws.row_dimensions[current_supervisor_row].collapsed = True
            for employee_row in current_employee_rows:
                dimensions = ws.row_dimensions[employee_row]
                dimensions.outlineLevel = 3
                dimensions.hidden = True
            supervisor_rows.append((current_supervisor_row, current_employee_rows))
        current_supervisor_row = None
        current_employee_rows = []

    for node in data.get("hierarchy", []):
        node_type = node.get("node_type")
        if node_type == "attraction":
            finish_supervisor()
            ws.append([f"景点圈：{node['name']}"])
            row_number = ws.max_row
            ws.row_dimensions[row_number].outlineLevel = 0
            for cell in ws[row_number]:
                cell.fill = attraction_fill
                cell.font = Font(bold=True, color="1F4E78")
            continue
        if node_type == "gsm":
            finish_supervisor()
            ws.append([f"GSM层：{node['name']}（{node.get('role_name') or 'GSM'}）"])
            row_number = ws.max_row
            ws.row_dimensions[row_number].outlineLevel = 1
            for cell in ws[row_number]:
                cell.fill = gsm_fill
                cell.font = Font(bold=True, color="38536D")
            continue
        if node_type == "gsm_team":
            finish_supervisor()
            ws.append([node["name"]])
            row_number = ws.max_row
            ws.row_dimensions[row_number].outlineLevel = 1
            for cell in ws[row_number]:
                cell.fill = gsm_fill
                cell.font = Font(bold=True, color="38536D")
            continue
        if node_type == "supervisor":
            finish_supervisor()
            ws.append([
                # A group: "热力追踪A组（主管 X · 代理主管 Y；共N人）".
                f"{node['name']}（{node['role_name'] + '；' if node.get('role_name') else ''}共{node.get('member_count') or 0}人）",
                "",
                "",
                "",
                node.get("recognition_score") or 0,
                node.get("attendance_score") or 0,
                node.get("deduction_score") or 0,
                node.get("total_score") or 0,
                "小组汇总",
                "",
            ])
            current_supervisor_row = ws.max_row
            ws.row_dimensions[current_supervisor_row].outlineLevel = 2
            for cell in ws[current_supervisor_row]:
                cell.fill = supervisor_fill
                cell.font = Font(bold=True, color="276749")
            continue
        if node_type != "employee":
            continue
        score = score_by_employee_id.get(int(node["employee_id"]))
        if not score:
            continue
        row_number = write_monthly_score_row(ws, score, export_roles.get(int(node["employee_id"])))
        ws.cell(row_number, 1).value, ws.cell(row_number, 2).value = ws.cell(row_number, 2).value, ws.cell(row_number, 1).value
        current_employee_rows.append(row_number)
        if not score.get("archive_disabled_on"):
            for cell in ws[row_number]:
                cell.fill = employee_fill

    finish_supervisor()

    if data.get("loa_rows"):
        ws.append(["LOA 当月不参与计分"])
        loa_header_row = ws.max_row
        for cell in ws[loa_header_row]:
            cell.fill = loa_fill
            cell.font = Font(bold=True, color="666666")
        for row in sorted(data["loa_rows"], key=lambda item: (str(item.get("attraction_name") or ""), str(item.get("employee_name") or ""), str(item.get("employee_no") or ""))):
            row_number = write_monthly_score_row(ws, row, loa_roles.get(int(row["employee_id"])), row.get("employment_status") or "LOA（当月不参与计分）")
            ws.cell(row_number, 1).value, ws.cell(row_number, 2).value = ws.cell(row_number, 2).value, ws.cell(row_number, 1).value
            ws.row_dimensions[row_number].outlineLevel = 1
            for cell in ws[row_number]:
                cell.fill = loa_fill

    apply_score_format(ws, (5, 6, 7, 8))
    ws.sheet_properties.outlinePr.summaryBelow = False
    ws.sheet_view.showOutlineSymbols = True
    style_sheet(ws, landscape=True)
    # The tree headings are navigation rows, not records. Filtering remains available
    # in the flat detail sheet where it cannot hide structural context.
    ws.auto_filter.ref = None
    # Reapply the tree heading styling because style_sheet owns the ordinary header only.
    for cell in ws[1]:
        cell.fill = header_fill


def append_supervisor_score_sheets(wb: Workbook, db: Session, data: dict, month: str) -> None:
    """Supervisor performance sits in its own sheets of the same monthly export."""
    month_start = date.fromisoformat(f"{month}-01")
    month_end = month_start.replace(day=monthrange(month_start.year, month_start.month)[1]).isoformat()
    archives = data.get("archive_rows", [])
    ids = [int(row["employee_id"]) for row in [*data["scores"], *data["loa_rows"], *archives]]
    roles = base_roles_at(db, ids, month_end) if ids else {}
    write_organization_score_sheet(wb.create_sheet("主管月度综合分"), data, roles, roles)
    ordered = sorted(data["scores"], key=lambda row: (-float(row.get("total_score") or 0), str(row.get("employee_no") or "")))
    write_monthly_score_detail_sheet(wb.create_sheet("主管月度综合分明细"), ordered, data["loa_rows"], roles, roles, archives)
    add_personnel_groups(wb["主管月度综合分明细"], data)


def write_monthly_score_detail_sheet(ws, rows: list[dict], loa_rows: list[dict], export_roles: dict[int, Role], loa_roles: dict[int, Role],
                                     archive_rows=()) -> None:
    """Keep the previous flat, filterable worksheet for editing and ad-hoc searches."""
    ws.append(["员工号", "姓名", "Title", "景点圈", "签卡加分", "全勤分", "扣分", "综合分", "人员状态", "工号状态", "备注"])
    for row in rows:
        write_monthly_score_row(ws, row, export_roles.get(int(row["employee_id"])))
    for row in loa_rows:
        write_monthly_score_row(ws, row, loa_roles.get(int(row["employee_id"])), row.get("employment_status") or "LOA（当月不参与计分）")
    for row in archive_rows:
        write_monthly_score_row(ws, row, export_roles.get(int(row["employee_id"])))
    apply_score_format(ws, (5, 6, 7, 8))
    style_sheet(ws, landscape=True)


def write_loa_detail_sheet(ws, rows: list[dict], employees: dict[int, Employee], roles: dict[int, Role]) -> None:
    """Keep the source LOA dates visible while making their exclusion obvious."""
    ws.append(["员工号", "姓名", "Title", "景点圈", "开始日期", "结束日期", "备注", "计分状态", "登记类型"])
    grey = PatternFill("solid", fgColor="D9D9D9")
    for row in rows:
        employee = employees.get(int(row["employee_id"]))
        role = roles.get(int(row["employee_id"]))
        ws.append(excel_row([
            employee.employee_no if employee else "",
            employee.name if employee else "",
            role.code if role else "",
            row.get("attraction_name") or "",
            row["starts_on"],
            row["ends_on"],
            row.get("note") or "",
            "当月不参与计分",
            row.get("period_type", "LOA"),
        ]))
        for cell in ws[ws.max_row]:
            cell.fill = grey
    style_sheet(ws, landscape=True)
    apply_date_format(ws, (5, 6))


def write_hierarchical_performance_sheet(ws, data: dict) -> None:
    """Write an editable, collapsible tree whose upper rows are formulas over record rows."""
    ws.append(["层级 / 明细", "日期", "类别", "对象", "详情", "加分", "全勤分", "扣分", "综合分", "景点圈键", "GSM键", "组长键", "员工ID", "行类型", "明细类型"])
    header_fill = PatternFill("solid", fgColor="D9EAF7")
    fills = {
        "attraction": PatternFill("solid", fgColor="EAF3FE"),
        "gsm": PatternFill("solid", fgColor="F0F5FA"),
        "supervisor": PatternFill("solid", fgColor="EBF8F0"),
        "employee": PatternFill("solid", fgColor="FFF9E6"),
        "category": PatternFill("solid", fgColor="FFFDF2"),
        "detail": PatternFill("solid", fgColor="FFFFFF"),
    }
    duplicate_fill = PatternFill("solid", fgColor="FFF2CC")
    for cell in ws[1]:
        cell.fill = header_fill
        cell.font = Font(bold=True)
    contexts: dict[int, dict[str, str]] = {}
    attraction_key = gsm_key = leader_key = ""
    for node in data.get("hierarchy", []):
        kind = node.get("node_type")
        if kind == "attraction":
            attraction_key = f"ATTRACTION:{node.get('node_id')}"
            gsm_key = leader_key = ""
        elif kind in {"gsm", "gsm_team"}:
            gsm_key = f"GSM:{node.get('node_id')}"
            leader_key = ""
        elif kind == "supervisor":
            leader_key = f"LEADER:{node.get('node_id')}"
        elif kind == "employee" and node.get("employee_id") is not None:
            contexts[int(node["employee_id"])] = {"attraction": attraction_key, "gsm": gsm_key, "leader": leader_key}

    records: dict[int, list[dict]] = {}
    def add_record(employee_id: int, record: dict) -> None:
        records.setdefault(int(employee_id), []).append(record)

    for row in data.get("recognitions", []):
        cap_note = row.get("monthly_cap_reason") or ""
        add_record(row["employee_id"], {"date": row["recognition_date"], "type": "加分", "object": row["recognition_type"], "detail": f"认可人：{row['recognizer_name']}；{row['content']}" + (f"；{cap_note}" if cap_note else ""), "add": float(row.get("credited_fraction", row["fraction"])) if row["status"] == "confirmed" else 0, "attendance": 0, "deduction": 0, "status": row["status_name"], "duplicate": bool(row.get("same_day_duplicate")), "duplicate_note": (f"同日重复：第{int(row.get('same_day_duplicate_sequence') or 0)}次" if row.get("same_day_duplicate") else "")})
    for row in data.get("deductions", []):
        upgrade_role = row.get("upgrade_role") or ""
        upgrade_state = row.get("upgrade_state") or ""
        add_record(row["employee_id"], {"date": row["occurred_on"], "type": "扣分", "object": f"{row['deduction_type']} · {row['deduction_level']}", "detail": row["description"], "add": 0, "attendance": 0, "deduction": -abs(float(row["actual_points"])) if row["status"] == "active" else 0, "status": row["status_name"], "duplicate": False, "duplicate_note": "", "upgrade_role": upgrade_role, "upgrade_state": upgrade_state, "upgrade_request_id": row.get("upgrade_request_id") or 0})
    for row in data.get("sick_leaves", []):
        add_record(row["employee_id"], {"date": f"{row['leave_start_date']} 至 {row['leave_end_date']}", "type": "缺勤", "object": f"{float(row['leave_days']):.1f}天", "detail": row.get("note") or "无备注", "add": 0, "attendance": 0, "deduction": 0, "status": row["status_name"], "duplicate": False, "duplicate_note": ""})
    for row in [*data.get("scores", []), *data.get("archive_rows", [])]:
        add_record(row["employee_id"], {"date": row.get("month") or data.get("month") or "", "type": "全勤", "object": "当月全勤分", "detail": "可编辑全勤分后将联动上层汇总", "add": 0, "attendance": float(row.get("attendance_score") or 0), "deduction": 0, "status": "计入综合分", "duplicate": False, "duplicate_note": ""})

    def formula_for(row_number: int, scope: str) -> None:
        column = {"attraction": "J", "gsm": "K", "leader": "L", "employee": "M"}[scope]
        for output_column, detail_type in (("F", "加分"), ("G", "全勤"), ("H", "扣分")):
            ws[f"{output_column}{row_number}"] = f'=SUMIFS(${output_column}:${output_column},${column}:${column},${column}{row_number},$N:$N,"明细",$O:$O,"{detail_type}")'
        ws[f"I{row_number}"] = f"=SUM(F{row_number}:H{row_number})"

    def append_header(label: str, level: int, scope: str, context: dict[str, str], kind: str, hidden: bool = False) -> int:
        ws.append([label, "", "", "", "", "", "", "", "", context["attraction"], context["gsm"], context["leader"], context.get("employee", ""), "汇总", ""])
        row_number = ws.max_row
        formula_for(row_number, scope)
        ws.row_dimensions[row_number].outlineLevel = level
        ws.row_dimensions[row_number].hidden = hidden
        for cell in ws[row_number]:
            cell.fill = fills[kind]
            cell.font = Font(bold=True)
        return row_number

    current_context = {"attraction": "", "gsm": "", "leader": "", "employee": ""}
    for node in data.get("hierarchy", []):
        kind = node.get("node_type")
        if kind == "attraction":
            current_context = {"attraction": f"ATTRACTION:{node.get('node_id')}", "gsm": "", "leader": "", "employee": ""}
            append_header(f"景点圈：{node['name']}", 0, "attraction", current_context, "attraction")
        elif kind in {"gsm", "gsm_team"}:
            current_context["gsm"] = f"GSM:{node.get('node_id')}"
            current_context["leader"] = current_context["employee"] = ""
            append_header(f"GSM层：{node['name']}（{node.get('role_name') or 'GSM'}）", 1, "gsm", current_context, "gsm")
        elif kind == "supervisor":
            current_context["leader"] = f"LEADER:{node.get('node_id')}"
            current_context["employee"] = ""
            row_number = append_header(f"{node['name']}（{node['role_name'] + '；' if node.get('role_name') else ''}{node.get('member_count') or 0}人）", 2, "leader", current_context, "supervisor")
            ws.row_dimensions[row_number].collapsed = True
        elif kind == "employee" and node.get("employee_id") is not None:
            employee_id = int(node["employee_id"])
            context = dict(contexts.get(employee_id, current_context))
            context["employee"] = str(employee_id)
            archived = node.get("archive_disabled_on")
            if archived:
                # Preserve personal detail formulas while removing these rows from the parent sums.
                context.update(attraction="", gsm="", leader="")
            label = f"组员：{node['employee_name']}（{node.get('role_name') or node.get('role_code') or ''}）"
            if archived:
                label += f" · {ARCHIVE_STATISTICS_STATUS}"
            employee_row = append_header(label, 3, "employee", context, "employee", hidden=True)
            if archived:
                for cell in ws[employee_row]:
                    cell.fill = ARCHIVE_STATISTICS_FILL
            ws.row_dimensions[employee_row].collapsed = True
            for category in ("加分", "扣分", "缺勤", "全勤"):
                category_rows = [item for item in records.get(employee_id, []) if item["type"] == category]
                ws.append([f"{category}明细（{len(category_rows)}条）", "", "", "", "", "", "", "", "", context["attraction"], context["gsm"], context["leader"], str(employee_id), "分类", category])
                category_row = ws.max_row
                for output_column, detail_type in (("F", "加分"), ("G", "全勤"), ("H", "扣分")):
                    ws[f"{output_column}{category_row}"] = f'=SUMIFS(${output_column}:${output_column},$M:$M,$M{category_row},$N:$N,"明细",$O:$O,"{detail_type}")'
                ws[f"I{category_row}"] = f"=SUM(F{category_row}:H{category_row})"
                ws.row_dimensions[category_row].outlineLevel = 4
                ws.row_dimensions[category_row].hidden = True
                ws.row_dimensions[category_row].collapsed = True
                for cell in ws[category_row]:
                    cell.fill = fills["category"]
                    cell.font = Font(bold=True)
                for item in category_rows:
                    detail = item["detail"] + (f"；{item['duplicate_note']}" if item["duplicate_note"] else "")
                    ws.append(["记录详情", item["date"], item["type"], excel_safe_value(item["object"]), excel_safe_value(detail), item["add"], item["attendance"], item["deduction"], f"=SUM(F{ws.max_row + 1}:H{ws.max_row + 1})", context["attraction"], context["gsm"], context["leader"], str(employee_id), "明细", item["type"]])
                    detail_row = ws.max_row
                    ws.row_dimensions[detail_row].outlineLevel = 5
                    ws.row_dimensions[detail_row].hidden = True
                    if item["duplicate"]:
                        for cell in ws[detail_row]:
                            cell.fill = duplicate_fill
                    if item.get("upgrade_role") == "source_first":
                        for cell in ws[detail_row]: cell.fill = PatternFill("solid", fgColor="DDEBF7")
                    elif item.get("upgrade_role") == "source_second":
                        for cell in ws[detail_row]: cell.fill = PatternFill("solid", fgColor="FFF2CC")
                    elif item.get("upgrade_role") == "result":
                        for cell in ws[detail_row]: cell.fill = PatternFill("solid", fgColor="E2F0D9")
                    elif item.get("upgrade_state") in {"pending", "rejected"}:
                        for cell in ws[detail_row]: cell.fill = PatternFill("solid", fgColor="FCE4D6" if item.get("upgrade_state") == "pending" else "E7E6E6")

    apply_score_format(ws, range(6, 10))
    for column in ("J", "K", "L", "M", "N", "O"):
        ws.column_dimensions[column].hidden = True
    ws.freeze_panes = "A2"
    ws.sheet_properties.outlinePr.summaryBelow = False
    ws.sheet_view.showOutlineSymbols = True
    for column in ws.columns:
        letter = column[0].column_letter
        if letter not in {"J", "K", "L", "M", "N", "O"}:
            ws.column_dimensions[letter].width = min(max(max(len(str(cell.value or "")) for cell in column) + 2, 12), 42)
    configure_sheet(ws, freeze="A2", landscape=True)

def build_points_ranking_workbook(db: Session, data: dict, keyword: str) -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "积点榜"
    write_merged_title(ws, "积点榜", 7)
    population = "LEAD" if data["population"] == "supervisor" else "CM/TR"
    context = (
        f"{data['attraction_name']}  ·  {population}  ·  "
        f"{data['start_date']} 至 {data['end_date']}  ·  {data['total']} 人"
    )
    for row, content in [
        (2, context),
        (3, "认可按认可日期统计，历史补录与修正按入账日期统计。活动支出与退款不计入排名。"),
    ]:
        ws.merge_cells(start_row=row, start_column=1, end_row=row, end_column=7)
        cell = ws.cell(row, 1, excel_safe_value(content))
        cell.font = Font(name="Microsoft YaHei", size=10, color="425A70")
        cell.alignment = BODY_ALIGNMENT
        ws.row_dimensions[row].height = 24

    ws.append(["排名", "员工号", "姓名", "角色", "所属景点圈", "小组", "区间累计积点（点）"])
    for row in data["rows"]:
        ws.append(excel_row([
            row["rank"], row["employee_no"], row["employee_name"], row["role_name"],
            row["attraction_name"], row["group_label"], int(row["score"]),
        ]))
    for column, width in zip("ABCDEFG", (9, 14, 16, 20, 17, 36, 22)):
        ws.column_dimensions[column].width = width
    heading_font = Font(name="Microsoft YaHei", bold=True, color="FFFFFF")
    for cell in ws[4]:
        cell.font = heading_font
        cell.fill = TITLE_FILL
        cell.alignment = BODY_ALIGNMENT
    body_font = Font(name="Microsoft YaHei", size=11, color="183451")
    points_font = Font(name="Microsoft YaHei", size=11, bold=True, color="155AC8")
    stripe = PatternFill("solid", fgColor="F2F7FC")
    for row in ws.iter_rows(min_row=5, max_row=ws.max_row, max_col=7):
        for cell in row:
            cell.font = body_font
            cell.border = THIN_BORDER
            cell.alignment = BODY_ALIGNMENT
            if cell.row % 2 == 0:
                cell.fill = stripe
        row[1].number_format = "@"
        row[-1].font = points_font
        row[-1].number_format = "#,##0"
        row[-1].alignment = Alignment(horizontal="right", vertical="center", indent=1)
    fit_row_heights(ws, start_row=4)
    configure_sheet(ws, freeze="D5", landscape=True)
    ws.print_title_rows = "1:4"
    ws.auto_filter.ref = f"A4:G{ws.max_row}"
    if not data["rows"]:
        ws.merge_cells("A5:G5")
        ws["A5"] = "当前条件下暂无排名数据"
        ws["A5"].font = body_font
        ws.row_dimensions[5].height = 24

    notes = wb.create_sheet("导出说明")
    notes.append(["项目", "内容"])
    append_export_context(notes, [
        ("景点圈", data["attraction_name"]),
        ("统计日期", f"{data['start_date']} 至 {data['end_date']}"),
        ("排名人群", population),
        ("员工搜索", keyword.strip() or "全部员工"),
        ("导出人数", data["total"]),
        ("排名范围", f"共 {data.get('rank_total', data['total'])} 人，搜索保留原名次"),
    ])
    notes.column_dimensions["A"].width = 16
    notes.column_dimensions["B"].width = 45
    configure_sheet(notes)
    write_employee_number_history_sheet(wb, db, [row["employee_id"] for row in data["rows"]])
    return wb


def build_pr_rankings_workbook(db: Session, data: dict, category: str, *, keyword: str = "") -> Workbook:
    if category == "points":
        return build_points_ranking_workbook(db, data, keyword)
    wb = Workbook()
    ws = wb.active
    ws.title = "PR排名数据"
    ranking_employee_ids = [int(row["employee_id"]) for row in data["rows"] if row.get("employee_id") is not None]
    ranking_employees = {employee.id: employee for employee in db.query(Employee).filter(Employee.id.in_(ranking_employee_ids)).all()} if ranking_employee_ids else {}
    ranking_histories = employee_number_history_context(db, ranking_employee_ids)
    for row in data["rows"]:
        employee_id = row.get("employee_id")
        if employee_id is None:
            row["employee_number_status"] = "当前工号"
            continue
        employee = ranking_employees.get(int(employee_id))
        current_no = employee.employee_no if employee else row["employee_no"]
        row["employee_no"] = current_no
        row["employee_number_status"] = employee_number_status(current_no, ranking_histories.get(int(employee_id)))
    if category == "overall":
        headers = ["排名", "员工号", "工号状态", "姓名", "角色", "小组", "加分", "扣分", "全勤分", "综合分"]
        ws.append(headers)
        for row in data["rows"]:
            ws.append(excel_row([row["rank"], row["employee_no"], row["employee_number_status"], row["employee_name"], row["role_name"], row["group_label"], row["recognition_score"], row["deduction_score"], row["attendance_score"], row["total_score"]]))
    elif category == "absence":
        headers = ["排名", "员工号", "工号状态", "姓名", "角色", "小组", "缺勤类型", "登记次数", "缺勤天数", "计费天数", "扣减全勤分", "最近一次缺勤"]
        ws.append(headers)
        for row in data["rows"]:
            ws.append(excel_row([row["rank"], row["employee_no"], row["employee_number_status"], row["employee_name"], row["role_name"], row["group_label"], data["subtype_name"], row["count"], row["leave_days"], row["charged_days"], row["score"], row["recent_date"]]))
    elif category in {"leader", "gsm_leader"}:
        venue_columns = data.get("venue_columns", [])
        person_label = "GSM/TA GSM/AM/OM" if category == "gsm_leader" else "LEAD/TA LEAD"
        ws.append(["排名", "员工号", "工号状态", person_label, "角色", "类型", "认可次数（总数）",
                   *[c["name"] for c in venue_columns], "累计加分", "最近一次认可"])
        for row in data["rows"]:
            ws.append(excel_row([row["rank"], row["employee_no"], row["employee_number_status"],
                                 row["employee_name"], row["role_name"], data["subtype_name"], row["count"],
                                 *[row["venue_counts"].get(c["key"], 0) for c in venue_columns],
                                 row["score"], row["recent_date"]]))
    else:
        person_label = "员工"
        headers = ["排名", "员工号", "工号状态", person_label, "角色", "小组", "类型", "登记次数", "累计分值", "最近一次登记"]
        ws.append(headers)
        for row in data["rows"]:
            ws.append(excel_row([row["rank"], row["employee_no"], row["employee_number_status"], row["employee_name"], row["role_name"], row["group_label"], data["subtype_name"], row["count"], row["score"], row["recent_date"]]))
    if data.get("uncapped_ranking"):
        ws.cell(1, 11, "未封顶分数（累计分值排名依据）")
        for index, row in enumerate(data["rows"], start=2):
            ws.cell(index, 11, row["uncapped_score"])
        apply_score_format(ws, (11,))
    if any(row.get("acting_note") for row in data["rows"]):
        # Acting-duty windows inside the ranking range, e.g. 含 TA 主管期间得分.
        note_column = ws.max_column + 1
        ws.cell(1, note_column, "备注")
        for index, row in enumerate(data["rows"], start=2):
            ws.cell(index, note_column, row.get("acting_note") or "")
    if category == "absence":
        # 保留原有的可选备注列位置，新增字段始终放在最后。
        registered_column = ws.max_column + 1
        ws.cell(1, registered_column, "原单登记天数")
        for index, row in enumerate(data["rows"], start=2):
            ws.cell(index, registered_column, row.get("registered_days", row["leave_days"]))
    style_sheet(ws, landscape=True)
    add_banded_table(ws, ws.dimensions, "PrRankingData")
    if category == "overall":
        apply_score_format(ws, (7, 8, 9, 10))
    elif category == "absence":
        apply_score_format(ws, (11,))
        apply_date_format(ws, (12,))
    elif category in {"leader", "gsm_leader"}:
        apply_score_format(ws, (8 + len(venue_columns),))
        apply_date_format(ws, (9 + len(venue_columns),))
    else:
        apply_score_format(ws, (9,))
        apply_date_format(ws, (10,))
    write_employee_number_history_sheet(wb, db, ranking_employee_ids)
    present_detail(ws)
    context = wb.create_sheet("导出说明")
    context.append(["项目", "内容"])
    append_export_context(context, [("统计日期", f"{data.get('start_date', '')} 至 {data.get('end_date', '')}"),
                                    ("签卡人所属圈" if data.get("circle_scope") == "issuer" else "景点圈", data.get("attraction_name", "")),
                                    ("排名类别", category), ("排序方式", data.get("sort_by", "")),
                                    ("导出人数", len(data["rows"]))])
    if category in {"leader", "gsm_leader"}:
        append_export_context(context, [("被认可人群", data["population_name"]),
                                        ("统计口径", "仅签卡人；代录不计；已确认且未撤回的有效认可，每条计一次。"),
                                        ("景点明细", "按签卡发生景点归入景点圈，各列合计等于认可总数。"),
                                        ("范围说明", "按签卡人所属圈筛选；无所属圈的AM/OM按接收人所属圈筛选。" if data["circle_scope"] == "issuer" else "仅本圈CM/TR收到的认可，不包含其他圈记录")])
    if "rank_total" in data:
        append_export_context(context, [("排名范围", f"共 {data['rank_total']} 人，搜索保留原名次")])
    if data.get("attendance_note"):
        append_export_context(context, [("涉及月份", "、".join(data["attendance_months"])),
                                        ("全勤口径", data["attendance_note"])])
        context.cell(context.max_row, 2).alignment = Alignment(wrap_text=True, vertical="center")
        context.row_dimensions[context.max_row].height = 60
    context.column_dimensions["A"].width = 24
    context.column_dimensions["B"].width = 64
    configure_sheet(context)
    return wb


def build_statistics_workbook(
    db: Session,
    data: dict,
    *,
    month: str,
    attraction_id: int | None,
    keyword: str | None,
    exporter_no: str,
    exporter_name: str,
    exporter_role_name: str,
    exporter_role_code: str,
) -> tuple[Workbook, str, str]:
    month_start = date.fromisoformat(f"{month}-01")
    month_end = month_start.replace(day=monthrange(month_start.year, month_start.month)[1]).isoformat()
    archives = data.get("archive_rows", [])
    export_roles = base_roles_at(db, [int(row["employee_id"]) for row in [*data["scores"], *data["loa_rows"], *archives, *data.get("loa_periods", [])]], month_end)
    recognition_counts: dict[int, int] = {}
    for row in data["recognitions"]:
        if row["status"] == "confirmed":
            recognition_counts[row["employee_id"]] = recognition_counts.get(row["employee_id"], 0) + 1
    wb = Workbook()
    # The hierarchy sheet deliberately rolls up editable record rows with formulas.
    # Ask Excel/WPS to recalculate those formulas immediately after opening the file.
    wb.calculation.fullCalcOnLoad = True
    wb.calculation.forceFullCalc = True
    wb.calculation.calcMode = "auto"
    exported_at = datetime.now()
    selected_attraction = db.get(Attraction, attraction_id) if attraction_id else None
    attraction_label = selected_attraction.name if selected_attraction else "全部可见景点圈"
    title_label = data["title"] or "CM/TR全部"
    keyword_label = (keyword or "").strip() or "无"
    ws0 = wb.active
    ws0.title = "导出说明"
    write_merged_title(ws0, f"认可数据 · {month} · {attraction_label}", 2)
    next_row = write_label_value_pairs(
        ws0,
        [
            ("统计月份", month),
            ("景点圈", attraction_label),
            ("Title", title_label),
            ("员工搜索", keyword_label),
            ("导出账号", f"{exporter_no} · {exporter_name}"),
            ("导出账号角色", f"{exporter_role_name}（{exporter_role_code}）"),
            ("导出时间", exported_at.strftime("%Y-%m-%d %H:%M:%S")),
            ("在职计分人数", len(data["scores"])),
            ("整月LOA/STA排除人数", len(data["loa_rows"])),
            ("停用后已删除（不计分）", len(archives)),
            ("小组平均分口径", f"{title_label}筛选后小组综合分 ÷ 参与计分人数"),
            ("组织归属依据", data.get("organization_basis") or "未提供"),
            ("数据更新时间", data.get("data_updated_at") or "未提供"),
        ],
        2,
    )
    scores = data["scores"]
    recognition_total = round(sum(float(row.get("recognition_score") or 0) for row in scores), 2)
    deduction_total = round(sum(float(row.get("deduction_score") or 0) for row in scores), 2)
    attendance_values = [float(row.get("attendance_score") or 0) for row in scores]
    if max(attendance_values, default=0.0) >= 11.99:
        perfect_count = sum(value >= 11.99 for value in attendance_values)
    else:
        sick_ids = {int(row["employee_id"]) for row in data["sick_leaves"] if row.get("status") != "void" and row.get("employee_id") is not None}
        perfect_count = sum(1 for row in scores if float(row.get("attendance_score") or 0) > 0 and int(row["employee_id"]) not in sick_ids)
    top3 = sorted(scores, key=lambda row: (-float(row.get("total_score") or 0), str(row.get("employee_no") or "")))[:3]
    top3_label = "、".join(f"{row.get('employee_name')} {float(row.get('total_score') or 0):.2f}" for row in top3) or "无"
    write_kpi_block(
        ws0,
        [
            ("加分合计", recognition_total),
            ("扣分合计", deduction_total),
            ("全勤人数", perfect_count),
            ("综合分 Top3", top3_label),
        ],
        next_row + 1,
    )
    configure_sheet(ws0, freeze="A2", landscape=False)
    loa_role_ids = [int(row["employee_id"]) for row in data["loa_rows"]]
    loa_roles = base_roles_at(db, loa_role_ids, month_end) if loa_role_ids else {}
    ordered_scores = ordered_statistics_score_rows(data)
    export_employee_ids = sorted(
        {
            int(row["employee_id"])
            for bucket in (data["scores"], data["loa_rows"], archives, data["recognitions"], data["deductions"], data["sick_leaves"], data.get("loa_periods", []))
            for row in bucket
            if row.get("employee_id") is not None
        }
    )
    export_employees = {employee.id: employee for employee in db.query(Employee).filter(Employee.id.in_(export_employee_ids)).all()} if export_employee_ids else {}
    number_histories = employee_number_history_context(db, export_employee_ids)
    for row in [*data["scores"], *data["loa_rows"], *archives]:
        current_no = export_employees.get(int(row["employee_id"]), None)
        row["employee_number_status"] = employee_number_status(current_no.employee_no if current_no else row["employee_no"], number_histories.get(int(row["employee_id"])))
    for bucket, date_key in ((data["recognitions"], "recognition_date"), (data["deductions"], "occurred_on"), (data["sick_leaves"], "leave_start_date")):
        for row in bucket:
            employee = export_employees.get(int(row["employee_id"]))
            current_no = employee.employee_no if employee else row["employee_no"]
            row["current_employee_no"] = current_no
            row["export_employee_no"] = employee_number_at_date(current_no, number_histories.get(int(row["employee_id"])), row.get(date_key))
            row["employee_number_status"] = employee_number_status(current_no, number_histories.get(int(row["employee_id"])))
    ws = wb.create_sheet("月度综合分")
    write_organization_score_sheet(ws, data, export_roles, loa_roles)
    ws_monthly_detail = wb.create_sheet("月度综合分明细")
    write_monthly_score_detail_sheet(ws_monthly_detail, ordered_scores, data["loa_rows"], export_roles, loa_roles, archives)
    add_personnel_groups(ws_monthly_detail, data)
    contains_sta = any(row.get("period_type") == "STA" for row in data.get("loa_periods", []))
    ws_loa = wb.create_sheet("LOA与STA明细" if contains_sta else "LOA明细")
    write_loa_detail_sheet(ws_loa, data.get("loa_periods", []), export_employees, export_roles)
    ws_hierarchy = wb.create_sheet("层级绩效明细")
    write_hierarchical_performance_sheet(ws_hierarchy, data)
    write_employee_number_history_sheet(wb, db, export_employee_ids)
    wb.active = wb.sheetnames.index(ws_hierarchy.title)
    ws2 = wb.create_sheet("签卡明细")
    ws2.append(["记录编号", "日期", "员工号", "姓名", "类型", "认可人", "原始分值", "实际计入分值", "封顶状态/原因", "POC周期", "POC原因", "内容", "状态", "录入人", "当月已确认认可次数", "同日重复登记", "撤回人", "撤回时间", "撤回原因", "发生时员工号", "当前员工号", "工号状态"])
    detail_locations: dict[str, tuple[str, int]] = {}
    for row in data["recognitions"]:
        record_no = f"REC-{row['id']}"
        duplicate_label = f"是（第{int(row.get('same_day_duplicate_sequence') or 0)}次）" if row.get("same_day_duplicate") else "否"
        cap_label = row.get("monthly_cap_reason") or ({"within_limit": "单项上限内", "legacy_not_limited": "生效日前历史记录"}.get(row.get("monthly_cap_status"), "不适用"))
        ws2.append(excel_row([record_no, row["recognition_date"], row["current_employee_no"], row["employee_name"], row["recognition_type"], row["recognizer_name"], row["fraction"], row.get("credited_fraction", row["fraction"]), cap_label, row.get("poc_period_key") or "", row.get("poc_reason") or "", row["content"], row["status_name"], row["operator_name"], recognition_counts.get(row["employee_id"], 0), duplicate_label, row["voided_by_name"], row["voided_at"], row["void_reason"], row["export_employee_no"], row["current_employee_no"], row["employee_number_status"]]))
        detail_locations[record_no] = (ws2.title, ws2.max_row)
    style_sheet(ws2, landscape=True)
    add_banded_table(ws2, ws2.dimensions, "RecognitionDetails")
    apply_score_format(ws2, (7, 8))
    apply_date_format(ws2, (2,))
    for row in data["recognitions"]:
        if row.get("same_day_duplicate"):
            detail_row = detail_locations[f"REC-{row['id']}"][1]
            for cell in ws2[detail_row]:
                cell.fill = PatternFill("solid", fgColor="FFF2CC")
    ws3 = wb.create_sheet("扣分明细")
    ws3.append(["记录编号", "日期", "员工号", "姓名", "类型", "等级", "实际扣分", "登记人", "状态", "说明", "升级关联", "升级角色", "升级状态", "作废人", "作废时间", "作废原因", "发生时员工号", "当前员工号", "工号状态"])
    for row in data["deductions"]:
        record_no = f"DED-{row['id']}"
        upgrade_no = f"UPG-{int(row['upgrade_request_id']):06d}" if row.get("upgrade_request_id") else ""
        ws3.append(excel_row([record_no, row["occurred_on"], row["current_employee_no"], row["employee_name"], row["deduction_type"], row["deduction_level"], row["actual_points"], row["submitter_name"], row["status_name"], row["description"], upgrade_no, row.get("upgrade_role") or "", row.get("upgrade_state_name") or "", row["voided_by_name"], row["voided_at"], row["void_reason"], row["export_employee_no"], row["current_employee_no"], row["employee_number_status"]]))
        detail_locations[record_no] = (ws3.title, ws3.max_row)
    style_sheet(ws3, landscape=True)
    add_banded_table(ws3, ws3.dimensions, "DeductionDetails")
    apply_score_format(ws3, (7,))
    apply_date_format(ws3, (2,))
    for row in data["deductions"]:
        detail_row = detail_locations[f"DED-{row['id']}"][1]
        color = {"source_first": "DDEBF7", "source_second": "FFF2CC", "result": "E2F0D9"}.get(row.get("upgrade_role") or "")
        if not color and (row.get("upgrade_state") or "") == "pending":
            color = "FCE4D6"
        if not color and (row.get("upgrade_state") or "") == "rejected":
            color = "E7E6E6"
        if color:
            for cell in ws3[detail_row]:
                cell.fill = PatternFill("solid", fgColor=color)
    ws4 = wb.create_sheet("病假明细")
    ws4.append(["记录编号", "开始日期", "结束日期", "员工号", "姓名", "实际天数", "计费天数", "登记人", "状态", "备注", "作废人", "作废时间", "作废原因", "发生时员工号", "当前员工号", "工号状态"])
    for row in data["sick_leaves"]:
        record_no = f"SICK-{row['id']}"
        ws4.append(excel_row([record_no, row["leave_start_date"], row["leave_end_date"], row["current_employee_no"], row["employee_name"], row["leave_days"], row["charged_days"], row["submitter_name"], row["status_name"], row["note"], row["voided_by_name"], row["voided_at"], row["void_reason"], row["export_employee_no"], row["current_employee_no"], row["employee_number_status"]]))
        detail_locations[record_no] = (ws4.title, ws4.max_row)
    style_sheet(ws4, landscape=True)
    add_banded_table(ws4, ws4.dimensions, "SickLeaveDetails")
    apply_date_format(ws4, (2, 3))
    ws5 = wb.create_sheet("作废操作记录")
    ws5.append(["记录类型", "记录编号", "原记录", "业务日期", "员工号", "姓名", "原登记人", "操作人", "操作时角色", "操作时管理范围", "操作时间", "操作原因", "作废前状态", "原分值/天数", "原始内容"])
    void_locations: dict[str, int] = {}
    for row in data["recognitions"]:
        if row["status"] == "void":
            record_no = f"REC-{row['id']}"
            ws5.append(excel_row(["签卡撤回", record_no, "查看原记录", row["recognition_date"], row["employee_no"], row["employee_name"], row["operator_name"], row["voided_by_name"], row["voided_by_role_name"] or "历史数据未记录", row["void_permission_scope"] or "历史数据未记录", row["voided_at"], row["void_reason"], row["voided_from_status"] or "历史数据未记录", f"{row['fraction']:.2f}分", f"{row['recognition_type']} · {row['content']}"]))
            void_locations[record_no] = ws5.max_row
    for row in data["deductions"]:
        if row["status"] == "void":
            record_no = f"DED-{row['id']}"
            ws5.append(excel_row(["扣分作废", record_no, "查看原记录", row["occurred_on"], row["employee_no"], row["employee_name"], row["submitter_name"], row["voided_by_name"], row["voided_by_role_name"] or "历史数据未记录", row["void_permission_scope"] or "历史数据未记录", row["voided_at"], row["void_reason"], row["voided_from_status"] or "历史数据未记录", f"-{row['points']:.2f}分", f"{row['deduction_type']} · {row['deduction_level']} · {row['description']}"]))
            void_locations[record_no] = ws5.max_row
    for row in data["sick_leaves"]:
        if row["status"] == "void":
            record_no = f"SICK-{row['id']}"
            ws5.append(excel_row(["病假作废", record_no, "查看原记录", row["leave_start_date"], row["employee_no"], row["employee_name"], row["submitter_name"], row["voided_by_name"], row["voided_by_role_name"] or "历史数据未记录", row["void_permission_scope"] or "历史数据未记录", row["voided_at"], row["void_reason"], row["voided_from_status"] or "历史数据未记录", f"{row['leave_days']:.1f}天（计费{row['charged_days']:.1f}天）", f"{row['leave_start_date']}至{row['leave_end_date']} · {row['note'] or '无备注'}"]))
            void_locations[record_no] = ws5.max_row
    style_sheet(ws5, landscape=True)
    void_fill = PatternFill("solid", fgColor="FDECEC")
    void_font = Font(color="9F1D1D")
    link_font = Font(color="0563C1", underline="single")
    for record_no, void_row_number in void_locations.items():
        detail_location = detail_locations.get(record_no)
        if detail_location:
            detail_sheet_name, detail_row_number = detail_location
            detail_sheet = wb[detail_sheet_name]
            for cell in detail_sheet[detail_row_number]:
                cell.fill = void_fill
                cell.font = void_font
            detail_sheet.cell(detail_row_number, 1).hyperlink = f"#'作废操作记录'!B{void_row_number}"
            detail_sheet.cell(detail_row_number, 1).font = link_font
            ws5.cell(void_row_number, 3).hyperlink = f"#'{detail_sheet_name}'!A{detail_row_number}"
            ws5.cell(void_row_number, 3).font = link_font
    if "issuer_counts" in data:
        issuers = data["issuer_counts"]
        ws = wb.create_sheet("管理层认可次数")
        ws.append(["员工号", "签卡人", "角色", "认可次数（总数）",
                   *[column["name"] for column in issuers["venue_columns"]], "累计加分"])
        for row in issuers["rows"]:
            ws.append(excel_row([
                row["employee_no"], row["employee_name"], row["role_name"], row["count"],
                *[row["venue_counts"].get(column["key"], 0) for column in issuers["venue_columns"]],
                row["score"],
            ]))
        ws.append(["统计日期", f"{issuers['start_date']} 至 {issuers['end_date']}"])
        ws.append(["被认可人群", issuers["population_name"]])
        ws.append(["签卡人所属圈", issuers["attraction_name"]])
        ws.append(excel_row(["签卡人搜索", data.get("issuer_keyword") or "全部"]))
        ws.append(["统计口径", "仅统计已确认认可，按GSM/TA GSM/AM/OM签卡人汇总；无所属圈的AM/OM按接收人所属圈筛选。"])
        style_sheet(ws, landscape=True)
    finalize_statistics_workbook(wb)
    return wb, attraction_label, title_label


def build_employee_import_template() -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "员工导入"
    ws.append(["员工号", "姓名", "角色代码", "景点圈", "Type", "实习结束日期"])
    ws.append(["1000001", "示例员工", "CM", "热力追踪", "Intern", ""])
    ref = wb.create_sheet("填写说明")
    ref.append(["可用角色代码", "CM、TR、Lead、GSM、AM、OM（忽略大小写）；Lead对应主管SUPERVISOR；沿用当前HR可管理角色范围，TA职务在页面设置。"])
    ref.append(["可用景点圈", "热力追踪、矮人迷宫、小熊罐子"])
    ref.append(["默认设置", "员工号为7位纯数字，前面可加一个0；系统按7位员工号保存和导出；初始密码自动使用员工号后4位（保留前导零），首次登录需修改；默认在职、账号启用，任职从导入当天开始。"])
    ref.append(["日期格式", "支持Excel日期、2026-12-04、2026/12/4、2026.12.4、2026年12月4日及12/4/2026，可带到期后缀；12/4/2026按月/日/年，即12月4日。"])
    ref.append(["Type", "选填；Intern表示实习生，忽略大小写及前后空格；Comp28、Comp40等其他非空值为正式工并保留具体值；新员工留空为未填写，已有员工留空则保留原值；不改变角色权限或计分。"])
    ref.append(["实习结束日期", "选填，仅Intern可填；到期日当天有效，次日起自动停用；已过期则创建为停用。连续实际停用满72小时后按现有约束删除，历史保留。"])
    ref.append(["重复员工", "先预检，工号和姓名一致的本圈可管理员工可覆盖为文件中的Type和Intern结束日期，空白也按文件覆盖清空；内容一致无需处理。姓名不一致只能跳过，请在系统员工管理中核对修改。跨圈仅跳过，调圈请用跨圈调动；已删除留档工号请通过新建员工重新入职。"])
    style_sheet(ws)
    style_sheet(ref)
    return wb
