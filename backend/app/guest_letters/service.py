from __future__ import annotations

import hashlib
import json
import secrets
from datetime import date, datetime, timedelta, timezone

from fastapi import HTTPException, Request
from sqlalchemy import func, or_
from sqlalchemy.orm import Session, joinedload

from app.date_utils import parse_iso_date
from app.employee_numbers import employee_number_aliases
from app.idempotency import existing_submission, remember_submission, submission_payload_digest
from app.recognition_policy import effective_recognition_credit
from app.services.audit import write_audit
from app.services.identity import base_roles_at, identity_labels
from app.v2_auth import V2User
from app.v2_models import Attraction, Employee, GroupMembership, UserAccount, WorkGroup

from .access import CAST_ROLES
from .models import (
    GuestLetter, GuestLetterEngagement, GuestLetterPrize, GuestLetterReceipt, GuestLetterReward, GuestLetterStockChange,
)


SHANGHAI = timezone(timedelta(hours=8))
CODE_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
CODE_LIFETIME = timedelta(minutes=10)
REWARD_STATUSES = {"waiting_stock", "ready", "drawn", "issued", "cancelled"}


def now() -> datetime:
    return datetime.now(SHANGHAI).replace(tzinfo=None)


def stamp(value: datetime | None) -> str | None:
    return value.replace(tzinfo=SHANGHAI).isoformat(timespec="seconds") if value else None


def date_value(value: str) -> date:
    result = parse_iso_date(value)
    if result.isoformat() != value:
        raise HTTPException(400, "日期格式必须为YYYY-MM-DD")
    return result


def get_letter(db: Session, letter_id: int) -> GuestLetter:
    letter = db.get(GuestLetter, letter_id)
    if letter is None:
        raise HTTPException(404, "未找到游客来信")
    return letter


def letter_row(letter: GuestLetter, engagement: GuestLetterEngagement | None, likes: int) -> dict:
    return {
        "id": letter.id,
        "title": letter.title,
        "body": letter.body,
        "teams": json.loads(letter.teams_json),
        "recognition_date": letter.recognition_date,
        "occurred_attraction_id": letter.occurred_attraction_id,
        "published_at": stamp(letter.published_at),
        "publisher_name": letter.publisher_name,
        "is_read": bool(engagement and engagement.read_at),
        "liked": bool(engagement and engagement.liked_at),
        "saved": bool(engagement and engagement.saved_at),
        "like_count": likes,
    }


def letter_rows(db: Session, letters: list[GuestLetter], employee_id: int | None = None) -> list[dict]:
    ids = [letter.id for letter in letters]
    if not ids:
        return []
    likes = dict(db.query(GuestLetterEngagement.letter_id, func.count())
                 .filter(GuestLetterEngagement.letter_id.in_(ids), GuestLetterEngagement.liked_at.is_not(None))
                 .group_by(GuestLetterEngagement.letter_id).all())
    personal = {
        row.letter_id: row for row in db.query(GuestLetterEngagement).filter(
            GuestLetterEngagement.employee_id == employee_id, GuestLetterEngagement.letter_id.in_(ids)
        ).all()
    } if employee_id is not None else {}
    return [letter_row(letter, personal.get(letter.id), likes.get(letter.id, 0)) for letter in letters]


def read_count(db: Session, employee_id: int) -> int:
    read = db.query(GuestLetterEngagement).filter(
        GuestLetterEngagement.employee_id == employee_id, GuestLetterEngagement.read_at.is_not(None)
    ).count()
    return db.query(GuestLetter).count() - read


def list_letters(db: Session, *, employee_id: int | None, saved: bool, q: str, page: int, page_size: int) -> dict:
    query = db.query(GuestLetter)
    if saved:
        query = query.join(GuestLetterEngagement, GuestLetterEngagement.letter_id == GuestLetter.id).filter(
            GuestLetterEngagement.employee_id == employee_id, GuestLetterEngagement.saved_at.is_not(None)
        )
    term = q.strip()
    if term:
        query = query.filter(or_(
            GuestLetter.title.contains(term, autoescape=True), GuestLetter.body.contains(term, autoescape=True),
            GuestLetter.teams_json.contains(term, autoescape=True),
        ))
    total = query.count()
    rows = query.order_by(GuestLetter.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    items = letter_rows(db, rows, employee_id)
    if employee_id is None and items:
        waiting = dict(db.query(GuestLetterReward.letter_id, func.count()).filter(
            GuestLetterReward.letter_id.in_([item["id"] for item in items]), GuestLetterReward.status == "waiting_stock"
        ).group_by(GuestLetterReward.letter_id).all())
        for item in items:
            item["waiting_count"] = waiting.get(item["id"], 0)
    return {
        "items": items, "total": total, "page": page, "page_size": page_size,
        "unread_count": read_count(db, employee_id) if employee_id is not None else 0,
    }


def engage(db: Session, letter_id: int, employee_id: int, field: str, active: bool) -> dict:
    letter = get_letter(db, letter_id)
    record = db.get(GuestLetterEngagement, (letter_id, employee_id))
    if record is None and active:
        record = GuestLetterEngagement(letter_id=letter_id, employee_id=employee_id)
        db.add(record)
    if record is not None and bool(getattr(record, field)) != active:
        setattr(record, field, now() if active else None)
    db.flush()
    return letter_rows(db, [letter], employee_id)[0]


def active_staff(db: Session):
    return db.query(Employee).options(joinedload(Employee.attraction)).join(
        UserAccount, UserAccount.employee_id == Employee.id
    ).filter(Employee.is_active.is_(True), UserAccount.enabled.is_(True))


def cast_staff(db: Session, people: list[Employee]) -> list[Employee]:
    roles = base_roles_at(db, [person.id for person in people], now().date())
    return [person for person in people if (role := roles[person.id]) and role.active and role.code in CAST_ROLES]


def staff_rows(db: Session, employees: list[Employee]) -> list[dict]:
    ids = [employee.id for employee in employees]
    if not ids:
        return []
    today = now().date().isoformat()
    roles = identity_labels(db, ids, today)
    teams = {}
    for employee_id, name in db.query(GroupMembership.employee_id, WorkGroup.name).join(
        WorkGroup, WorkGroup.id == GroupMembership.group_id
    ).filter(
        GroupMembership.employee_id.in_(ids), GroupMembership.status == "active", GroupMembership.starts_on <= today,
        or_(GroupMembership.ends_on.is_(None), GroupMembership.ends_on >= today), WorkGroup.status == "active",
    ).order_by(GroupMembership.starts_on.desc(), GroupMembership.id.desc()).all():
        teams.setdefault(employee_id, name)
    return [{
        "id": employee.id,
        "name": employee.name,
        "employee_no": employee.employee_no,
        "team": teams.get(employee.id) or (employee.attraction.name if employee.attraction else ""),
        "role": roles.get(employee.id, ""),
    } for employee in employees]


def candidates(db: Session, q: str) -> list[dict]:
    term = q.strip().lstrip("@＠").strip()
    if not term:
        return []
    exact = Employee.employee_no.in_(employee_number_aliases(term))
    query = active_staff(db).filter(or_(
        exact, Employee.name.contains(term, autoescape=True), Employee.employee_no.contains(term, autoescape=True)
    )).order_by(exact.desc(), (Employee.name == term).desc(), Employee.name, Employee.employee_no)
    people = []
    offset = 0
    while len(people) < 30:
        batch = query.offset(offset).limit(100).all()
        people.extend(cast_staff(db, batch))
        if len(batch) < 100:
            break
        offset += len(batch)
    return staff_rows(db, people[:30])


def stock_status(db: Session) -> dict:
    reservations = dict(db.query(GuestLetterReward.prize_id, func.count()).filter(
        GuestLetterReward.status == "drawn"
    ).group_by(GuestLetterReward.prize_id).all())
    held = db.query(GuestLetterReward).filter_by(status="ready").count()
    items = []
    for prize in db.query(GuestLetterPrize).order_by(GuestLetterPrize.name).all():
        count = reservations.get(prize.id, 0)
        items.append({"id": prize.id, "name": prize.name, "on_hand": prize.on_hand,
                      "reserved": count, "available": prize.on_hand - count})
    return {"items": items, "available_stock": sum(item["available"] for item in items) - held,
            "held_qualifications": held}


def waiting_letters(db: Session, page: int, page_size: int) -> dict:
    """Only the reward manager needs this queue. Keep ineligible cases visible for review."""
    reward = GuestLetterReward
    waiting = (db.query(reward.letter_id.label("letter_id"), func.count().label("waiting_count"),
                        func.min(reward.created_at).label("since"))
               .filter(reward.status == "waiting_stock").group_by(reward.letter_id).subquery())
    total, count, oldest = db.query(func.count(), func.sum(waiting.c.waiting_count), func.min(waiting.c.since)).one()
    page = min(page, max(1, (total + page_size - 1) // page_size))
    today = now().date()
    # Page the open groups before loading titles. No bodies, likes or closed reward history.
    batch = (db.query(waiting).order_by(waiting.c.since, waiting.c.letter_id)
             .offset((page - 1) * page_size).limit(page_size).subquery())
    rows = (db.query(GuestLetter.id, GuestLetter.title, GuestLetter.published_at,
                     batch.c.waiting_count, batch.c.since)
            .join(batch, GuestLetter.id == batch.c.letter_id)
            .order_by(batch.c.since, batch.c.letter_id).all()) if total else []
    return {"stock": stock_status(db), "total": total, "page": page, "page_size": page_size,
            "waiting_total": count or 0, "oldest_days": max(0, (today - oldest.date()).days) if oldest else 0,
            "items": [{"id": r.id, "title": r.title, "published_at": stamp(r.published_at),
                       "waiting_count": r.waiting_count, "waiting_days": max(0, (today - r.since.date()).days)}
                      for r in rows]}


def replenish(db: Session, user: V2User, name: str, quantity: int, request_id: str) -> dict:
    digest = submission_payload_digest({"name": name, "quantity": quantity})
    previous = existing_submission(db, user.id, "guest_letter_stock", request_id, GuestLetterStockChange, digest)
    if previous:
        return {**stock_status(db), "duplicate": True}
    prize = db.query(GuestLetterPrize).filter_by(name=name).one_or_none()
    if prize is None:
        prize = GuestLetterPrize(name=name, on_hand=0)
        db.add(prize)
    prize.on_hand += quantity
    db.flush()
    change = GuestLetterStockChange(prize_id=prize.id, quantity=quantity, employee_id=user.id, created_at=now())
    db.add(change)
    db.flush()
    remember_submission(db, user.id, "guest_letter_stock", request_id, change.id, digest)
    write_audit(db, user.employee, "登记游客来信奖品入库", "guest_letter_stock", change.id,
                after={"prize": name, "quantity": quantity, "on_hand": prize.on_hand})
    return {**stock_status(db), "duplicate": False}


def publish_preview(db: Session, user: V2User, payload: dict) -> tuple[dict, list[Employee]]:
    from .scoring import preview_score

    recognition_date = payload["recognition_date"]
    if date_value(recognition_date) > now().date():
        raise HTTPException(400, "认可日期不能晚于今天")
    ids = payload["employee_ids"]
    occurred = payload["occurred_attraction_id"]
    if ids and occurred is None:
        raise HTTPException(400, "发放个人奖励时请选择认可发生景点")
    if occurred is not None:
        attraction = db.get(Attraction, occurred)
        if attraction is None or not attraction.active or not attraction.recognition_venue:
            raise HTTPException(400, "请选择有效的认可发生景点")
    nominees = cast_staff(db, active_staff(db).filter(Employee.id.in_(ids)).all()) if ids else []
    by_id = {employee.id: employee for employee in nominees}
    if len(by_id) != len(ids):
        raise HTTPException(409, "有获认可人员不再具备在职演职人员资格，请重新选择")
    employees = [by_id[item] for item in ids]
    available = stock_status(db)["available_stock"]
    items = []
    for index, person in enumerate(staff_rows(db, employees)):
        employee = employees[index]
        items.append({"employee_id": employee.id, "employee_name": employee.name, "employee_no": employee.employee_no,
                      "team": person["team"], "role": person["role"],
                      "pr": preview_score(db, user, employee, occurred, recognition_date),
                      "reward_status": "ready" if index < available else "waiting_stock"})
    token = submission_payload_digest({"publisher": user.id, "payload": payload, "items": items})
    return {"preview_token": token, "items": items, "available_stock": available}, employees


def publish_result(db: Session, letter: GuestLetter, *, duplicate: bool) -> dict:
    reward_list = rewards_query(db).filter(GuestLetterReward.letter_id == letter.id).order_by(GuestLetterReward.id).all()
    return {"id": letter.id, "letter": letter_rows(db, [letter])[0],
            "rewards": [reward_row(reward) for reward in reward_list], "duplicate": duplicate}


async def publish(db: Session, user: V2User, payload: dict, *, request: Request, request_id: str, preview_token: str) -> dict:
    from .scoring import record_score

    digest = submission_payload_digest(payload)
    existing = existing_submission(db, user.id, "guest_letter_publish", request_id, GuestLetter, digest)
    if existing:
        return publish_result(db, existing, duplicate=True)
    preview, employees = publish_preview(db, user, payload)
    if not secrets.compare_digest(preview_token, preview["preview_token"]):
        raise HTTPException(409, {"code": "GUEST_LETTER_PREVIEW_CHANGED", "message": "发布内容、计分或库存已变化，请重新预览。"})

    current_time = now()
    letter = GuestLetter(title=payload["title"], body=payload["body"], teams_json=json.dumps(payload["teams"], ensure_ascii=False),
                         recognition_date=payload["recognition_date"], occurred_attraction_id=payload["occurred_attraction_id"],
                         publisher_employee_id=user.id, publisher_name=user.name, published_at=current_time)
    db.add(letter)
    db.flush()
    for employee, row in zip(employees, preview["items"], strict=True):
        pr = row["pr"]
        if pr["status"] == "credited":
            pr = await record_score(db, user, employee, letter.occurred_attraction_id, letter.recognition_date,
                                    letter.id, request=request)
        db.add(GuestLetterReward(letter_id=letter.id, employee_id=employee.id, employee_name=employee.name,
                                 employee_no=employee.employee_no, created_at=current_time, status=row["reward_status"],
                                 pr_json=json.dumps(pr, ensure_ascii=False), recognition_record_id=pr.get("record_id")))
    db.flush()
    remember_submission(db, user.id, "guest_letter_publish", request_id, letter.id, digest)
    write_audit(db, user.employee, "发布游客来信", "guest_letter", letter.id,
                after={"title": letter.title, "employees": payload["employee_ids"], "teams": payload["teams"]})
    return publish_result(db, letter, duplicate=False)


def rewards_query(db: Session):
    return db.query(GuestLetterReward).options(joinedload(GuestLetterReward.letter), joinedload(GuestLetterReward.receipt),
                                               joinedload(GuestLetterReward.recognition_record))


def reward_score(row: GuestLetterReward) -> dict:
    result = json.loads(row.pr_json)
    recognition = row.recognition_record
    if recognition is None:
        return result
    if recognition.status == "confirmed":
        points = float(effective_recognition_credit(recognition))
        return {**result, "points": points, "status": "credited" if points else "blocked",
                "reason": result["reason"] if points else "关联表扬信未计分"}
    if recognition.status == "void":
        return {**result, "points": 0, "status": "voided", "reason": "关联表扬信已撤回"}
    return {**result, "points": 0, "status": "blocked", "reason": "关联表扬信当前未计分"}


def reward_row(row: GuestLetterReward, *, personal: bool = False) -> dict:
    receipt = row.receipt
    return {
        "id": row.id, "letter_id": row.letter_id, "employee_id": row.employee_id,
        "employee_name": receipt.employee_name if receipt else row.employee_name,
        "employee_no": receipt.employee_no if receipt else row.employee_no,
        "title": receipt.title if receipt else row.letter.title, "recognition_date": row.letter.recognition_date,
        "status": row.status, "pr": reward_score(row),
        "prize_name": receipt.prize_name if receipt else row.prize_name, "created_at": stamp(row.created_at),
        "drawn_at": stamp(row.drawn_at), "issued_at": stamp(receipt.issued_at) if receipt else None,
        "cancelled_at": stamp(row.cancelled_at), "cancel_reason": None if personal else row.cancel_reason,
        "operator_name": receipt.operator_name if receipt else None if personal else row.cancelled_by_name,
        "receipt_id": receipt.id if receipt else None, "receipt_no": receipt.receipt_no if receipt else None,
        "quantity": receipt.quantity if receipt else 1,
    }


def pending_reward_count(db: Session, employee_id: int) -> int:
    return db.query(GuestLetterReward).filter(
        GuestLetterReward.employee_id == employee_id, GuestLetterReward.status.in_(("ready", "drawn"))
    ).count()


def page_rewards(query, page: int, page_size: int, *, personal: bool = False) -> dict:
    total = query.count()
    rows = query.order_by(GuestLetterReward.id.desc()).offset((page - 1) * page_size).limit(page_size).all()
    return {"items": [reward_row(row, personal=personal) for row in rows], "total": total, "page": page, "page_size": page_size}


def get_reward(db: Session, reward_id: int, employee_id: int | None = None) -> GuestLetterReward:
    query = rewards_query(db).filter(GuestLetterReward.id == reward_id)
    if employee_id is not None:
        query = query.filter(GuestLetterReward.employee_id == employee_id)
    row = query.one_or_none()
    if row is None:
        raise HTTPException(404, "未找到游客来信奖励")
    return row


def release(db: Session, user: V2User, letter_id: int) -> dict:
    get_letter(db, letter_id)
    free = stock_status(db)["available_stock"]
    waiting = db.query(GuestLetterReward).filter_by(letter_id=letter_id, status="waiting_stock").order_by(GuestLetterReward.id).all()
    ids = [row.employee_id for row in waiting]
    eligible = {person.id for person in cast_staff(db, active_staff(db).filter(Employee.id.in_(ids)).all())} if ids else set()
    ready = [row for row in waiting if row.employee_id in eligible][:max(0, free)]
    if ready:
        for row in ready:
            row.status = "ready"
        write_audit(db, user.employee, "补发游客来信抽奖资格", "guest_letter", letter_id,
                    after={"reward_ids": [row.id for row in ready]})
    return {"released": len(ready), "waiting": len(waiting) - len(ready), "ineligible": len(waiting) - len(eligible),
            "available_stock": free - len(ready)}


def draw(db: Session, user: V2User, reward_id: int) -> dict:
    row = get_reward(db, reward_id, user.id)
    if row.status in ("drawn", "issued"):
        return reward_row(row, personal=True)
    if row.status != "ready":
        raise HTTPException(409, "该奖励当前不能抽奖")
    stock = [item for item in stock_status(db)["items"] if item["available"] > 0]
    total = sum(item["available"] for item in stock)
    if total <= 0:
        raise HTTPException(409, "奖池库存需要核对，请联系礼仪 GSM")
    index = secrets.randbelow(total)
    for item in stock:
        index -= item["available"]
        if index < 0:
            row.prize_id = item["id"]
            row.prize_name = item["name"]
            break
    row.status = "drawn"
    row.drawn_at = now()
    write_audit(db, user.employee, "抽取游客来信奖品", "guest_letter_reward", row.id, after={"prize": row.prize_name})
    return reward_row(row, personal=True)


def digest_code(value: str) -> str:
    return hashlib.sha256(value.encode("ascii")).hexdigest()


def valid_code_format(code: str) -> bool:
    return len(code) == 8 and all(char in CODE_ALPHABET for char in code)


def show_code(db: Session, user: V2User, reward_id: int) -> dict:
    row = get_reward(db, reward_id, user.id)
    if row.status != "drawn":
        raise HTTPException(409, "该奖励当前不能生成领取码")
    for _ in range(5):
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(8))
        digest = digest_code(code)
        if not db.query(GuestLetterReward.id).filter_by(code_hash=digest).first():
            row.code_hash = digest
            row.code_expires_at = now() + CODE_LIFETIME
            return {"code": code, "expires_at": stamp(row.code_expires_at)}
    raise HTTPException(503, "暂时无法生成领取码，请重试")


def valid_code(row: GuestLetterReward, code: str) -> bool:
    return bool(row.status == "drawn" and row.code_hash and row.code_expires_at and row.code_expires_at > now()
                and secrets.compare_digest(row.code_hash, digest_code(code)))


def verify_code(db: Session, code: str) -> dict:
    if not valid_code_format(code):
        raise HTTPException(404, "领取码无效或已过期")
    row = rewards_query(db).filter(GuestLetterReward.code_hash == digest_code(code)).one_or_none()
    if row is None or not valid_code(row, code):
        raise HTTPException(404, "领取码无效或已过期")
    return reward_row(row)


def issue(db: Session, user: V2User, reward_id: int, code: str) -> dict:
    row = get_reward(db, reward_id)
    if not valid_code_format(code):
        raise HTTPException(409, "领取码无效或已过期")
    if row.status == "issued" and row.code_hash and secrets.compare_digest(row.code_hash, digest_code(code)):
        return reward_row(row)
    if not valid_code(row, code):
        raise HTTPException(409, "领取码无效或已过期")
    prize = db.get(GuestLetterPrize, row.prize_id) if row.prize_id is not None else None
    if prize is None or prize.on_hand <= 0 or not row.prize_name:
        raise HTTPException(409, "实物库存需要核对，暂时不能出库")
    issued_at = now()
    prize.on_hand -= 1
    row.status = "issued"
    row.code_expires_at = None
    row.receipt = GuestLetterReceipt(
        receipt_no=f"LY-{issued_at:%Y%m%d}-{row.id:06d}", operator_employee_id=user.id, operator_name=user.name,
        employee_name=row.employee_name, employee_no=row.employee_no, title=row.letter.title,
        prize_name=row.prize_name, quantity=1, issued_at=issued_at,
    )
    db.flush()
    write_audit(db, user.employee, "核销游客来信奖品出库", "guest_letter_reward", row.id,
                after={"receipt_no": row.receipt.receipt_no, "prize": row.prize_name, "quantity": 1})
    return reward_row(row)


def cancel(db: Session, user: V2User, reward_id: int, reason: str) -> dict:
    row = get_reward(db, reward_id)
    if row.status == "cancelled" and row.cancel_reason == reason:
        return reward_row(row)
    if row.status not in ("waiting_stock", "ready", "drawn"):
        raise HTTPException(409, "该奖励当前不能取消")
    previous = row.status
    row.status = "cancelled"
    row.code_hash = None
    row.code_expires_at = None
    row.cancelled_at = now()
    row.cancelled_by_employee_id = user.id
    row.cancelled_by_name = user.name
    row.cancel_reason = reason
    write_audit(db, user.employee, "取消游客来信奖品", "guest_letter_reward", row.id,
                before={"status": previous, "prize": row.prize_name}, after={"status": row.status}, reason=reason)
    return reward_row(row)


def ledger_query(db: Session, *, q: str = "", status: str = "", date: str = ""):
    query = rewards_query(db).join(GuestLetter, GuestLetter.id == GuestLetterReward.letter_id).outerjoin(
        GuestLetterReceipt, GuestLetterReceipt.reward_id == GuestLetterReward.id
    )
    term = q.strip().lstrip("@＠").strip()
    if term:
        query = query.filter(or_(
            GuestLetterReward.employee_name.contains(term, autoescape=True),
            GuestLetterReward.employee_no.in_(employee_number_aliases(term)),
            GuestLetterReward.employee_no.contains(term, autoescape=True), GuestLetter.title.contains(term, autoescape=True),
            GuestLetterReceipt.receipt_no.contains(term, autoescape=True),
        ))
    if status:
        if status not in REWARD_STATUSES:
            raise HTTPException(400, "未知的游客来信奖励状态")
        query = query.filter(GuestLetterReward.status == status)
    if date:
        date_value(date)
        activity_at = func.coalesce(GuestLetterReceipt.issued_at, GuestLetterReward.cancelled_at, GuestLetterReward.created_at)
        query = query.filter(func.date(activity_at) == date)
    return query


def ledger_rows(db: Session, *, q: str = "", status: str = "", date: str = "") -> list[dict]:
    query = ledger_query(db, q=q, status=status, date=date).order_by(GuestLetterReward.id.desc())
    return [reward_row(row) for row in query.all()]


def receipt_data(db: Session, receipt_id: int) -> dict:
    row = rewards_query(db).join(GuestLetterReceipt, GuestLetterReceipt.reward_id == GuestLetterReward.id).filter(
        GuestLetterReceipt.id == receipt_id
    ).one_or_none()
    if row is None:
        raise HTTPException(404, "未找到游客来信领取凭据")
    return reward_row(row)
