"""Exercise STA and the dashboard through the isolated ranking fixture."""
from datetime import datetime
from io import BytesIO

from openpyxl import load_workbook

from test_issuer_rankings import fixture, login

from app.database.connection import SessionLocal
from app.score_queries import employee_month_scores
from app.v2_models import EmployeeLOAPeriod, EmployeeSTAPeriod, MonthClosure, RecognitionRecord, UserAccount


def test_sta_cross_month_overlap_and_recognition_rates(fixture):
    client, sample = fixture
    employee = sample["people"]["own_cm"]
    disabled = sample["people"]["ta"]
    circle = sample["circles"][0]
    with SessionLocal() as db:
        account = UserAccount(employee_id=disabled, login_account="disabled-rates-fixture", password_hash="fixture",
                              enabled=False, disabled_at=datetime(2026, 10, 20))
        db.add(account)
        award = db.get(RecognitionRecord, sample["records"]["lead_home"])
        award.recognition_date, award.recognition_month = "2026-10-10", "2026-10"
        db.commit()

    def overview(month):
        response = client.get("/api/statistics", params={"month": month, "keyword": "no matching employee", "title": "SUPERVISOR"})
        assert response.status_code == 200, response.text
        groups = {row["name"]:row for row in response.json()["recognition_rates"]}
        assert list(groups) == ["主管", "热力追踪", "矮人迷宫", "小熊罐子"]
        return groups["热力追踪"]

    before_sep, before_oct, before_nov = [overview(f"2026-{n}") for n in ("09", "10", "11")]
    assert before_oct["recognition_count"] == 1
    assert before_oct["employee_count"] == before_sep["employee_count"] - 1
    assert before_nov["employee_count"] == before_oct["employee_count"]
    sta = {"employee_id": employee, "starts_on":"2026-10-31", "ends_on":"2026-11-02", "period_type":"STA"}
    assert client.post("/api/sta-periods", json=sta).status_code == 403
    assert client.get("/api/employee-targets", params={"usage":"sta","keyword":"签卡测试"}).status_code == 403
    login(client, "TAGSMTEST01")
    assert overview("2026-10") == before_oct
    login(client, "HR-HEAT")
    assert "recognition_rates" not in client.get("/api/statistics", params={"month":"2026-10"}).json()
    assert client.post("/api/sta-periods", json={**sta,"employee_id":sample["people"]["cm"]}).status_code == 403
    loa = client.post("/api/loa-periods", json={**sta, "starts_on":"2026-11-01", "period_type":"LOA"})
    assert loa.status_code == 200, loa.text
    period = client.post("/api/sta-periods", json=sta)
    assert period.status_code == 200, period.text
    assert period.json()["excluded_months"] == ["2026-10","2026-11"]
    assert client.post("/api/sta-periods", json=sta).status_code == 409
    assert [row["period_type"] for row in client.get("/api/sta-periods").json()["items"]] == ["STA"]
    assert [row["period_type"] for row in client.get("/api/loa-periods").json()["items"]] == ["LOA"]
    login(client)
    for month, before in (("2026-10",before_oct),("2026-11",before_nov)):
        group = overview(month)
        assert group["employee_count"] == before["employee_count"] - 1
        assert group["recognition_count"] == before["recognition_count"]
        with SessionLocal() as db:
            score = employee_month_scores(db, month, [employee])[0]
            assert score["loa_excluded"] and score["total_score"] == 0
    assert overview("2026-09") == before_sep
    response = client.get("/api/statistics/export", params={"month": "2026-11"})
    assert response.status_code == 200, response.text
    book = load_workbook(BytesIO(response.content), read_only=True)
    sheet = list(book["LOA与STA明细"].values)
    assert sheet[0][-1] == "登记类型"
    assert {row[-1] for row in sheet[1:] if row[0] == sample["numbers"]["own_cm"]} == {"LOA", "STA"}
    book.close()
    with SessionLocal() as db:
        db.add(MonthClosure(closure_month="2026-10", attraction_id=circle, status="closed", closed_by=sample["people"]["gsm"]))
        db.commit()
    url = f'/api/sta-periods/{period.json()["record"]["id"]}'
    assert client.request("DELETE", url, json={"reason":"隔离测试"}).status_code == 403
    login(client,"HR-HEAT")
    assert client.request("DELETE", url, json={"reason":"隔离测试"}).status_code == 423
    with SessionLocal() as db:
        db.query(MonthClosure).filter_by(closure_month="2026-10",attraction_id=circle).one().status = "open"
        db.commit()
    assert client.request("DELETE", url, json={"reason":"隔离测试"}).status_code == 200
    login(client)
    assert overview("2026-10") == before_oct
    assert overview("2026-11")["employee_count"] == before_nov["employee_count"] - 1


def test_sta_stale_create_cannot_end_another_window_record(fixture):
    client, sample = fixture
    login(client, "HR-HEAT")
    employee_id = sample["people"]["lead"]
    payload = {"employee_id":employee_id, "starts_on":"2026-09-10"}
    created = client.post("/api/sta-periods", json=payload)
    assert created.status_code == 200, created.text
    period_id = created.json()["record"]["id"]
    stale = client.post("/api/sta-periods", json={**payload,"starts_on":"2026-10-10","ends_on":"2026-10-11"})
    assert stale.status_code == 409 and "刷新" in stale.json()["detail"]
    with SessionLocal() as db:
        row = db.get(EmployeeSTAPeriod, period_id)
        assert row.starts_on == "2026-09-10" and row.ends_on is None
        assert db.query(EmployeeLOAPeriod).filter_by(employee_id=employee_id).count() == 0
    url = f"/api/sta-periods/{period_id}/end"
    assert client.post(url, json={"ends_on":"2026-09-30"}).status_code == 200
    repeated = client.post(url, json={"ends_on":"2026-10-11"})
    assert repeated.status_code == 409 and "刷新" in repeated.json()["detail"]
    with SessionLocal() as db:
        assert db.get(EmployeeSTAPeriod, period_id).ends_on == "2026-09-30"
