"""Monthly recipient counts and the four workforce denominators."""
from collections import Counter

from sqlalchemy import and_, func
from sqlalchemy.orm import Session

from app.database.reference_data import EMPLOYEE_CIRCLES
from app.role_constants import FRONTLINE_CODES, GSM_CODES
from app.score_policy import loa_month_exclusion
from app.services.attendance import month_end
from app.services.employment import monthly_archive_cutoffs
from app.services.identity import base_roles_at, employee_active_on
from app.v2_models import Attraction, Employee, EmployeeMonthOrganizationSnapshot, RecognitionRecord, UserAccount


RECOGNITION_RATE_VIEW_ROLES = GSM_CODES | {"AM", "OM", "SYSTEM_ADMIN"}


def monthly_recognition_rates(db: Session, month: str) -> list[dict]:
    end = month_end(month)
    circles = dict(db.query(Attraction.id, Attraction.name).filter(Attraction.employee_circle.is_(True)).all())
    rows = (db.query(Employee, EmployeeMonthOrganizationSnapshot, UserAccount, loa_month_exclusion(Employee.id, month))
            .outerjoin(EmployeeMonthOrganizationSnapshot, and_(
                EmployeeMonthOrganizationSnapshot.employee_id == Employee.id,
                EmployeeMonthOrganizationSnapshot.score_month == month))
            .outerjoin(UserAccount, UserAccount.employee_id == Employee.id)
            .all())
    roles = base_roles_at(db, [employee.id for employee, snapshot, *_ in rows if not snapshot or not snapshot.base_role_code], end)
    grouped = {}
    people = set()
    eligible_circles = {}
    for employee, snapshot, account, excluded in rows:
        role = roles.get(employee.id)
        code = snapshot.base_role_code if snapshot and snapshot.base_role_code else role.code if role else None
        circle = snapshot.attraction_id if snapshot else employee.attraction_id
        if circle not in circles or (employee.hired_on and employee.hired_on > end):
            continue
        group = "主管" if code == "SUPERVISOR" else circles[circle] if code in FRONTLINE_CODES else None
        if not group:
            continue
        grouped[employee.id] = group
        disabled = account is not None and not account.enabled and (
            account.disabled_at is None or account.disabled_at.date().isoformat() <= end)
        if not excluded and not disabled and employee_active_on(employee, end):
            people.add(employee.id)
            eligible_circles[employee.id] = (employee, circle)
    people.difference_update(monthly_archive_cutoffs(db, end, eligible_circles.values()))
    people_counts = Counter(grouped[employee_id] for employee_id in people)
    recognitions = Counter()
    for employee_id, count in db.query(RecognitionRecord.employee_id, func.count(RecognitionRecord.id)).filter(
        RecognitionRecord.recognition_month == month, RecognitionRecord.status == "confirmed",
    ).group_by(RecognitionRecord.employee_id):
        if employee_id in grouped:
            recognitions[grouped[employee_id]] += count
    return [
        {"name": name, "recognition_count": recognitions[name], "employee_count": people_counts[name],
         "rate": round(100 * recognitions[name] / people_counts[name], 2) if people_counts[name] else None}
        for name in ("主管", *EMPLOYEE_CIRCLES)
    ]
