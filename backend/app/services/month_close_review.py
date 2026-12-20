"""Read-only reminders for an explicit month-close review, never close blockers."""
from datetime import datetime

from sqlalchemy import and_, func, or_, select

from app.attendance_medals_models import MedalCircleRun
from app.quarterly_efficiency_models import EFFICIENCY_SOURCE, QuarterlyEfficiencyFile, QuarterlyEfficiencyMonth
from app.services.quarterly_efficiency_points import loa_unrecovered
from app.v2_models import (Attraction, CircleTransferRequest, HRMonthlyReportArchive, MonthClosure,
                           RecognitionRecord, SickLeaveRecord)


def settlement_dates(db, month):
    """Small, month-indexed projection. A global close also covers each circle."""
    return {row.attraction_id: row for row in db.query(
        MonthClosure.attraction_id, MonthClosure.status, MonthClosure.closed_at, MonthClosure.reopened_at
    ).filter(MonthClosure.closure_month == month)}


def settlement_review(dates, circle_ids, saved_at):
    affected = []
    for cid in circle_ids:
        applicable = [dates[key] for key in (None, cid) if key in dates]
        closed = any(row.status == "closed" for row in applicable)
        # A later seal signals a possible change, not proof of a score change.
        if not closed or any(t and t > saved_at for row in applicable for t in (row.closed_at, row.reopened_at)):
            affected.append({"id": cid, "closed": closed})
    return affected


def pending_efficiency(db, month):
    # Check only file keys. The file contents, decisions and names stay private.
    f, selection = QuarterlyEfficiencyFile, QuarterlyEfficiencyMonth
    number = int(month[5:])
    candidates = select(selection.quarter).where(selection.month == month)
    assigned = selection.month == month
    if number % 3 == 0:
        quarter = f"{month[:4]}-Q{number // 3}"
        candidates = candidates.union(select(f.quarter).where(f.quarter == quarter))
        assigned = or_(assigned, and_(selection.month.is_(None), f.quarter == quarter))
    return db.query(f.entry).outerjoin(selection, and_(
        f.quarter == selection.quarter, f.entry == selection.entry
    )).filter(f.quarter.in_(candidates), f.posted_batch_id.is_(None), assigned).first() is not None


def month_review(db, month, circle, user, closed):
    notes = []
    delegated = user.base_role.code == "ADMIN"

    def add(code, title, message, target=None):
        notes.append({"code": code, "title": title, "message": message, "target": target})

    if not closed:
        if (not delegated or user.delegated("quarter")) and pending_efficiency(db, month):
            add("efficiency", "季度效率有未入账文件",
                "共享名单的计入月份为本月。请与 GSM 核对是否涉及本次月结范围。", "quarterlyEfficiency")
        if user.role.code == "SYSTEM_ADMIN" or user.delegated("quarter"):
            card = RecognitionRecord
            policies = db.query(card.scoring_policy_json).filter(
                card.recognition_month == month, card.source == EFFICIENCY_SOURCE,
                card.status == "confirmed", card.credited_fraction == 0)
            if circle is not None:
                policies = policies.filter(card.home_attraction_id == circle)
            if any(loa_unrecovered(policy) for policy, in policies):
                add("points", "季度积点有未扣回差额",
                    "免计分调整时可用余额不足。请核对调整流水，恢复计分时系统会抵扣这部分差额。")
        if not delegated or user.delegated("absence"):
            leave = SickLeaveRecord
            records = db.query(leave.import_source, func.count(leave.id)).filter(
                leave.attendance_month == month, leave.status == "active",
                leave.import_source.in_(("monthly_transaction_import", "single_backup")))
            if circle is not None:
                records = records.filter(leave.attraction_id_snapshot == circle)
            sources = dict(records.group_by(leave.import_source).all())
            imported = sources.get("monthly_transaction_import", 0)
            backup = sources.get("single_backup", 0)
            message = (f"月度文件有 {imported} 条有效缺勤，请与原表核对。" if imported else
                       "未见月度文件的有效缺勤明细。零缺勤也可能没有明细，请与原表核对。")
            if backup:
                message += f"另有 {backup} 条单人备用登记，请核对是否需要更新月度文件。"
            add("leave", "缺勤文件核对", message, "sickLeaveImport")

        transfer = CircleTransferRequest
        earlier = db.query(transfer.id).filter(transfer.status == "pending",
            transfer.requested_at < datetime.fromisoformat(month + "-01"))
        if circle is not None:
            earlier = earlier.filter(or_(transfer.source_attraction_id == circle, transfer.target_attraction_id == circle))
        if earlier.first():
            add("prior_transfer", "前期调动仍待确认", "请核实调动生效时间与本月计分归属。", "circleTransfers")

    # Query metadata only. Never deserialize medal rosters or archived reports here.
    runs = db.query(MedalCircleRun.attraction_id, MedalCircleRun.confirmed_at).filter_by(month=month)
    if circle is not None:
        runs = runs.filter(MedalCircleRun.attraction_id == circle)
    runs = runs.all() if not delegated or user.delegated("medals") else []
    dates = settlement_dates(db, month) if runs else {}
    if any(settlement_review(dates, [cid], at) for cid, at in runs):
        add("medals", "全勤勋章需复核", "发放后月结状态有变化，请在重新月结后核对发放名单。", "sickLeaveImport")

    if "HR_MONTHLY_REPORT" in user.permissions:
        archive = HRMonthlyReportArchive
        reports = db.query(archive.scope_key, func.max(archive.archived_at)).filter(archive.month == month)
        if circle is not None:
            reports = reports.filter(archive.scope_key.in_(("0", str(circle))))
        reports = reports.group_by(archive.scope_key).all()
        if reports and not runs:
            dates = settlement_dates(db, month)
        for key, saved in reports:
            if circle is not None or key != "0":
                ids = [circle or int(key)]
            else:
                ids = [cid for cid, in db.query(Attraction.id).filter_by(employee_circle=True)]
            if settlement_review(dates, ids, saved):
                add("report", "归档月报需复核", "归档后月结状态有变化，请在 HR 月报中核对差异。", "hrMonthlyReport")
                break
    return notes
