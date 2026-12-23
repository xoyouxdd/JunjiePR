"""Request-scoped storage boundaries, including background work on behalf of a warehouse."""
from contextlib import contextmanager

from fastapi import Depends, HTTPException
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session, with_loader_criteria

from app.database.connection import get_db
from app.warehouse import models as m

WAREHOUSES = {"main": "原有仓库", "d23": "热力追踪D23仓库", "back": "矮人后场仓库", "drop": "矮人下客仓库"}
_RANGES = {"main": range(1, 26), "d23": range(26, 39), "back": range(39, 42), "drop": range(42, 43)}
_TAGGED = (m.WarehouseTransaction, m.WarehouseTransactionPhoto, m.WarehouseMovement, m.WarehouseIssue, m.WarehouseOwner)
_POSITION_LINKS = (m.WarehouseBalance, m.WarehouseIssueLine, m.WarehousePositionPhotoTask,
                   m.WarehousePositionPhotoRevision, m.WarehousePositionPhotoReuse)


def warehouse_names(db):
    return {**WAREHOUSES, **dict(db.query(m.WarehouseName.warehouse_code, m.WarehouseName.name)
                                  .filter(m.WarehouseName.warehouse_code.in_(WAREHOUSES)).all())}


def warehouse_name(db, code):
    row = db.get(m.WarehouseName, code)
    return row.name if row else WAREHOUSES[code]


def position_ids(code):
    return list(_RANGES[code])


def current(db):
    return db.info.get("warehouse", "main")


def _restrict(state):
    code = state.session.info.get("warehouse")
    if not code or not (state.is_select or state.is_update or state.is_delete):
        return
    from app.warehouse.assessment import WarehouseAlert, WarehouseThreshold
    ids = position_ids(code)
    state.statement = state.statement.options(
        with_loader_criteria(m.WarehousePosition, m.WarehousePosition.id.in_(ids), include_aliases=True),
        *(with_loader_criteria(cls, cls.position_id.in_(ids), include_aliases=True) for cls in _POSITION_LINKS),
        *(with_loader_criteria(cls, cls.warehouse_code == code, include_aliases=True)
          for cls in (*_TAGGED, WarehouseAlert, WarehouseThreshold)),
    )


def _check_writes(db, flush_context, instances):
    if not db.info.get("warehouse"):
        return
    code = current(db)
    ids = _RANGES[code]
    for row in db.new.union(db.dirty):
        if isinstance(row, _TAGGED):
            if row in db.new and row.warehouse_code is None:
                row.warehouse_code = code
            if row.warehouse_code != code and db.is_modified(row):
                raise HTTPException(409, "单据所属仓库已变化，请返回原仓库办理")
        if isinstance(row, m.WarehousePhoto):
            if row in db.new:
                row.warehouse_code = code
            elif inspect(row).attrs.attached_at.history.has_changes() and row.warehouse_code != code:
                raise HTTPException(409, "照片不属于当前仓库，请重新拍摄")
        if isinstance(row, (*_POSITION_LINKS, m.WarehouseMovement, m.WarehouseTransactionPhoto, m.WarehousePosition)):
            pid = row.id if isinstance(row, m.WarehousePosition) else row.position_id
            if pid is not None and pid not in ids and (row in db.new or db.is_modified(row)):
                raise HTTPException(409, "货位与当前仓库不符，请重新选择")


def _set(db, code):
    if code not in WAREHOUSES:
        raise HTTPException(422, "仓库不存在")
    if not event.contains(db, "do_orm_execute", _restrict):
        event.listen(db, "do_orm_execute", _restrict)
        event.listen(db, "before_flush", _check_writes)
    db.info["warehouse"] = code


def bind_warehouse(warehouse: str = "main", db: Session = Depends(get_db)):
    _set(db, warehouse)


@contextmanager
def using(db, code):
    previous = db.info.get("warehouse")
    _set(db, code)
    try:
        yield
    finally:
        db.info["warehouse"] = previous


def migrate_warehouses(engine):
    """Atomic upgrade of legacy SQLite tables, preserving IDs and photo bytes."""
    from app.warehouse.assessment import migrate_assessment
    with engine.begin() as conn:
        conn.exec_driver_sql("BEGIN IMMEDIATE")
        inspector = inspect(conn)
        for model in (*_TAGGED, m.WarehousePhoto):
            name = model.__tablename__
            if not inspector.has_table(name) or "warehouse_code" in {c["name"] for c in inspector.get_columns(name)}:
                continue
            if model is m.WarehouseOwner:
                conn.exec_driver_sql("ALTER TABLE warehouse_owners RENAME TO warehouse_owners_single")
                model.__table__.create(conn)
                conn.exec_driver_sql("INSERT INTO warehouse_owners (employee_id, assigned_by_id, assigned_at, warehouse_code) "
                                     "SELECT employee_id, assigned_by_id, assigned_at, 'main' FROM warehouse_owners_single")
                conn.exec_driver_sql("DROP TABLE warehouse_owners_single")
            else:
                conn.exec_driver_sql(f"ALTER TABLE {name} ADD COLUMN warehouse_code VARCHAR(16) NOT NULL DEFAULT 'main'")
        if inspector.has_table("warehouse_photos") and "binding" not in {
            col["name"] for col in inspector.get_columns("warehouse_photos")
        }:
            conn.exec_driver_sql("ALTER TABLE warehouse_photos ADD COLUMN binding VARCHAR(160)")
        if inspector.has_table("warehouse_transfers") and "revision" not in {
            col["name"] for col in inspector.get_columns("warehouse_transfers")
        }:
            conn.exec_driver_sql("ALTER TABLE warehouse_transfers ADD COLUMN revision INTEGER NOT NULL DEFAULT 1")
        migrate_assessment(conn)
