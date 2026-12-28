from __future__ import annotations

import os
import tempfile
from datetime import date, timedelta
from io import BytesIO
from pathlib import Path

from PIL import Image


TEST_DATA_DIR = Path(tempfile.mkdtemp(prefix="recognition-formal-acting-"))
os.environ["RECOGNITION_V2_DATA_DIR"] = str(TEST_DATA_DIR)
os.environ["RECOGNITION_ENABLE_TEST_ACCOUNTS"] = "1"
os.environ["RECOGNITION_TEST_DEFAULT_PASSWORD"] = "1234"
os.environ["RECOGNITION_TEST_ADMIN_PASSWORD"] = "HR123"

from fastapi.testclient import TestClient  # noqa: E402

from app.main import app  # noqa: E402
from app.database.connection import SessionLocal
from app.v2_models import Employee, EmployeeActingDuty, GroupLeaderAssignment, Role, WorkGroup  # noqa: E402
from app.services.organization import current_leader_for_employee, groups_led_by


def login(client: TestClient, account: str, password: str = "1234") -> None:
    client.post("/api/logout")
    response = client.post("/api/login", json={"employee_no": account, "password": password})
    assert response.status_code == 200, response.text


def employee_id(employee_no: str) -> int:
    with SessionLocal() as db:
        return db.query(Employee).filter_by(employee_no=employee_no).one().id


def ta_group_id() -> int:
    # Seeded: 热力追踪A组 (主管 SUPTEST01), 热力追踪B组 (代理主管 TATEST01).
    with SessionLocal() as db:
        return db.query(WorkGroup).filter_by(name="热力追踪B组").one().id


def heat_circle_id(client: TestClient) -> int:
    return next(row["id"] for row in client.get("/api/options").json()["employee_circles"] if row["name"] == "热力追踪")


def png_bytes() -> bytes:
    stream = BytesIO()
    Image.new("RGB", (4, 4), "white").save(stream, format="PNG")
    return stream.getvalue()


def self_recognize(client: TestClient, recognizer_no: str, key: str) -> int:
    options = client.get("/api/options").json()
    venue_id = next(row["id"] for row in options["recognition_venues"] if row["name"] == "热力追踪")
    circle_id = next(row["id"] for row in options["employee_circles"] if row["name"] == "热力追踪")
    type_id = next(row["id"] for row in options["recognition_types"] if row["code"] == "SAFETY")
    today = date.today().isoformat()
    recognizers = client.get("/api/recognizers", params={"attraction_id": circle_id, "recognition_date": today}).json()
    recognizer = next(row for row in recognizers if row.get("employee_no") == recognizer_no)
    response = client.post(
        "/api/recognitions",
        data={
            "recognition_date": today,
            "occurred_attraction_id": str(venue_id),
            "recognition_type_id": str(type_id),
            "recognizer_employee_id": str(recognizer["id"]),
            "content": "主管与代理主管",
            "idempotency_key": key,
            "same_day_duplicate_confirmed": "true",
        },
        files={"image": ("proof.png", png_bytes(), "image/png")},
    )
    assert response.status_code == 200, response.text
    return response.json()["record"]["id"]


def set_leaders(client: TestClient, group_id: int, supervisor_no: str | None, acting_no: str | None):
    with SessionLocal() as db:
        revision = db.get(WorkGroup, group_id).revision
    return client.post(
        f"/api/hr/groups/{group_id}/leaders",
        json={
            "supervisor_id": employee_id(supervisor_no) if supervisor_no else None,
            "acting_id": employee_id(acting_no) if acting_no else None,
            "reason": "设置负责人",
            "revision": revision,
        },
    )


def test_formal_and_acting_leaders_split_reviewing_and_viewing() -> None:
    with TestClient(app) as client:
        group_id = ta_group_id()
        login(client, "HR01", "HR123")
        # Only a base 主管 can be 主管, and one 主管 leads one group.
        assert set_leaders(client, group_id, "CMTEST02", "TATEST01").status_code == 400
        assert set_leaders(client, group_id, "GSMTEST01", "TATEST01").status_code == 400
        assert set_leaders(client, group_id, "SUPTEST01", "TATEST01").status_code == 400  # already leads A组
        formal = set_leaders(client, group_id, "TAGSMTEST01", "TATEST01")
        assert formal.status_code == 200, formal.text
        with SessionLocal() as db:
            types = {row.leader_type for row in db.query(GroupLeaderAssignment).filter_by(group_id=group_id, status="active")}
            assert types == {"formal", "acting"}
            assert current_leader_for_employee(db, employee_id("CMTEST01")).employee_no == "TATEST01"
            assert db.get(WorkGroup, group_id).name == "热力追踪B组"

        login(client, "CMTEST01")
        me = client.get("/api/me").json()
        assert me["group_name"] == "热力追踪B组"
        assert me["group_leader_label"] == "主管 测试TA GSM · 代理主管 测试TA主管"
        record_id = self_recognize(client, "SUPTEST01", "cm-under-acting")

        # The 代理主管 reviews; the 主管 only views.
        login(client, "TAGSMTEST01")
        assert record_id not in {row["id"] for row in client.get("/api/reviews").json()["items"]}
        viewed = client.get("/api/member-records", params={"record_type": "recognition"}).json()
        assert record_id in {row["id"] for row in viewed}
        summary = client.get("/api/member-score-summary")
        assert summary.status_code == 200, summary.text
        roster = summary.json()
        assert employee_id("CMTEST01") in {row["employee_id"] for row in roster["rows"]}
        assert roster["member_count"] == client.get("/api/me").json()["member_count"] < len(roster["rows"])
        login(client, "TATEST01")
        assert record_id in {row["id"] for row in client.get("/api/reviews").json()["items"]}
        assert client.post(f"/api/reviews/{record_id}", json={"action": "confirm"}).status_code == 200


def test_groups_get_the_next_letter_and_close_only_when_empty() -> None:
    with TestClient(app) as client:
        login(client, "HR01", "HR123")
        circle_id = heat_circle_id(client)
        created = client.post("/api/hr/groups", json={"attraction_id": circle_id})
        assert created.status_code == 200, created.text
        empty_id, code = created.json()["id"], created.json()["code"]
        assert created.json()["name"] == f"热力追踪{code}组"
        with SessionLocal() as db:
            empty_revision = db.get(WorkGroup, empty_id).revision
            busy_id = ta_group_id()
            busy_revision = db.get(WorkGroup, busy_id).revision

        assert client.post(f"/api/hr/groups/{busy_id}/close", json={"reason": "关闭", "revision": busy_revision}).status_code == 400
        closed = client.post(f"/api/hr/groups/{empty_id}/close", json={"reason": "多余空组", "revision": empty_revision})
        assert closed.status_code == 200, closed.text
        circle = next(row for row in client.get("/api/hr/groups").json()["circles"] if row["id"] == circle_id)
        assert empty_id not in {row["id"] for row in circle["groups"]}
        assert empty_id not in {row["id"] for row in client.get("/api/hr/group-options").json()}
        # The closed group frees its letter; the next new group takes the earliest gap.
        again = client.post("/api/hr/groups", json={"attraction_id": circle_id})
        assert again.status_code == 200, again.text
        assert again.json()["code"] == code and again.json()["name"] == f"热力追踪{code}组"
        with SessionLocal() as db:
            closed_group = db.get(WorkGroup, empty_id)
            assert closed_group.status == "closed" and closed_group.code is None
            assert closed_group.name == f"热力追踪{code}组（已关闭）"


def test_hr_renames_a_group_and_members_may_join_a_group_without_leaders() -> None:
    with TestClient(app) as client:
        login(client, "HR01", "HR123")
        circle_id = heat_circle_id(client)
        created = client.post("/api/hr/groups", json={"attraction_id": circle_id}).json()
        with SessionLocal() as db:
            revision = db.get(WorkGroup, created["id"]).revision
        assert client.post(f"/api/hr/groups/{created['id']}/rename", json={"name": "热力追踪A组", "revision": revision}).status_code == 400
        renamed = client.post(f"/api/hr/groups/{created['id']}/rename", json={"name": "热力追踪夜班组", "revision": revision})
        assert renamed.status_code == 200, renamed.text
        with SessionLocal() as db:
            group = db.get(WorkGroup, created["id"])
            assert group.name == "热力追踪夜班组" and group.code == created["code"]
        # Joining a group without leaders is allowed and returns a hint.
        joined = client.put(f"/api/hr/employees/{employee_id('CMTEST02')}", json={"group_id": created["id"], "reason": "无负责人小组"})
        assert joined.status_code == 200, joined.text
        assert "暂时无人复核" in joined.json()["warnings"][0]


def test_acting_leader_inside_the_group_is_reviewed_by_its_formal_leader() -> None:
    with TestClient(app) as client:
        group_id = ta_group_id()
        ta_id = employee_id("TATEST01")
        login(client, "HR01", "HR123")
        joined = client.put(f"/api/hr/employees/{ta_id}", json={"group_id": group_id, "reason": "代理主管归入所代理的组"})
        assert joined.status_code == 200, joined.text
        with SessionLocal() as db:
            assert current_leader_for_employee(db, ta_id).employee_no == "TAGSMTEST01"

        login(client, "TATEST01")
        own = self_recognize(client, "GSMTEST01", "acting-own")
        assert own not in {row["id"] for row in client.get("/api/reviews").json()["items"]}
        login(client, "TAGSMTEST01")
        assert own in {row["id"] for row in client.get("/api/reviews").json()["items"]}

        login(client, "HR01", "HR123")
        # A group may lose its 主管; saving succeeds with a hint.
        removed = set_leaders(client, group_id, None, "TATEST01")
        assert removed.status_code == 200, removed.text
        assert "本人的签卡暂时无人复核" in removed.json()["warnings"][0]
        with SessionLocal() as db:
            assert current_leader_for_employee(db, ta_id) is None
        ended = set_leaders(client, group_id, "TAGSMTEST01", None)
        assert ended.status_code == 200, ended.text
        with SessionLocal() as db:
            assert current_leader_for_employee(db, employee_id("CMTEST01")).employee_no == "TAGSMTEST01"
            assert group_id not in {group.id for group in groups_led_by(db, ta_id)}
            assert group_id in {group.id for group in groups_led_by(db, employee_id("TAGSMTEST01"))}


def test_ta_gsm_reviews_own_group_without_an_effective_acting_leader(monkeypatch) -> None:
    from app import v2_auth

    monkeypatch.setattr(v2_auth, "maybe_process_role_expirations", lambda db: None)
    with TestClient(app) as client, TestClient(app) as proxy:
        group_id = ta_group_id()
        member_id, acting_id = employee_id("CMTEST01"), employee_id("TATEST01")

        def queue_ids(reviewer=client):
            response = reviewer.get("/api/reviews")
            assert response.status_code == 200, response.text
            return {row["id"] for row in response.json()["items"]}

        def todo_details(reviewer):
            response = reviewer.get("/api/action-center")
            assert response.status_code == 200, response.text
            count = sum(item["count"] for item in response.json()["items"] if item["type"] == "recognition_review")
            response = reviewer.get("/api/action-center/recognition_review/details")
            assert response.status_code == 200, response.text
            details = {row["id"]: row for row in response.json()["items"]}
            assert count == len(details)
            assert set(details) == queue_ids(reviewer)
            return details

        login(client, "HR01", "HR123")
        response = set_leaders(client, group_id, "TAGSMTEST01", "TATEST01")
        assert response.status_code == 200, response.text
        response = set_leaders(client, group_id, "TAGSMTEST01", None)
        assert response.status_code == 200, response.text
        login(client, "TRTEST01")
        unstaffed = self_recognize(client, "SUPTEST01", "ta-gsm-no-acting")
        login(client, "TAGSMTEST01")
        assert unstaffed in queue_ids()
        assert todo_details(client)[unstaffed]["reviewer_no"] == "TAGSMTEST01"
        assert client.post(f"/api/reviews/{unstaffed}", json={"action": "confirm"}).status_code == 200

        login(client, "HR01", "HR123")
        response = set_leaders(client, group_id, "TAGSMTEST01", "TATEST01")
        assert response.status_code == 200, response.text
        login(client, "CMTEST01")
        handoff = self_recognize(client, "GSMTEST01", "ta-gsm-expiry-handoff")
        login(proxy, "TATEST01")
        assert todo_details(proxy)[handoff]["reviewer_no"] == "TATEST01"
        login(client, "TAGSMTEST01")
        assert handoff not in todo_details(client)
        assert client.post(f"/api/reviews/{handoff}", json={"action": "confirm"}).status_code == 404
        roster = client.get("/api/member-score-summary").json()["rows"]
        assert member_id in {row["employee_id"] for row in roster}
        identity = client.get("/api/me").json()
        assert identity["role_code"] == "TA_GSM" and identity["base_role_code"] == "SUPERVISOR"
        assert {"id": group_id, "name": "热力追踪B组", "leader_type": "formal"} in identity["led_groups"]

        with SessionLocal() as db:
            role_id = db.query(Role.id).filter_by(code="TA_SUPERVISOR").scalar()
            duty = db.query(EmployeeActingDuty).filter_by(employee_id=acting_id, role_id=role_id, status="active").one()
            duty.ends_on = date.today().isoformat()
            db.commit()
        assert handoff not in queue_ids()
        assert handoff in todo_details(proxy)

        with SessionLocal() as db:
            duty = db.query(EmployeeActingDuty).filter_by(employee_id=acting_id, role_id=role_id, status="active").one()
            yesterday = (date.today() - timedelta(days=1)).isoformat()
            duty.starts_on = min(duty.starts_on, yesterday)
            duty.ends_on = yesterday
            db.commit()
            assignment = db.query(GroupLeaderAssignment).filter_by(
                group_id=group_id, leader_type="acting", status="active").one()
            assert assignment.ends_on is None
            assert current_leader_for_employee(db, member_id).employee_no == "TAGSMTEST01"

        assert todo_details(client)[handoff]["reviewer_no"] == "TAGSMTEST01"
        assert proxy.get("/api/action-center/recognition_review/details").status_code == 403
        assert all(item["type"] != "recognition_review" for item in proxy.get("/api/action-center").json()["items"])
        assert proxy.post(f"/api/reviews/{handoff}", json={"action": "confirm"}).status_code == 403
        assert client.post(f"/api/reviews/{handoff}", json={"action": "confirm"}).status_code == 200
        assert handoff not in todo_details(client)


def test_circle_hr_delegates_group_reviews_to_a_formal_gsm() -> None:
    from datetime import datetime

    from app.services.review_followup import pending_reviews_for_management
    from app.services.role_lifecycle import process_role_expirations
    from app.v2_models import RecognitionRecord

    with TestClient(app) as hr, TestClient(app) as gsm, TestClient(app) as member:
        login(hr, "HR01", "HR123")
        circle_id = heat_circle_id(hr)
        other_circle = next(row["id"] for row in hr.get("/api/options").json()["employee_circles"] if row["id"] != circle_id)
        foreign = hr.post("/api/hr/groups", json={"attraction_id": other_circle}).json()["id"]
        gsm_id = employee_id("GSMTEST01")
        moved = hr.put(f"/api/hr/employees/{gsm_id}", json={"attraction_id": other_circle})
        assert moved.status_code == 200, moved.text
        assert set_leaders(hr, foreign, "SUPTEST01", None).status_code == 400
        assert set_leaders(hr, foreign, None, "TATEST01").status_code == 400
        hr_id = employee_id("HR-HEAT")
        password = hr.post(f"/api/admin/circle-hr-accounts/{hr_id}/reset-password").json()["temporary_password"]
        login(hr, "HR-HEAT", password)
        assert hr.post("/api/password", json={"current_password": password, "new_password": "HeatTest123", "confirm_password": "HeatTest123"}).status_code == 200

        group_id = ta_group_id()
        formal_id = employee_id("TAGSMTEST01")
        before = hr.get("/api/hr/groups").json()["circles"]
        assert [circle["id"] for circle in before] == [circle_id]
        candidate = next(row for row in before[0]["acting_candidates"] if row["id"] == gsm_id)
        assert candidate["gsm_circle_name"] and candidate["gsm_circle_name"] != before[0]["name"]
        assert foreign not in {row["id"] for row in before[0]["groups"]}
        assert formal_id not in {row["id"] for row in before[0]["acting_candidates"]}
        assert set_leaders(hr, foreign, None, "GSMTEST01").status_code == 403
        assert hr.put(f"/api/hr/employees/{gsm_id}", json={"role_code": "CM"}).status_code == 403

        login(gsm, "GSMTEST01")
        original = gsm.get("/api/me").json()
        assert gsm.get("/api/reviews").status_code == 403
        login(member, "CMTEST01")
        pending = self_recognize(member, "AMTEST01", "gsm-delegation-group")
        request = member.post("/api/learning/requests", json={"circle_id": other_circle, "reason": "跨圈学习"})
        assert request.status_code == 200, request.text
        login(member, "CMTEST02")
        external = self_recognize(member, "SUPTEST01", "gsm-delegation-other")

        saved = set_leaders(hr, group_id, "TAGSMTEST01", "GSMTEST01")
        assert saved.status_code == 200, saved.text
        with SessionLocal() as db:
            process_role_expirations(db)
            assert db.get(RecognitionRecord, pending).assigned_reviewer_id == gsm_id
            ownership = {entry.row.id: entry.reviewer for entry in pending_reviews_for_management(db, datetime.now())}
            assert ownership[pending].id == gsm_id
        identity = gsm.get("/api/me").json()
        assert identity["role_code"] == identity["base_role_code"] == "GSM" and not identity["duty_role_codes"]
        assert set(identity["permissions"]) == set(original["permissions"]) | {"MEMBER_RECORDS", "REVIEW_DIRECT"}
        assert gsm.get("/api/supervisor-reviews").status_code == 200
        assert {item["id"] for item in gsm.get("/api/reviews").json()["items"]} >= {pending}
        detail = gsm.get("/api/action-center/recognition_review/details").json()["items"]
        assert pending in {row["id"] for row in detail} and external not in {row["id"] for row in detail}
        assert gsm.post(f"/api/reviews/{external}", json={"action": "confirm"}).status_code == 404
        requests = gsm.get("/api/learning/requests").json()["items"]
        learning = next(row for row in requests if row["employee_no"] == "CMTEST01")
        assert gsm.post(f"/api/learning/requests/{learning['id']}/decision", json={"expected_version": learning["generation"], "action":"approve"}).status_code == 200
        assert hr.post("/api/hr/groups", json={"attraction_id": circle_id, "acting_id": gsm_id}).status_code == 400

        login(member, "TAGSMTEST01")
        assert employee_id("CMTEST01") in {row["employee_id"] for row in member.get("/api/member-score-summary").json()["rows"]}
        assert member.post(f"/api/reviews/{pending}", json={"action": "confirm"}).status_code == 404
        assert gsm.post(f"/api/reviews/{pending}", json={"action": "confirm"}).status_code == 200
        latest = gsm.get("/api/reviews", params={"view": "history", "record_id": pending}).json()["items"][0]
        restored = gsm.post(f"/api/reviews/{pending}", json={"action": "restore", "expected_revision": latest["review_revision"]})
        assert restored.status_code == 200
        assert set_leaders(hr, group_id, "TAGSMTEST01", None).status_code == 200
        assert gsm.get("/api/reviews").status_code == 403
        assert gsm.get("/api/member-score-summary").status_code == 403
        assert gsm.get("/api/supervisor-reviews").status_code == 200
        assert member.post(f"/api/reviews/{pending}", json={"action": "confirm"}).status_code == 409
        fresh = member.get("/api/reviews", params={"record_id": pending}).json()["items"][0]
        assert member.post(f"/api/reviews/{pending}", json={"action": "confirm", "expected_revision": fresh["review_revision"]}).status_code == 200
        with SessionLocal() as db:
            assert db.get(RecognitionRecord, pending).assigned_reviewer_id == formal_id

        assert set_leaders(hr, group_id, "TAGSMTEST01", "GSMTEST01").status_code == 200
        login(hr, "HR01", "HR123")
        assert hr.put(f"/api/hr/employees/{gsm_id}", json={"attraction_id": circle_id}).status_code == 200
        assert gsm.get("/api/reviews").status_code == 403

        assert set_leaders(hr, group_id, None, "GSMTEST01").status_code == 200
        disabled = hr.put(f"/api/hr/employees/{gsm_id}", json={"account_enabled": False})
        assert disabled.status_code == 200 and any("没有负责人" in msg for msg in disabled.json()["warnings"])
        with SessionLocal() as db:
            assert current_leader_for_employee(db, employee_id("CMTEST01")) is None
        assert set_leaders(hr, group_id, None, "GSMTEST01").status_code == 400
        assert hr.put(f"/api/hr/employees/{gsm_id}", json={"account_enabled": True}).status_code == 200
        assert gsm.get("/api/reviews").status_code == 403
