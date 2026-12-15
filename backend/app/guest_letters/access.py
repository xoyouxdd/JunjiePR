"""Permission boundary for the guest letter column and its award administration."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, StrictBool
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.database.connection import get_db, write_transaction
from app.employee_numbers import employee_number_aliases
from app.guest_letters.models import GuestLetterManager
from app.http_utils import client_ip
from app.role_constants import FRONTLINE_CODES, GSM_CODES, LEADER_CODES
from app.services.audit import write_audit
from app.services.identity import base_roles_at
from app.v2_auth import V2User, current_user
from app.v2_models import Employee, UserAccount
from app.warehouse.access import active_people, is_regular


router = APIRouter(prefix="/guest-letters/admin", tags=["guest-letters"])
CAST_ROLES = FRONTLINE_CODES | LEADER_CODES | GSM_CODES | {"AM", "OM"}


def can_view(user: V2User) -> bool:
    if not user.rotation_temporary and user.base_role.code == "ADMIN":
        return user.delegated("letters", "publish", "reward")
    return (
        is_regular(user) and user.account.enabled and not user.account.must_change_password
        and user.employee.is_active and user.base_role.active and user.base_role.code in CAST_ROLES
    )


def can_assign(user: V2User) -> bool:
    return (
        is_regular(user) and user.account.enabled and not user.account.must_change_password
        and user.employee.is_active and user.base_role.active and user.base_role.code == "SYSTEM_ADMIN"
        and "SYSTEM_ADMIN" in user.permissions
    )


def can_manage(db: Session, user: V2User) -> bool:
    return (not user.rotation_temporary and user.base_role.code == "ADMIN" and user.delegated("publish","reward")) or can_view(user) and user.base_role.code == "GSM" and db.get(GuestLetterManager, user.id) is not None


def require_employee(user: V2User) -> None:
    if not can_view(user):
        raise HTTPException(403, "游客来信仅向在职演职人员开放")


def require_manager(db: Session, user: V2User) -> None:
    if not can_manage(db, user):
        raise HTTPException(403, "仅获授权的礼仪 GSM 可以办理此操作")


def grant_payload(db: Session, user: V2User) -> dict:
    return {
        "guest_letter_access": can_view(user),
        "guest_letter_manage": can_manage(db, user),
        "guest_letter_assign": can_assign(user),
    }


def _require_assignment(user: V2User) -> None:
    if not can_assign(user):
        raise HTTPException(403, "仅最高管理员可以安排礼仪 GSM")


def _rows(db: Session, people: list[Employee]) -> list[dict]:
    ids = [person.id for person in people]
    roles = base_roles_at(db, ids)
    granted = {row.employee_id for row in db.query(GuestLetterManager).filter(GuestLetterManager.employee_id.in_(ids))}
    enabled = {value for (value,) in db.query(UserAccount.employee_id).filter(
        UserAccount.employee_id.in_(ids), UserAccount.enabled.is_(True),
    )}
    output = []
    for person in people:
        role = roles.get(person.id)
        output.append({
            "id": person.id,
            "name": person.name,
            "employee_no": person.employee_no,
            "role": role.name if role else "",
            "active": person.id in granted,
            "eligible": bool(person.is_active and person.id in enabled and role and role.active and role.code == "GSM"),
        })
    return output


@router.get("/managers")
def managers(db: Session = Depends(get_db), user: V2User = Depends(current_user)):
    _require_assignment(user)
    people = db.query(Employee).join(GuestLetterManager, GuestLetterManager.employee_id == Employee.id).order_by(
        Employee.name, Employee.employee_no,
    ).all()
    return {"items": _rows(db, people)}


@router.get("/manager-candidates")
def manager_candidates(
    q: str = Query("", max_length=100), db: Session = Depends(get_db), user: V2User = Depends(current_user),
):
    _require_assignment(user)
    query = q.strip().lstrip("@＠").strip()
    if not query:
        return {"items": []}
    aliases = employee_number_aliases(query)
    people = active_people(db).filter(or_(
        Employee.name.contains(query, autoescape=True),
        Employee.employee_no.in_(aliases),
        Employee.employee_no.contains(query, autoescape=True),
    )).order_by(Employee.employee_no.in_(aliases).desc(), (Employee.name == query).desc(), Employee.name, Employee.id).all()
    return {"items": [row for row in _rows(db, people) if row["eligible"]][:25]}


class ManagerGrant(BaseModel):
    active: StrictBool


@router.put("/managers/{employee_id}")
def update_manager(
    employee_id: int, payload: ManagerGrant, request: Request,
    db: Session = Depends(get_db), user: V2User = Depends(current_user),
):
    _require_assignment(user)
    with write_transaction(db):
        _require_assignment(user)
        employee = db.get(Employee, employee_id)
        if employee is None:
            raise HTTPException(404, "员工不存在")
        grant = db.get(GuestLetterManager, employee_id)
        if payload.active:
            if not _rows(db, [employee])[0]["eligible"]:
                raise HTTPException(409, "只能授权账号启用的在职正式 GSM")
            if grant is None:
                db.add(GuestLetterManager(employee_id=employee_id, granted_by_employee_id=user.id))
        elif grant is not None:
            db.delete(grant)
        if payload.active != (grant is not None):
            write_audit(
                db, user.employee, "授权礼仪 GSM" if payload.active else "撤销礼仪 GSM 授权",
                "guest_letter_manager", employee_id, after={"active": payload.active}, ip_address=client_ip(request),
            )
        db.commit()
    return {"ok": True}
