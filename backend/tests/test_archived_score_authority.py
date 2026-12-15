"""Run the historical work-order shape only in a new, disposable SQLite database."""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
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
from app.services.warning_escalation import find_prior_warning
from app.v2_crypto import hash_password
from app.v2_models import (
    Attraction, AuditLog, DeductionLevel, DeductionRecord, DeductionType, DeductionUpgradeRequest,
    DeductionWarningEscalation, DeductionWarningWithdrawal,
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
                            ("MANAGER", "GSM"), ("ACTING", "TA_GSM"), ("HR", "HR_ADMIN"),
                            ("CIRCLEHR", "HR_CIRCLE"), ("WORKER", "CM")):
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


WARNING_URL = "/api/archived-scores/upgrades/4/warning-escalation"


@pytest.fixture
def warning_case(archive):
    _, sessions, ids, _ = archive
    with sessions() as db:
        result = db.get(DeductionRecord, 161)
        work = db.get(DeductionUpgradeRequest, 4)
        level = db.query(DeductionLevel).filter_by(code="WARNING_1").one()
        work.result_level_id = result.deduction_level_id = level.id
        result.deduction_level_name, result.points = level.name, 5
        work.resolved_at = datetime(2026, 10, 7, 15, 1)
        kind = db.query(DeductionType).filter(DeductionType.id != result.deduction_type_id).first()
        for rid, day, status, person in (
            (280, "2025-10-06", "active", "WORKER"),
            (281, "2025-10-07", "active", "WORKER"),
            (282, "2026-08-01", "void", "WORKER"),
            (283, "2026-09-01", "active", "MANAGER"),
            (284, "2026-10-07", "active", "WORKER"),
        ):
            db.add(DeductionRecord(
                id=rid, employee_id=ids[person], employee_no=person, employee_name=person,
                employee_role_snapshot="CM", attraction_id_snapshot=db.get(Employee, ids["MANAGER"]).attraction_id,
                deduction_type_id=kind.id, deduction_type_name=kind.name, deduction_level_id=level.id,
                deduction_level_name=level.name, occurred_on=day, deduction_month=day[:7],
                points=5, status=status, description="历史警告", document_file_id=result.document_file_id,
                submitter_id=ids["MANAGER"], submitter_name="测试登记人",
                submitter_role_snapshot="GSM", permission_scope_snapshot="test",
            ))
        db.commit()
    return archive


def test_warning_escalation_retains_original_work_order_and_counts_fifteen(warning_case, monkeypatch):
    client, sessions, ids, circle = warning_case
    for denied in ("MANAGER", "ACTING", "HR", "CIRCLEHR"):
        login(client, denied)
        assert client.get(WARNING_URL).status_code == 403
        assert client.post(WARNING_URL, json={"reason":"测试", "confirmation":"a"*64}).status_code == 403
        row = client.get("/api/declaration-statistics", params={"month":"2026-10", "keyword":"#161"}).json()["records"][0]
        assert not row["can_escalate_warning"]
    login(client, "ADMINA")
    with sessions() as db:
        db.add(MonthClosure(closure_month="2025-10", status="closed", closed_by=ids["ADMINA"]))
        db.add(MonthClosure(closure_month="2026-10", attraction_id=circle, status="closed", closed_by=ids["ADMINA"]))
        db.commit()
    assert client.get(WARNING_URL).status_code == 423
    with sessions() as db:
        db.query(MonthClosure).filter_by(closure_month="2026-10").one().status = "open"
        db.commit()
    params = {"month":"2026-10", "keyword":"#161"}
    row = client.get("/api/declaration-statistics", params=params).json()["records"][0]
    assert row["can_escalate_warning"] and row["actual_points"] == 5
    response = client.get(WARNING_URL)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert (plan["prior_record_id"], plan["prior_points"], plan["new_points"], plan["total_points"]) == (281,5,10,15)
    body = {"reason":"已开具二级警告", "confirmation":plan["confirmation"]}
    assert client.post(WARNING_URL, json={**body, "reason":" "}).status_code == 422
    assert client.post(WARNING_URL, json={**body, "confirmation":"0"*64}).status_code == 409
    def fail_audit(*args, **kwargs):
        raise RuntimeError("test audit failure")
    with monkeypatch.context() as patch:
        patch.setattr("app.routers.archived_scores.write_audit", fail_audit)
        with pytest.raises(RuntimeError, match="test audit failure"):
            client.post(WARNING_URL, json=body)
    assert client.get(WARNING_URL).json()["confirmation"] == plan["confirmation"]
    response = client.post(WARNING_URL, json=body)
    assert response.status_code == 200, response.text
    assert client.post(WARNING_URL, json=body).status_code == 409
    row = client.get("/api/declaration-statistics", params=params).json()["records"][0]
    assert (row["id"], row["level_code"], row["actual_points"], row["deduction_month"]) == (161,"WARNING_2",10,"2026-10")
    assert row["upgrade_links"][0]["request_id"] == 4 and not row["can_escalate_warning"]
    assert row["warning_escalation"]["prior_record_id"] == 281 and row["warning_escalation"]["reason"] == body["reason"]
    prior = client.get("/api/declaration-statistics", params={"month":"2025-10", "keyword":"#281"}).json()["records"][0]
    assert prior["actual_points"] + row["actual_points"] == 15
    total = 0
    for month, record_id in (("2025-10", 281), ("2026-10", 161)):
        details = client.get("/api/statistics/details", params={"month":month, "employee_ids":ids["WORKER"]})
        assert details.status_code == 200, details.text
        records = details.json()["details"][str(ids["WORKER"])]["all_records"]
        total += next(record["score"] for record in records
                      if record["record_type"] == "deduction" and record["record_id"] == record_id)
    assert total == -15
    assert prior["used_as_prior_warning"]
    assert client.post("/api/deductions/281/void", json={"reason":"测试阻止改单"}).status_code == 409
    assert client.get("/api/deductions/281/effective-date").status_code == 409
    with sessions() as db:
        work = db.get(DeductionUpgradeRequest, 4)
        result = db.get(DeductionRecord, 161)
        assert (work.first_deduction_id, work.second_deduction_id, work.result_deduction_id) == (141,160,161)
        assert work.resolved_by == ids["MANAGER"] and work.result_level_id == result.deduction_level_id
        assert result.description == "合成测试材料" and result.occurred_on == "2026-10-07"
        assert find_prior_warning(db, db.get(DeductionRecord, 284)) is None
        assert db.query(DeductionWarningEscalation).one().operator_id == ids["ADMINA"]
        assert db.query(AuditLog).filter_by(action="原工单升级二级警告").one().reason == body["reason"]


def test_warning_escalation_rechecks_prior_and_serializes_two_admins(warning_case):
    client, sessions, ids, _ = warning_case
    login(client, "ADMINA")
    stale = client.get(WARNING_URL).json()["confirmation"]
    with sessions() as db:
        newer = db.get(DeductionRecord, 282)
        newer.status = "active"
        db.commit()
    assert client.post(WARNING_URL, json={"reason":"候选已变化", "confirmation":stale}).status_code == 409
    with TestClient(client.app) as second:
        login(second, "ADMINB")
        plans = [(c, c.get(WARNING_URL).json()) for c in (client, second)]
        with ThreadPoolExecutor(max_workers=2) as pool:
            writes = [pool.submit(c.post, WARNING_URL, json={"reason":"并发复核", "confirmation":p["confirmation"]})
                      for c, p in plans]
            assert sorted(f.result().status_code for f in writes) == [200, 409]
    with sessions() as db:
        assert db.query(DeductionWarningEscalation).one().prior_record_id == 282
        assert db.query(AuditLog).filter_by(action="原工单升级二级警告").count() == 1


def test_warning_withdrawal_frees_prior_and_only_reminds_for_new_approved_warning(warning_case, monkeypatch):
    client, sessions, ids, circle = warning_case
    withdraw_url = WARNING_URL + "/withdrawal"
    reminders_url = "/api/action-center/warning_escalation/details"
    login(client, "ADMINA")
    assert client.get(withdraw_url).status_code == 409
    original_confirmation = client.get(WARNING_URL).json()["confirmation"]
    assert client.post(WARNING_URL, json={"reason":"原升级备注", "confirmation":original_confirmation}).status_code == 200
    assert client.get(reminders_url).json()["items"] == []
    for denied in ("MANAGER", "ACTING", "HR", "CIRCLEHR"):
        login(client, denied)
        assert client.get(withdraw_url).status_code == 403
        assert client.post(withdraw_url, json={"reason":"测试", "confirmation":"a"*64}).status_code == 403
        assert client.get(reminders_url).status_code == 403
    login(client, "ADMINB")
    response = client.get(withdraw_url)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert (plan["prior_record_id"], plan["old_actual_points"], plan["new_actual_points"]) == (281, 10, 5)
    body = {"reason":"撤回测试备注", "confirmation":plan["confirmation"]}
    with sessions() as db:
        db.add(MonthClosure(closure_month="2025-10", status="closed", closed_by=ids["ADMINB"]))
        db.add(MonthClosure(closure_month="2026-10", attraction_id=circle, status="closed", closed_by=ids["ADMINB"]))
        db.commit()
    assert client.post(withdraw_url, json=body).status_code == 423
    with sessions() as db:
        db.query(MonthClosure).filter_by(closure_month="2026-10").one().status = "open"
        db.commit()
    assert client.post(withdraw_url, json={**body, "reason":" "}).status_code == 422
    def fail_audit(*args, **kwargs):
        raise RuntimeError("withdraw audit failure")
    with monkeypatch.context() as patch:
        patch.setattr("app.routers.archived_scores.write_audit", fail_audit)
        with pytest.raises(RuntimeError, match="withdraw audit failure"):
            client.post(withdraw_url, json=body)
    assert client.get(withdraw_url).json()["confirmation"] == plan["confirmation"]
    assert client.post(withdraw_url, json=body).status_code == 200
    assert client.post(withdraw_url, json=body).status_code == 409
    login(client, "ADMINA")
    assert client.post(WARNING_URL, json={"reason":"旧预览", "confirmation":original_confirmation}).status_code == 409
    row = client.get("/api/declaration-statistics", params={"month":"2026-10", "keyword":"#161"}).json()["records"][0]
    assert (row["level_code"], row["actual_points"], row["warning_withdrawals"][0]["reason"]) == ("WARNING_1", 5, body["reason"])
    assert row["warning_escalation"] is None and not row["can_withdraw_warning"]
    prior = client.get("/api/declaration-statistics", params={"month":"2025-10", "keyword":"#281"}).json()["records"][0]
    assert prior["actual_points"] == 5 and not prior["used_as_prior_warning"]
    assert client.get(reminders_url).json()["items"] == []
    with sessions() as db:
        assert db.query(DeductionWarningEscalation).count() == 0
        withdrawal = db.query(DeductionWarningWithdrawal).one()
        assert withdrawal.operator_id == ids["ADMINB"] and withdrawal.escalation_reason == "原升级备注"
        assert db.query(AuditLog).filter_by(action="撤回二级警告升级").one().reason == body["reason"]
        existing = db.get(DeductionUpgradeRequest, 4)
        assert (existing.first_deduction_id, existing.second_deduction_id, existing.result_deduction_id) == (141,160,161)
        # Use an existing same-day warning result so only the older, released warning can match it.
        newer = db.get(DeductionRecord, 284)
        newer.deduction_type_id = existing.deduction_type_id
        newer.upgrade_role = "result"
        level = db.query(DeductionLevel).filter_by(code="STATEMENT").one()
        extra_second = DeductionRecord(
            employee_id=newer.employee_id, employee_no=newer.employee_no, employee_name=newer.employee_name,
            employee_role_snapshot="CM", attraction_id_snapshot=circle, deduction_type_id=newer.deduction_type_id,
            deduction_type_name=newer.deduction_type_name, deduction_level_id=level.id, deduction_level_name=level.name,
            occurred_on="2026-10-07", deduction_month="2026-10", points=0, status="active", upgrade_role="source_second",
            description="测试第二条声明", document_file_id=newer.document_file_id, submitter_id=ids["MANAGER"],
            submitter_name="测试GSM", submitter_role_snapshot="GSM", permission_scope_snapshot="test",
        )
        db.add(extra_second)
        db.flush()
        extra_work = DeductionUpgradeRequest(
            id=5, employee_id=newer.employee_id, deduction_type_id=newer.deduction_type_id, first_deduction_id=162,
            second_deduction_id=extra_second.id, result_deduction_id=newer.id, result_level_id=newer.deduction_level_id,
            reviewer_id=ids["MANAGER"], reviewer_name="测试GSM", submitted_by=ids["MANAGER"], submitted_by_name="测试GSM",
            resolved_at=withdrawal.withdrawn_at + timedelta(seconds=1), status="approved", issued_confirmed=True,
        )
        db.add(extra_work)
        db.commit()
    detail = client.get(reminders_url)
    assert detail.status_code == 200, detail.text
    assert [(item["work_id"], item["prior_record_id"]) for item in detail.json()["items"]] == [(5, 281)]
    monkeypatch.setattr("app.routers.governance.backup_health_payload", lambda: {"ok": True})
    center = client.get("/api/action-center")
    assert center.status_code == 200, center.text
    assert next(i for i in center.json()["items"] if i["type"] == "warning_escalation")["count"] == 1
    next_preview = client.get("/api/archived-scores/upgrades/5/warning-escalation").json()
    assert next_preview["prior_record_id"] == 281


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
