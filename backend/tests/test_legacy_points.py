import json

import pytest
from fastapi.testclient import TestClient

from test_supervisor_performance import SessionLocal, app, employee_id, login
from app.activity_points_models import ActivityPointsEntry, LegacyPointsBalance
from app.v2_models import AuditLog, Employee, RecognitionRecord


TARGETS = "/api/activity-points/manual/targets"
GRANT = "/api/activity-points/manual"


def login_admin(client):
    response = client.post("/api/login", json={"employee_no": "HR01", "password": "HR123"})
    assert response.status_code == 200, response.text


def test_old_import_api_removed_and_only_highest_admin_can_search_or_grant():
    with TestClient(app) as client:
        payload = {"employee_id": employee_id("CMTEST01"), "points": 5, "note": "复核", "idempotency_key": "scope"}
        assert client.get(TARGETS, params={"keyword": "CM"}).status_code == 401
        for account in ("GSMTEST01", "TAGSMTEST01", "AMTEST01", "OMTEST01", "SUPTEST01", "CMTEST01"):
            login(client, account)
            assert client.get(TARGETS, params={"keyword": "CM"}).status_code == 403
            assert client.post(GRANT, json=payload).status_code == 403
        for method, route in (("GET", "options"), ("GET", "roster"), ("POST", "export"), ("POST", "preview"), ("POST", "apply")):
            assert client.request(method, f"/api/activity-points/legacy/{route}").status_code == 404


def test_admin_search_by_name_and_number_with_optional_circle():
    with TestClient(app) as client:
        login_admin(client)
        target = employee_id("CMTEST01")
        by_name = client.get(TARGETS, params={"keyword": "测试CM甲"})
        assert by_name.headers["cache-control"] == "private, no-store"
        (row,) = by_name.json()["items"]
        assert row["id"] == target
        assert client.get(TARGETS, params={"keyword": "CMTEST01", "attraction_id": row["attraction_id"]}).json()["items"] == [row]
        for params in ({"keyword": ""}, {"keyword": "最高管理员"}, {"keyword": "%"}, {"keyword": "CMTEST01", "attraction_id": 999999}):
            assert client.get(TARGETS, params=params).json() == {"items": [], "total": 0}


def test_grant_adds_to_prior_history_and_replays_without_minting_more_points():
    with TestClient(app) as client:
        eid, actor = employee_id("CMTEST02"), employee_id("HR01")
        with SessionLocal() as db:
            existing = ActivityPointsEntry(employee_id=eid, revision=1, delta=12, kind="legacy_import",
                origin="legacy_import", business_date="2026-11-01", detail_json='{"category":"历史积点补录"}')
            db.add(existing)
            db.add(LegacyPointsBalance(employee_id=eid, total=12, revision=1, updated_by=actor))
            recognition_count = db.query(RecognitionRecord).count()
            db.commit()

        login_admin(client)
        payload = {"employee_id": eid, "points": 5, "note": " 纸卡核对 ", "idempotency_key": "manual-grant"}
        original = client.post(GRANT, json=payload)
        assert original.status_code == 200, original.text
        result = original.json()
        assert result["points"] == 5 and result["total"] == 17
        assert client.post(GRANT, json=payload).json() == result
        assert client.post(GRANT, json={**payload, "points": 10}).status_code == 409
        second = client.post(GRANT, json={**payload, "idempotency_key": "manual-grant-next"})
        assert second.json()["total"] == 22
        assert client.post(GRANT, json=payload).json() == result
        with SessionLocal() as db:
            balance = db.get(LegacyPointsBalance, eid)
            assert (balance.total, balance.revision) == (22, 3)
            entry = db.get(ActivityPointsEntry, result["entry_id"])
            assert entry.employee_id == eid and entry.recognition_id is None
            assert json.loads(entry.detail_json)["note"] == "纸卡核对"
            audit = db.query(AuditLog).filter_by(action="单人积点补录", entity_id=str(entry.id)).one()
            assert audit.operator_id == actor and audit.attraction_id == db.get(Employee, eid).attraction_id
            assert json.loads(audit.before_json) == {"total": 12}
            assert db.query(RecognitionRecord).count() == recognition_count

        login(client, "CMTEST02")
        card = client.get("/api/activity-points/me").json()
        assert card["earned"] == card["available"] == 22
        assert [item["delta"] for item in card["items"]] == [5, 5, 12]


@pytest.mark.parametrize("update,status", [
    ({"note": " "}, 422), ({"points": 0}, 422), ({"points": -1}, 422),
    ({"points": 1.5}, 422), ({"points": True}, 422), ({"points": 1_000_001}, 422),
    ({"employee_id": 999999}, 404), ({"idempotency_key": ""}, 422),
])
def test_invalid_grants_do_not_write(update, status):
    with TestClient(app) as client:
        login_admin(client)
        payload = {"employee_id": employee_id("CMTEST01"), "points": 5, "note": "复核", "idempotency_key": "invalid-grant"}
        assert client.post(GRANT, json={**payload, **update}).status_code == status
        with SessionLocal() as db:
            assert db.get(LegacyPointsBalance, payload["employee_id"]) is None
