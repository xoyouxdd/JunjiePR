from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import date
from io import BytesIO
from PIL import Image
import os
from pathlib import Path
import tempfile
from threading import Barrier, Lock

from fastapi.testclient import TestClient
from sqlalchemy import event


TEST_DATA_DIR = Path(tempfile.mkdtemp(prefix="recognition-concurrency-test-"))
os.environ["RECOGNITION_V2_DATA_DIR"] = str(TEST_DATA_DIR)
os.environ["RECOGNITION_ENABLE_TEST_ACCOUNTS"] = "1"
os.environ["RECOGNITION_TEST_DEFAULT_PASSWORD"] = "1234"
os.environ["RECOGNITION_TEST_ADMIN_PASSWORD"] = "HR123"

from app.main import app  # noqa: E402
from app.database.connection import SessionLocal, engine
from app.v2_crypto import hash_password  # noqa: E402
from app.v2_models import AttendanceMonthlyScore, Employee, RecognitionRecord, UserAccount  # noqa: E402


def login(client: TestClient, account: str) -> None:
    response = client.post("/api/login", json={"employee_no": account, "password": "1234"})
    assert response.status_code == 200, response.text


def activate_circle_hr() -> None:
    with SessionLocal() as db:
        employee = db.query(Employee).filter_by(employee_no="HR-HEAT").one()
        account = db.query(UserAccount).filter_by(employee_id=employee.id).one()
        account.password_hash = hash_password("1234")
        account.enabled = True
        account.must_change_password = False
        db.commit()


def concurrent_calls(count: int, callback):
    barrier = Barrier(count)

    def run_one(_index: int):
        barrier.wait(timeout=10)
        return callback()

    with ThreadPoolExecutor(max_workers=count) as executor:
        return list(executor.map(run_one, range(count)))


def recognition_form(client: TestClient) -> dict:
    options = client.get("/api/options").json()
    target = client.get("/api/employee-targets", params={"usage": "recognition", "keyword": "CMTEST01"}).json()["items"][0]
    me = client.get("/api/me").json()
    return {
        "recognition_date": date.today().isoformat(),
        "occurred_attraction_id": str(next(row["id"] for row in options["recognition_venues"] if row["name"] == "热力追踪")),
        "recognition_type_id": str(next(row["id"] for row in options["recognition_types"] if row["code"] == "SAFETY")),
        "recognizer_employee_id": str(me["id"]),
        "content": "并发冒烟测试",
        "employee_id": str(target["id"]),
        "idempotency_key": "concurrency-recognition-001",
    }


def png_bytes() -> bytes:
    stream = BytesIO()
    Image.new("RGB", (4, 4), "white").save(stream, format="PNG")
    return stream.getvalue()


def create_pending_self_recognition() -> int:
    with TestClient(app) as client:
        login(client, "CMTEST01")
        options = client.get("/api/options").json()
        heat_id = next(row["id"] for row in options["employee_circles"] if row["name"] == "热力追踪")
        recognizers = client.get("/api/recognizers", params={"attraction_id": heat_id, "recognition_date": date.today().isoformat()}).json()
        recognizer_id = next(row["id"] for row in recognizers if row["employee_no"] == "TATEST01")
        data = {
            "recognition_date": date.today().isoformat(),
            "occurred_attraction_id": str(next(row["id"] for row in options["recognition_venues"] if row["name"] == "热力追踪")),
            "recognition_type_id": str(next(row["id"] for row in options["recognition_types"] if row["code"] == "SAFETY")),
            "recognizer_employee_id": str(recognizer_id),
            "content": "并发复核测试",
            "idempotency_key": "concurrency-review-source-001",
        }
        files = {"image": ("review.png", png_bytes(), "image/png")}
        response = client.post("/api/recognitions", data=data, files=files)
        # The preceding idempotency test can leave a matching manager entry.
        if response.status_code == 409:
            detail = response.json()["detail"]
            assert detail["code"] == "SAME_DAY_RECOGNITION_DUPLICATE"
            data.update(same_day_duplicate_confirmed="true", same_day_duplicate_token=detail["same_day_duplicate_token"])
            response = client.post("/api/recognitions", data=data, files=files)
        assert response.status_code == 200, response.text
        assert response.json()["record"]["status"] == "pending"
        return response.json()["record"]["id"]


def test_concurrent_dashboard_requests_share_the_first_attendance_row() -> None:
    month = "2026-01"
    barrier = Barrier(2)
    guard = Lock()
    reads = 0

    def align_initial_queries(_connection, _cursor, statement, parameters, *_):
        nonlocal reads
        if ("FROM attendance_monthly_scores" not in statement
                or "WHERE attendance_monthly_scores.employee_id = ?" not in statement
                or month not in parameters):
            return
        with guard:
            reads += 1
            should_wait = reads <= 2
        if should_wait:
            barrier.wait(timeout=10)

    with TestClient(app) as client:
        login(client, "CMTEST01")
        employee_id = client.get("/api/me").json()["id"]
        with SessionLocal() as db:
            assert db.query(AttendanceMonthlyScore).filter_by(employee_id=employee_id, attendance_month=month).count() == 0
        event.listen(engine, "after_cursor_execute", align_initial_queries)
        try:
            responses = concurrent_calls(2, lambda: client.get("/api/dashboard", params={"month": month}))
        finally:
            event.remove(engine, "after_cursor_execute", align_initial_queries)

    assert reads >= 2
    assert [response.status_code for response in responses] == [200, 200]
    assert responses[0].json() == responses[1].json()
    with SessionLocal() as db:
        assert db.query(AttendanceMonthlyScore).filter_by(employee_id=employee_id, attendance_month=month).count() == 1


def test_concurrent_recognition_submission_is_idempotent() -> None:
    with TestClient(app) as seed:
        login(seed, "TATEST01")
        payload = recognition_form(seed)

    def submit():
        with TestClient(app) as client:
            login(client, "TATEST01")
            return client.post("/api/recognitions", data=payload)

    responses = concurrent_calls(2, submit)
    assert all(response.status_code == 200 for response in responses), [response.text for response in responses]
    assert len({response.json()["record"]["id"] for response in responses}) == 1
    with SessionLocal() as db:
        assert db.query(RecognitionRecord).filter_by(content="并发冒烟测试").count() == 1


def test_concurrent_review_and_month_close_are_conflict_safe(monkeypatch) -> None:
    class Clock(date):
        @classmethod
        def today(cls):
            return cls(2100, 1, 10)
    monkeypatch.setattr("app.month_closure.date", Clock)
    with TestClient(app) as seed:
        login(seed, "TATEST01")
        circles = seed.get("/api/options").json()["employee_circles"]
        heat_id = next(row["id"] for row in circles if row["name"] == "热力追踪")
    recognition_id = create_pending_self_recognition()
    activate_circle_hr()

    def review():
        with TestClient(app) as client:
            login(client, "TATEST01")
            return client.post(f"/api/reviews/{recognition_id}", json={"action": "confirm"})

    review_responses = concurrent_calls(2, review)
    assert sorted(response.status_code for response in review_responses) == [200, 409]

    def close_month():
        with TestClient(app) as client:
            login(client, "HR-HEAT")
            return client.post("/api/month-closes/2099-12/close", json={"attraction_id": heat_id, "reason": "并发月结冒烟"})

    close_responses = concurrent_calls(2, close_month)
    assert sorted(response.status_code for response in close_responses) == [200, 409]
