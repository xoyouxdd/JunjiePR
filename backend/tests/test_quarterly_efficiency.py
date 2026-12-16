import os
import tempfile
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
from io import BytesIO
from threading import Barrier, Event
from zipfile import ZIP_STORED, ZipFile

import pytest
from fastapi.testclient import TestClient
from openpyxl import Workbook, load_workbook


os.environ["RECOGNITION_V2_DATA_DIR"] = tempfile.mkdtemp(prefix="quarterly-efficiency-")
os.environ["RECOGNITION_ENABLE_TEST_ACCOUNTS"] = "1"
os.environ["RECOGNITION_TEST_DEFAULT_PASSWORD"] = "1234"
os.environ["RECOGNITION_TEST_ADMIN_PASSWORD"] = "HR123"

from app.activity_points_models import ActivityPointsEntry
from app.database.connection import SessionLocal
from app.main import app
from app.quarterly_efficiency_models import QuarterlyEfficiencyBatch
from app.quarterly_efficiency_xlsx import HEADERS, read_workbook
from app.routers import quarterly_efficiency
from app.v2_models import Attraction, Employee, EmployeeActingDuty, EmployeeLOAPeriod, EmployeeMonthOrganizationSnapshot, MonthClosure, RecognitionRecord, UserAccount


API = "/api/quarterly-efficiency"
TODAY = date.today()
QUARTER = f"{TODAY.year}-Q{(TODAY.month - 1) // 3 + 1}"
MONTH = f"{TODAY.year}-{((TODAY.month - 1) // 3 + 1) * 3:02d}"


def workbook(*rows):
    book = Workbook()
    book.active.append(("员工号", "姓名", "分数"))
    for row in rows:
        book.active.append(row)
    output = BytesIO()
    book.save(output)
    book.close()
    return output.getvalue()


def login(client, employee_no):
    client.post("/api/logout")
    response = client.post("/api/login", json={"employee_no": employee_no, "password": "1234"})
    assert response.status_code == 200, response.text


def shared_status(client, entry="frontline", quarter=QUARTER):
    response = client.get(API + "/status", params={"quarter": quarter, "entry": entry})
    assert response.status_code == 200, response.text
    return response.json()


def upload(client, entry, slot, *rows, quarter=QUARTER):
    old = shared_status(client, entry, quarter)["files"].get(slot)
    response = client.post(API + "/files", data={"quarter": quarter, "entry": entry, "slot": slot,
                                               "previous_token": old["token"] if old else ""},
                           files={"file": (slot + ".xlsx", workbook(*rows))})
    assert response.status_code == 200, response.text
    return response.json()


def review(client, slot, file, choices, entry="frontline", quarter=QUARTER):
    decisions = {issue["line"]: {"choice": choices[issue["line"]], "fingerprint": issue["fingerprint"]}
                 for issue in file["issues"]}
    response = client.post(f"{API}/files/{slot}/review", json={
        "quarter": quarter, "entry": entry, "token": file["token"], "decisions": decisions,
    })
    assert response.status_code == 200, response.text
    return response.json()


def frontline(client, highest, *, resolve=True):
    rows = {"heat": [("01234567", "周晨", highest), ("8765432", "不在系统", 5)],
            "dwarf": [("1234567", "周辰", 1)], "bear": [("12345678", "周晨", min(2, highest))], "pot": []}
    files = {slot: upload(client, "frontline", slot, *values) for slot, values in rows.items()}
    if resolve:
        files["heat"] = review(client, "heat", files["heat"], {3: "skip"})
        files["dwarf"] = review(client, "dwarf", files["dwarf"], {2: "use"})
    return {"quarter": QUARTER, "entry": "frontline", "files": {slot: file["token"] for slot, file in files.items()}}


def preview(client, payload):
    response = client.post(API + "/preview", json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def confirm(client, payload, plan):
    response = client.post(API + "/commit", json={**payload, "confirmation": plan["confirmation"]})
    assert response.status_code == 200, response.text
    return response.json()


def test_import_template_uses_upload_headers_and_respects_entry_permissions():
    with TestClient(app) as client:
        endpoint = API + "/template"
        login(client, "CMTEST01")
        assert client.get(endpoint, params={"entry": "frontline"}).status_code == 403
        login(client, "SUPTEST01")
        response = client.get(endpoint, params={"entry": "frontline"})
        assert response.status_code == 200
        assert response.headers["content-disposition"].startswith("attachment;")
        assert read_workbook(response.content, "xlsx") == []
        book = load_workbook(BytesIO(response.content))
        try:
            assert tuple(cell.value for cell in book.active[1]) == HEADERS
            assert book.active["A2"].number_format == "@"
            assert book.active["A2001"].number_format == "@"
        finally:
            book.close()
        assert client.get(endpoint, params={"entry": "supervisor"}).status_code == 403
        for operator in ("GSMTEST01", "TAGSMTEST01"):
            login(client, operator)
            for entry in ("frontline", "supervisor"):
                assert client.get(endpoint, params={"entry": entry}).content == response.content


def test_two_entries_and_floor_at_zero():
    with TestClient(app) as client:
        with SessionLocal() as db:
            employee = db.query(Employee).filter_by(employee_no="TATEST01").one()
            employee.employee_no, employee.name = "1234567", "周晨 Evan"
            employee.attraction_id = db.query(Attraction.id).filter_by(name="小熊罐子").scalar()
            employee_id, circle_id = employee.id, employee.attraction_id
            db.commit()

        login(client, "CMTEST01")
        assert client.get(API + "/status", params={"quarter": QUARTER, "entry": "frontline"}).status_code == 403
        assert client.get(API + "/history", params={"quarter": QUARTER}).status_code == 403
        login(client, "SUPTEST01")
        assert client.get(API + "/status", params={"quarter": QUARTER, "entry": "supervisor"}).status_code == 403
        assert client.post(API + "/files", data={"quarter": QUARTER, "entry": "supervisor", "slot": "supervisors"},
                           files={"file": ("supervisors.xlsx", workbook())}).status_code == 403
        first = frontline(client, 3, resolve=False)
        assert client.post(API + "/preview", json=first).status_code == 403
        assert client.post(API + "/commit", json={**first, "confirmation": "0" * 64}).status_code == 403
        files = shared_status(client)["files"]
        assert {file["uploader"] for file in files.values()} == {"测试主管"}
        assert files["dwarf"]["issues"][0]["system_name"] == "周晨 Evan"
        reviewed = review(client, "heat", files["heat"], {3: "skip"})
        assert (reviewed["uploader"], reviewed["reviewer"]) == ("测试主管", "测试主管")
        first["files"]["heat"] = reviewed["token"]

        login(client, "GSMTEST01")
        plan = preview(client, first)
        assert plan["pending"] == 1 and any(issue["reason"] == "未找到员工" and issue["handled"] for issue in plan["issues"])
        reviewed = review(client, "dwarf", shared_status(client)["files"]["dwarf"], {2: "use"})
        assert reviewed["uploader"] == "测试主管" and reviewed["reviewer"] != reviewed["uploader"]
        first["files"]["dwarf"] = reviewed["token"]
        plan = preview(client, first)
        assert [(row["score"], row["source"]) for row in plan["rows"]] == [(3, "热力")]
        result = confirm(client, first, plan)
        assert confirm(client, first, plan) == result
        login(client, "SUPTEST01")
        status = shared_status(client)
        assert status["batch"]["operator"] == "测试GSM"
        assert all(file["posted"] for file in status["files"].values())

        login(client, "TAGSMTEST01")
        supervisor_file = upload(client, "supervisor", "supervisors", ("1234567", "周晨", 2))
        second = {"quarter": QUARTER, "entry": "supervisor", "files": {"supervisors": supervisor_file["token"]}}
        plan = preview(client, second)
        assert [(row["label"], row["population"], row["score"]) for row in plan["rows"]] == [("TA主管效率加分", "CM/TR", 2)]
        confirm(client, second, plan)
        assert client.get(API + "/status", params={"quarter": QUARTER, "entry": "frontline"}).json()["batch"]["score"] == 3

        login(client, "TATEST01")
        home = client.get("/api/dashboard", params={"month": MONTH}).json()
        assert home["recognition_score"] == 5
        assert {row["recognition_type"] for row in home["records"]} == {"效率加分", "TA主管效率加分"}
        card = client.get("/api/activity-points/me").json()
        assert card["available"] == card["earned"] == 10
        assert {(row["category"], row["delta"]) for row in card["items"]} == {("效率加分", 6), ("TA主管效率加分", 4)}
        assert client.delete(f"/api/recognitions/{home['records'][0]['id']}").status_code == 409

        with SessionLocal() as db:
            db.add(ActivityPointsEntry(employee_id=employee_id, revision=1, delta=-9, kind="redemption", origin="activity",
                                       business_date=TODAY.isoformat(), detail_json='{"category":"测试消费","signer_name":"活动消费"}'))
            db.commit()
        login(client, "TAGSMTEST01")
        before_overwrite = shared_status(client)
        login(client, "SUPTEST01")
        heat = upload(client, "frontline", "heat", ("1234567", "周晨", 1))
        assert heat["uploader"] == "测试主管" and not heat["posted"]
        login(client, "TAGSMTEST01")
        files = shared_status(client)["files"]
        assert {slot: file["token"] for slot, file in files.items() if slot != "heat"} == {
            slot: file["token"] for slot, file in before_overwrite["files"].items() if slot != "heat"}
        bear = upload(client, "frontline", "bear", ("1234567", "周晨", 1))
        files["bear"] = bear
        overwrite = {"quarter": QUARTER, "entry": "frontline", "files": {slot: file["token"] for slot, file in files.items()}}
        plan = preview(client, overwrite)
        row = plan["rows"][0]
        assert (row["old_score"], row["score"], row["points_due"], row["points_delta"], row["shortfall"]) == (3, 1, -4, -1, 3)
        assert confirm(client, overwrite, plan)["revision"] == 2
        assert client.get(API + "/status", params={"quarter": QUARTER, "entry": "supervisor"}).json()["batch"]["score"] == 2
        history = client.get(API + "/history", params={"quarter": QUARTER})
        assert history.status_code == 200, history.text
        assert [(row["entry"], row["revision"], row["effective"], row["score"]) for row in history.json()["records"]] == [
            ("frontline", 2, True, 1), ("supervisor", 1, True, 2), ("frontline", 1, False, 3),
        ]
        login(client, "SUPTEST01")
        history = client.get(API + "/history", params={"quarter": QUARTER}).json()
        assert [(row["entry"], row["revision"], row["effective"]) for row in history["records"]] == [
            ("frontline", 2, True), ("frontline", 1, False),
        ]
        assert client.get(API + "/history", params={"quarter": "2099-Q1"}).json()["records"] == []

        login(client, "TATEST01")
        assert client.get("/api/dashboard", params={"month": MONTH}).json()["recognition_score"] == 3
        card = client.get("/api/activity-points/me").json()
        assert card["available"] == 0
        assert (card["items"][0]["points_due"], card["items"][0]["delta"], card["items"][0]["shortfall"]) == (-4, -1, 3)

        login(client, "GSMTEST01")
        increase = frontline(client, 2)
        increased_plan = preview(client, increase)
        assert increased_plan["points_delta"] == 2
        confirm(client, increase, increased_plan)
        login(client, "TATEST01")
        assert client.get("/api/activity-points/me").json()["available"] == 2

        login(client, "GSMTEST01")
        with SessionLocal() as db:
            operator = db.query(Employee).filter_by(employee_no="GSMTEST01").one()
            employee = db.get(Employee, employee_id)
            db.add(EmployeeMonthOrganizationSnapshot(employee_id=employee.id, score_month=MONTH, attraction_id=circle_id, base_role_code="CM"))
            employee.attraction_id = operator.attraction_id
            db.commit()
        closing_payload = frontline(client, 3)
        closing_plan = preview(client, closing_payload)
        assert closing_plan["rows"][0]["circle_id"] == circle_id
        with SessionLocal() as db:
            operator = db.query(Employee).filter_by(employee_no="GSMTEST01").one()
            db.add(MonthClosure(closure_month=MONTH, attraction_id=circle_id, status="closed", closed_by=operator.id,
                                closed_by_name=operator.name, close_reason="测试月结"))
            db.commit()
        response = client.post(API + "/commit", json={**closing_payload, "confirmation": closing_plan["confirmation"]})
        assert response.status_code == 423 and response.json()["detail"]["code"] == "MONTH_CLOSED"

        login(client, "TAGSMTEST01")
        with SessionLocal() as db:
            employee = db.query(Employee).filter_by(employee_no="TAGSMTEST01").one()
            db.query(EmployeeActingDuty).filter_by(employee_id=employee.id).update({"status": "cancelled"})
            db.commit()
        assert client.get(API + "/status", params={"quarter": QUARTER, "entry": "frontline"}).status_code == 200
        assert client.get(API + "/status", params={"quarter": QUARTER, "entry": "supervisor"}).status_code == 403
        assert client.post(API + "/commit", json={**closing_payload, "confirmation": closing_plan["confirmation"]}).status_code == 403


def test_loa_excludes_quarterly_score_and_points_and_reconciles_changes():
    year = TODAY.year + (TODAY.month > 9)
    next_quarter = (TODAY.month - 1) // 3 + 2 if TODAY.month <= 9 else 1
    quarter = f"{year}-Q{next_quarter}"
    month = f"{year}-{next_quarter * 3:02d}"
    with TestClient(app) as client:
        with SessionLocal() as db:
            employee = db.query(Employee).filter_by(employee_no="CMTEST02").one()
            manager = db.query(Employee).filter_by(employee_no="GSMTEST01").one()
            employee.employee_no, employee.name = "9876543", "林晓 Lina"
            employee_id = employee.id
            loa = EmployeeLOAPeriod(employee_id=employee.id, starts_on=f"{month}-01", ends_on=f"{month}-28",
                                    created_by=manager.id, created_by_name=manager.name, status="active")
            db.add(loa)
            db.flush()
            loa_id = loa.id
            db.commit()

        login(client, "GSMTEST01")
        heat_rows = (("9876543", "林晓", 1),)
        files = {slot: upload(client, "frontline", slot, *(heat_rows if slot == "heat" else ()), quarter=quarter)["token"]
                 for slot in ("heat", "dwarf", "bear", "pot")}
        payload = {"quarter": quarter, "entry": "frontline", "files": files}
        plan = preview(client, payload)
        row = plan["rows"][0]
        assert (row["file_score"], row["score"], row["points_delta"], row["loa_excluded"]) == (1, 0, 0, True)
        assert confirm(client, payload, plan)["score"] == 0

        login(client, "CMTEST02")
        assert client.get("/api/dashboard", params={"month": month}).json()["records"][0]["credited_fraction"] == 0
        assert client.get("/api/activity-points/me").json()["items"] == []

        login(client, "GSMTEST01")
        result = client.request("DELETE", f"/api/loa-periods/{loa_id}", json={"reason": "更正测试"})
        assert result.status_code == 200, result.text
        assert client.get(API + "/status", params={"quarter": quarter, "entry": "frontline"}).json()["batch"]["score"] == 1
        login(client, "CMTEST02")
        assert client.get("/api/dashboard", params={"month": month}).json()["recognition_score"] == 1
        assert client.get("/api/activity-points/me").json()["available"] == 2

        login(client, "GSMTEST01")
        result = client.post("/api/loa-periods", json={"employee_id": employee_id, "starts_on": f"{month}-15", "ends_on": f"{month}-15"})
        assert result.status_code == 200, result.text
        login(client, "CMTEST02")
        assert client.get("/api/dashboard", params={"month": month}).json()["recognition_score"] == 0
        card = client.get("/api/activity-points/me").json()
        assert card["available"] == 0
        assert [(row["delta"], row["loa_adjustment"]) for row in card["items"]] == [(-2, True), (2, True)]


def test_shared_file_conflicts_and_incomplete_batch():
    quarter = f"{TODAY.year + 2}-Q4"
    with TestClient(app) as client:
        with SessionLocal() as db:
            employee = db.query(Employee).filter_by(employee_no="TRTEST01").one()
            employee.employee_no, employee.name = "7254301", "样例郭佳"
            db.commit()
        login(client, "SUPTEST01")
        first = upload(client, "frontline", "heat", ("7254301", "姓名录错", 2), quarter=quarter)
        draft = {"quarter": quarter, "entry": "frontline", "files": {"heat": first["token"]}}
        login(client, "GSMTEST01")
        assert client.post(API + "/preview", json=draft).status_code == 400
        assert shared_status(client, quarter=quarter)["files"]["heat"]["token"] == first["token"]
        current = upload(client, "frontline", "heat", ("7254301", "郭佳", 2), quarter=quarter)

        login(client, "SUPTEST01")
        stale_review = client.post(API + "/files/heat/review", json={
            "quarter": quarter, "entry": "frontline", "token": first["token"],
            "decisions": {2: {"choice": "use", "fingerprint": first["issues"][0]["fingerprint"]}},
        })
        assert stale_review.status_code == 409
        upload_data = {"quarter": quarter, "entry": "frontline", "slot": "heat", "previous_token": first["token"]}
        stale_upload = client.post(API + "/files", data=upload_data, files={"file": ("old.xlsx", workbook())})
        assert stale_upload.status_code == 409
        broken = client.post(API + "/files", data={**upload_data, "previous_token": current["token"]},
                             files={"file": ("broken.xlsx", b"not a workbook")})
        assert broken.status_code == 400
        assert shared_status(client, quarter=quarter)["files"]["heat"] == current
        for slot in ("dwarf", "bear", "pot"):
            upload(client, "frontline", slot, quarter=quarter)
        login(client, "GSMTEST01")
        draft["files"] = {slot: file["token"] for slot, file in shared_status(client, quarter=quarter)["files"].items()}
        prepared = preview(client, draft)
        login(client, "SUPTEST01")
        replacement = upload(client, "frontline", "heat", ("7254301", "郭佳", 3), quarter=quarter)
        login(client, "GSMTEST01")
        assert client.post(API + "/commit", json={**draft, "confirmation": prepared["confirmation"]}).status_code == 409
        draft["files"]["heat"] = replacement["token"]
        result = confirm(client, draft, preview(client, draft))
        assert result["score"] == 3
        draft["files"] = {slot: file["token"] for slot, file in shared_status(client, quarter=quarter)["files"].items()}
        assert client.post(API + "/preview", json=draft).status_code == 409


def test_concurrent_confirmation_consistent_status_and_account_revocation(monkeypatch):
    quarter = f"{TODAY.year + 3}-Q4"
    end_on = f"{TODAY.year + 3}-12-31"
    with TestClient(app) as supervisor, TestClient(app) as gsm, TestClient(app) as ta, ThreadPoolExecutor(2) as pool:
        with SessionLocal() as db:
            member = db.query(Employee).filter_by(employee_no="CMTEST01").one()
            member.employee_no, member.name = "7245619", "样例陈晨"
            member_id = member.id
            acting = db.query(Employee).filter_by(employee_no="TAGSMTEST01").one()
            db.query(EmployeeActingDuty).filter_by(employee_id=acting.id).update({"status": "active"})
            db.commit()
        login(supervisor, "SUPTEST01")
        login(gsm, "GSMTEST01")
        login(ta, "TAGSMTEST01")
        for slot in ("heat", "dwarf", "bear", "pot"):
            rows = [("7245619", "陈晨", 3)] if slot == "heat" else []
            upload(supervisor, "frontline", slot, *rows, quarter=quarter)

        def confirmation(client):
            files = shared_status(client, quarter=quarter)["files"]
            payload = {"quarter": quarter, "entry": "frontline", "files": {slot: file["token"] for slot, file in files.items()}}
            return {**payload, "confirmation": preview(client, payload)["confirmation"]}

        gate = Barrier(2)

        def commit_at_barrier(client, payload):
            gate.wait(5)
            return client.post(API + "/commit", json=payload)

        plans = [confirmation(gsm), confirmation(ta)]
        tasks = [pool.submit(commit_at_barrier, actor, payload) for actor, payload in zip((gsm, ta), plans)]
        responses = [task.result(15) for task in tasks]
        assert sorted(response.status_code for response in responses) == [200, 409]
        winner = 0 if responses[0].status_code == 200 else 1
        assert (gsm, ta)[winner].post(API + "/commit", json=plans[winner]).status_code == 200
        with SessionLocal() as db:
            assert db.query(QuarterlyEfficiencyBatch).filter_by(quarter=quarter).count() == 1
            assert db.query(RecognitionRecord).filter_by(employee_id=member_id, recognition_date=end_on, status="confirmed").count() == 1
            assert db.query(ActivityPointsEntry).filter_by(employee_id=member_id, business_date=end_on).one().delta == 6

        upload(supervisor, "frontline", "heat", ("7245619", "陈晨", 4), quarter=quarter)
        plan = confirmation(gsm)
        reading, finish_read = Event(), Event()
        latest = quarterly_efficiency.latest_batch

        def pause_after_batch(db, scope, entry):
            batch = latest(db, scope, entry)
            if not reading.is_set():
                reading.set()
                assert finish_read.wait(10)
            return batch

        with monkeypatch.context() as patch:
            patch.setattr(quarterly_efficiency, "latest_batch", pause_after_batch)
            old_view = pool.submit(shared_status, supervisor, quarter=quarter)
            try:
                assert reading.wait(5)
                assert gsm.post(API + "/commit", json=plan).status_code == 200
            finally:
                finish_read.set()
            before = old_view.result(15)
        after = shared_status(supervisor, quarter=quarter)
        assert (before["batch"]["revision"], before["batch"]["score"], before["files"]["heat"]["posted"]) == (1, 3, False)
        assert (after["batch"]["revision"], after["batch"]["score"], after["files"]["heat"]["posted"]) == (2, 4, True)

        upload(supervisor, "frontline", "heat", ("7245619", "陈晨", 5), quarter=quarter)
        plan = confirmation(gsm)
        waiting, finish_lock = Event(), Event()
        write = quarterly_efficiency.write_transaction

        @contextmanager
        def pause_before_lock(db):
            waiting.set()
            assert finish_lock.wait(10)
            with write(db):
                yield db

        with monkeypatch.context() as patch:
            patch.setattr(quarterly_efficiency, "write_transaction", pause_before_lock)
            commit = pool.submit(gsm.post, API + "/commit", json=plan)
            try:
                assert waiting.wait(5)
                with SessionLocal() as db:
                    db.query(UserAccount).filter_by(login_account="GSMTEST01").one().enabled = False
                    db.commit()
            finally:
                finish_lock.set()
            assert commit.result(15).status_code == 401
        assert shared_status(supervisor, quarter=quarter)["batch"]["revision"] == 2
        with SessionLocal() as db:
            db.query(UserAccount).filter_by(login_account="GSMTEST01").one().enabled = True
            db.commit()


def test_xlsx_upload_accepts_30_mb_and_keeps_previous_file_on_rejection():
    quarter = f"{TODAY.year + 4}-Q1"
    maximum = 30 * 1024 * 1024
    contents = workbook()
    padding_name = "xl/media/size-check.bin"
    buffer = BytesIO(contents)
    with ZipFile(buffer, "a", compression=ZIP_STORED) as archive:
        # One uncompressed member adds a 30-byte local header and a 46-byte directory entry.
        padding_size = maximum - len(contents) - 76 - 2 * len(padding_name)
        archive.writestr(padding_name, bytes(padding_size))
    contents = buffer.getvalue()
    assert len(contents) == maximum

    with TestClient(app) as client:
        login(client, "SUPTEST01")
        payload = {"quarter": quarter, "entry": "frontline", "slot": "heat"}
        accepted = client.post(API + "/files", data=payload, files={"file": ("limit.xlsx", contents)})
        assert accepted.status_code == 200, accepted.text
        previous = accepted.json()["token"]
        rejected = client.post(API + "/files", data={**payload, "previous_token": previous},
                               files={"file": ("oversized.xlsx", contents + b"\0")})
        assert rejected.status_code == 400
        assert "30 MB" in rejected.json()["detail"]
        status = shared_status(client, quarter=quarter)
        assert status["file_limit_mb"] == 30
        assert status["files"]["heat"]["token"] == previous


def test_independent_credit_month_keeps_reviewed_files_and_controls_posting():
    quarter = f"{TODAY.year + 5}-Q1"
    default_month, selected_month = f"{TODAY.year + 5}-03", f"{TODAY.year + 4}-11"
    scope = {"quarter": quarter, "entry": "frontline"}
    selection = {**scope, "month": selected_month, "previous_month": default_month}
    with TestClient(app) as client:
        with SessionLocal() as db:
            member = db.query(Employee).join(UserAccount).filter(UserAccount.login_account == "CMTEST01").one()
            member.employee_no, member.name = "6854321", "测试员工"
            member_id, circle_id = member.id, member.attraction_id
            db.commit()
        login(client, "SUPTEST01")
        first = upload(client, "frontline", "heat", ("6854321", "姓名录错", 3), quarter=quarter)
        first = review(client, "heat", first, {2: "use"}, quarter=quarter)
        other = upload(client, "frontline", "dwarf", ("6854321", "测试员工", 2), quarter=quarter)
        assert client.put(API + "/month", json=selection).status_code == 403

        login(client, "GSMTEST01")
        assert client.put(API + "/month", json={**selection, "month": "2026-13"}).status_code == 400
        assert client.put(API + "/month", json=selection).json() == {"month": selected_month}
        assert client.put(API + "/month", json=selection).status_code == 200
        assert client.put(API + "/month", json={**selection, "month": "2026-12"}).status_code == 409
        after = shared_status(client, quarter=quarter)
        assert (after["month"], after["batch"], after["files"]) == (selected_month, None, {"heat": first, "dwarf": other})
        assert shared_status(client, entry="supervisor", quarter=quarter)["month"] == default_month

        issue = first["issues"][0]
        stale_review = {**scope, "month": default_month, "token": first["token"],
                        "decisions": {2: {"choice": "use", "fingerprint": issue["fingerprint"]}}}
        assert client.post(API + "/files/heat/review", json=stale_review).status_code == 409
        for slot in ("bear", "pot"):
            upload(client, "frontline", slot, quarter=quarter)
        files = shared_status(client, quarter=quarter)["files"]
        payload = {**scope, "files": {slot: file["token"] for slot, file in files.items()}}
        saved_preview = preview(client, payload)
        assert (saved_preview["month"], saved_preview["close_date"], saved_preview["total_score"]) == (
            selected_month, f"{selected_month}-30", 3,
        )
        alternate = {**scope, "month": default_month, "previous_month": selected_month}
        assert client.put(API + "/month", json=alternate).status_code == 200
        assert client.post(API + "/commit", json={**payload, "confirmation": saved_preview["confirmation"]}).status_code == 409
        assert client.put(API + "/month", json=selection).status_code == 200
        with SessionLocal() as db:
            operator = db.query(Employee).filter_by(employee_no="GSMTEST01").one()
            closure = MonthClosure(closure_month=selected_month, attraction_id=circle_id, status="closed",
                                   closed_by=operator.id, closed_by_name=operator.name, close_reason="测试月结")
            db.add(closure)
            db.commit()
            blocked = client.post(API + "/commit", json={**payload, "confirmation": saved_preview["confirmation"]})
            assert blocked.status_code == 423
            db.delete(closure)
            db.commit()
        receipt = confirm(client, {**payload, "month": selected_month}, saved_preview)
        assert receipt["month"] == selected_month
        assert client.put(API + "/month", json=alternate).status_code == 409
        assert client.get(API + "/history", params={"quarter": quarter}).json()["records"][0]["month"] == selected_month
        with SessionLocal() as db:
            record = db.query(RecognitionRecord).filter_by(employee_id=member_id, recognition_month=selected_month).one()
            assert record.recognition_date == f"{selected_month}-30"
            assert db.query(ActivityPointsEntry).filter_by(employee_id=member_id, business_date=record.recognition_date).one().delta == 6


@pytest.mark.parametrize("year,scenario", [
    (2096, "same_score"), (2095, "lower_score"), (2094, "omitted_then_lower"),
    (2093, "exclude_again"), (2092, "remove_again"),
])
def test_loa_restores_only_debited_points_including_replacement_and_reentry(year, scenario):
    from app.services.activities import balances
    from app.v2_models import EmployeeRoleAssignment, Role

    month, quarter = f"{year}-03", f"{year}-Q1"
    member = (f"73{year}1", "季度核对", 3)
    peer = (f"73{year}2", "同批核对", 1)
    with TestClient(app) as client:
        with SessionLocal() as db:
            circle = db.query(Attraction).filter_by(name="热力追踪").one()
            role = db.query(Role).filter_by(code="CM").one()
            for number, name, _ in (peer, member):
                employee = Employee(employee_no=number, name=name, attraction_id=circle.id, hired_on="2020-01-01")
                db.add(employee)
                db.flush()
                db.add(EmployeeRoleAssignment(employee_id=employee.id, role_id=role.id, starts_on="2020-01-01"))
            eid = employee.id
            db.commit()
        login(client, "GSMTEST01")
        for slot in ("dwarf", "bear", "pot"):
            upload(client, "frontline", slot, quarter=quarter)

        def post_file(*rows):
            upload(client, "frontline", "heat", peer, *rows, quarter=quarter)
            files = shared_status(client, quarter=quarter)["files"]
            data = {"entry": "frontline", "quarter": quarter, "files": {s: f["token"] for s, f in files.items()}}
            plan = preview(client, data)
            assert "_omitted" not in plan
            receipt = confirm(client, data, plan)
            assert confirm(client, data, plan)["id"] == receipt["id"]
            return plan

        def spend(amount):
            with SessionLocal() as db:
                db.add(ActivityPointsEntry(employee_id=eid, revision=1, delta=-amount, kind="activity_spend",
                                           origin="activity", business_date=month + "-31", detail_json="{}"))
                db.commit()

        def check(credit, available):
            with SessionLocal() as db:
                record = db.query(RecognitionRecord).filter_by(employee_id=eid, status="confirmed").one()
                assert record.credited_fraction == credit
                assert balances(db, eid)["available"] == available

        def exclude():
            result = client.post("/api/loa-periods", json={"employee_id": eid, "starts_on": month + "-15",
                                                           "ends_on": month + "-15"})
            assert result.status_code == 200, result.text
            return result.json()["record"]["id"]

        def restore(period):
            result = client.request("DELETE", f"/api/loa-periods/{period}", json={"reason": "更正隔离测试"})
            assert result.status_code == 200, result.text

        post_file(member)
        spend(5)
        check(3, 1)
        period = exclude()
        check(0, 0)
        from app.services.month_close_review import month_review
        from app.v2_auth import V2User
        def hints():
            with SessionLocal() as db:
                admin = V2User(db.get(Employee, eid), None, Role(code="SYSTEM_ADMIN"), {"SYSTEM_ADMIN"})
                return {item["code"] for item in month_review(db, month, None, admin, False)}
        assert "points" in hints() and "efficiency" not in hints()
        if scenario != "same_score":
            lower = (*member[:2], 1)
            if scenario == "omitted_then_lower":
                post_file()
                restore(period)
                post_file(lower)
            else:
                post_file(lower)
                restore(period)
            check(1, 0)
            if scenario == "exclude_again":
                restore(exclude())
            if scenario == "remove_again":
                post_file()
            # Reposting an unchanged file must not erase the remaining offset.
            unchanged = post_file(lower)
            row = next(r for r in unchanged["rows"] if r["employee_id"] == eid)
            assert (row["loa_unrecovered"], row["points_delta"]) == (3, 0)
            final = post_file(member)
            row = next(r for r in final["rows"] if r["employee_id"] == eid)
            assert (row["loa_offset"], row["loa_unrecovered"], row["points_delta"]) == (3, 0, 1)
            check(3, 1)
            with SessionLocal() as db:
                entries = db.query(ActivityPointsEntry).filter_by(employee_id=eid).all()
                assert sum(r.delta for r in entries if r.kind != "activity_spend") == 6
            return
        restore(period)
        check(3, 1)
        assert "points" not in hints()
        period = exclude()
        post_file(member)
        restore(period)
        check(3, 1)
        spend(1)
        period = exclude()
        restore(period)
        check(3, 0)
        period = exclude()
        post_file()
        post_file()
        restore(period)
        plan = post_file(member)
        assert plan["points_delta"] == 0
        check(3, 0)
        with SessionLocal() as db:
            ledger = db.query(ActivityPointsEntry).filter_by(employee_id=eid).order_by(ActivityPointsEntry.id).all()
            assert [row.delta for row in ledger] == [6, -5, -1, 1, -1, 1, -1, 0, 0, 0, 0]
