from __future__ import annotations

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request, Response
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_validator
from sqlalchemy.orm import Session

from app.data_cache import invalidate_data_caches
from app.database.connection import get_db, read_transaction, write_transaction
from app.v2_auth import V2User, current_user

from . import service
from .access import require_employee, require_manager
from .models import GuestLetterReward


def private_response(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Vary"] = "Cookie"


router = APIRouter(prefix="/guest-letters", dependencies=[Depends(private_response)])
DB = Annotated[Session, Depends(get_db)]
User = Annotated[V2User, Depends(current_user)]
RowId = Annotated[int, Path(gt=0)]
Page = Annotated[int, Query(ge=1, le=1_000_000)]
PageSize = Annotated[int, Query(ge=1, le=200)]
Search = Annotated[str, Query(max_length=120)]
ShortText = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LetterDraft(Payload):
    title: ShortText
    body: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]
    teams: list[ShortText] = Field(default_factory=list, max_length=20)
    employee_ids: list[Annotated[int, Field(gt=0)]] = Field(default_factory=list, max_length=50)
    occurred_attraction_id: int | None = Field(default=None, gt=0)
    recognition_date: str = Field(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")

    @field_validator("employee_ids", "teams")
    @classmethod
    def unique_selection(cls, values):
        return list(dict.fromkeys(values))


class Publish(LetterDraft):
    request_id: ShortText
    preview_token: str = Field(pattern=r"^[0-9a-f]{64}$")


class StockChange(Payload):
    name: ShortText
    quantity: int = Field(ge=1, le=10_000, strict=True)
    request_id: ShortText


class Engagement(Payload):
    active: bool = Field(strict=True)


class Code(Payload):
    code: str = Field(max_length=32)

    @field_validator("code")
    @classmethod
    def normalize_code(cls, value: str) -> str:
        return value.strip().upper()


class Issue(Code):
    delivered: Literal[True]


class Cancel(Payload):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


@router.get("")
def public_letters(db: DB, user: User, saved: bool = False, q: Search = "", page: Page = 1, page_size: PageSize = 50):
    require_employee(user)
    return service.list_letters(db, employee_id=user.id, saved=saved, q=q, page=page, page_size=page_size)


@router.get("/me/rewards")
def employee_rewards(db: DB, user: User, active: bool = False, page: Page = 1, page_size: PageSize = 50):
    require_employee(user)
    query = service.rewards_query(db).filter(GuestLetterReward.employee_id == user.id)
    if active:
        query = query.filter(GuestLetterReward.status.in_(("waiting_stock", "ready", "drawn")))
    return service.page_rewards(query, page, page_size, personal=True)


@router.get("/me/receipts")
def employee_receipts(db: DB, user: User, page: Page = 1, page_size: PageSize = 50):
    require_employee(user)
    query = service.rewards_query(db).filter(GuestLetterReward.employee_id == user.id, GuestLetterReward.status == "issued")
    return service.page_rewards(query, page, page_size, personal=True)


@router.post("/me/rewards/{reward_id}/draw")
def draw_reward(reward_id: RowId, db: DB, user: User):
    with write_transaction(db):
        require_employee(user)
        result = service.draw(db, user, reward_id)
        db.commit()
    return result


@router.post("/me/rewards/{reward_id}/code")
def display_code(reward_id: RowId, db: DB, user: User):
    with write_transaction(db):
        require_employee(user)
        result = service.show_code(db, user, reward_id)
        db.commit()
    return result


@router.get("/admin/candidates")
def candidates(db: DB, user: User, q: Search = ""):
    require_manager(db, user)
    return {"items": service.candidates(db, q)}


@router.post("/admin/preview")
def preview(payload: LetterDraft, db: DB, user: User):
    require_manager(db, user)
    return service.publish_preview(db, user, payload.model_dump())[0]


@router.post("/admin/publish")
async def publish(payload: Publish, request: Request, db: DB, user: User):
    with write_transaction(db):
        require_manager(db, user)
        result = await service.publish(
            db, user, payload.model_dump(exclude={"request_id", "preview_token"}),
            request=request, request_id=payload.request_id, preview_token=payload.preview_token,
        )
        db.commit()
    if not result["duplicate"]:
        invalidate_data_caches()
    return result


@router.get("/admin/letters")
def manager_letters(db: DB, user: User, q: Search = "", page: Page = 1, page_size: PageSize = 50,
                    waiting_only: bool = False):
    if waiting_only:
        with read_transaction(db):
            require_manager(db, user)
            if user.base_role.code == "ADMIN" and not user.delegated("reward"):
                raise HTTPException(403, "未开通奖励库存与发放")
            return service.waiting_letters(db, page, page_size)
    require_manager(db, user)
    return service.list_letters(db, employee_id=None, saved=False, q=q, page=page, page_size=page_size)


@router.get("/admin/stock")
def stock(db: DB, user: User):
    require_manager(db, user)
    return service.stock_status(db)


@router.post("/admin/stock")
def replenish(payload: StockChange, db: DB, user: User):
    with write_transaction(db):
        require_manager(db, user)
        result = service.replenish(db, user, payload.name, payload.quantity, payload.request_id)
        db.commit()
    return result


@router.post("/admin/letters/{letter_id}/release")
def release(letter_id: RowId, db: DB, user: User):
    with write_transaction(db):
        require_manager(db, user)
        result = service.release(db, user, letter_id)
        db.commit()
    return result


@router.post("/admin/verify")
def verify(payload: Code, db: DB, user: User):
    require_manager(db, user)
    return service.verify_code(db, payload.code)


@router.post("/admin/rewards/{reward_id}/issue")
def issue(reward_id: RowId, payload: Issue, db: DB, user: User):
    with write_transaction(db):
        require_manager(db, user)
        result = service.issue(db, user, reward_id, payload.code)
        db.commit()
    return result


@router.post("/admin/rewards/{reward_id}/cancel")
def cancel(reward_id: RowId, payload: Cancel, db: DB, user: User):
    with write_transaction(db):
        require_manager(db, user)
        result = service.cancel(db, user, reward_id, payload.reason)
        db.commit()
    return result


@router.get("/admin/ledger")
def ledger(db: DB, user: User, q: Search = "", status: str = "", date: str = "",
           page: Page = 1, page_size: PageSize = 50):
    require_manager(db, user)
    return service.page_rewards(service.ledger_query(db, q=q, status=status, date=date), page, page_size)


@router.get("/{letter_id}")
def letter_detail(letter_id: RowId, db: DB, user: User):
    require_employee(user)
    return service.letter_rows(db, [service.get_letter(db, letter_id)], user.id)[0]


def record_engagement(db: Session, user: V2User, letter_id: int, field: str, active: bool):
    with write_transaction(db):
        require_employee(user)
        result = service.engage(db, letter_id, user.id, field, active)
        db.commit()
    return result


@router.post("/{letter_id}/read")
def mark_read(letter_id: RowId, db: DB, user: User):
    return record_engagement(db, user, letter_id, "read_at", True)


@router.put("/{letter_id}/like")
def like(letter_id: RowId, payload: Engagement, db: DB, user: User):
    return record_engagement(db, user, letter_id, "liked_at", payload.active)


@router.put("/{letter_id}/save")
def save(letter_id: RowId, payload: Engagement, db: DB, user: User):
    return record_engagement(db, user, letter_id, "saved_at", payload.active)
