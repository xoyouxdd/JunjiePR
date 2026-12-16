"""Real guest-letter, PR, and prize flows against an isolated SQLite database."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import date, datetime, timedelta
from io import BytesIO
from uuid import uuid4

import fitz
import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker


PREFIX = "/api/guest-letters"


def ok(response):
    assert response.is_success, response.text
    return response.json()


def get(client, path="", **options):
    return ok(client.get(PREFIX + path, **options))


def post(client, path, payload=None):
    return ok(client.post(PREFIX + path, json=payload))


def change(client, path, payload):
    return ok(client.put(PREFIX + path, json=payload))


def key():
    return uuid4().hex


def login(client, employee_no, password="1234"):
    ok(client.post("/api/login", json={"employee_no": employee_no, "password": password}))
    return ok(client.get("/api/me"))


@pytest.fixture
def system(tmp_path, monkeypatch):
    monkeypatch.setenv("RECOGNITION_ENVIRONMENT", "test")
    monkeypatch.setenv("RECOGNITION_V2_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("RECOGNITION_BACKUP_HEALTH_STATUS_FILE", raising=False)
    monkeypatch.setenv("RECOGNITION_ENABLE_TEST_ACCOUNTS", "1")
    monkeypatch.setenv("RECOGNITION_TEST_DEFAULT_PASSWORD", "1234")
    monkeypatch.setenv("RECOGNITION_TEST_ADMIN_PASSWORD", "HR123")

    from app.database.accounts import seed_test_accounts
    from app.database.connection import Base, get_db
    from app.database.reference_data import seed_reference_data
    from app.main import app
    from app.v2_crypto import hash_password
    from app.v2_models import Attraction, Employee, EmployeeRoleAssignment, Role, UserAccount
    from app.warehouse.models import seed_positions

    engine = create_engine(f"sqlite:///{(tmp_path / 'guest-letter-test.db').as_posix()}")

    @event.listens_for(engine, "connect")
    def sqlite_pragmas(connection, _):
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA journal_mode=WAL")

    factory = sessionmaker(bind=engine, autoflush=False)
    Base.metadata.create_all(engine)
    with factory() as db:
        seed_reference_data(db)
        seed_test_accounts(db)
        seed_positions(db)
        home = db.query(Attraction).filter_by(name="热力追踪").one()
        other = Employee(employee_no="GSMTEST02", name="测试普通GSM", attraction_id=home.id, is_active=True)
        db.add(other)
        db.flush()
        db.add(EmployeeRoleAssignment(
            employee_id=other.id, role_id=db.query(Role).filter_by(code="GSM").one().id,
            assignment_type="permanent", starts_on=date.today().isoformat(), status="active", reason="测试",
        ))
        db.add(UserAccount(
            employee_id=other.id, login_account=other.employee_no, password_hash=hash_password("1234"),
            enabled=True, must_change_password=False,
        ))
        venue_id = db.query(Attraction).filter_by(active=True, recognition_venue=True).first().id
        db.commit()

    def isolated_db():
        with factory() as db:
            yield db

    monkeypatch.setitem(app.dependency_overrides, get_db, isolated_db)
    try:
        with ExitStack() as stack:
            clients = {}
            users = {}
            for label, account in {
                "admin": "HR01", "manager": "GSMTEST01", "other_gsm": "GSMTEST02", "acting": "TAGSMTEST01",
                "first": "CMTEST01", "second": "SUPTEST01", "other_employee": "CMTEST02",
            }.items():
                client = TestClient(app)
                stack.callback(client.close)
                clients[label] = client
                users[label] = login(client, account, "HR123" if label == "admin" else "1234")
            yield clients, users, venue_id, factory
    finally:
        engine.dispose()


def grant(clients, users):
    return change(clients["admin"], f"/admin/managers/{users['manager']['id']}", {"active": True})


def draft(venue_id, employees=(), *, title="感谢帮忙找回水杯的伙伴"):
    return {
        "title": title,
        "body": "感谢团队认真核对失物并通知我们，孩子拿回水杯后很开心。",
        "teams": ["景点运营组", "游客服务组"],
        "employee_ids": list(employees),
        "occurred_attraction_id": venue_id,
        "recognition_date": date.today().isoformat(),
    }


def publish_payload(manager, draft_payload, *, request_id=None):
    preview = post(manager, "/admin/preview", draft_payload)
    return preview, {**draft_payload, "preview_token": preview["preview_token"], "request_id": request_id or key()}


def publish(manager, draft_payload):
    preview, payload = publish_payload(manager, draft_payload)
    return preview, post(manager, "/admin/publish", payload)


def stock(manager, name="礼仪纪念本", quantity=1):
    return post(manager, "/admin/stock", {"name": name, "quantity": quantity, "request_id": key()})


def tasks(client):
    return [item for item in ok(client.get("/api/action-center"))["items"] if item["type"] == "guest_letter_reward"]


def recognition_score(client):
    return ok(client.get("/api/dashboard"))["recognition_score"]


def reward_by_employee(entries):
    return {entry["employee_id"]: entry for entry in entries}


def stock_entry(manager, name="礼仪纪念本"):
    return next(row for row in get(manager, "/admin/stock")["items"] if row["name"] == name)


def excel_text(response):
    workbook = load_workbook(BytesIO(response.content), read_only=True, data_only=True)
    try:
        return "\n".join(str(value) for sheet in workbook for row in sheet.values for value in row if value is not None)
    finally:
        workbook.close()


def test_explicit_grant_limits_management_to_regular_formal_gsm(system):
    clients, users, venue, _ = system
    manager = clients["manager"]
    assert not users["manager"]["guest_letter_manage"]
    assert users["first"]["guest_letter_access"] and not users["first"]["guest_letter_manage"]
    assert users["admin"]["guest_letter_assign"]
    assert manager.get(PREFIX + "/admin/ledger").status_code == 403
    assert clients["first"].get(PREFIX + "/admin/managers").status_code == 403
    assert manager.put(PREFIX + f"/admin/managers/{users['manager']['id']}", json={"active": True}).status_code == 403

    admin = clients["admin"]
    candidates = get(admin, "/admin/manager-candidates", params={"q": "GSMTEST"})["items"]
    assert users["manager"]["id"] in {entry["id"] for entry in candidates}
    acting_id = users["acting"]["id"]
    assert admin.put(PREFIX + f"/admin/managers/{acting_id}", json={"active": True}).status_code in {400, 403, 409}
    grant(clients, users)
    assert ok(manager.get("/api/me"))["guest_letter_manage"]
    assert users["manager"]["id"] in {entry["id"] for entry in get(admin, "/admin/managers")["items"]}
    for user in ("other_gsm", "acting", "first"):
        assert clients[user].post(PREFIX + "/admin/preview", json=draft(venue)).status_code == 403
        assert clients[user].get(PREFIX + "/admin/ledger.xlsx").status_code == 403

    change(admin, f"/admin/managers/{users['manager']['id']}", {"active": False})
    assert not ok(manager.get("/api/me"))["guest_letter_manage"]
    assert manager.get(PREFIX + "/admin/stock").status_code == 403


def test_publish_pr_draw_dispatch_and_private_history_are_one_workflow(system):
    clients, users, venue, _ = system
    grant(clients, users)
    manager, first, second, other = (clients[name] for name in ("manager", "first", "second", "other_employee"))
    first_id, second_id = users["first"]["id"], users["second"]["id"]
    before_first, before_second = recognition_score(first), recognition_score(second)
    stock(manager)
    preview, payload = publish_payload(manager, draft(venue, (first_id, second_id)))
    previews = reward_by_employee(preview["items"])
    assert preview["available_stock"] == 1
    assert previews[first_id]["pr"]["points"] == 3 and previews[first_id]["reward_status"] == "ready"
    assert previews[second_id]["pr"]["points"] == 3 and previews[second_id]["reward_status"] == "waiting_stock"
    result = post(manager, "/admin/publish", payload)
    letter_id = result["id"]
    first_reward, second_reward = (reward_by_employee(result["rewards"])[who] for who in (first_id, second_id))
    retried = post(manager, "/admin/publish", payload)
    assert retried["id"] == letter_id and retried["duplicate"]
    assert [row["id"] for row in get(first)["items"]] == [letter_id]
    assert recognition_score(first) == pytest.approx(before_first + 3)
    assert recognition_score(second) == pytest.approx(before_second + 3)
    assert len(tasks(first)) == 1 and tasks(first)[0]["tab"] == "guestLetters"
    assert tasks(second) == [] and tasks(other) == []

    assert get(first)["unread_count"] == 1 and get(other)["unread_count"] == 1
    public = get(other, f"/{letter_id}")
    assert public["teams"] == payload["teams"]
    assert "CMTEST01" not in str(public) and "SUPTEST01" not in str(public)
    post(first, f"/{letter_id}/read")
    assert get(first)["unread_count"] == 0 and get(other)["unread_count"] == 1
    change(first, f"/{letter_id}/like", {"active": True})
    change(first, f"/{letter_id}/like", {"active": True})
    change(first, f"/{letter_id}/save", {"active": True})
    own_item, = get(first, params={"saved": True})["items"]
    assert own_item["id"] == letter_id and own_item["liked"] and own_item["saved"] and own_item["is_read"]
    other_item, = get(other)["items"]
    assert other_item["like_count"] == 1 and not other_item["liked"] and not other_item["saved"]
    assert get(other, params={"saved": True})["items"] == []

    first_path = f"/me/rewards/{first_reward['id']}"
    assert other.post(PREFIX + first_path + "/draw").status_code == 404
    assert other.post(PREFIX + first_path + "/code").status_code == 404
    draw = post(first, first_path + "/draw")
    assert draw["status"] == "drawn" and draw["prize_name"] == "礼仪纪念本"
    assert post(first, first_path + "/draw")["prize_name"] == draw["prize_name"]
    reserved = stock_entry(manager)
    assert reserved["on_hand"] == reserved["reserved"] == 1 and reserved["available"] == 0
    code = post(first, first_path + "/code")["code"]
    assert len(code) >= 6
    assert code not in str(get(first, "/me/rewards")) and code not in str(get(manager, "/admin/ledger"))
    verified = post(manager, "/admin/verify", {"code": code})
    assert verified["id"] == first_reward["id"] and verified["employee_id"] == first_id
    wrong_reward_url = PREFIX + f"/admin/rewards/{second_reward['id']}/issue"
    assert manager.post(wrong_reward_url, json={"code": code, "delivered": True}).status_code == 409
    issue_url = f"/admin/rewards/{first_reward['id']}/issue"
    assert manager.post(PREFIX + issue_url, json={"code": code, "delivered": False}).status_code >= 400
    receipt = post(manager, issue_url, {"code": code, "delivered": True})
    assert receipt["status"] == "issued" and receipt["receipt_id"] and receipt["receipt_no"]
    assert post(manager, issue_url, {"code": code, "delivered": True})["receipt_id"] == receipt["receipt_id"]
    dispatched = stock_entry(manager)
    assert dispatched["on_hand"] == dispatched["reserved"] == dispatched["available"] == 0
    assert tasks(first) == []
    assert manager.post(PREFIX + "/admin/verify", json={"code": code}).status_code == 404
    assert not get(second, "/me/receipts")["items"]
    assert not get(other, "/me/receipts")["items"]
    history, ledger = get(first, "/me/receipts")["items"], get(manager, "/admin/ledger", params={"status": "issued"})["items"]
    assert len(history) == len(ledger) == 1
    for field in ("receipt_id", "receipt_no", "issued_at", "prize_name", "quantity", "employee_id", "letter_id"):
        assert history[0][field] == ledger[0][field] == receipt[field]

    ledger_excel = manager.get(PREFIX + "/admin/ledger.xlsx", params={"status": "issued"})
    assert ledger_excel.is_success and ledger_excel.headers["content-type"].endswith("spreadsheetml.sheet")
    excel = excel_text(ledger_excel)
    assert receipt["receipt_no"] in excel and "礼仪纪念本" in excel
    pdf_path = PREFIX + f"/admin/receipts/{receipt['receipt_id']}.pdf"
    document = manager.get(pdf_path)
    assert document.is_success and document.headers["content-type"].startswith("application/pdf")
    with fitz.open(stream=document.content, filetype="pdf") as pdf:
        assert receipt["receipt_no"] in "\n".join(page.get_text() for page in pdf)
    assert first.get(pdf_path).status_code == 403
    assert first.get(PREFIX + "/admin/ledger.xlsx").status_code == 403

    stock(manager, "主题徽章")
    release_path = f"/admin/letters/{letter_id}/release"
    assert post(manager, release_path)["released"] == 1
    assert post(manager, release_path)["released"] == 0
    assert len(tasks(second)) == 1
    assert get(second, "/me/rewards")["items"][0]["id"] == second_reward["id"]
    assert post(second, f"/me/rewards/{second_reward['id']}/draw")["prize_name"] == "主题徽章"


def test_waiting_queue_keeps_old_letters_visible_and_rechecks_eligibility(system):
    from app.guest_letters import service
    from app.guest_letters.models import GuestLetter, GuestLetterReward
    from app.v2_models import UserAccount

    clients, users, venue, factory = system
    grant(clients, users)
    manager = clients["manager"]
    first, second = users["first"]["id"], users["second"]["id"]
    _, old = publish(manager, draft(venue, (first, second), title="等候时间最长"))
    _, new = publish(manager, draft(venue, (first,), title="另一封"))
    path = "/admin/letters?waiting_only=true&page_size=1"
    assert clients["first"].get(PREFIX + path).status_code == 403
    assert clients["other_gsm"].get(PREFIX + path).status_code == 403
    with factory() as db:
        earlier = service.now() - timedelta(days=31)
        db.query(GuestLetterReward).filter_by(letter_id=old["id"]).update({"created_at": earlier})
        for i in range(25):
            db.add(GuestLetter(title=f"已处理{i}", body="不应出现在待补发列表", teams_json="[]",
                recognition_date=date.today().isoformat(), publisher_employee_id=users["manager"]["id"],
                publisher_name="测试", published_at=service.now()))
        db.commit()
    queue = get(manager, path)
    assert (queue["total"], queue["waiting_total"], queue["oldest_days"]) == (2, 3, 31)
    assert queue["items"][0]["id"] == old["id"] and queue["items"][0]["waiting_count"] == 2
    assert "body" not in queue["items"][0] and queue["stock"]["available_stock"] == 0
    assert get(manager, path+"&page=2")["items"][0]["id"] == new["id"]
    assert get(manager, "/admin/letters")["total"] == 27
    stock(manager, quantity=1)
    assert get(manager, path)["waiting_total"] == 3 and not tasks(clients["first"])
    with factory() as db:
        db.query(UserAccount).filter_by(employee_id=first).update({"enabled":False})
        db.commit()
    url = f"/admin/letters/{old['id']}/release"
    result = post(manager, url)
    assert (result["released"], result["waiting"], result["ineligible"]) == (1, 1, 1)
    assert post(manager, url)["released"] == 0
    assert get(manager, path)["stock"]["available_stock"] == 0
    with factory() as db:
        db.query(UserAccount).filter_by(employee_id=first).update({"enabled":True})
        db.commit()
    stock(manager, quantity=2)
    assert post(manager,url)["released"] == 1
    remaining = get(manager, path+"&page=2")
    assert remaining["page"] == 1 and remaining["items"][0]["id"] == new["id"]
    assert post(manager,f"/admin/letters/{new['id']}/release")["released"] == 1
    assert get(manager,path)["waiting_total"] == 0


def test_monthly_pr_and_team_only_publication_are_independent_of_per_letter_prizes(system):
    clients, users, venue, _ = system
    grant(clients, users)
    manager, employee = clients["manager"], clients["first"]
    person = users["first"]["id"]
    before = recognition_score(employee)
    stock(manager, quantity=2)
    _, initial = publish(manager, draft(venue, (person,)))
    second_preview, second = publish(manager, draft(venue, (person,), title="感谢第二次协助找寻失物"))
    assert initial["id"] != second["id"]
    assert second_preview["items"][0]["pr"]["points"] == 0
    assert {reward["letter_id"] for reward in get(employee, "/me/rewards")["items"]} == {initial["id"], second["id"]}
    assert all(reward["status"] == "ready" for reward in get(employee, "/me/rewards")["items"])
    assert recognition_score(employee) == pytest.approx(before + 3)

    _, collective = publish(manager, draft(venue, title="感谢当班所有伙伴"))
    assert collective["rewards"] == []
    assert collective["id"] in {item["id"] for item in get(clients["other_employee"])["items"]}
    assert len(get(employee, "/me/rewards")["items"]) == 2
    assert recognition_score(employee) == pytest.approx(before + 3)


def test_existing_manual_commendation_uses_the_same_monthly_pr_quota(system):
    clients, users, venue, _ = system
    grant(clients, users)
    manager, employee = clients["manager"], clients["first"]
    person = users["first"]["id"]
    before = recognition_score(employee)
    category = next(row for row in ok(manager.get("/api/options"))["recognition_types"]
                    if row["code"] == "COMMENDATION_LETTER")
    existing = ok(manager.post("/api/recognitions", data={
        "employee_id": person,
        "recognition_date": date.today().isoformat(),
        "recognition_type_id": category["id"],
        "occurred_attraction_id": venue,
        "recognizer_employee_id": "special:COMMENDATION_LETTER",
        "content": "原登记入口已有的表扬信",
        "idempotency_key": key(),
    }))
    assert existing["record"]["credited_fraction"] == 3
    stock(manager)
    preview, publication = publish(manager, draft(venue, (person,)))
    assert preview["items"][0]["pr"]["status"] == "monthly_limit"
    assert publication["rewards"][0]["status"] == "ready"
    assert recognition_score(employee) == pytest.approx(before + 3)


def test_expired_code_and_cancellation_release_the_reserved_prize_without_reversing_pr(system):
    clients, users, venue, factory = system
    grant(clients, users)
    manager, first, second = (clients[name] for name in ("manager", "first", "second"))
    first_id, second_id = users["first"]["id"], users["second"]["id"]
    stock(manager)
    _, publication = publish(manager, draft(venue, (first_id, second_id)))
    first_reward = reward_by_employee(publication["rewards"])[first_id]
    draw_url = f"/me/rewards/{first_reward['id']}/draw"
    code_url = f"/me/rewards/{first_reward['id']}/code"
    with ThreadPoolExecutor(max_workers=2) as pool:
        first_draw, second_draw = (future.result() for future in [
            pool.submit(post, first, draw_url), pool.submit(post, first, draw_url),
        ])
    assert first_draw["id"] == second_draw["id"] and first_draw["prize_name"] == second_draw["prize_name"]
    old_code = post(first, code_url)["code"]

    from app.guest_letters.models import GuestLetterReward

    with factory() as db:
        db.get(GuestLetterReward, first_reward["id"]).code_expires_at = datetime.now() - timedelta(days=1)
        db.commit()
    assert manager.post(PREFIX + "/admin/verify", json={"code": old_code}).status_code == 404
    new_code = post(first, code_url)["code"]
    assert new_code != old_code
    assert post(manager, "/admin/verify", {"code": new_code})["id"] == first_reward["id"]

    already_scored = recognition_score(first)
    cancelled = post(manager, f"/admin/rewards/{first_reward['id']}/cancel", {"reason": "核对原信后确认点名有误"})
    assert cancelled["status"] == "cancelled" and cancelled["cancel_reason"] == "核对原信后确认点名有误"
    assert manager.post(PREFIX + "/admin/verify", json={"code": new_code}).status_code == 404
    assert first.post(PREFIX + code_url).status_code >= 400
    released = stock_entry(manager)
    assert released["on_hand"] == released["available"] == 1 and released["reserved"] == 0
    assert recognition_score(first) == pytest.approx(already_scored)
    assert get(first, "/me/receipts")["items"] == [] and tasks(first) == []

    assert post(manager, f"/admin/letters/{publication['id']}/release")["released"] == 1
    second_reward = get(second, "/me/rewards")["items"][0]
    assert post(second, f"/me/rewards/{second_reward['id']}/draw")["prize_name"] == "礼仪纪念本"


def test_publish_previews_detect_stock_changes_and_request_ids_cannot_be_rebound(system):
    clients, users, venue, _ = system
    grant(clients, users)
    manager, employee = clients["manager"], clients["first"]
    _, payload = publish_payload(manager, draft(venue, (users["first"]["id"],)))
    stock(manager)
    stale = manager.post(PREFIX + "/admin/publish", json=payload)
    assert stale.status_code == 409
    assert get(employee)["items"] == []
    _, refreshed = publish_payload(manager, draft(venue, (users["first"]["id"],)), request_id=payload["request_id"])
    committed = post(manager, "/admin/publish", refreshed)
    changed = {**refreshed, "title": "与原请求不同的感谢信"}
    assert manager.post(PREFIX + "/admin/publish", json=changed).status_code == 409
    assert [row["id"] for row in get(employee)["items"]] == [committed["id"]]
