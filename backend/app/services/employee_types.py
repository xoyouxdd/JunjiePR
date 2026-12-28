"""Optional identity markers, independent of roles, scoring and group membership."""
from datetime import datetime, timedelta, timezone

from fastapi import HTTPException
from sqlalchemy import bindparam, select

from app.date_utils import parse_iso_date
from app.v2_models import Employee, UserAccount, UserSession


def business_today():
    return datetime.now(timezone(timedelta(hours=8))).date()


def normalize(employee_type, ends_on):
    if employee_type is not None and not isinstance(employee_type, str):
        raise HTTPException(400, '员工Type必须为文字')
    kind = (employee_type or '').strip()
    if len(kind) > 80:
        raise HTTPException(400, '员工Type不能超过80个字符')
    if kind.lower() == 'intern':
        kind = 'Intern'
    end = str(ends_on or '').strip()
    if end:
        end = parse_iso_date(end, '实习结束日期').isoformat()
        if kind != 'Intern':
            raise HTTPException(400, '实习结束日期仅可用于Intern，请先核对Type')
    return kind or None, end or None


def is_due(employee_type, ends_on):
    return bool((employee_type or '').strip().lower() == 'intern' and ends_on and ends_on < business_today().isoformat())


def _due_employees(day):
    return select(Employee.id).where(Employee.employee_type == 'Intern',
        Employee.internship_ends_on < day, Employee.account_deleted_at.is_(None))


# Bind both the current business date and the account's employee on every
# login check. The single-account lookup needs no scan of other employees.
_PERSON = bindparam('checked_employee')
_EXPIRED_ACCOUNT = select(UserAccount).where(
    UserAccount.enabled.is_(True), UserAccount.employee_id == _PERSON,
    UserAccount.employee_id.in_(_due_employees(bindparam('cutoff')).where(Employee.id == _PERSON)),
)


def expire_accounts(db, employee_id=None):
    """Caller commits. CAS avoids duplicate audits and preserves manual-disable time."""
    from app.services.audit import write_audit
    day = business_today().isoformat()
    if employee_id is None:
        accounts = db.query(UserAccount).filter(
            UserAccount.enabled.is_(True), UserAccount.employee_id.in_(_due_employees(day))).all()
    else:
        accounts = db.scalars(_EXPIRED_ACCOUNT, {'checked_employee': employee_id, 'cutoff': day}).all()
    count = 0
    for account in accounts:
        stamp = datetime.now()
        updated = db.query(UserAccount).filter(UserAccount.id == account.id, UserAccount.enabled.is_(True),
            UserAccount.employee_id.in_(_due_employees(day))).update({'enabled': False, 'disabled_at': stamp}, synchronize_session=False)
        if not updated:
            continue
        account.enabled = False
        account.disabled_at = stamp
        db.query(UserSession).filter(UserSession.account_id == account.id).delete(synchronize_session=False)
        employee = db.get(Employee, account.employee_id)
        write_audit(db, None, '实习到期自动停用账号', 'employee', employee.id,
                    after={'employee_type': employee.employee_type, 'internship_ends_on': employee.internship_ends_on,
                           'account_enabled': False, 'disabled_at': stamp.isoformat()},
                    reason='实习结束日期次日起停用；连续停用满72小时后按原规则删除')
        count += 1
    return count


def enforce_account_expiry(db, employee_id):
    if expire_accounts(db, employee_id):
        db.commit()
        from app.data_cache import invalidate_data_caches
        invalidate_data_caches()
        return True
    return False
