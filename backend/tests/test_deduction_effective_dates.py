"""Registration, date correction and month-close guards on isolated SQLite."""
import json
from datetime import date, datetime

import fitz
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app import deduction_materials, month_closure, upload_storage
from app.database.connection import Base, get_db
from app.database.reference_data import seed_reference_data
from app.routers import deductions
from app.routers.declaration_statistics import build_declaration_workbook
from app.routers.v2 import router
from app.services import scoring_policies
from app.services.audit import write_audit
from app.services.deduction_dates import DATE_CORRECTION_ACTION
from app.v2_crypto import hash_password
from app.v2_models import Attraction, AuditLog, DeductionLevel, DeductionMaterialJob, DeductionRecord, DeductionType, Employee, EmployeeLOAPeriod, EmployeeRoleAssignment, MonthClosure, Role, ScoringPolicy, UserAccount


INCIDENT = "2036-11-28"
DECEMBER = "2036-12-03"
NOVEMBER = "2036-11-30"
POINTS = {"STATEMENT": 1, "MEMO": 3, "WARNING_1": 5, "WARNING_2": 10}


@pytest.fixture
def workflow(tmp_path, monkeypatch):
    class RegistrationClock(datetime):
        @classmethod
        def now(cls):
            return cls(2036, 12, 3, 10, 30)

    monkeypatch.setattr(deductions, "datetime", RegistrationClock)
    monkeypatch.setattr(deduction_materials, "FILE_DIR", tmp_path / "materials")
    monkeypatch.setattr(upload_storage, "FILE_DIR", tmp_path / "materials")
    engine = create_engine(f"sqlite:///{(tmp_path / 'deduction-dates.db').as_posix()}")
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
        circle = db.query(Attraction.id).filter_by(name="矮人迷宫").scalar()
        password = hash_password("local-dates-only")
        ids = {}
        for name, code in (("FORMALGSM", "GSM"), ("OTHERGSM", "GSM"), ("SUPERVISOR", "SUPERVISOR"),
                           ("TASUPERVISOR", "TA_SUPERVISOR"), ("ADMIN", "SYSTEM_ADMIN"), ("WORKER", "CM")):
            actor = Employee(employee_no=name, name=name, hired_on="2020-01-01", attraction_id=circle)
            db.add(actor)
            db.flush()
            ids[name] = actor.id
            db.add(EmployeeRoleAssignment(employee_id=actor.id,
                role_id=db.query(Role.id).filter_by(code=code).scalar(), starts_on="2020-01-01", status="active"))
            db.add(UserAccount(employee_id=actor.id, login_account=name, password_hash=password,
                               must_change_password=False, enabled=True))
        kind = db.query(DeductionType.id).filter_by(code="OTHER").scalar()
        levels = {row.code: row.id for row in db.query(DeductionLevel)}
        db.commit()
    with fitz.open() as pdf:
        pdf.new_page().insert_text((72, 72), "Synthetic material")
        material = {"document": ("synthetic.pdf", pdf.tobytes(), "application/pdf")}
    try:
        with TestClient(app) as client:
            yield client, sessions, ids, levels, kind, circle, material
    finally:
        engine.dispose()


def login(client, account):
    result = client.post("/api/login", json={"employee_no": account, "password": "local-dates-only"})
    assert result.status_code == 200, result.text


def entry(workflow, level, date=DECEMBER, material=True):
    _, _, ids, levels, kind, _, files = workflow
    body = {"employee_id": ids["WORKER"], "deduction_type_id": kind, "deduction_level_id": levels[level],
            "occurred_on": INCIDENT, "description": "隔离扣分测试"}
    if date is not None:
        body["effective_on"] = date
    return body, files if material else None


def create(workflow, level, date=DECEMBER, material=True):
    body, files = entry(workflow, level, date, material)
    client = workflow[0]
    if date is not None:
        body["effective_date_confirmation"] = entry_preview(client, body)["confirmation"]
    response = client.post("/api/deductions", data=body, files=files)
    assert response.status_code == 200, response.text
    return response.json()["record"]


def entry_preview(client, body):
    response = client.get("/api/deductions/effective-date-preview", params=body)
    assert response.status_code == 200, response.text
    return response.json()


def correction(client, url, date=NOVEMBER):
    response = client.get(url, params={"effective_on": date})
    assert response.status_code == 200, response.text
    return response.json()


def save(client, url, plan):
    return client.patch(url, json={"effective_on": plan["effective_on"], "confirmation": plan["confirmation"], "reason": "核实归属月份"})


def score_in(client, employee_id, month):
    response = client.get("/api/statistics/details", params={"month": month, "employee_ids": employee_id, "effective_only": True})
    assert response.status_code == 200, response.text
    details = response.json()["details"][str(employee_id)]["all_records"]
    return sum(row["score"] for row in details if row["record_type"] == "deduction")


@pytest.mark.parametrize("actor,level", [("FORMALGSM", code) for code in POINTS] + [("SUPERVISOR", "STATEMENT")])
def test_registration_and_self_correction(workflow, actor, level):
    client, sessions, ids, *_ = workflow
    login(client, actor)
    menus = client.get("/api/options").json()["deduction_effective_date_levels"]
    assert menus == (list(POINTS) if actor == "FORMALGSM" else ["STATEMENT"])
    body, _ = entry(workflow, level, NOVEMBER)
    preview = client.get("/api/deductions/effective-date-preview", params=body)
    assert preview.status_code == 200, preview.text
    assert (preview.json()["month"], preview.json()["points"]) == ("2036-11", POINTS[level])
    record = create(workflow, level)
    assert (record["incident_on"], record["occurred_on"], record["deduction_month"]) == (INCIDENT, DECEMBER, "2036-12")
    assert record["actual_points"] == POINTS[level]
    mine = client.get("/api/my-entries", params={"record_type": "deduction", "month": "2036-12"}).json()["items"]
    assert mine[0]["effective_date_correction"] == {"mode": "self", "locked": False}
    url = f'/api/deductions/{record["id"]}/effective-date'
    login(client, "OTHERGSM")
    assert client.get(url).status_code == 403
    login(client, actor)
    plan = correction(client, url)
    assert (plan["old_month"], plan["new_month"], plan["old_points"], plan["new_points"]) == ("2036-12", "2036-11", POINTS[level], POINTS[level])
    changed = save(client, url, plan)
    assert changed.status_code == 200, changed.text
    result = changed.json()["record"]
    assert (result["id"], result["incident_on"], result["submitted_at"], result["document_url"]) == (
        record["id"], INCIDENT, record["submitted_at"], record["document_url"],
    )
    assert result["occurred_on"] == NOVEMBER and result["deduction_month"] == "2036-11"
    assert save(client, url, plan).status_code == 400
    found = client.get("/api/deductions/event-check", params={"employee_id": ids["WORKER"], "occurred_on": INCIDENT}).json()
    assert [row["id"] for row in found["records"]] == [record["id"]]
    history = client.get(url).json()["history"]
    assert [(row["old_date"], row["new_date"], row["operator"]) for row in history] == [(DECEMBER, NOVEMBER, actor)]
    with sessions() as db:
        assert db.query(AuditLog).filter_by(action=DATE_CORRECTION_ACTION, entity_id=str(record["id"])).count() == 1
    login(client, "ADMIN")
    assert [score_in(client, ids["WORKER"], month) for month in ("2036-11", "2036-12")] == [-POINTS[level], 0]


def test_admin_corrects_legacy_date_and_denies_unrelated_actors(workflow):
    client, _, ids, *_ = workflow
    login(client, "SUPERVISOR")
    record = create(workflow, "STATEMENT", date=None)
    assert record["incident_on"] is None and record["occurred_on"] == INCIDENT
    url = f'/api/deductions/{record["id"]}/effective-date'
    login(client, "TASUPERVISOR")
    body, files = entry(workflow, "STATEMENT")
    assert client.post("/api/deductions", data=body, files=files).status_code == 403
    assert client.get(url).status_code == 403
    login(client, "ADMIN")
    rows = client.get("/api/declaration-statistics", params={"month": "2036-11"}).json()["records"]
    assert rows[0]["effective_date_correction"] == {"mode": "admin", "locked": False}
    changed = save(client, url, correction(client, url, DECEMBER))
    assert changed.status_code == 200, changed.text
    assert changed.json()["record"]["incident_on"] == INCIDENT
    assert [score_in(client, ids["WORKER"], month) for month in ("2036-11", "2036-12")] == [0, -1]
    login(client, "SUPERVISOR")
    assert client.get(url).json()["history"][0]["operator"] == "ADMIN"


def test_admin_moves_existing_warning_back_one_month(workflow):
    client, _, ids, *_ = workflow
    login(client, "FORMALGSM")
    record = create(workflow, "WARNING_1", date=None)
    assert record["occurred_on"] == DECEMBER
    url = f'/api/deductions/{record["id"]}/effective-date'
    login(client, "ADMIN")
    assert [score_in(client, ids["WORKER"], month) for month in ("2036-11", "2036-12")] == [0, -5]
    assert save(client, url, correction(client, url)).status_code == 200
    assert [score_in(client, ids["WORKER"], month) for month in ("2036-11", "2036-12")] == [-5, 0]
    history = client.get(url).json()
    assert (history["incident_on"], history["history"][0]["operator"]) == (INCIDENT, "ADMIN")


def test_legacy_type_correction_uses_effective_date_then_date_correction_keeps_points(workflow):
    client, sessions, ids, levels, original_type, *_ = workflow
    login(client, "FORMALGSM")
    record = create(workflow, "WARNING_1", date=None)
    with sessions() as db:
        target = db.query(DeductionType).filter_by(code="COURTESY").one()
        target_id = target.id
        level = db.get(DeductionLevel, levels["WARNING_1"])
        db.add(ScoringPolicy(kind="deduction", scope="all", code=target.code, effective_date="2036-12-01",
                             policy_json=json.dumps({"mode": "fixed", "score": 7, "repeat": "sum"})))
        db.flush()
        assert scoring_policies.deduction_points(db, target, level, INCIDENT) == 5
        assert scoring_policies.deduction_points(db, target, level, DECEMBER) == 7
        db.commit()

    login(client, "ADMIN")
    base_url = f'/api/deductions/{record["id"]}'
    changed = client.patch(base_url + "/type", json={
        "type_id": target_id, "expected_type_id": original_type, "expected_status": "active",
        "expected_level_id": levels["WARNING_1"], "reason": "隔离测试处分类型更正",
    })
    assert changed.status_code == 200, changed.text
    assert score_in(client, ids["WORKER"], "2036-12") == -7

    url = base_url + "/effective-date"
    plan = correction(client, url)
    assert (plan["old_points"], plan["new_points"]) == (7, 7)
    moved = save(client, url, plan)
    assert moved.status_code == 200, moved.text
    saved = moved.json()["record"]
    assert (saved["incident_on"], saved["occurred_on"], saved["points"]) == (INCIDENT, NOVEMBER, 7)
    assert [score_in(client, ids["WORKER"], month) for month in ("2036-11", "2036-12")] == [-7, 0]
    details = client.get("/api/declaration-statistics", params={"month": "2036-11"}).json()
    header, exported = list(build_declaration_workbook(details)["逐条明细"].values)
    cells = dict(zip(header, exported))
    assert (cells["原事件日期"], cells["扣分生效日"]) == (INCIDENT, NOVEMBER)


@pytest.mark.parametrize("change", ["pricing", "loa"])
def test_entry_requires_reconfirmation_if_preview_points_change(workflow, change):
    client, sessions, ids, _, type_id, *_ = workflow
    login(client, "FORMALGSM")
    body, files = entry(workflow, "WARNING_1")
    plan = entry_preview(client, body)
    assert plan["points"] == 5
    body["effective_date_confirmation"] = plan["confirmation"]
    body["idempotency_key"] = "reconfirmation-test"
    with sessions() as db:
        if change == "pricing":
            db.add(ScoringPolicy(kind="deduction", scope="all", code=db.get(DeductionType, type_id).code,
                                 effective_date=INCIDENT, policy_json=json.dumps({"mode": "fixed", "score": 7, "repeat": "sum"})))
        else:
            db.add(EmployeeLOAPeriod(employee_id=ids["WORKER"], starts_on=DECEMBER, ends_on=DECEMBER,
                                     created_by=ids["ADMIN"], created_by_name="ADMIN"))
        db.commit()
    stale = client.post("/api/deductions", data=body, files=files)
    assert stale.status_code == 409, stale.text
    assert stale.json()["detail"]["code"] == "DEDUCTION_ENTRY_PREVIEW_CHANGED"
    with sessions() as db:
        assert db.query(DeductionRecord).count() == 0
    fresh = entry_preview(client, body)
    assert fresh["points"] == (7 if change == "pricing" else 0)
    body["effective_date_confirmation"] = fresh["confirmation"]
    result = client.post("/api/deductions", data=body, files=files)
    assert result.status_code == 200, result.text
    assert result.json()["record"]["points"] == (7 if change == "pricing" else 5)
    duplicate = client.post("/api/deductions", data=body, files=files)
    assert duplicate.status_code == 200 and duplicate.json()["duplicate"] is True


def test_correction_preview_exposes_source_revision_changes(workflow):
    client, *_ = workflow
    login(client, "FORMALGSM")
    record = create(workflow, "WARNING_1")
    url = f'/api/deductions/{record["id"]}/effective-date'
    opened = client.get(url).json()
    old_plan = correction(client, url, "2036-11-29")
    assert old_plan["revision"] == opened["revision"]
    login(client, "ADMIN")
    assert save(client, url, correction(client, url)).status_code == 200
    login(client, "FORMALGSM")
    assert save(client, url, old_plan).status_code == 409
    fresh = correction(client, url, "2036-11-29")
    assert fresh["current_effective_on"] == NOVEMBER and fresh["revision"] != opened["revision"]


def test_transferred_pending_deduction_respects_score_circle_close(workflow, monkeypatch):
    client, sessions, ids, _, _, original_circle, files = workflow
    login(client, "FORMALGSM")
    record = create(workflow, "WARNING_1", material=False)
    base_url = f'/api/deductions/{record["id"]}'
    with sessions() as db:
        new_circle = db.query(Attraction.id).filter_by(name="热力追踪").scalar()
        assert new_circle != original_circle
        db.get(Employee, ids["WORKER"]).attraction_id = new_circle
        db.commit()
    url = base_url + "/effective-date"
    assert save(client, url, correction(client, url)).status_code == 200

    class CompletedMonthClock(date):
        @classmethod
        def today(cls):
            return cls(2036, 12, 4)

    monkeypatch.setattr(month_closure, "date", CompletedMonthClock)
    login(client, "ADMIN")
    payload = {"attraction_id": new_circle, "reason": "隔离测试月结"}
    closed = client.post("/api/month-closes/2036-11/close", json=payload)
    assert closed.status_code == 409, closed.text
    assert any(item["code"] == "deduction_material" and item["count"] == 1 for item in closed.json()["detail"]["items"])

    with sessions() as db:
        # Represent a legacy month that was closed before this guard existed.
        db.add(MonthClosure(closure_month="2036-11", attraction_id=new_circle, status="closed", closed_by=ids["ADMIN"]))
        db.commit()
    login(client, "FORMALGSM")
    upload = client.post(base_url + "/material", files=files)
    assert upload.status_code == 423 and upload.json()["detail"]["attraction_id"] == new_circle, upload.text
    with sessions() as db:
        assert db.query(DeductionMaterialJob).count() == 0
        closure = db.query(MonthClosure).one()
        closure.status = "open"
        db.commit()
    assert client.post(base_url + "/material", files=files).status_code == 200
    with sessions() as db:
        db.query(MonthClosure).one().status = "closed"
        db.commit()
    monkeypatch.setattr(deduction_materials, "SessionLocal", sessions)
    assert deduction_materials.process_next_deduction_material_job()
    with sessions() as db:
        stored = db.get(DeductionRecord, record["id"])
        assert stored.status == "material_failed" and "已月结" in stored.material_error
        assert db.query(DeductionMaterialJob).one().error_code == "month_closed"
    login(client, "ADMIN")
    assert score_in(client, ids["WORKER"], "2036-11") == 0


@pytest.mark.parametrize("locked", ["2036-11", "2036-12"])
@pytest.mark.parametrize("operator", ["FORMALGSM", "ADMIN"])
def test_month_close_blocks_preview_and_commit_after_preview(workflow, locked, operator):
    client, sessions, ids, _, _, circle, _ = workflow
    login(client, "FORMALGSM")
    record = create(workflow, "WARNING_1")
    url = f'/api/deductions/{record["id"]}/effective-date'
    login(client, operator)
    plan = correction(client, url)
    with sessions() as db:
        db.add(MonthClosure(closure_month=locked, attraction_id=circle, status="closed", closed_by=ids["ADMIN"]))
        db.commit()
    for response in (client.get(url, params={"effective_on": NOVEMBER}), save(client, url, plan)):
        assert response.status_code == 423, response.text
        assert response.json()["detail"]["month"] == locked
    if operator == "ADMIN":
        rows = client.get("/api/declaration-statistics", params={"month": "2036-12"}).json()["records"]
    else:
        rows = client.get("/api/my-entries", params={"record_type": "deduction"}).json()["items"]
    assert rows[0]["effective_date_correction"]["locked"] == (locked == "2036-12")
    with sessions() as db:
        assert db.get(DeductionRecord, record["id"]).occurred_on == DECEMBER
        assert db.query(AuditLog).filter_by(action=DATE_CORRECTION_ACTION).count() == 0
    login(client, "SUPERVISOR")
    body, files = entry(workflow, "STATEMENT", "2036-12-01" if locked == "2036-12" else NOVEMBER)
    response = client.post("/api/deductions", data=body, files=files)
    assert response.status_code == 423, response.text


def test_pending_material_and_audit_rollback(workflow, monkeypatch):
    client, sessions, *_ = workflow
    login(client, "FORMALGSM")
    record = create(workflow, "WARNING_2", material=False)
    url = f'/api/deductions/{record["id"]}/effective-date'
    plan = correction(client, url)
    assert plan["old_points"] == plan["new_points"] == 0

    def rejected_audit(*args, **kwargs):
        raise RuntimeError("synthetic audit error")

    monkeypatch.setattr(deductions, "write_audit", rejected_audit)
    with pytest.raises(RuntimeError, match="synthetic audit error"):
        save(client, url, plan)
    with sessions() as db:
        assert db.get(DeductionRecord, record["id"]).occurred_on == DECEMBER
    monkeypatch.setattr(deductions, "write_audit", write_audit)
    assert save(client, url, plan).status_code == 200
    _, files = entry(workflow, "WARNING_2")
    monkeypatch.setattr(deduction_materials, "SessionLocal", sessions)
    assert client.post(f'/api/deductions/{record["id"]}/material', files=files).status_code == 200
    processing_date = "2036-11-29"
    assert save(client, url, correction(client, url, processing_date)).status_code == 200
    assert deduction_materials.process_next_deduction_material_job()
    with sessions() as db:
        saved = db.get(DeductionRecord, record["id"])
        assert (saved.status, saved.incident_on, saved.occurred_on, saved.deduction_month) == ("active", INCIDENT, processing_date, "2036-11")
