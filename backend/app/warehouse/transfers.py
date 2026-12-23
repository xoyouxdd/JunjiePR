"""Cross-warehouse moves. Stock leaves availability once and stays in transit until settled."""
from datetime import datetime, timedelta
from hashlib import sha256
from typing import Literal

from fastapi import APIRouter, HTTPException
from sqlalchemy import CheckConstraint, ForeignKey, String, func, or_
from sqlalchemy.orm import Mapped, Session, mapped_column

from app.database.connection import Base, write_transaction
from app.warehouse.access import active_owner_ids, require_manager
from app.warehouse.core import DB, User, sync_inventory_alerts
from app.warehouse.models import WarehouseTransactionPhoto, warehouse_now
from app.warehouse.schemas import ClientId, Document, Id, PhotoId, PositiveQuantity, Quantity, Text, Version
from app.warehouse.scope import warehouse_name, WAREHOUSES, current, position_ids, using
from app.warehouse.service import (
    add_movement, get_item, get_position, get_quantity, mark_posted, new_transaction, require_no_pending_outbound,
    require_versions, save_current_location_photo, staged_photo, stamp, touch_positions,
)

router = APIRouter(prefix="/warehouse", tags=["warehouse"])


class WarehouseTransfer(Base):
    __tablename__ = "warehouse_transfers"
    __table_args__ = (CheckConstraint("quantity > 0 AND remaining BETWEEN 0 AND quantity AND source <> target"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    source: Mapped[str] = mapped_column(String(16), index=True)
    target: Mapped[str] = mapped_column(String(16), index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("warehouse_items.id"), index=True)
    name: Mapped[str]
    unit: Mapped[str]
    quantity: Mapped[int]
    remaining: Mapped[int]
    revision: Mapped[int] = mapped_column(default=1, server_default="1")
    from_position_id: Mapped[int] = mapped_column(ForeignKey("warehouse_positions.id"))
    status: Mapped[str]
    created_at: Mapped[datetime]
    actor_name: Mapped[str]
    note: Mapped[str] = mapped_column(default="")


class TransferEvent(Base):
    """Durable audit and per-actor retry key, including exceptions with no stock movement."""
    __tablename__ = "warehouse_transfer_events"

    actor_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    fingerprint: Mapped[str]
    transfer_id: Mapped[int] = mapped_column(ForeignKey("warehouse_transfers.id"), index=True)
    action: Mapped[str]
    quantity: Mapped[int]
    note: Mapped[str]
    created_at: Mapped[datetime]


class ReservationInput(Document):
    client_id: ClientId
    item_id: Id
    from_position_id: Id
    from_version: Version
    quantity: PositiveQuantity
    target: str


class Dispatch(ReservationInput):
    from_photo_id: PhotoId
    to_position_id: Id | None = None
    to_version: Version | None = None
    to_photo_id: PhotoId | None = None


class CancelInput(Document):
    client_id: ClientId


class CancelledTransfer(Base):
    """Keep cancelled keys even after the temporary stock hold expires."""
    __tablename__ = "warehouse_cancelled_transfers"
    actor_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    warehouse_code: Mapped[str]
    cancelled_at: Mapped[datetime]


def require_live_key(db, key):
    if db.get(CancelledTransfer, key):
        raise HTTPException(409, "该调拨已取消，请重新发起")


class TransferReservation(Base):
    __tablename__ = "warehouse_transfer_reservations"

    actor_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), primary_key=True)
    client_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    position_id: Mapped[int] = mapped_column(ForeignKey("warehouse_positions.id"), index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("warehouse_items.id"), index=True)
    quantity: Mapped[int]
    target: Mapped[str]
    expires_at: Mapped[datetime] = mapped_column(index=True)


def _reserved(db):
    hold = TransferReservation
    return db.query(hold.item_id, func.sum(hold.quantity)).filter(
        hold.position_id.in_(position_ids(current(db))), hold.expires_at > warehouse_now(),
    ).group_by(hold.item_id)


def reserved_quantity(db, item_id, position_id):
    result = _reserved(db).filter_by(item_id=item_id, position_id=position_id).first()
    return result[1] if result else 0


def hold_delay(db):
    hold = TransferReservation
    now = warehouse_now()
    deadline = db.query(func.min(hold.expires_at)).filter(
        hold.position_id.in_(position_ids(current(db))), hold.expires_at > now).scalar()
    return max(1, int((deadline - now).total_seconds() * 1000)) if deadline else None


def reserved_by_bin(db):
    hold = TransferReservation
    return {(item, pid): qty for item, pid, qty in db.query(
        hold.item_id, hold.position_id, func.sum(hold.quantity)
    ).filter(hold.position_id.in_(position_ids(current(db))), hold.expires_at > warehouse_now()
             ).group_by(hold.item_id, hold.position_id)}


def transit_totals(db):
    t = WarehouseTransfer
    return dict(db.query(t.item_id, func.sum(t.remaining)).filter(t.remaining > 0).group_by(t.item_id).all())


def reserved_by_item(db):
    return dict(_reserved(db).all())


def _check_hold(row, body):
    if (row.position_id, row.item_id, row.quantity, row.target) != (
            body.from_position_id, body.item_id, body.quantity, body.target):
        raise HTTPException(409, "预占的调拨内容已变化，请重新办理")


@router.post("/transfers/reserve")
def reserve_transfer(body: ReservationInput, db: DB, user: User):
    with write_transaction(db):
        require_manager(db, user)
        pid = body.from_position_id
        if pid not in position_ids(current(db)) or body.target not in WAREHOUSES or body.target == current(db):
            raise HTTPException(422, "请核对调拨仓库和货位")
        with using(db, body.target):
            require_manager(db, user)
            get_item(db, body.item_id, active=True)
        key = (user.id, body.client_id)
        require_live_key(db, key)
        if db.get(TransferEvent, key):
            raise HTTPException(409, "该调拨单已处理")
        get_item(db, body.item_id, active=True)
        require_versions(db, {pid: body.from_version}, {(body.item_id, pid)})
        require_no_pending_outbound(db, pid, {body.item_id})
        now = warehouse_now()
        db.query(TransferReservation).filter(TransferReservation.expires_at <= now).delete(synchronize_session=False)
        row = db.get(TransferReservation, key)
        if row:
            _check_hold(row, body)
        else:
            if get_quantity(db, (body.item_id, pid)) - reserved_quantity(db, body.item_id, pid) < body.quantity:
                raise HTTPException(409, "可调库存不足，请核对余量或在办调拨")
            row = TransferReservation(actor_id=user.id, client_id=body.client_id, item_id=body.item_id,
                                      position_id=pid, quantity=body.quantity, target=body.target,
                                      expires_at=now + timedelta(minutes=10))
            db.add(row)
        result = {"expires_at": stamp(row.expires_at)}
        db.commit()
        return result


@router.post("/transfers/cancel")
def cancel_reservation(body: CancelInput, db: DB, user: User):
    with write_transaction(db):
        require_manager(db, user)
        key = (user.id, body.client_id)
        if db.get(TransferEvent, key):
            raise HTTPException(409, "调拨已入账，请刷新查看记录")
        row = db.get(TransferReservation, key)
        if row:
            if row.position_id not in position_ids(current(db)):
                raise HTTPException(409, "请在原仓取消调拨")
            db.delete(row)
        if not db.get(CancelledTransfer, key):
            db.add(CancelledTransfer(actor_id=user.id, client_id=body.client_id,
                                     warehouse_code=current(db), cancelled_at=warehouse_now()))
        db.commit()
        return {"ok": True}


class Settlement(Document):
    client_id: ClientId
    action: Literal["receive", "reject", "return", "loss"]
    expected_remaining: PositiveQuantity
    expected_revision: Version | None = None
    quantity: Quantity
    position_id: Id | None = None
    version: Version | None = None
    photo_id: PhotoId | None = None
    note: Text = ""


def _data(row: WarehouseTransfer) -> dict:
    return dict(id=row.id, source=row.source, target=row.target, item_id=row.item_id, name=row.name, unit=row.unit,
                quantity=row.quantity, remaining=row.remaining, revision=row.revision, from_position_id=row.from_position_id, status=row.status,
                created_at=stamp(row.created_at), actor_name=row.actor_name, note=row.note,
                overdue=bool(row.remaining and warehouse_now() - row.created_at >= timedelta(hours=24)))


def _query(db: Session):
    code = current(db)
    return db.query(WarehouseTransfer).filter(or_(WarehouseTransfer.source == code, WarehouseTransfer.target == code))


def open_transfers(db: Session) -> list[dict]:
    return [_data(row) for row in _query(db).filter(WarehouseTransfer.remaining > 0).order_by(WarehouseTransfer.id.desc())]


def transfer_tasks(db: Session, managed=()) -> list[dict]:
    code = current(db)
    result = []
    for row in open_transfers(db):
        if row["status"] == "returning":
            if code == row["source"]:
                result.append(row)
        elif code == row["target"]:
            result.append(row)
        elif (row["status"] == "difference" or row["overdue"]) and row["target"] not in managed:
            result.append(row)
    return result


@router.get("/transfers")
def list_transfers(db: DB, user: User):
    require_manager(db, user)
    history = _query(db).filter_by(remaining=0).order_by(WarehouseTransfer.id.desc()).limit(50)
    managed = {current(db)}
    for code in WAREHOUSES:
        if code != current(db):
            with using(db, code):
                if user.id in active_owner_ids(db):
                    managed.add(code)
    return {"transfers": open_transfers(db) + [_data(row) for row in history],
            "task_ids": [row["id"] for row in transfer_tasks(db, managed)]}


def _post(db, user, row, kind, delta, pid, version, photo_id, now, client_id):
    if pid not in position_ids(current(db)) or version is None or not photo_id:
        raise HTTPException(422, "请核对当前仓库、货位和现场照片")
    get_item(db, row.item_id, active=True)
    require_versions(db, {pid: version}, {(row.item_id, pid)})
    require_no_pending_outbound(db, pid, {row.item_id})
    position = get_position(db, pid)
    checkpoint = position.updated_at
    photo = staged_photo(db, photo_id, user, f"transfer:{client_id}:{pid}")
    tx = new_transaction(db, user, kind, now,
                         reason=f"调拨 #{row.id} · {warehouse_name(db, row.source)} → {warehouse_name(db, row.target)}")
    tx.payload = {"transfer_id": row.id, "lines": [{"item_id": row.item_id, "position_id": pid, "quantity": delta}]}
    add_movement(db, tx, row.item_id, pid, kind, delta, now)
    touch_positions(db, {pid}, now)
    save_current_location_photo(db, position, photo, now, tx.id, checkpoint)
    photo.attached_at = now
    db.add(WarehouseTransactionPhoto(transaction_id=tx.id, position_id=pid, photo_id=photo.id))
    mark_posted(tx, user, now)
    sync_inventory_alerts(db, {row.item_id})
    db.flush()


def _retry(db, user, body, transfer_id=None):
    # Preserve fingerprints for exact retries of pre-upgrade requests.
    exclude = {"expected_revision"} if isinstance(body, Settlement) and body.expected_revision is None else set()
    key = f"{current(db)}:{transfer_id}:{body.model_dump_json(exclude=exclude)}"
    signature = sha256(key.encode()).hexdigest()
    require_live_key(db, (user.id, body.client_id))
    event = db.get(TransferEvent, (user.id, body.client_id))
    if event and event.fingerprint != signature:
        raise HTTPException(409, "该单号已用于另一笔操作")
    return signature, event


def _finish(db, user, row, body, signature, action, now):
    db.add(TransferEvent(actor_id=user.id, client_id=body.client_id, fingerprint=signature, transfer_id=row.id,
                         action=action, quantity=body.quantity, note=getattr(body, "note", ""), created_at=now))
    result = _data(row)
    db.commit()
    return result


@router.post("/transfers")
def dispatch_transfer(body: Dispatch, db: DB, user: User):
    with write_transaction(db):
        require_manager(db, user)
        source = current(db)
        if body.target not in WAREHOUSES or body.target == source:
            raise HTTPException(422, "请选择另一个仓库")
        direct = any(value is not None for value in (body.to_position_id, body.to_version, body.to_photo_id))
        signature, event = _retry(db, user, body)
        if event:
            return _data(db.get(WarehouseTransfer, event.transfer_id))
        with using(db, body.target):
            if direct:
                require_manager(db, user)
            get_item(db, body.item_id, active=True)
            if not active_owner_ids(db):
                raise HTTPException(409, "调入仓尚未安排有效负责人")
        now = warehouse_now()
        hold = db.get(TransferReservation, (user.id, body.client_id))
        if direct and (not hold or hold.expires_at <= now):
            raise HTTPException(409, {"code": "HOLD_EXPIRED", "message": "预占已到期，请重新核对货位余量"})
        if hold:
            _check_hold(hold, body)
            if not direct:
                raise HTTPException(409, "请完成原预占的直接调拨")
            db.delete(hold)
            db.flush()
        item = get_item(db, body.item_id, active=True)
        row = WarehouseTransfer(source=source, target=body.target, item_id=item.id, name=item.name, unit=item.unit,
                                quantity=body.quantity, remaining=body.quantity, from_position_id=body.from_position_id,
                                status="transit", created_at=now, actor_name=user.name)
        if body.from_position_id not in position_ids(source):
            raise HTTPException(422, "请核对调出货位")
        db.add(row)
        db.flush()
        _post(db, user, row, "transfer_out", -body.quantity, body.from_position_id, body.from_version, body.from_photo_id, now, body.client_id)
        if direct:
            with using(db, row.target):
                _post(db, user, row, "transfer_in", body.quantity, body.to_position_id, body.to_version, body.to_photo_id, now, body.client_id)
            row.remaining, row.status = 0, "completed"
        return _finish(db, user, row, body, signature, "direct" if direct else "dispatch", now)


@router.post("/transfers/{transfer_id}")
def settle_transfer(transfer_id: Id, body: Settlement, db: DB, user: User):
    with write_transaction(db):
        require_manager(db, user)
        row = _query(db).filter_by(id=transfer_id).one_or_none()
        if not row:
            raise HTTPException(404, "调拨单不存在")
        action = body.action
        if current(db) != (row.target if action in {"receive", "reject"} else row.source):
            raise HTTPException(403, "该操作须由对方仓库负责人办理")
        signature, event = _retry(db, user, body, row.id)
        if event:
            return _data(row)
        allowed = {"transit": {"receive", "reject"}, "difference": {"receive", "reject", "loss"},
                   "returning": {"return"}}
        if (body.expected_revision != row.revision or action not in allowed.get(row.status, ())
                or row.remaining != body.expected_remaining):
            raise HTTPException(409, {"message": "调拨已更新，请刷新后核对", "transfer": _data(row)})
        partial = body.quantity < row.remaining
        if (body.quantity > row.remaining or (partial and action != "receive")
                or (not body.quantity and row.status == "difference")):
            raise HTTPException(422, "请核对待处理数量")
        if (partial or action in {"reject", "loss"}) and not body.note:
            raise HTTPException(422, "请说明差异、拒收或损耗原因")
        now = warehouse_now()
        if body.note:
            row.note = body.note
        if action == "reject":
            row.status = "returning"
        else:
            if action != "loss" and body.quantity:
                kind = "transfer_in" if action == "receive" else "transfer_return"
                _post(db, user, row, kind, body.quantity, body.position_id, body.version, body.photo_id, now, body.client_id)
            row.remaining -= body.quantity
            row.status = "difference" if partial else {"receive": "completed", "return": "returned", "loss": "lost"}[action]
        row.revision += 1
        return _finish(db, user, row, body, signature, action, now)
