"""Private personal cards and administrator-only point maintenance."""
import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, Field, StringConstraints

from app.database.connection import get_db, write_transaction
from app.v2_auth import current_user
from app.v2_models import AuditLog
from app.services import activity_points as points
from app.services import legacy_points as legacy

router = APIRouter()


def private(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"


def admin(user):
    if "SYSTEM_ADMIN" not in user.permissions and not user.delegated("points"):
        raise HTTPException(403, "仅系统管理员可执行历史积点补计")


@router.get("/activity-points/me")
def my_card(response: Response, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
            db=Depends(get_db), user=Depends(current_user)):
    private(response)
    eligible = user.base_role.code in points.LEVELS and not user.role.code.startswith("HR")
    if not eligible:
        return {"eligible": False}
    return {"eligible": True, **points.personal_card(db, user.id, page, page_size)}


@router.get("/activity-points/backfill-preview")
def preview(response: Response, db=Depends(get_db), user=Depends(current_user)):
    private(response)
    admin(user)
    return points.backfill_preview(db)


class BackfillRequest(BaseModel):
    fingerprint: str = Field(min_length=64, max_length=64)


@router.post("/activity-points/backfill")
def apply(payload: BackfillRequest, db=Depends(get_db), user=Depends(current_user)):
    admin(user)
    with write_transaction(db):
        result = points.backfill_apply(db, payload.fingerprint)
        db.add(AuditLog(operator_id=user.id, operator_name=user.name,
            action="历史活动积点补计", entity_type="activity_points", after_json=json.dumps(result, ensure_ascii=False)))
        db.commit()
        return result


def highest_admin(user=Depends(current_user)):
    if user.delegated("points"):
        return user
    if user.base_role.code != "SYSTEM_ADMIN" or user.role.code != "SYSTEM_ADMIN" or "SYSTEM_ADMIN" not in user.permissions:
        raise HTTPException(403, "仅最高管理员可补录积点")
    return user


@router.get("/activity-points/manual/targets")
def manual_targets(response: Response, keyword: str = Query("", max_length=100),
                   attraction_id: int | None = Query(None, gt=0), limit: int = Query(30, ge=1, le=50),
                   db=Depends(get_db), user=Depends(highest_admin)):
    private(response)
    return legacy.search_targets(db, keyword, attraction_id, limit)


class ManualGrantRequest(BaseModel):
    employee_id: int = Field(gt=0, strict=True)
    points: int = Field(gt=0, le=legacy.LIMIT, strict=True)
    note: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]
    idempotency_key: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


@router.post("/activity-points/manual")
def manual_grant(payload: ManualGrantRequest, db=Depends(get_db), user=Depends(highest_admin)):
    with write_transaction(db):
        result = legacy.grant(db, user, payload.employee_id, payload.points, payload.note, payload.idempotency_key)
        db.commit()
        return result
