"""Run the historical work-order shape only in a new, disposable SQLite database."""
from datetime import datetime
from io import BytesIO

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from openpyxl import Workbook
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.database.connection import Base, get_db
from app.database.reference_data import seed_reference_data
from app.routers.v2 import router
from app.v2_crypto import hash_password
from app.v2_models import (
    Attraction, AuditLog, DeductionLevel, DeductionRecord, DeductionType, DeductionUpgradeRequest,
    Employee, EmployeeRoleAssignment, MonthClosure, RecognitionRecord, RecognitionType, Role,
    SickLeaveRecord, StoredFile, UserAccount,
)


@pytest.fixture
def archive(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'archive-test.db').as_posix()}", connect_args={"check_same_thread": False})
    @event.listens_for(engine, "connect")
    def foreign_keys(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, autoflush=False)
    def local_db():
        with sessions() as db:
            yield db
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_db] = local_db
    with sessions() as db:
        seed_reference_data(db)
        circle = db.query(Attraction).filter_by(name="矮人迷宫").one().id
        second_circle = db.query(Attraction).filter_by(name="热力追踪").one().id
        password = hash_password("local-test-only")
        ids = {}
        for label, code in (("ADMINA", "SYSTEM_ADMIN"), ("ADMINB", "SYSTEM_ADMIN"),
                            ("MANAGER", "GSM"), ("ACTING", "TA_GSM"), ("WORKER", "CM")):
            person = Employee(employee_no=label, name=label, hired_on="2020-01-01",
                              attraction_id=circle if label == "WORKER" else second_circle)
            db.add(person)
            db.flush()
            ids[label] = person.id
            db.add(EmployeeRoleAssignment(employee_id=person.id, role_id=db.query(Role).filter_by(code=code).one().id,
                                          starts_on="2020-01-01", status="active"))
            db.add(UserAccount(employee_id=person.id, login_account=label, password_hash=password,
                               must_change_password=False, enabled=True))
        file = StoredFile(storage_key="synthetic/source.pdf", original_filename="synthetic.pdf", extension=".pdf",
                          mime_type="application/pdf", file_size=1, sha256="1"*64, uploaded_by=ids["MANAGER"])
        db.add(file)
        db.flush()
        kind = db.query(DeductionType).filter_by(name="违规病假").one()
        levels = {row.code: row for row in db.query(DeductionLevel)}
        for rid, day, role, points in ((141, "2026-11-01", "source_first", 1), (160, "2026-10-07", "source_second", 1),
                                       (161, "2026-10-07", "result", 3), (162, "2026-10-09", None, 1)):
            level = levels["MEMO" if rid == 161 else "STATEMENT"]
            db.add(DeductionRecord(id=rid, employee_id=ids["WORKER"], employee_no="WORKER", employee_name="合成测试员工",
                employee_role_snapshot="CM", attraction_id_snapshot=circle, deduction_type_id=kind.id,
                deduction_type_name=kind.name, deduction_level_id=level.id, deduction_level_name=level.name,
                occurred_on=day, deduction_month=day[:7], points=points, status="active", upgrade_role=role,
                description="合成测试材料", document_file_id=file.id, submitter_id=ids["MANAGER"],
                submitter_name="测试登记人", submitter_role_snapshot="GSM", permission_scope_snapshot="test"))
        db.flush()
        db.add(DeductionUpgradeRequest(id=4, employee_id=ids["WORKER"], deduction_type_id=kind.id,
            first_deduction_id=141, second_deduction_id=160, result_deduction_id=161, result_level_id=levels["MEMO"].id,
            reviewer_id=ids["MANAGER"], reviewer_name="测试GSM", submitted_by=ids["MANAGER"], submitted_by_name="测试登记人",
            resolved_by=ids["MANAGER"], resolved_by_name="测试GSM", resolved_at=datetime(2026,11,8,15,1,35),
            status="approved", issued_confirmed=True))
        db.commit()
    try:
        with TestClient(app) as client:
            yield client, sessions, ids, circle
    finally:
        engine.dispose()


def login(client, name):
    response = client.post("/api/login", json={"employee_no": name, "password": "local-test-only"})
    assert response.status_code == 200, response.text


def deduction_totals(client, employee):
    totals = []
    for month in ("2026-10", "2026-11"):
        result = client.get("/api/statistics/details", params={"month": month, "employee_ids": employee, "effective_only": True})
        assert result.status_code == 200, result.text
        rows = result.json()["details"][str(employee)]["all_records"]
        totals.append(sum(row["score"] for row in rows if row["record_type"] == "deduction"))
    return totals


@pytest.mark.parametrize("operator", ["ADMINA", "ADMINB"])
def test_work_order_four(archive, operator):
    client, sessions, ids, circle = archive
    url = "/api/archived-scores/upgrades/4/month"
    for denied in ("MANAGER", "ACTING"):
        login(client, denied)
        assert client.get(url).status_code == 403
        assert client.post(url, json={"reason":"测试", "confirmation":"a"*64}).status_code == 403
    login(client, operator)
    assert deduction_totals(client, ids["WORKER"]) == [-4, -1]
    response = client.get(url)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert (plan["record_id"],plan["old_month"],plan["new_month"],plan["old_deduction"],plan["new_deduction"]) == (161,"2026-10","2026-11",3,3)
    body = {"confirmation":plan["confirmation"], "reason":"按原GSM确认月更正"}
    assert client.post(url, json={**body, "reason":" "}).status_code == 422
    assert client.post(url, json={**body, "month":"2026-12"}).status_code == 422
    for month, scope in (("2026-10",circle),("2026-11",None)):
        with sessions() as db:
            closed = MonthClosure(closure_month=month, attraction_id=scope, status="closed", closed_by=ids[operator])
            db.add(closed)
            db.commit()
            closure_id = closed.id
        assert client.post(url, json=body).status_code == 423
        with sessions() as db:
            db.get(MonthClosure, closure_id).status="open"
            db.commit()
    assert client.post(url, json={**body, "confirmation":"0"*64}).status_code == 409
    assert deduction_totals(client, ids["WORKER"]) == [-4, -1]
    result = client.post(url, json=body)
    assert result.status_code == 200, result.text
    assert client.post(url, json=body).status_code == 409
    assert deduction_totals(client, ids["WORKER"]) == [-1, -4]
    with sessions() as db:
        rows = db.query(DeductionRecord).order_by(DeductionRecord.id).all()
        assert [(r.id,r.deduction_month,r.occurred_on,r.upgrade_role) for r in rows] == [
            (141,"2026-11","2026-11-01","source_first"), (160,"2026-10","2026-10-07","source_second"),
            (161,"2026-11","2026-11-08","result"), (162,"2026-10","2026-10-09",None)]
        assert db.get(DeductionRecord,161).incident_on == "2026-10-07"
        assert len({r.document_file_id for r in rows}) == db.query(StoredFile).count() == 1
        audit = db.query(AuditLog).filter_by(action="更正升级工单计分月份").one()
        assert audit.operator_id == ids[operator] and audit.reason == body["reason"]


def test_awards_and_attendance(archive):
    client, sessions, ids, circle = archive
    with sessions() as db:
        for rid, kind in ((1,"SAFETY"),(2,"POC"),(3,"SAFETY")):
            db.add(RecognitionRecord(id=rid, employee_id=ids["WORKER"], employee_no="WORKER", employee_name="员工",
                employee_role_snapshot="CM", home_attraction_id=circle, occurred_attraction_id=circle,
                recognition_date="2026-11-01", recognition_month="2026-11",
                recognition_type_id=db.query(RecognitionType).filter_by(code=kind).one().id, recognition_type_name=kind,
                content="测试", recognizer_employee_id=ids["MANAGER"], recognizer_name="测试", recognizer_role_snapshot="GSM",
                operator_employee_id=ids["MANAGER"], operator_name="测试", source="manager", status="confirmed",
                poc_period_type="month" if kind=="POC" else None, fraction=4 if rid==3 else 1, credited_fraction=4 if rid==3 else 1))
        db.add(SickLeaveRecord(id=1, employee_id=ids["WORKER"], attendance_month="2026-11", leave_start_date="2026-11-01",
            leave_end_date="2026-11-01", leave_days=1,charged_days=1, submitted_by=ids["MANAGER"], submitted_by_name="测试"))
        db.commit()
    for rid in (1, 2):
        url=f"/api/archived-scores/recognitions/{rid}"
        login(client,"MANAGER")
        assert client.get(url,params={"score":3}).status_code == 403
        assert client.post(url,json={"reason":"测试","confirmation":"x"*64,"score":3}).status_code == 403
        login(client,"ADMINB")
        response=client.get(url,params={"score":3})
        assert response.status_code == 200, response.text
        plan=response.json()
        assert plan["new_credit"] == (1 if rid==1 else 3) and plan["activity_points_delta"] == 0
        body={"score":3,"reason":"核对原记录","confirmation":plan["confirmation"]}
        assert client.post(url,json={**body,"confirmation":"0"*64}).status_code == 409
        assert client.post(url,json=body).status_code == 200
        assert client.post(url,json=body).status_code == 409
    assert client.get(url,params={"score":6}).status_code == 400
    # A later confirmation must not consume an existing record's counted slot again.
    with sessions() as db:
        award = db.get(RecognitionRecord,1)
        award.scoring_policy_json = '{"configured":true,"count":1,"cap":5}'
        db.commit()
    capped = client.get("/api/archived-scores/recognitions/1", params={"score":4}).json()
    assert capped["new_credit"] == 1
    assert client.post("/api/sick-leaves/1/void", json={"reason":"原缺勤重复"}).status_code == 200
    with sessions() as db:
        assert db.get(SickLeaveRecord,1).voided_by == ids["ADMINB"]
        assert db.get(RecognitionRecord,1).credited_fraction == 1
        assert db.get(RecognitionRecord,2).credited_fraction == 3
        assert db.query(AuditLog).filter_by(action="更正已入档认可分值").count() == 2


def test_quarterly_admin_can_only_replace_posted_list(archive):
    client, sessions, ids, _ = archive
    prefix = "/api/quarterly-efficiency"
    batch = {"quarter":"2026-Q4", "entry":"frontline"}

    def upload(slot, score=None, old=""):
        book = Workbook()
        book.active.append(["员工号", "姓名", "分数"])
        if score is not None:
            book.active.append(["1234567", "WORKER", score])
        file = BytesIO()
        book.save(file)
        book.close()
        return client.post(prefix+"/files", data={**batch, "slot":slot, "previous_token":old},
                           files={"file":("test.xlsx", file.getvalue())})

    with sessions() as db:
        db.get(Employee, ids["WORKER"]).employee_no = "1234567"
        db.commit()
    login(client, "ADMINA")
    assert upload("heat", 3).status_code == 403
    assert client.post(prefix+"/preview",json={**batch,"files":{}}).status_code == 403
    assert client.put(prefix+"/month",json={**batch,"month":"2026-11","previous_month":"2026-12"}).status_code == 403
    login(client, "MANAGER")
    files = {}
    for slot in ("heat","dwarf","bear","pot"):
        response = upload(slot, 3 if slot=="heat" else None)
        assert response.status_code == 200, response.text
        files[slot] = response.json()["token"]
    plan = client.post(prefix+"/preview", json={**batch,"files":files}).json()
    assert client.post(prefix+"/commit", json={**batch,"files":files,"confirmation":plan["confirmation"]}).status_code == 200
    login(client, "ADMINB")
    status = client.get(prefix+"/status",params=batch).json()
    files = {slot:item["token"] for slot,item in status["files"].items()}
    changed=upload("heat", 2, files["heat"])
    assert changed.status_code == 200, changed.text
    files["heat"] = changed.json()["token"]
    plan = client.post(prefix+"/preview", json={**batch,"files":files}).json()
    assert plan["points_delta"] == -2 and plan["total_score"] == 2
    command = {**batch, "files":files, "confirmation":plan["confirmation"]}
    assert client.post(prefix+"/commit",json=command).status_code == 400
    command["reason"] = "按季度原名单核对"
    assert client.post(prefix+"/commit",json=command).status_code == 200
    assert client.post(prefix+"/commit",json=command).status_code == 200
    with sessions() as db:
        audit = db.query(AuditLog).filter_by(action="覆盖季度效率加分").one()
        assert audit.operator_id == ids["ADMINB"] and audit.reason == command["reason"]
