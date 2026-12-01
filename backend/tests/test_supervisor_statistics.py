from __future__ import annotations

import os
import tempfile
import json
from calendar import monthrange
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from io import BytesIO
from pathlib import Path


TEST_DATA_DIR = Path(tempfile.mkdtemp(prefix="recognition-supervisor-statistics-"))
os.environ["RECOGNITION_V2_DATA_DIR"] = str(TEST_DATA_DIR)
os.environ["RECOGNITION_ENABLE_TEST_ACCOUNTS"] = "1"
os.environ["RECOGNITION_TEST_DEFAULT_PASSWORD"] = "1234"
os.environ["RECOGNITION_TEST_ADMIN_PASSWORD"] = "HR123"

from fastapi.testclient import TestClient  # noqa: E402
from openpyxl import load_workbook

from app.main import app  # noqa: E402
from app.database.connection import SessionLocal
from app.hr_monthly_report import report_data
from app.v2_models import Employee, EmployeeLOAPeriod, EmployeeRoleAssignment, GroupMembership, MonthClosure, RecognitionRecord, RecognitionType, UserAccount  # noqa: E402
from app.role_constants import SUPERVISOR_SCORING_START_MONTH
from app.services.identity import acting_duty_summary
from app.services.monthly_ranks import sealed_self_score


def login(client: TestClient, account: str) -> None:
    client.post("/api/logout")
    response = client.post("/api/login", json={"employee_no": account, "password": "1234"})
    assert response.status_code == 200, response.text


def test_supervisor_attendance_starts_with_the_supervisor_scoring_month() -> None:
    month = date.today().strftime("%Y-%m")
    assert month >= SUPERVISOR_SCORING_START_MONTH
    with TestClient(app) as client:
        login(client, "SUPTEST01")
        current = client.get("/api/dashboard", params={"month": month}).json()
        assert current["attendance_score"] == 12.0
        earlier = client.get("/api/dashboard", params={"month": "2026-09"}).json()
        assert earlier["attendance_score"] == 0


def test_statistics_split_frontline_and_supervisor_pages() -> None:
    month = date.today().strftime("%Y-%m")
    with TestClient(app) as client:
        login(client, "GSMTEST01")
        frontline = client.get("/api/statistics", params={"month": month}).json()
        frontline_nos = {node.get("employee_no") for node in frontline["hierarchy"] if node.get("node_type") == "employee"}
        assert {"CMTEST01", "TATEST01"}.issubset(frontline_nos)
        assert not {"SUPTEST01", "TAGSMTEST01"} & frontline_nos
        assert frontline["summary"]["employee_count"] == len(frontline_nos)

        supervisors = client.get("/api/statistics", params={"month": month, "title": "SUPERVISOR"}).json()
        supervisor_nodes = [node for node in supervisors["hierarchy"] if node.get("node_type") == "employee"]
        assert {node["employee_no"] for node in supervisor_nodes} == {"SUPTEST01", "TAGSMTEST01"}
        assert any(node["role_name"] == "主管 · 代理TA GSM" for node in supervisor_nodes)
        trend = client.get("/api/statistics/trend", params={"month": month, "title": "SUPERVISOR", "months": 2})
        assert trend.status_code == 200, trend.text


def test_statistics_export_preview_matches_filters_and_requires_export_permission() -> None:
    month = date.today().strftime("%Y-%m")
    with TestClient(app) as client:
        login(client, "SUPTEST01")
        assert client.get("/api/statistics/export-preview", params={"month": month}).status_code == 403
        login(client, "GSMTEST01")
        for scope, has_supervisor_sheets in (({}, True), ({"keyword": "CMTEST01"}, False),
                                             ({"title": "SUPERVISOR"}, False)):
            filters = {"month": month, **scope}
            stats = client.get("/api/statistics", params=filters)
            preview = client.get("/api/statistics/export-preview", params=filters)
            assert stats.status_code == preview.status_code == 200, preview.text
            data = stats.json()
            assert preview.json() == {
                "employee_count": data["summary"]["employee_count"],
                "loa_count": len(data["loa_rows"]),
                "archive_count": data["archive_count"],
                "has_supervisor_sheets": has_supervisor_sheets,
            }


def test_pr_ranking_has_a_supervisor_population() -> None:
    start = date.today().replace(day=1).isoformat()
    end = date.today().isoformat()
    with TestClient(app) as client:
        login(client, "GSMTEST01")
        supervisors = client.get("/api/pr-rankings", params={"start_date": start, "end_date": end, "population": "supervisor"}).json()
        assert supervisors["population"] == "supervisor"
        assert {row["employee_no"] for row in supervisors["rows"]} == {"SUPTEST01", "TAGSMTEST01"}
        frontline = client.get("/api/pr-rankings", params={"start_date": start, "end_date": end}).json()
        assert "TATEST01" in {row["employee_no"] for row in frontline["rows"]}
        assert not {"SUPTEST01", "TAGSMTEST01"} & {row["employee_no"] for row in frontline["rows"]}


def test_acting_duty_summary_counts_days_inside_the_month() -> None:
    today = date.today()
    month = today.strftime("%Y-%m")
    with TestClient(app):
        with SessionLocal() as db:
            ta = db.query(Employee).filter_by(employee_no="TATEST01").one()
            code, days = acting_duty_summary(db, ta.id, month)
    assert code == "TA_SUPERVISOR"
    assert days == monthrange(today.year, today.month)[1] - today.day + 1


def test_archived_suspension_month_excludes_totals_but_preserves_details_and_closed_months() -> None:
    current_start = date.today().replace(day=1)
    suspended_on = current_start - timedelta(days=3)
    prior_start = suspended_on.replace(day=1)
    earlier = (prior_start - timedelta(days=1)).strftime("%Y-%m")
    prior, current = prior_start.strftime("%Y-%m"), current_start.strftime("%Y-%m")
    starts_on = earlier + "-01"
    disabled_at = datetime.combine(suspended_on, time.min)
    keyword = "跨月样例"

    with TestClient(app) as client:
        with SessionLocal() as db:
            archived = db.query(Employee).filter_by(employee_no="CMTEST01").one()
            active = db.query(Employee).filter_by(employee_no="TRTEST01").one()
            hr = db.query(Employee).filter_by(employee_no="HR01").one()
            kind = db.query(RecognitionType).first()
            archived_id, active_id, circle_id = archived.id, active.id, archived.attraction_id
            for employee, label in ((archived, "跨月样例甲"), (active, "跨月样例乙")):
                employee.name, employee.hired_on = label, starts_on
                db.query(EmployeeRoleAssignment).filter_by(employee_id=employee.id).update({"starts_on": starts_on})
                db.query(GroupMembership).filter_by(employee_id=employee.id).update({"starts_on": starts_on})
            account = db.query(UserAccount).filter_by(employee_id=archived_id).one()
            account.enabled, account.disabled_at = False, disabled_at
            for employee, role, points in ((archived, "CM", 2), (active, "TR", 4)):
                db.add(RecognitionRecord(
                    employee_id=employee.id, employee_no=employee.employee_no, employee_name=employee.name,
                    employee_role_snapshot=role, employee_role_code_snapshot=role,
                    home_attraction_id=circle_id, home_attraction_name=employee.attraction.name, occurred_attraction_id=circle_id,
                    recognition_date=(prior_start + timedelta(days=2)).isoformat(), recognition_month=prior,
                    recognition_type_id=kind.id, recognition_type_name=kind.name, content="跨月样例签卡",
                    recognizer_employee_id=hr.id, recognizer_name=hr.name, recognizer_role_snapshot="最高管理员",
                    operator_employee_id=hr.id, operator_name=hr.name, operator_role_snapshot="最高管理员",
                    source="admin", fraction=Decimal(points), credited_fraction=Decimal(points), status="confirmed",
                ))
            db.commit()

        assert client.post("/api/login", json={"employee_no": "HR01", "password": "HR123"}).status_code == 200

        def stats(month):
            response = client.get("/api/statistics", params={"month": month, "keyword": keyword})
            assert response.status_code == 200, response.text
            return response.json()

        for month in (earlier, prior, current):
            assert stats(month)["summary"]["employee_count"] == 2
        restored = client.put(f"/api/hr/employees/{archived_id}", json={"account_enabled": True})
        assert restored.status_code == 200, restored.text
        assert stats(prior)["summary"]["employee_count"] == 2
        with SessionLocal() as db:
            hr = db.query(Employee).filter_by(employee_no="HR01").one()
            account = db.query(UserAccount).filter_by(employee_id=archived_id).one()
            assert account.disabled_at is None
            account.enabled, account.disabled_at = False, disabled_at
            db.add(MonthClosure(closure_month=prior, attraction_id=circle_id, status="closed",
                                closed_by=hr.id, closed_by_name=hr.name, close_reason="原有月结",
                                closed_at=datetime.now() - timedelta(seconds=1)))
            db.commit()

        before = stats(prior)
        trend_params = {"month": current, "attraction_id": circle_id, "months": 2}
        trend_before = client.get("/api/statistics/trend", params=trend_params).json()["overall"]
        delete = client.request("DELETE", f"/api/hr/employees/{archived_id}/account", json={"reason": "跨月样例归档"})
        assert delete.status_code == 200, delete.text
        assert stats(prior)["summary"] == before["summary"]
        assert stats(earlier)["summary"]["employee_count"] == 2
        assert stats(current)["summary"]["employee_count"] == 1
        assert all(node.get("employee_id") != archived_id for node in stats(current)["hierarchy"])

        opened = client.post(f"/api/month-closes/{prior}/reopen", json={"attraction_id": circle_id, "reason": "修正停用名单"})
        assert opened.status_code == 200, opened.text
        payload = stats(prior)
        assert payload["archive_count"] == 1
        gray = next(node for node in payload["hierarchy"] if node.get("employee_id") == archived_id)
        assert gray["archive_disabled_on"] == suspended_on.isoformat()
        assert gray["recognition_score"] == 2
        group = next(node for node in payload["hierarchy"] if node["node_type"] == "supervisor")
        assert group["employee_ids"] == [active_id]
        assert group["member_count"] == 1 and group["total_score"] == group["average_score"]
        assert payload["summary"]["recognition_score"] == 4
        trend_after = client.get("/api/statistics/trend", params=trend_params).json()["overall"]
        assert [row["employee_count"] for row in trend_after] == [row["employee_count"] - 1 for row in trend_before]
        with SessionLocal() as db:
            report = report_data(db, prior, circle_id, with_trend=False)
            for summary in (report["summary"], report["circles"][0]):
                assert (summary["recognition_count"], summary["scoring_recognition_count"]) == (2, 1)
                assert summary["recognition_rate"] == round(100 / summary["employee_count"], 2)

        # An old archive can recover the suspension date from the deletion audit.
        with SessionLocal() as db:
            archived = db.get(Employee, archived_id)
            history = json.loads(archived.employment_history)
            assert history[-1].pop("disabled_at") == disabled_at.isoformat()
            archived.employment_history = json.dumps(history)
            db.commit()

        filters = {"month": prior, "keyword": keyword}
        preview = client.get("/api/statistics/export-preview", params=filters).json()
        assert (preview["employee_count"], preview["archive_count"]) == (1, 1)
        export = client.get("/api/statistics/export", params=filters)
        assert export.status_code == 200, export.text
        wb = load_workbook(BytesIO(export.content))
        try:
            detail = next(row for row in wb["月度综合分明细"] if row[0].value == "CMTEST01")
            assert detail[0].fill.fgColor.rgb.endswith("E5E7EB")
            assert "停用后已删除，不计分" in detail[8].value
            assert detail[4].value == 2
            tree = wb["层级绩效明细"]
            old_card = next(row for row in tree if row[12].value == str(archived_id) and row[13].value == "明细" and row[14].value == "加分")
            assert old_card[5].value == 2 and all(cell.value is None for cell in old_card[9:12])
            assert any(row[11].value == "跨月样例签卡" for row in wb["签卡明细"])
        finally:
            wb.close()

        with SessionLocal() as db:
            hr = db.query(Employee).filter_by(employee_no="HR01").one()
            loa = EmployeeLOAPeriod(employee_id=active_id, starts_on=prior_start.isoformat(),
                                    ends_on=(current_start - timedelta(days=1)).isoformat(),
                                    status="ended", created_by=hr.id, created_by_name=hr.name)
            db.add(loa)
            db.commit()
            loa_id = loa.id
        try:
            preview = client.get("/api/statistics/export-preview", params=filters).json()
            assert (preview["employee_count"], preview["loa_count"], preview["archive_count"]) == (0, 1, 1)
            export = client.get("/api/statistics/export", params=filters)
            assert export.status_code == 200, export.text
            wb = load_workbook(BytesIO(export.content))
            try:
                totals = {row[0]: row[1] for row in wb["导出说明"].values if row[0] in {"加分合计", "扣分合计"}}
                assert totals == {"加分合计": 0, "扣分合计": 0}
                assert wb["签卡明细"].max_row == 3
            finally:
                wb.close()
        finally:
            with SessionLocal() as db:
                db.delete(db.get(EmployeeLOAPeriod, loa_id))
                db.commit()

        closed = client.post(f"/api/month-closes/{prior}/close", json={"attraction_id": circle_id, "reason": "修正后重新月结"})
        assert closed.status_code == 200, closed.text
        assert stats(prior)["archive_count"] == 1
        circle_preview = client.get("/api/statistics/export-preview", params={"month": prior, "attraction_id": circle_id}).json()
        with SessionLocal() as db:
            archived_rank = sealed_self_score(db, prior, archived_id)
            assert (archived_rank.status, archived_rank.recognition_score, archived_rank.tier) == ("archived", 2, None)
            active_rank = sealed_self_score(db, prior, active_id)
            assert active_rank.cohort_size == circle_preview["employee_count"]
