"""Keep quarterly PR credit and its integer point entitlement in sync with LOA."""
from decimal import Decimal
import json

from app.activity_points_models import ActivityPointsEntry
from app.quarterly_efficiency_models import EFFICIENCY_SOURCE
from app.score_policy import loa_month_exclusion
from app.services.activities import available_points_for_employees
from app.v2_models import Employee, RecognitionRecord


def excluded_employees(db, month, employee_ids):
    if not employee_ids:
        return set()
    return {employee_id for (employee_id,) in db.query(Employee.id).filter(
        Employee.id.in_(employee_ids), loa_month_exclusion(Employee.id, month)).all()}


def bounded_points_change(due: int, available: int) -> int:
    return max(due, -max(0, available)) if due < 0 else due


def loa_unrecovered(policy_json: str | None) -> int:
    """Only a deduction limited by the balance during exclusion offsets restoration.

    Older excluded records have just 'shortfall'. A normal roster correction
    has its own shortfall and must not reduce a later ordinary increase.
    """
    policy = json.loads(policy_json or "{}")
    legacy = policy.get("shortfall", 0) if policy.get("loa_excluded") else 0
    return max(0, int(policy.get("loa_unrecovered", legacy)))


def quarterly_adjustment(due: int, available: int, pending: int, *, excluded: bool) -> dict:
    """A partial restoration consumes only the offset covered by this increase."""
    offset = min(max(due, 0), pending)
    actual = bounded_points_change(due - offset, available)
    shortfall = max(0, actual - due)
    # If a partially restored entitlement is removed again before settlement,
    # its unpaid debit goes back into the same offset. Ordinary corrections
    # outside that cycle keep the existing zero-balance floor without a debt.
    remaining = pending - offset + (shortfall if excluded or pending else 0)
    return {"points_due": due, "points_delta": actual, "shortfall": shortfall,
            "loa_offset": offset, "loa_unrecovered": remaining}


def reconcile_loa_change(db, employee_id: int, months) -> None:
    if not months:
        return
    rows = db.query(RecognitionRecord, loa_month_exclusion(RecognitionRecord.employee_id, RecognitionRecord.recognition_month)).filter(
        RecognitionRecord.employee_id == employee_id, RecognitionRecord.recognition_month.in_(months),
        RecognitionRecord.source == EFFICIENCY_SOURCE, RecognitionRecord.status == "confirmed",
    ).order_by(RecognitionRecord.recognition_month, RecognitionRecord.id).all()
    changes = [(record, excluded, 0 if excluded else int(2 * record.fraction), int(2 * record.credited_fraction))
               for record, excluded in rows]
    changes = [change for change in changes if change[2] != change[3]]
    if not changes:
        return
    # Restoring an award depends only on its own prior debit, not lifetime activity.
    available = (available_points_for_employees(db, {employee_id}).get(employee_id, 0)
                 if any(new < old for _, _, new, old in changes) else 0)
    for record, excluded, new, old in changes:
        adjustment = quarterly_adjustment(new - old, available, loa_unrecovered(record.scoring_policy_json),
                                          excluded=excluded)
        actual = adjustment["points_delta"]
        available += actual
        quarter, _, source = record.content.partition(" · ")
        record.credited_fraction = Decimal(new) / 2
        record.monthly_cap_rule_code = "configured_category"
        record.scoring_policy_json = json.dumps({"configured": True, "loa_excluded": excluded, **adjustment})
        db.add(ActivityPointsEntry(
            employee_id=employee_id, recognition_id=None, revision=1, delta=actual,
            kind=EFFICIENCY_SOURCE, origin=EFFICIENCY_SOURCE, business_date=record.recognition_date,
            detail_json=json.dumps({"category": record.recognition_type_name, "signer_name": "LOA调整",
                                    "quarter": quarter, "source": source, "score_month": record.recognition_month,
                                    "related_recognition_id": record.id, "loa_adjustment": True,
                                    **adjustment}, ensure_ascii=False),
        ))
