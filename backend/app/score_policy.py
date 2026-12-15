"""Shared predicates for scores that participate in monthly performance."""
from __future__ import annotations

from sqlalchemy import exists, func, or_

from app.v2_models import EmployeeLOAPeriod, EmployeeSTAPeriod


SCORE_EXCLUSION_MODELS = {"LOA": EmployeeLOAPeriod, "STA": EmployeeSTAPeriod}


def loa_month_exclusion(employee_id, month, *, through=None):
    """Exclude a whole calendar month if a non-cancelled LOA touches it.

    Both arguments may be SQL columns, allowing range rankings to check each
    record's own month without excluding unaffected months in the range.
    """
    month_start = month + "-01"
    end = through if through is not None else func.date(month_start, "+1 month", "-1 day")
    return or_(*(exists().where(
        period.employee_id == employee_id,
        period.status != "cancelled",
        period.starts_on <= end,
        or_(period.ends_on.is_(None), period.ends_on >= month_start),
    ).correlate_except(period) for period in SCORE_EXCLUSION_MODELS.values()))


def score_exclusion_periods(db, employee_ids, start, end):
    if not employee_ids:
        return []
    return [
        row for period in SCORE_EXCLUSION_MODELS.values()
        for row in db.query(period).filter(
            period.employee_id.in_(employee_ids), period.status != "cancelled", period.starts_on <= end,
            or_(period.ends_on.is_(None), period.ends_on >= start),
        ).all()
    ]
