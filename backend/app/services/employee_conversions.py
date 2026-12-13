"""Review and reverse HR account creation and internship conversions."""
from datetime import datetime
from hashlib import sha256
import json

from fastapi import HTTPException
from sqlalchemy import func, literal, or_, select, union_all

from app.access_policy import CIRCLE_HR_MANAGED_ROLE_CODES, SCOPED_HR_ROLE_CODE, ensure_scoped_hr_attraction
from app.database.connection import Base
from app.employee_numbers import employee_number, employee_number_aliases
from app.month_closure import ensure_month_open
from app.services.audit import AUDIT_EMPLOYEE_ENTITY_TYPES, write_audit
from app.services.employee_status import employee_circle_id
from app.services.employee_types import business_today, expire_accounts, normalize
from app.services.identity import base_role_at, role_at
from app.v2_models import AttendanceMonthlyScore, AuditLog, Employee, EmployeeAccountChange, EmployeeNumberHistory, EmployeeRoleAssignment, UserAccount, UserSession


PROTECTED_ROLES = {"ADMIN", "HR_ADMIN", "HR_CIRCLE", "SYSTEM_ADMIN"}
EMPLOYEE_FIELDS = ("employee_no", "employee_type", "internship_ends_on", "is_active", "account_deleted_at", "account_deleted_by_name")
ACCOUNT_FIELDS = ("login_account", "enabled", "disabled_at")
IGNORED_REFERENCES = {"employees", "user_accounts", "employee_role_assignments", "audit_logs", "user_sessions",
                      "hr_employee_account_changes", "medal_account_identities"}


def dump(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, default=str)


def digest(value):
    return sha256(dump(value).encode()).hexdigest()


def account_for(db, employee):
    return db.query(UserAccount).filter_by(employee_id=employee.id).one_or_none()


def allowed_target(db, user, employee):
    if user.base_role.code == "ADMIN":
        circle_allowed = user.admin_circles is None or employee.attraction_id in user.admin_circles
    elif user.role.code in {"HR_ADMIN", "SYSTEM_ADMIN"}:
        circle_allowed = True
    else:
        circle_allowed = (user.role.code == SCOPED_HR_ROLE_CODE and user.employee.attraction_id is not None
                          and user.employee.attraction_id == employee.attraction_id)
    if not circle_allowed:
        return False
    role = role_at(db, employee.id)
    base = base_role_at(db, employee.id)
    return role is not None and base is not None and not {role.code, base.code} & PROTECTED_ROLES and (
        user.role.code == "SYSTEM_ADMIN" or role.code in CIRCLE_HR_MANAGED_ROLE_CODES)


def describe(db, employee):
    account = account_for(db, employee)
    role = role_at(db, employee.id)
    return {"id": employee.id, "name": employee.name, "employee_no": employee.employee_no,
            "employee_type": employee.employee_type or "", "attraction": employee.attraction.name if employee.attraction else "未分配景点圈",
            "account_status": "已删除留档" if employee.account_deleted_at else "启用" if account and account.enabled else "停用" if account else "无账号",
            "role": role.name if role else "无有效角色"}


def profile_stamp(employee, account, *, include_timestamp=True, include_credentials=True):
    # The digest detects credential changes without retaining any password or hash.
    return digest([{column.key: getattr(row, column.key) for column in row.__table__.columns
                    if (include_timestamp or column.key != "updated_at") and
                    (include_credentials or row is not account or column.key in ("id", "employee_id", *ACCOUNT_FIELDS))}
                   for row in (employee, account) if row is not None])


def lookup(db, user, payload):
    number = employee_number(payload.get("employee_no"))
    name = str(payload.get("name") or "").strip()
    if len(number) != 7 or not number.isascii() or not number.isdigit() or not name:
        raise HTTPException(400, "请填写姓名和有效的7位员工号")
    circle = employee_circle_id(db, payload.get("attraction_id"))
    ensure_scoped_hr_attraction(db, user, circle)
    same_name = db.query(Employee).filter(func.trim(Employee.name) == name).order_by(Employee.id).all()
    candidates = [row for row in same_name if not row.employee_no.startswith("HR-VOID-")
                  and (employee_number(row.employee_no) != number or (row.employee_type or "").lower() == "intern")
                  and allowed_target(db, user, row)]
    return number, name, circle, candidates


def creation_review(db, user, payload):
    number, name, circle, candidates = lookup(db, user, payload)
    employees, accounts = get_occupants(db, number)
    return {"candidates": [describe(db, row) for row in candidates],
            "can_create": not accounts and not any(not row.account_deleted_at for row in employees),
            "digest": digest([user.id, number, name, circle, [profile_stamp(row, account_for(db, row)) for row in candidates]])}


def get_occupants(db, number):
    aliases = employee_number_aliases(number)
    employees = db.query(Employee).filter(Employee.employee_no.in_(aliases)).order_by(Employee.id).all()
    accounts = db.query(UserAccount).filter(UserAccount.login_account.in_(aliases)).order_by(UserAccount.id).all()
    return employees, accounts


def reference_counts(db, employee, account):
    """Inspect declared business references without rewriting any of them."""
    values = {"employees.id": employee.id, "user_accounts.id": account.id if account else None}
    queries = []
    for table in sorted(Base.metadata.tables.values(), key=lambda item: item.name):
        if table.name in IGNORED_REFERENCES:
            continue
        predicates = [fk.parent == values[fk.target_fullname] for fk in table.foreign_keys
                      if values.get(fk.target_fullname) is not None]
        if predicates:
            queries.append(select(literal(table.name), func.count()).select_from(table).where(or_(*predicates)).having(func.count() > 0))
    return dict(db.execute(union_all(*queries)).all())


def rotation_conflict(db, numbers, *, include_history=False):
    from app.rotation.namespace import FORMAL_TABLES as tables
    from app.rotation.participation import contexts
    from app.rotation.service import day_state, week_bounds
    from app.rotation.temporary import TemporaryMember

    aliases = {alias for number in numbers for alias in employee_number_aliases(number)}
    today = business_today().isoformat()
    week_start, _ = week_bounds(today)
    if db.query(TemporaryMember.id).filter(TemporaryMember.employee_no.in_(aliases)).first():
        return True
    for model in (tables.RotationRosterEntry, tables.RotationNotice, tables.RotationSegment, tables.RotationDuty, tables.RotationEvent):
        query = db.query(model.id).filter(model.employee_no.in_(aliases))
        if not include_history:
            if model is tables.RotationNotice:
                query = query.filter(or_(model.work_date >= today, model.status == "open"))
            else:
                threshold = week_start if model in (tables.RotationSegment, tables.RotationDuty) else today
                query = query.filter(model.work_date >= threshold)
        if query.first():
            return True
    days = db.query(tables.RotationDay)
    if not include_history:
        if any(contexts(db, number, day=today) for number in aliases):
            return True
        days = days.filter(tables.RotationDay.work_date >= today)
    # Use the existing state reader. Do not update boards or reinterpret their history.
    for row in days.filter(or_(*(tables.RotationDay.state_json.contains(f'"{no}"') for no in aliases))):
        if not aliases.isdisjoint(day_state(row, use_cache=False).get("persons", {})):
            return True
    return False


RECORD_LABELS = {"recognition_records": "认可记录", "deduction_records": "扣分记录", "sick_leave_records": "病缺勤记录",
                 "attendance_monthly_scores": "出勤月分", "employee_month_organization_snapshots": "月结员工快照",
                 "employee_month_rank_snapshots": "月结排名", "activity_points_entries": "活动积分",
                 "employee_number_history": "工号变更记录", "release_announcement_reads": "公告阅读记录",
                 "guest_letter_rewards": "宾客来信奖励"}


def record_summary(counts):
    items = [{"label": label, "count": counts[table]} for table, label in RECORD_LABELS.items() if table in counts]
    other = sum(count for table, count in counts.items() if table not in RECORD_LABELS)
    if other:
        items.append({"label": "其他业务或权限关联", "count": other})
    return items


def overlapping_records(db, source_id, duplicate_id):
    from app.guest_letters.models import GuestLetterReward

    results = []
    for field, label in ((AttendanceMonthlyScore.attendance_month, "同月出勤分"), (GuestLetterReward.letter_id, "同一封宾客来信奖励")):
        employee_id = field.class_.employee_id
        matches = db.query(field).filter(employee_id.in_([source_id, duplicate_id])).group_by(field).having(
            func.count(func.distinct(employee_id)) == 2).order_by(field).all()
        if matches:
            results.append({"label": label, "values": [str(row[0]) for row in matches]})
    return results


def unused_blockers(db, employee, account, counts, *, undoing_creation=False):
    blockers = []
    if not account or employee.account_deleted_at or not employee.is_active:
        blockers.append("档案或账号状态需要人工复核")
    elif account.last_login_at or account.password_changed_at or db.query(UserSession.id).filter_by(account_id=account.id).first():
        blockers.append("账号已有登录或凭据变更记录")
    assignments = db.query(EmployeeRoleAssignment).filter_by(employee_id=employee.id).all()
    if len(assignments) != 1 or assignments[0].reason not in {"HR新建员工", "HR Excel导入"} or assignments[0].assignment_type != "permanent":
        blockers.append("档案已有角色变更或非普通开户记录")
    allowed_actions = {"新建员工", "实习到期自动停用账号"}
    if undoing_creation:
        conversions = db.query(EmployeeAccountChange).filter_by(employee_id=employee.id, kind="conversion").all()
        if conversions and all(row.undone_at for row in conversions):
            allowed_actions.update({"实习转正", "撤销员工账号操作"})
            expected_history = 2 * sum(row.old_no != row.new_no for row in conversions)
            if counts.get("employee_number_history") == expected_history:
                counts = {key: value for key, value in counts.items() if key != "employee_number_history"}
    audit_conditions = [AuditLog.entity_type.in_(AUDIT_EMPLOYEE_ENTITY_TYPES), AuditLog.entity_id == str(employee.id)]
    audit_query = db.query(AuditLog.id).filter(*audit_conditions).filter(~AuditLog.action.in_(allowed_actions))
    if audit_query.first() or (account and db.query(AuditLog.id).filter_by(entity_type="user_account", entity_id=str(account.id)).first()):
        blockers.append("档案已有其他管理操作")
    if counts:
        blockers.append("档案已有业务、月结或权限关联")
    if rotation_conflict(db, [employee.employee_no], include_history=True):
        blockers.append("工号关联轮岗排班、临时身份或历史")
    return blockers


def conversion_review(db, user, payload):
    number, name, circle, candidates = lookup(db, user, payload)
    old_no = employee_number(payload.get("old_employee_no"))
    source = next((row for row in candidates if str(row.id) == str(payload.get("employee_id"))), None)
    if source is None or old_no != employee_number(source.employee_no) or (source.employee_type or "").lower() != "intern":
        raise HTTPException(409, "请选择实习档案并核对原员工号，人员变化后请重新选择")
    kind, _ = normalize(payload.get("employee_type"), None)
    enabled = payload.get("account_enabled")
    reason = str(payload.get("reason") or "").strip()
    if not kind or kind == "Intern" or not isinstance(enabled, bool) or not reason or len(reason) > 300:
        raise HTTPException(400, "请填写正式员工Type、确认账号启用状态，并填写300字以内的转正依据")

    account = account_for(db, source)
    employees, accounts = get_occupants(db, number)
    duplicates = [item for item in employees if item.id != source.id]
    duplicate = duplicates[0] if len(duplicates) == 1 and allowed_target(db, user, duplicates[0]) else None
    duplicate_account = account_for(db, duplicate) if duplicate else None
    blockers = []
    if user.role.code not in {SCOPED_HR_ROLE_CODE, "SYSTEM_ADMIN", "ADMIN"}:
        blockers.append("请由所在景点圈HR或最高管理员确认转正")
    if not account or source.account_deleted_at or not source.is_active or employee_number(account.login_account) != old_no:
        blockers.append("实习档案已删除、非在职或登录账号不匹配，需人工核对")
    if circle != source.attraction_id:
        blockers.append("创建表单的景点圈与原档案不同，请先核对，调圈需单独处理")
    if duplicates and (not duplicate or duplicate.name.strip() != name or duplicate.attraction_id != source.attraction_id):
        blockers.append("正式工号已有其他档案，请交由有权限的管理员核对")
        duplicate = duplicate_account = None
    if any(row.id not in {item.id for item in (account, duplicate_account) if item} for row in accounts):
        blockers.append("正式工号被其他登录账号占用")
    if duplicate and (not duplicate_account or employee_number(duplicate_account.login_account) != number):
        blockers.append("正式档案的登录账号与工号不一致")
    today = business_today().isoformat()
    try:
        ensure_month_open(db, today[:7], source.attraction_id, "实习转正")
    except HTTPException as error:
        blockers.append(str(error.detail))
    duplicate_counts = reference_counts(db, duplicate, duplicate_account) if duplicate else {}
    if duplicate:
        blockers.extend(unused_blockers(db, duplicate, duplicate_account, duplicate_counts))
    affects_rotation_access = source.employee_no != number or (account and account.enabled and not enabled)
    if affects_rotation_access and rotation_conflict(db, [source.employee_no, number]):
        blockers.append("旧工号或正式工号仍关联轮岗排班、待办或本周统计，请先核对")
    foreign_history = db.query(EmployeeNumberHistory.id).filter(
        EmployeeNumberHistory.employee_id != source.id,
        or_(EmployeeNumberHistory.old_employee_no.in_(employee_number_aliases(number)),
            EmployeeNumberHistory.new_employee_no.in_(employee_number_aliases(number))),
    ).first()
    if foreign_history:
        blockers.append("正式工号关联其他人的工号历史")

    source_counts = reference_counts(db, source, account) if duplicate else {}
    overlaps = overlapping_records(db, source.id, duplicate.id) if duplicate and duplicate_counts and source_counts else []
    state = [user.id, today, source.id, number, name, circle, kind, enabled, reason, profile_stamp(source, account),
             profile_stamp(duplicate, duplicate_account) if duplicate else None, source_counts, duplicate_counts, overlaps, blockers]
    review = {"digest": digest(state), "source": describe(db, source), "official_no": number, "employee_type": kind,
              "account_enabled": enabled, "blockers": blockers, "duplicate": describe(db, duplicate) if duplicate else None,
              "source_records": record_summary(source_counts),
              "duplicate_records": record_summary(duplicate_counts), "overlaps": overlaps}
    return review, source, account, duplicate, duplicate_account


def revoke_sessions(db, account):
    return db.query(UserSession).filter_by(account_id=account.id).delete(synchronize_session=False)


def number_history(db, employee, old_no, new_no, user, reason, *, effective_on):
    if old_no != new_no:
        db.add(EmployeeNumberHistory(employee_id=employee.id, old_employee_no=old_no, new_employee_no=new_no,
                                    effective_on=effective_on, reason=reason, changed_by=user.id, changed_by_name=user.name))


def snapshot(employee, account):
    return {"employee": {key: getattr(employee, key) for key in EMPLOYEE_FIELDS},
            "account": {key: getattr(account, key) for key in ACCOUNT_FIELDS}}


def restore(employee, account, before):
    dates = {"account_deleted_at", "disabled_at"}
    for row, fields in ((employee, "employee"), (account, "account")):
        for key, value in before[fields].items():
            setattr(row, key, datetime.fromisoformat(value) if value and key in dates else value)
    employee.updated_at = datetime.now()


def quarantine(db, employee, account, user):
    employee.employee_no = account.login_account = f"HR-VOID-{employee.id}"
    employee.is_active = account.enabled = False
    employee.account_deleted_at = employee.updated_at = account.disabled_at = datetime.now()
    employee.account_deleted_by_name = user.name
    revoke_sessions(db, account)
    db.flush()  # Release both unique number constraints before assigning the formal number.


def save_change(db, employee, account, *, kind, old_no, before=None, duplicate=None, duplicate_account=None, duplicate_before=None):
    db.flush()
    change = EmployeeAccountChange(
        employee_id=employee.id, duplicate_id=duplicate.id if duplicate else None, kind=kind, name=employee.name,
        old_no=old_no, new_no=employee.employee_no, attraction_id=employee.attraction_id,
        snapshot_json=dump({"before": before, "after": profile_stamp(employee, account, include_timestamp=False,
                                                                    include_credentials=kind == "creation"),
                            "references_after": reference_counts(db, employee, account) if kind == "conversion" else {},
                            "duplicate_before": duplicate_before,
                            "duplicate_after": profile_stamp(duplicate, duplicate_account, include_timestamp=False) if duplicate else None}),
    )
    db.add(change)
    db.flush()
    return change


def commit_conversion(db, user, payload, ip):
    review, employee, account, duplicate, duplicate_account = conversion_review(db, user, payload)
    if review["digest"] != payload.get("expected_digest"):
        raise HTTPException(409, "档案或表单内容已变化，请返回上一步重新核对")
    if review["blockers"]:
        raise HTTPException(409, "；".join(review["blockers"]))
    before = snapshot(employee, account)
    duplicate_before = snapshot(duplicate, duplicate_account) if duplicate else None
    if duplicate:
        quarantine(db, duplicate, duplicate_account, user)
    old_no = employee.employee_no
    employee.employee_no = account.login_account = review["official_no"]
    employee.employee_type, employee.internship_ends_on = review["employee_type"], None
    employee.updated_at = datetime.now()
    if account.enabled != review["account_enabled"]:
        account.enabled = review["account_enabled"]
        account.disabled_at = None if account.enabled else datetime.now()
    reason = payload["reason"].strip()
    number_history(db, employee, old_no, employee.employee_no, user, reason, effective_on=business_today().isoformat())
    revoked = revoke_sessions(db, account)
    change = save_change(db, employee, account, kind="conversion", old_no=old_no, before=before,
                         duplicate=duplicate, duplicate_account=duplicate_account, duplicate_before=duplicate_before)
    write_audit(db, user.employee, "实习转正", "employee", employee.id, reason=reason, ip_address=ip,
                before={"employee_no": old_no, "employee_type": before["employee"]["employee_type"], "account_enabled": before["account"]["enabled"]},
                after={"change_id": change.id, "employee_no": employee.employee_no, "employee_type": employee.employee_type,
                       "account_enabled": account.enabled, "duplicate_id": change.duplicate_id, "sessions_revoked": revoked})
    return change


def undo_change(db, user, change, reason, ip):
    employee = db.get(Employee, change.employee_id)
    if not employee or not allowed_target(db, user, employee):
        raise HTTPException(404, "找不到可撤销的操作")
    if change.kind == "conversion" and user.role.code not in {SCOPED_HR_ROLE_CODE, "SYSTEM_ADMIN", "ADMIN"}:
        raise HTTPException(403, "请由所在景点圈HR或最高管理员撤销转正")
    ensure_scoped_hr_attraction(db, user, change.attraction_id)
    if change.undone_at:
        return
    later = db.query(EmployeeAccountChange.id).filter(
        EmployeeAccountChange.id > change.id, EmployeeAccountChange.undone_at.is_(None),
        or_(EmployeeAccountChange.employee_id.in_([change.employee_id, change.duplicate_id]),
            EmployeeAccountChange.duplicate_id.in_([change.employee_id, change.duplicate_id])),
    ).first()
    if later:
        raise HTTPException(409, "档案有后续开户或转正操作，请先撤销后发生的操作")
    ensure_month_open(db, business_today().isoformat()[:7], change.attraction_id, "撤销员工账号操作")
    ensure_month_open(db, change.created_at.strftime("%Y-%m"), change.attraction_id, "撤销员工账号操作")
    account = account_for(db, employee)
    stored = json.loads(change.snapshot_json)
    if not account or profile_stamp(employee, account, include_timestamp=False, include_credentials=change.kind == "creation") != stored["after"]:
        raise HTTPException(409, "员工档案或账号已发生后续变更，请先人工复核")
    if change.kind == "creation":
        blockers = unused_blockers(db, employee, account, reference_counts(db, employee, account), undoing_creation=True)
        if blockers:
            raise HTTPException(409, "；".join(blockers))
        quarantine(db, employee, account, user)
    else:
        if reference_counts(db, employee, account) != stored["references_after"]:
            raise HTTPException(409, "转正档案已新增或移除业务关联，请先人工复核")
        duplicate = db.get(Employee, change.duplicate_id) if change.duplicate_id else None
        duplicate_account = account_for(db, duplicate) if duplicate else None
        if change.duplicate_id and (not duplicate or not allowed_target(db, user, duplicate) or
                                   not duplicate_account or profile_stamp(duplicate, duplicate_account, include_timestamp=False) != stored["duplicate_after"]):
            raise HTTPException(409, "误建档案已发生后续变化，请先人工复核")
        if duplicate and reference_counts(db, duplicate, duplicate_account):
            raise HTTPException(409, "误建档案已新增业务关联，请先人工复核")
        old_employees, old_accounts = get_occupants(db, change.old_no)
        if any(row.id != employee.id for row in old_employees) or any(row.id != account.id for row in old_accounts):
            raise HTTPException(409, "原工号已被其他档案占用")
        affects_rotation_access = change.old_no != change.new_no or (account.enabled and not stored["before"]["account"]["enabled"])
        if affects_rotation_access and rotation_conflict(db, [change.old_no, change.new_no]):
            raise HTTPException(409, "工号已有轮岗排班、待办或本周统计关联，请先核对")
        restore(employee, account, stored["before"])
        revoke_sessions(db, account)
        db.flush()
        if duplicate:
            restore(duplicate, duplicate_account, stored["duplicate_before"])
        number_history(db, employee, change.new_no, change.old_no, user, "撤销实习转正：" + reason,
                       effective_on=business_today().isoformat())
        db.flush()
        # A return to Intern must still obey the expiry rule as of the undo date.
        expire_accounts(db, employee.id)
    change.undone_at = datetime.now()
    write_audit(db, user.employee, "撤销员工账号操作", "employee", employee.id, reason=reason, ip_address=ip,
                before={"employee_no": change.new_no}, after={"employee_no": employee.employee_no, "change_id": change.id,
                                                             "restored_duplicate_id": change.duplicate_id})


def change_payload(change):
    return {"id": change.id, "name": change.name, "kind": change.kind, "old_no": change.old_no, "new_no": change.new_no,
            "corrected_duplicate": change.duplicate_id is not None, "created_at": change.created_at.isoformat(timespec="seconds"),
            "undone": change.undone_at is not None}
