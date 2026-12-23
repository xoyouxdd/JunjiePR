"""A disposable database with the ten approved IDs, synthetic identities and frozen policies."""
import hashlib
import json

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from app.database import clock_reclassification as migration
from app.database.connection import Base
from app.deduction_policy import statement_upgrade_candidate
from app.services.original_deduction_upgrade import restore_event_check
from app.services.scoring_policies import validate_material_repeat, validate_statement_upgrade_pair
from app.v2_models import (
    Attraction, AuditLog, DeductionLevel, DeductionRecord, DeductionType, DeductionUpgradeRequest, Employee, StoredFile,
)


@pytest.fixture
def catalog(tmp_path, monkeypatch):
    path = tmp_path / "isolated.db"
    engine = create_engine("sqlite:///" + path.as_posix())
    Base.metadata.create_all(engine)
    names = ["fixture-" + str(i) for i in migration.PLAN]
    monkeypatch.setattr(migration, "NAME_DIGEST", hashlib.sha256("|".join(names).encode()).hexdigest())
    with Session(engine) as db:
        db.add(Attraction(id=1, name="test", employee_circle=True))
        db.add_all([DeductionLevel(id=1, code="STATEMENT", name="声明", points=1),
                    DeductionLevel(id=2, code="MEMO", name="备忘录", points=3)])
        codes = [migration.EARLY, migration.LATE, migration.LEAVE, migration.TARDY, migration.MISSING]
        for i, code in enumerate(codes, 1):
            db.add(DeductionType(id=i, code=code, name=code, active=i>2))
        db.add(StoredFile(id=1, storage_key="test.pdf", original_filename="test.pdf",
                          extension=".pdf", file_size=1, sha256="0"*64, uploaded_by=27))
        for name, (key, (day, old, _)) in zip(names, migration.PLAN.items()):
            db.add(Employee(id=key, employee_no=str(key), name=name, attraction_id=1))
            db.add(record(key, key, name, day, codes.index(old)+1, old))
        db.add(record(400, 188, names[3], "2026-11-12", 2, migration.LATE, "void"))
        db.commit()
    try:
        yield path, engine
    finally:
        engine.dispose()


def record(key, employee, name, day, kind, label, status="active"):
    return DeductionRecord(id=key, employee_id=employee, employee_no=str(employee), employee_name=name,
        employee_role_snapshot="CM", attraction_id_snapshot=1, deduction_type_id=kind,
        deduction_type_name=label, deduction_level_id=1, deduction_level_name="声明", points=1,
        occurred_on=day, incident_on=day, deduction_month=day[:7], description="fixture", document_file_id=1,
        submitter_id=27, submitter_name="fixture", submitter_role_snapshot="GSM",
        permission_scope_snapshot="fixture", status=status,
        scoring_policy_json=json.dumps(dict(group=[migration.EARLY, migration.LATE], repeat="upgrade",
                                            levels={"STATEMENT": "1", "MEMO": "3"})))


def rows(engine):
    with engine.connect() as conn:
        return conn.exec_driver_sql("select * from deduction_records order by id").all()


def test_batch_round_trip_and_pairing(catalog):
    path, engine = catalog
    before = rows(engine)
    assert migration.run(path) == list(migration.PLAN)
    assert rows(engine) == before
    assert migration.run(path, "apply") == list(migration.PLAN)
    assert migration.run(path, "apply") == []
    with Session(engine) as db:
        assert db.query(AuditLog).count() == 10
        assert [db.get(DeductionRecord, k).deduction_type_id for k in migration.PLAN] == [3,3,3,5,3,3,4,4,4,4]
        assert db.get(DeductionRecord, 400).status == "void"
        with pytest.raises(HTTPException, match="已合并"):
            restore_event_check(db, db.get(DeductionRecord, 400))
        for emp, target, boundary, outside in [
            (188, 5, "2027-02-14", "2027-02-15"), (223, 4, "2027-02-23", "2027-02-24"),
            (322, 3, "2027-03-22", "2027-03-23"), (100, 4, "2026-07-19", "2026-07-18")]:
            assert statement_upgrade_candidate(db, emp, target, boundary).id == emp
            assert statement_upgrade_candidate(db, emp, target, outside) is None
        assert not statement_upgrade_candidate(db, 188, 4, "2026-12-23")
        assert not statement_upgrade_candidate(db, 27, 4, "2026-12-23")
        assert not statement_upgrade_candidate(db, 322, 5, "2026-12-23")
        assert sum(bool(statement_upgrade_candidate(db,k,4,"2026-12-23")) for k in migration.PLAN) == 8
        first = db.get(DeductionRecord, 223)
        db.add(record(401, 223, first.employee_name, "2026-11-22", 4, migration.TARDY))
        db.flush()
        assert validate_statement_upgrade_pair(db, first, 401).code == "MEMO"
        with pytest.raises(HTTPException, match="409"):
            validate_material_repeat(db, first)
    assert len(migration.run(path, "undo")) == 10
    assert migration.run(path, "undo") == []
    assert rows(engine) == before


@pytest.mark.parametrize("change", [
    "update deduction_records set employee_name='other' where id=188",
    "update deduction_records set incident_on='2026-11-12' where id=188",
    "update deduction_records set upgrade_state='pending' where id=322",
    "update deduction_records set legacy_upgrade_excluded=1 where id=188",
    "update deduction_records set status='active' where id=400",
    "update deduction_records set status='active',deduction_type_id=5 where id=400",
    "create trigger stop_batch before update on deduction_records when old.id=322 begin select raise(abort,'abort'); end",
])
def test_drift_conflicts_and_transaction_rollback(catalog, change):
    from sqlalchemy.exc import IntegrityError
    path, engine = catalog
    with engine.begin() as conn:
        conn.exec_driver_sql(change)
    before = rows(engine)
    with pytest.raises((ValueError, IntegrityError)):
        migration.run(path, "apply")
    assert rows(engine) == before
    with Session(engine) as db:
        assert not db.query(AuditLog).count()


def test_undo_does_not_overwrite_later_activity(catalog):
    path, engine = catalog
    migration.run(path, "apply")
    with engine.begin() as conn:
        conn.exec_driver_sql("update deduction_records set upgrade_state='pending' where id=100")
    before = rows(engine)
    with pytest.raises(ValueError, match="变动"):
        migration.run(path, "undo")
    assert rows(engine) == before


def test_migration_preserves_rejected_sources_approved_work_and_totals(catalog):
    path, engine = catalog
    with Session(engine) as db:
        common = dict(reviewer_id=27, reviewer_name="fixture", submitted_by=27, submitted_by_name="fixture")
        db.get(DeductionRecord, 188).upgrade_state = "eligible"
        rejected = db.get(DeductionRecord, 400)
        rejected.upgrade_request_id, rejected.upgrade_role, rejected.upgrade_state = 1, "source_second", "rejected"
        db.add(DeductionUpgradeRequest(id=1, employee_id=188, deduction_type_id=2, first_deduction_id=188,
                                      second_deduction_id=400, status="rejected", **common))
        for i in range(3):
            start = 500 + 3*i
            for j, role in enumerate(("source_first", "source_second", "result")):
                row = record(start+j, 223, "fixture-223", "2026-11-20", 4, migration.TARDY)
                row.upgrade_request_id, row.upgrade_role, row.upgrade_state = i+2, role, role
                if j == 2:
                    row.deduction_level_id, row.deduction_level_name, row.points = 2, "备忘录", 3
                db.add(row)
            db.add(DeductionUpgradeRequest(id=i+2, employee_id=223, deduction_type_id=4,
                first_deduction_id=start, second_deduction_id=start+1, result_deduction_id=start+2,
                result_level_id=2, status="approved", **common))
        db.commit()

    def unchanged():
        with engine.connect() as conn:
            return [conn.exec_driver_sql(sql).all() for sql in (
                "select * from deduction_upgrade_requests order by id",
                "select * from deduction_records where id>=400 order by id",
                "select employee_id,deduction_month,status,sum(points),count(*) from deduction_records "
                "group by employee_id,deduction_month,status order by 1,2,3",
                "select id,document_file_id,incident_on,occurred_on,scoring_policy_json from deduction_records order by id",
            )]
    before = unchanged()
    assert len(migration.run(path, "apply")) == 10
    assert before == unchanged()
    with Session(engine) as db:
        assert statement_upgrade_candidate(db, 223, 4, "2026-12-23").id == 223
        assert statement_upgrade_candidate(db, 188, 5, "2026-12-23").id == 188
