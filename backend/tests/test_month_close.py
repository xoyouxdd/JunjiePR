from __future__ import annotations

import os
from datetime import date
from io import BytesIO
from pathlib import Path
import tempfile

from fastapi.testclient import TestClient
from PIL import Image
import pytest


TEST_DATA_DIR = Path(tempfile.mkdtemp(prefix="recognition-month-close-test-"))
os.environ["RECOGNITION_V2_DATA_DIR"] = str(TEST_DATA_DIR)
os.environ["RECOGNITION_ENABLE_TEST_ACCOUNTS"] = "1"
os.environ["RECOGNITION_TEST_DEFAULT_PASSWORD"] = "1234"
os.environ["RECOGNITION_TEST_ADMIN_PASSWORD"] = "HR123"

from app.main import app  # noqa: E402
from app.v2_crypto import hash_password  # noqa: E402
from app.v2_models import AuditLog, Employee, EmployeeRoleAssignment, MonthClosure, Role, UserAccount, UserSession  # noqa: E402
from app.database.reference_data import ROLE_PERMISSION_CODES
from app.database.connection import SessionLocal

# The old sick-leave flow remains regression-tested only with a test-only grant.
ROLE_PERMISSION_CODES["TA_SUPERVISOR"] = (*ROLE_PERMISSION_CODES["TA_SUPERVISOR"], "SICK_REGISTER")


@pytest.fixture(autouse=True)
def completed_fixture_months(monkeypatch):
    # Existing scenarios use distant months for isolation; keep the real gate enabled.
    class Clock(date):
        @classmethod
        def today(cls):
            return cls(2100, 1, 10)
    monkeypatch.setattr("app.month_closure.date", Clock)


def login(client: TestClient, account: str, password: str = "1234") -> None:
    response = client.post("/api/login", json={"employee_no": account, "password": password})
    assert response.status_code == 200, response.text


def restore_test_accounts() -> None:
    with SessionLocal() as db:
        for login_account, password in (
            ("CMTEST01", "1234"),
            ("TATEST01", "1234"),
            ("GSMTEST01", "1234"),
            ("TAGSMTEST01", "1234"),
            ("HR-HEAT", "1234"),
            ("HR-BEAR", "1234"),
            ("HR01", "HR123"),
        ):
            account = db.query(UserAccount).filter_by(login_account=login_account).one()
            account.password_hash = hash_password(password)
            account.enabled = True
            account.must_change_password = False
            account.failed_attempts = 0
            account.locked_until = None
            db.query(UserSession).filter_by(account_id=account.id).delete(synchronize_session=False)
        tagsm = db.query(Employee).filter_by(employee_no="TAGSMTEST01").one()
        tagsm_role = db.query(Role).filter_by(code="TA_GSM").one()
        assignment = db.query(EmployeeRoleAssignment).filter_by(employee_id=tagsm.id, status="active").one()
        assignment.role_id = tagsm_role.id
        db.commit()


def make_png() -> bytes:
    stream = BytesIO()
    Image.new("RGB", (4, 4), "white").save(stream, format="PNG")
    return stream.getvalue()


def make_pdf() -> bytes:
    stream = BytesIO()
    Image.new("RGB", (8, 8), "white").save(stream, format="PDF")
    return stream.getvalue()


@pytest.mark.parametrize("today,month,allowed,latest", [
    (date(2026, 1, 1), "2025-12", True, "2025-12"),
    (date(2026, 1, 1), "2024-08", True, "2025-12"),
    (date(2026, 1, 1), "2026-01", False, "2025-12"),
    (date(2026, 1, 1), "2026-02", False, "2025-12"),
    (date(2028, 3, 1), "2028-02", True, "2028-02"),
])
def test_completed_month_policy_calendar_boundaries(monkeypatch, today, month, allowed, latest):
    from app.month_closure import month_close_period_policy
    class Clock(date):
        @classmethod
        def today(cls):
            return today
    monkeypatch.setattr("app.month_closure.date", Clock)
    policy = month_close_period_policy(month)
    assert policy["latest_close_month"] == latest
    assert policy["close_period_allowed"] is allowed
    assert bool(policy["close_block_reason"]) is not allowed


def test_api_month_gate_matches_status_and_preserves_rejected_months(monkeypatch):
    class Clock(date):
        @classmethod
        def today(cls):
            return cls(2101, 1, 10)
    monkeypatch.setattr("app.month_closure.date", Clock)
    with TestClient(app) as client:
        restore_test_accounts()
        login(client, "HR01", "HR123")
        with SessionLocal() as db:
            before = (db.query(MonthClosure).count(), db.query(AuditLog).filter_by(entity_type="month_close").count())
        for month in ("2101-01", "2101-02", "2102-01"):
            status = client.get(f"/api/month-closes/{month}").json()
            assert status["can_close"] is False and status["close_period_allowed"] is False
            assert status["latest_close_month"] == "2100-12"
            rejected = client.post(f"/api/month-closes/{month}/close", json={"reason": "未结束月份不得封存"})
            assert rejected.status_code == 400
            assert rejected.json()["detail"]["code"] == "MONTH_CLOSE_PERIOD_NOT_ENDED"
        with SessionLocal() as db:
            assert (db.query(MonthClosure).count(), db.query(AuditLog).filter_by(entity_type="month_close").count()) == before
        for month in ("2100-12", "2098-12"):
            assert client.get(f"/api/month-closes/{month}").json()["can_close"] is True
            closed = client.post(f"/api/month-closes/{month}/close", json={"reason": "已完成月份补结"})
            assert closed.status_code == 200, closed.text
        class EarlierClock(date):
            @classmethod
            def today(cls):
                return cls(2100, 12, 10)
        monkeypatch.setattr("app.month_closure.date", EarlierClock)
        # A legacy premature seal must remain reopenable for correction.
        assert client.get('/api/month-closes/2100-12').json()['can_reopen'] is True
        assert client.post('/api/month-closes/2100-12/reopen', json={"reason": "复核补结"}).status_code == 200


def test_scoped_review_reminders_are_separate_from_month_close_blockers():
    from datetime import datetime
    from app.attendance_medals_models import MedalCircleRun
    from app.quarterly_efficiency_models import QuarterlyEfficiencyFile, QuarterlyEfficiencyMonth
    from app.v2_models import Attraction, CircleTransferRequest, HRMonthlyReportArchive, SickLeaveRecord

    month = "2095-05"
    with TestClient(app) as client:
        restore_test_accounts()
        login(client, "HR01", "HR123")
        with SessionLocal() as db:
            operator = db.query(Employee).filter_by(employee_no="GSMTEST01").one()
            ids = dict(db.query(Attraction.name, Attraction.id).filter_by(employee_circle=True))
            own, other = ids["热力追踪"], ids["小熊罐子"]
            db.add(QuarterlyEfficiencyMonth(quarter="2095-Q2", entry="frontline", month=month))
            db.add(QuarterlyEfficiencyFile(quarter="2095-Q2", entry="frontline", slot="heat",
                token="review-only", name="private-name.xlsx", rows_json="[]", decisions_json="{}",
                uploader_id=operator.id, uploader_name=operator.name, uploaded_at=datetime.now()))
            db.add(CircleTransferRequest(employee_id=operator.id, employee_name=operator.name, employee_no=operator.employee_no,
                source_attraction_id=own, source_attraction_name="热力追踪", target_attraction_id=other,
                target_attraction_name="小熊罐子", reason="前期申请", requested_by=operator.id,
                requested_by_name=operator.name, requested_at=datetime(2095, 4, 11)))
            for cid, source in [(own, "single_backup"), (other, "monthly_transaction_import")]:
                db.add(SickLeaveRecord(employee_id=operator.id, attraction_id_snapshot=cid, attendance_month=month,
                    leave_start_date=month+"-02", leave_end_date=month+"-02", leave_days=1, charged_days=1,
                    submitted_by=operator.id, submitted_by_name=operator.name, import_source=source))
            db.commit()

        def status(key=month, cid=own):
            response = client.get(f"/api/month-closes/{key}", params={"attraction_id": cid})
            assert response.status_code == 200, response.text
            return response.json()

        view = status()
        assert not any(item["count"] for item in view["checklist"])
        notes = {r["code"]:r["message"] for r in view["advisories"]}
        assert {"efficiency", "leave", "prior_transfer"} <= notes.keys()
        assert "单人备用" in notes["leave"] and "未见" in notes["leave"]
        assert "private-name" not in str(view)
        assert "efficiency" not in {r["code"] for r in status("2095-06")["advisories"]}
        with SessionLocal() as db:
            db.query(QuarterlyEfficiencyMonth).filter_by(quarter="2095-Q2").delete()
            db.commit()
        assert "efficiency" in {r["code"] for r in status("2095-06")["advisories"]}
        with SessionLocal() as db:
            db.add(QuarterlyEfficiencyMonth(quarter="2095-Q2", entry="frontline", month=month))
            db.commit()
        assert client.post(f"/api/month-closes/{month}/close",
            json={"attraction_id":own, "reason":"核对提醒不阻断"}).status_code == 200
        with SessionLocal() as db:
            db.add(MedalCircleRun(month=month, attraction_id=own, fingerprint="test", results="[]",
                                  confirmed_by="测试", confirmed_at=datetime.now()))
            db.add(HRMonthlyReportArchive(month=month, scope_key=str(own), version=1,
                                          payload="{}", archived_by=db.query(Employee.id).first()[0]))
            db.commit()
        assert status()["advisories"] == []
        assert client.post(f"/api/month-closes/{month}/reopen",
            json={"attraction_id":own, "reason":"更正核对"}).status_code == 200
        assert {"report","medals"} <= {r["code"] for r in status()["advisories"]}
        client.post("/api/logout")
        login(client, "HR-HEAT")
        assert "report" not in {r["code"] for r in status()["advisories"]}
        assert client.get(f"/api/month-closes/{month}", params={"attraction_id":other}).status_code == 403
        with SessionLocal() as db:
            db.query(CircleTransferRequest).filter_by(reason="前期申请").delete()
            db.commit()


def test_month_close_is_scoped_to_circle_hr_and_reopen_is_controlled() -> None:
    month = "2099-01"
    with TestClient(app) as client:
        restore_test_accounts()
        login(client, "HR-HEAT")
        circles = client.get("/api/options").json()["employee_circles"]
        heat_id = next(row["id"] for row in circles if row["name"] == "热力追踪")

        assert client.post(f"/api/month-closes/{month}/close", json={"attraction_id": heat_id, "reason": "月度核对完成"}).status_code == 200
        closed = client.get(f"/api/month-closes/{month}", params={"attraction_id": heat_id})
        assert closed.status_code == 200
        assert closed.json()["is_closed"] is True

        client.post("/api/logout")
        login(client, "TAGSMTEST01")
        assert client.post(f"/api/month-closes/{month}/close", json={"attraction_id": heat_id, "reason": "越权"}).status_code == 403
        assert client.post(f"/api/month-closes/{month}/reopen", json={"attraction_id": heat_id, "reason": "越权"}).status_code == 403

        client.post("/api/logout")
        login(client, "GSMTEST01")
        assert client.post(f"/api/month-closes/{month}/reopen", json={"attraction_id": heat_id, "reason": "GSM越权重开"}).status_code == 403

        client.post("/api/logout")
        login(client, "HR01", "HR123")
        dwarf_id = next(row["id"] for row in client.get("/api/options").json()["employee_circles"] if row["name"] == "矮人迷宫")
        assert client.post(f"/api/month-closes/{month}/reopen", json={"attraction_id": heat_id}).status_code == 400
        reopened = client.post(f"/api/month-closes/{month}/reopen", json={"attraction_id": heat_id, "reason": "景点圈HR复查后重开"})
        assert reopened.status_code == 200, reopened.text
        assert reopened.json()["is_closed"] is False

        global_month = "2099-03"
        global_close = client.post(f"/api/month-closes/{global_month}/close", json={"attraction_id": None, "reason": "全部景点圈月结"})
        assert global_close.status_code == 200, global_close.text
        assert client.get(f"/api/month-closes/{global_month}", params={"attraction_id": dwarf_id}).json()["effective_scope"] == "全部景点圈"
        assert client.post(f"/api/month-closes/{global_month}/close", json={"attraction_id": None, "reason": "重复关闭"}).status_code == 409
        assert client.post(f"/api/month-closes/{global_month}/reopen", json={"attraction_id": None, "reason": "全局复查重开"}).status_code == 200

    with SessionLocal() as db:
        actions = [row.action for row in db.query(AuditLog).filter(AuditLog.entity_type == "month_close").all()]
        assert "关闭月结" in actions
        assert "重新开启月结" in actions
        assert db.query(MonthClosure).filter(MonthClosure.closure_month == global_month, MonthClosure.attraction_id.is_(None)).count() == 1


def test_global_month_close_uses_checklist_and_blocks_pending_work() -> None:
    month = "2099-04"
    with TestClient(app) as client:
        restore_test_accounts()
        login(client, "CMTEST01")
        options = client.get("/api/options").json()
        venue_id = next(row["id"] for row in options["recognition_venues"] if row["name"] == "热力追踪")
        type_id = next(row["id"] for row in options["recognition_types"] if row["code"] == "SAFETY")
        heat_id = next(row["id"] for row in options["employee_circles"] if row["name"] == "热力追踪")
        recognizers = client.get("/api/recognizers", params={"attraction_id": heat_id, "recognition_date": f"{month}-10"}).json()
        recognizer_id = next(row["id"] for row in recognizers if row["employee_no"] == "TATEST01")
        pending = client.post(
            "/api/recognitions",
            data={
                "recognition_date": f"{month}-10",
                "occurred_attraction_id": str(venue_id),
                "recognition_type_id": str(type_id),
                "recognizer_employee_id": str(recognizer_id),
                "content": "全局月结待复核",
                "idempotency_key": "global-month-close-pending",
            },
            files={"image": ("recognition.png", make_png(), "image/png")},
        )
        assert pending.status_code == 200, pending.text
        pending_id = pending.json()["record"]["id"]

        client.post("/api/logout")
        login(client, "HR01", "HR123")
        preview = client.get(f"/api/month-closes/{month}")
        assert preview.status_code == 200, preview.text
        assert preview.json()["attraction_name"] == "全部景点圈"
        assert any(item["code"] == "recognition_review" and item["count"] for item in preview.json()["checklist"])
        details = client.get(f"/api/month-closes/{month}/blockers/recognition_review")
        assert details.status_code == 200, details.text
        pending_detail = next(row for row in details.json()["items"] if row["id"] == pending_id)
        assert pending_detail["employee_no"] == "CMTEST01" and pending_detail["responsible"]
        assert "image_url" not in pending_detail
        blocked = client.post(f"/api/month-closes/{month}/close", json={"attraction_id": None, "reason": "全局关闭"})
        assert blocked.status_code == 409, blocked.text
        assert blocked.json()["detail"]["code"] == "MONTH_CLOSE_CHECKLIST_INCOMPLETE"

        client.post("/api/logout")
        login(client, "TATEST01")
        assert client.post(f"/api/reviews/{pending_id}", json={"action": "confirm"}).status_code == 200
        client.post("/api/logout")
        login(client, "HR01", "HR123")
        closed = client.post(f"/api/month-closes/{month}/close", json={"attraction_id": None, "reason": "全局关闭"})
        assert closed.status_code == 200, closed.text


def test_pending_card_follows_transfer_and_checks_all_affected_circles():
    from app.month_closure import month_close_work_queries
    from app.v2_models import Attraction, EmployeeMonthOrganizationSnapshot, RecognitionRecord, RecognitionReview

    month = "2097-06"
    with TestClient(app) as client:
        restore_test_accounts()
        login(client, "CMTEST01")
        with SessionLocal() as db:
            employee = db.query(Employee).filter_by(employee_no="CMTEST01").one()
            target, live = employee.id, employee.attraction_id
            issuer = db.query(Employee).filter_by(employee_no="GSMTEST01").one().id
            original, frozen = [i for i, in db.query(Attraction.id).filter(
                Attraction.employee_circle.is_(True), Attraction.id != live).limit(2)]
        options = client.get("/api/options").json()
        form = {"recognition_date": month + "-12", "employee_id": target,
                "occurred_attraction_id": options["recognition_venues"][0]["id"],
                "recognition_type_id": next(t["id"] for t in options["recognition_types"] if t["code"] == "SAFETY"),
                "recognizer_employee_id": issuer, "content": "转圈前待复核", "idempotency_key": "cross-month-card"}
        response = client.post("/api/recognitions", data=form, files={"image": ("test.png", make_png(), "image/png")})
        assert response.status_code == 200, response.text
        card = response.json()["record"]["id"]
        with SessionLocal() as db:
            db.get(RecognitionRecord, card).home_attraction_id = original
            db.commit()
            for circle in (original, live, None):
                assert month_close_work_queries(db, month, circle)["recognition_review"].one().id == card
            assert month_close_work_queries(db, month, frozen)["recognition_review"].count() == 0
            db.add(EmployeeMonthOrganizationSnapshot(employee_id=target, score_month=month, attraction_id=frozen))
            db.commit()
            assert month_close_work_queries(db, month, frozen)["recognition_review"].one().id == card
        client.post("/api/logout")
        login(client, "TATEST01")
        for circle in (original, live, frozen):
            with SessionLocal() as db:
                db.add(MonthClosure(closure_month=month, attraction_id=circle, status="closed"))
                db.commit()
            blocked = client.post(f"/api/reviews/{card}", json={"action": "confirm"})
            assert blocked.status_code == 423, blocked.text
            assert blocked.json()["detail"]["attraction_id"] == circle
            with SessionLocal() as db:
                assert db.get(RecognitionRecord, card).status == "pending"
                assert db.query(RecognitionReview).filter_by(recognition_id=card).count() == 0
                db.query(MonthClosure).filter_by(closure_month=month, attraction_id=circle).one().status = "open"
                db.commit()
        assert client.post(f"/api/reviews/{card}", json={"action": "confirm"}).status_code == 200
        with SessionLocal() as db:
            db.query(MonthClosure).filter_by(closure_month=month, attraction_id=frozen).one().status = "closed"
            db.commit()
        assert client.post(f"/api/reviews/{card}", json={"action": "restore"}).status_code == 423
        client.post("/api/logout")
        login(client, "CMTEST01")
        assert client.delete(f"/api/recognitions/{card}").status_code == 423
        again = client.post("/api/recognitions", data={**form, "recognition_date": month + "-13",
            "idempotency_key": "cross-month-new"}, files={"image": ("test.png", make_png(), "image/png")})
        assert again.status_code == 423, again.text
        with SessionLocal() as db:
            assert db.query(RecognitionRecord).filter_by(recognition_month=month).one().status == "confirmed"


def test_closed_circle_blocks_record_mutations() -> None:
    month = "2099-02"
    with TestClient(app) as client:
        restore_test_accounts()
        login(client, "GSMTEST01")
        options = client.get("/api/options").json()
        circle_id = next(row["id"] for row in options["employee_circles"] if row["name"] == "热力追踪")
        venue_id = next(row["id"] for row in options["recognition_venues"] if row["name"] == "热力追踪")
        type_id = next(row["id"] for row in options["recognition_types"] if row["code"] == "SAFETY")
        deduction_type_id = next(row["id"] for row in options["deduction_types"] if row["code"] == "SAFETY")
        statement_id = next(row["id"] for row in options["deduction_levels"] if row["code"] == "STATEMENT")
        target_id = client.get("/api/employee-targets", params={"usage": "recognition", "keyword": "CMTEST01"}).json()["items"][0]["id"]
        gsm_id = client.get("/api/me").json()["id"]

        created = client.post(
            "/api/recognitions",
            data={
                "recognition_date": f"{month}-15",
                "occurred_attraction_id": venue_id,
                "recognition_type_id": type_id,
                "recognizer_employee_id": client.get("/api/me").json()["id"],
                "content": "月结前测试",
                "employee_id": target_id,
                "idempotency_key": "month-close-record-before",
            },
        )
        assert created.status_code == 200, created.text
        record_id = created.json()["record"]["id"]
        deduction = client.post(
            "/api/deductions",
            data={
                "employee_id": target_id,
                "deduction_type_id": deduction_type_id,
                "deduction_level_id": statement_id,
                "occurred_on": f"{month}-14",
                "description": "月结前扣分",
                "idempotency_key": "month-close-deduction-before",
            },
            files={"document": ("statement.pdf", make_pdf(), "application/pdf")},
        )
        assert deduction.status_code == 200, deduction.text
        deduction_id = deduction.json()["record"]["id"]

        client.post("/api/logout")
        login(client, "CMTEST01")
        pending = client.post(
            "/api/recognitions",
            data={
                "recognition_date": f"{month}-13",
                "occurred_attraction_id": venue_id,
                "recognition_type_id": type_id,
                "recognizer_employee_id": gsm_id,
                "content": "月结前待复核",
                "employee_id": target_id,
                "idempotency_key": "month-close-pending-before",
            },
            files={"image": ("recognition.png", make_png(), "image/png")},
        )
        assert pending.status_code == 200, pending.text
        pending_id = pending.json()["record"]["id"]

        client.post("/api/logout")
        login(client, "TATEST01")
        sick_leave = client.post(
            "/api/sick-leaves",
            data={
                "employee_id": target_id,
                "leave_start_date": f"{month}-12",
                "leave_end_date": f"{month}-12",
                "leave_days": "0.5",
                "idempotency_key": "month-close-sick-before",
            },
            files={"proof": ("proof.pdf", make_pdf(), "application/pdf")},
        )
        assert sick_leave.status_code == 200, sick_leave.text
        sick_leave_id = client.get("/api/sick-leaves", params={"month": month}).json()[0]["id"]

        client.post("/api/logout")
        login(client, "HR-HEAT")
        blocked_close = client.post(f"/api/month-closes/{month}/close", json={"attraction_id": circle_id, "reason": "冻结测试月份"})
        assert blocked_close.status_code == 409
        assert blocked_close.json()["detail"]["code"] == "MONTH_CLOSE_CHECKLIST_INCOMPLETE"
        client.post("/api/logout")
        login(client, "TATEST01")
        assert client.post(f"/api/reviews/{pending_id}", json={"action": "confirm"}).status_code == 200
        client.post("/api/logout")
        login(client, "HR-HEAT")
        assert client.post(f"/api/month-closes/{month}/close", json={"attraction_id": circle_id, "reason": "冻结测试月份"}).status_code == 200

        client.post("/api/logout")
        login(client, "GSMTEST01")
        blocked = client.post(
            "/api/recognitions",
            data={
                "recognition_date": f"{month}-16",
                "occurred_attraction_id": venue_id,
                "recognition_type_id": type_id,
                "recognizer_employee_id": client.get("/api/me").json()["id"],
                "content": "冻结后不得新增",
                "employee_id": target_id,
                "idempotency_key": "month-close-record-after",
            },
        )
        assert blocked.status_code == 423
        assert blocked.json()["detail"]["code"] == "MONTH_CLOSED"
        assert client.delete(f"/api/recognitions/{record_id}").status_code == 423
        blocked_deduction = client.post(
            "/api/deductions",
            data={
                "employee_id": target_id,
                "deduction_type_id": deduction_type_id,
                "deduction_level_id": statement_id,
                "occurred_on": f"{month}-18",
                "description": "冻结后不得扣分",
                "idempotency_key": "month-close-deduction-after",
            },
            files={"document": ("statement.pdf", make_pdf(), "application/pdf")},
        )
        assert blocked_deduction.status_code == 423
        assert client.post(f"/api/deductions/{deduction_id}/void", json={"reason": "冻结后不得作废"}).status_code == 423

        client.post("/api/logout")
        login(client, "TATEST01")
        blocked_sick = client.post(
            "/api/sick-leaves",
            data={
                "employee_id": target_id,
                "leave_start_date": f"{month}-19",
                "leave_end_date": f"{month}-19",
                "leave_days": "0.5",
                "idempotency_key": "month-close-sick-after",
            },
            files={"proof": ("proof.pdf", make_pdf(), "application/pdf")},
        )
        assert blocked_sick.status_code == 423
        assert client.post(f"/api/sick-leaves/{sick_leave_id}/void", json={"reason": "冻结后不得作废"}).status_code == 423
        assert client.post(f"/api/reviews/{pending_id}", json={"action": "confirm"}).status_code == 423


def test_group_keeps_its_fixed_name_when_the_supervisor_changes() -> None:
    with TestClient(app) as client:
        restore_test_accounts()
        with SessionLocal() as db:
            if not db.query(Employee).filter_by(employee_no="SUPTEST02").first():
                heat = db.query(Employee).filter_by(employee_no="SUPTEST01").one().attraction_id
                second = Employee(employee_no="SUPTEST02", name="测试主管乙", attraction_id=heat, is_active=True)
                db.add(second)
                db.flush()
                supervisor_role = db.query(Role).filter_by(code="SUPERVISOR").one()
                db.add(EmployeeRoleAssignment(employee_id=second.id, role_id=supervisor_role.id, starts_on=date.today().isoformat(), status="active"))
                db.commit()
        login(client, "HR-HEAT")
        circle = client.get("/api/hr/groups").json()["circles"][0]
        group = next(row for row in circle["groups"] if row["formal_leader"] and not row["acting_leader"])
        candidate = next(row for row in circle["supervisors"] if not row["group_id"])
        moved = client.post(
            f"/api/hr/groups/{group['id']}/leaders",
            json={"revision": group["revision"], "supervisor_id": candidate["id"], "acting_id": None, "reason": "测试固定组名"},
        )
        assert moved.status_code == 200, moved.text
        current = next(row for row in client.get("/api/hr/groups").json()["circles"][0]["groups"] if row["id"] == group["id"])
        # The group keeps its fixed name; only its 主管 changes.
        assert current["name"] == group["name"]
        assert current["formal_leader"]["id"] == candidate["id"]


def test_global_effective_scope_does_not_offer_circle_hr_an_impossible_reopen():
    month='2097-07'
    with TestClient(app) as client:
        restore_test_accounts();login(client,'HR01','HR123')
        heat=next(c['id'] for c in client.get('/api/options').json()['employee_circles'] if c['name']=='热力追踪')
        assert client.post(f'/api/month-closes/{month}/close',json={'reason':'全局封存测试'}).status_code==200
        admin=client.get(f'/api/month-closes/{month}',params={'attraction_id':heat}).json()
        assert admin['can_reopen'] and admin['reopen_target_attraction_id'] is None
        wrong=client.post(f'/api/month-closes/{month}/reopen',json={'attraction_id':heat,'reason':'错误单圈目标'})
        assert wrong.status_code==409 and wrong.json()['detail']['code']=='MONTH_CLOSE_SCOPE_MISMATCH'
        login(client,'HR-HEAT')
        hr=client.get(f'/api/month-closes/{month}',params={'attraction_id':heat}).json()
        assert hr['is_closed'] and not hr['can_reopen'] and '最高管理员' in hr['reopen_block_reason']
        assert client.post(f'/api/month-closes/{month}/reopen',json={'attraction_id':None,'reason':'不能越权全局'}).status_code in (400,403)
        with SessionLocal() as db:
            assert db.query(MonthClosure).filter_by(closure_month=month,attraction_id=None).one().status=='closed'
        login(client,'HR01','HR123')
        assert client.post(f'/api/month-closes/{month}/reopen',json={'attraction_id':admin['reopen_target_attraction_id'],'reason':'正确全局目标'}).status_code==200
        assert not client.get(f'/api/month-closes/{month}',params={'attraction_id':heat}).json()['is_closed']


def test_reopening_global_does_not_silently_open_independent_circle_closure():
    month='2097-08'
    with TestClient(app) as client:
        restore_test_accounts();login(client,'HR01','HR123')
        heat=next(c['id'] for c in client.get('/api/options').json()['employee_circles'] if c['name']=='热力追踪')
        assert client.post(f'/api/month-closes/{month}/close',json={'attraction_id':heat,'reason':'单圈封存'}).status_code==200
        assert client.post(f'/api/month-closes/{month}/close',json={'reason':'全局封存'}).status_code==200
        assert client.post(f'/api/month-closes/{month}/reopen',json={'reason':'仅开放全局层'}).status_code==200
        local=client.get(f'/api/month-closes/{month}',params={'attraction_id':heat}).json()
        assert local['is_closed'] and local['effective_scope']=='热力追踪' and local['reopen_target_attraction_id']==heat
        assert client.post(f'/api/month-closes/{month}/reopen',json={'attraction_id':heat,'reason':'再开放单圈'}).status_code==200
        assert not client.get(f'/api/month-closes/{month}',params={'attraction_id':heat}).json()['is_closed']


def test_loa_global_gate_message_and_registration_after_correct_reopen():
    month='2097-09'
    with TestClient(app) as client:
        restore_test_accounts();login(client,'HR01','HR123')
        bear=next(c['id'] for c in client.get('/api/options').json()['employee_circles'] if c['name']=='小熊罐子')
        created=client.post('/api/hr/employees',json={'employee_no':'9876100','name':'月结LOA合成员工','role_code':'CM','attraction_id':bear})
        assert created.status_code==200,created.text
        with SessionLocal() as db:eid=db.query(Employee).filter_by(employee_no='9876100').one().id
        assert client.post(f'/api/month-closes/{month}/close',json={'reason':'模拟截图中的全局月结'}).status_code==200
        body={'employee_id':eid,'starts_on':'2097-09-03','ends_on':'2097-09-05'}
        login(client,'HR-BEAR')
        blocked=client.post('/api/loa-periods',json=body)
        assert blocked.status_code==423,blocked.text
        detail=blocked.json()['detail'];assert '最高管理员' in detail['message'] and '全部景点圈' in detail['message']
        assert detail['attraction_id'] is None
        login(client,'HR01','HR123')
        view=client.get(f'/api/month-closes/{month}',params={'attraction_id':bear}).json()
        assert client.post(f'/api/month-closes/{month}/reopen',json={'attraction_id':view['reopen_target_attraction_id'],'reason':'更正LOA'}).status_code==200
        login(client,'HR-BEAR')
        saved=client.post('/api/loa-periods',json=body)
        assert saved.status_code==200,saved.text


@pytest.mark.parametrize("mode", ["resume", "revoked", "continuous", "clock_first", "late_lock", "late_attendance"])
def test_month_close_yields_to_rotation_before_commit(monkeypatch, mode):
    """A replay must not retain the writer, old authorization or partial snapshots."""
    from app.routers import governance
    from app.v2_models import (
        AttendanceMonthlyScore, EmployeeMonthOrganizationSnapshot, EmployeeMonthRankSnapshot,
    )

    month = {"resume": "2096-01", "revoked": "2096-02", "continuous": "2096-03", "clock_first": "2096-04",
             "late_lock": "2096-05", "late_attendance": "2096-06"}[mode]
    reason = f"轮岗优先月结回归 {month}"
    capture = governance.capture_month_organization_snapshots
    attempts = []
    handoffs = []
    late = []
    attendance = governance.prepare_rank_attendance
    prepared = []

    def during_attendance(db, month, attraction_id, checkpoint):
        attendance(db, month, attraction_id, checkpoint)
        prepared.append(month)
        checkpoint()

    def after_organization(*args):
        count = capture(*args)
        assert count > 0
        attempts.append(count)
        return count

    def pending():
        if mode == "late_attendance":
            # Stay busy even after the last rollback. A fourth attempt must
            # still be able to finish and commit exactly one set of snapshots.
            return len(prepared) >= 3 or len(attempts) > len(handoffs)
        if mode == "late_lock":
            return len(handoffs) == 2 or len(attempts) > len(handoffs)
        if mode == "clock_first":
            return len(handoffs) >= 2 and len(attempts) > len(handoffs)
        return len(attempts) > len(handoffs) and (mode == "continuous" or not handoffs)

    def wait_without_writer(**kwargs):
        if not attempts:
            return
        with SessionLocal() as other:
            governance.reserve_month_write(other)
            assert not other.query(MonthClosure).filter_by(closure_month=month).count()
            assert not other.query(AttendanceMonthlyScore).filter_by(attendance_month=month).count()
            assert not other.query(EmployeeMonthOrganizationSnapshot).filter_by(score_month=month).count()
            assert not other.query(EmployeeMonthRankSnapshot).filter_by(score_month=month).count()
            assert not other.query(AuditLog).filter_by(reason=reason).count()
            if mode == "revoked":
                account = other.query(UserAccount).filter_by(login_account="HR01").one()
                other.query(UserSession).filter_by(account_id=account.id).delete()
            other.commit()
        if mode in {"late_lock", "late_attendance"} and len(handoffs) == 2:
            assert not late and len(attempts) == 2
            assert len(prepared) == (3 if mode == "late_attendance" else 2)
            assert kwargs["last_attempt"]
            late.append(True)
            return
        handoffs.append(bool(kwargs.get("last_attempt")))

    monkeypatch.setattr(governance, "capture_month_organization_snapshots", after_organization)
    monkeypatch.setattr(governance, "prepare_rank_attendance", during_attendance)
    monkeypatch.setattr(governance, "rotation_action_pending", pending)
    monkeypatch.setattr(governance, "clock_write_pending",
                        lambda: mode == "clock_first" and len(attempts) > len(handoffs))
    monkeypatch.setattr(governance, "yield_before_background_write", wait_without_writer)
    with TestClient(app) as client:
        restore_test_accounts()
        login(client, "HR01", "HR123")
        response = client.post(f"/api/month-closes/{month}/close", json={"reason": reason})
        assert response.status_code == (401 if mode == "revoked" else 200), response.text
        assert len(handoffs) == {"continuous": 2, "clock_first": 4, "late_lock": 2, "late_attendance": 2}.get(mode, 1)
        assert sum(handoffs) == int(mode in {"continuous", "clock_first", "late_lock", "late_attendance"})
        assert bool(late) == (mode in {"late_lock", "late_attendance"})
        assert len(attempts) == len(handoffs) + int(mode != "revoked")
        assert len(set(attempts)) == 1
        with SessionLocal() as db:
            closed = int(mode != "revoked")
            assert db.query(MonthClosure).filter_by(closure_month=month).count() == closed
            assert db.query(AuditLog).filter_by(reason=reason).count() == closed
            assert db.query(EmployeeMonthOrganizationSnapshot).filter_by(score_month=month).count() == closed * attempts[0]
            assert bool(db.query(EmployeeMonthRankSnapshot).filter_by(score_month=month).count()) == bool(closed)


@pytest.mark.parametrize("stage", ["waiting", "reserved"])
def test_month_close_rechecks_session_after_clock_handoff(monkeypatch, stage):
    from app import activity_priority as priority
    from app.routers import governance

    month, reason = "2096-07", "时钟等待后重新验证"
    from app.rotation import service
    waits = []
    reserve = governance.reserve_month_write

    def lock_and_signal(db):
        reserve(db)
        if stage == "reserved" and not waits:
            priority.set_clock_retry(True)

    def revoke_during_handoff(predicate, timeout):
        assert not waits and not predicate()
        if stage == "reserved":
            assert timeout == .6
        else:
            assert 0 < timeout <= 4.
        waits.append(True)
        with SessionLocal() as other:
            reserve(other)
            assert not other.query(MonthClosure).filter_by(closure_month=month).count()
            account = other.query(UserAccount).filter_by(login_account="HR01").one()
            other.query(UserSession).filter_by(account_id=account.id).delete()
            other.commit()
        priority.set_clock_retry(False)
        return False

    with TestClient(app) as client:
        restore_test_accounts()
        login(client, "HR01", "HR123")
        # Own the retry signal for the test. The normal idle ticker could
        # otherwise clear it before the request reaches the chosen phase.
        monkeypatch.setattr(service, "set_clock_retry", lambda waiting: None)
        monkeypatch.setattr(priority, "_clock_retry", stage == "waiting")
        monkeypatch.setattr(governance, "reserve_month_write", lock_and_signal)
        if stage == "reserved":
            monkeypatch.setattr(priority._guard, "wait_for", revoke_during_handoff)
        else:
            monkeypatch.setattr(priority._guard, "wait", lambda timeout:
                                revoke_during_handoff(lambda: not priority._clock_retry, timeout))
        response = client.post(f"/api/month-closes/{month}/close", json={"reason": reason})
        assert waits == [True]
        assert response.status_code == 401, response.text
        with SessionLocal() as db:
            assert not db.query(MonthClosure).filter_by(closure_month=month).count()
            assert not db.query(AuditLog).filter_by(reason=reason).count()


def test_final_close_can_yield_a_clean_lock_once_after_two_confirmations(monkeypatch):
    from app.routers import governance

    month, reason = "2096-08", "两次确认后的最后一次让锁"
    phases = []
    original = governance._close_reserved_month

    def release(db):
        phases.append("release")
        assert phases.count("release") <= 3
        db.rollback()
        return True

    def calculate(*args, **kwargs):
        phases.append("calculate")
        if phases.count("calculate") <= 2:
            raise governance._YieldMonthWriter("action")
        return original(*args, **kwargs)

    monkeypatch.setattr(governance, "handoff_reserved_writer", release)
    monkeypatch.setattr(governance, "yield_before_background_write", lambda **kwargs: None)
    monkeypatch.setattr(governance, "_close_reserved_month", calculate)
    with TestClient(app) as client:
        restore_test_accounts()
        login(client, "HR01", "HR123")
        response = client.post(f"/api/month-closes/{month}/close", json={"reason": reason})
        assert response.status_code == 200, response.text
        assert phases == ["release", "calculate"] * 3
        with SessionLocal() as db:
            assert db.query(MonthClosure).filter_by(closure_month=month).count() == 1
            assert db.query(AuditLog).filter_by(reason=reason).count() == 1


def test_close_requeued_behind_bulk_writer_gives_one_extra_clean_handoff(monkeypatch):
    from app.routers import governance

    attempts = []
    month, reason = '2096-09', '后台二次排队检查'

    def give_way(db):
        assert not db.dirty and not db.new and not db.deleted
        attempts.append("clean")
        assert len(attempts) <= 2
        db.rollback()
        return True

    monkeypatch.setattr(governance, 'handoff_reserved_writer', give_way)
    monkeypatch.setattr(governance, 'queued_clock_retry', lambda started: True)
    monkeypatch.setattr(governance, 'yield_before_background_write', lambda **kwargs: None)
    with TestClient(app) as client:
        restore_test_accounts()
        login(client, "HR01", "HR123")
        response = client.post(f"/api/month-closes/{month}/close", json={"reason": reason})
        assert response.status_code == 200, response.text
        assert attempts == ["clean", "clean"]
        with SessionLocal() as db:
            assert db.query(MonthClosure).filter_by(closure_month=month).count() == 1
            assert db.query(AuditLog).filter_by(reason=reason).count() == 1
