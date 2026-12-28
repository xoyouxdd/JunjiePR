"""Frontline picker searches with real role filters and synthetic identities."""
from datetime import date
import os
from pathlib import Path
import tempfile

import pytest
from fastapi.testclient import TestClient

ROOT = Path(tempfile.mkdtemp(prefix="fz-pinyin-"))
os.environ.update(RECOGNITION_V2_DATA_DIR=str(ROOT), RECOGNITION_ENABLE_TEST_ACCOUNTS="1",
                  RECOGNITION_TEST_DEFAULT_PASSWORD="1234", RECOGNITION_TEST_ADMIN_PASSWORD="HR123")

from app.database.connection import DB_PATH, SessionLocal
from app.employee_pinyin import pinyin_rank
from app.main import app
from app.v2_models import Attraction, Employee, EmployeeRoleAssignment, RecognitionRecord, Role, UserAccount


def login(c, no):
    r = c.post("/api/login", json={"employee_no": no, "password": "1234"})
    assert r.status_code == 200, r.text


@pytest.fixture(scope="module")
def client():
    assert DB_PATH.resolve().parent == ROOT.resolve()
    with TestClient(app) as c:
        login(c, "TATEST01")
        with SessionLocal() as db:
            cm = db.query(Employee).filter_by(employee_no="CMTEST01").one()
            cm.name = "张小林"
            role = db.query(Role).filter_by(code="TR").one()
            password_hash = db.query(UserAccount).filter_by(employee_id=cm.id).one().password_hash
            names = ["赵晓琳", "Jack, 单小木", "ZXL", "Xzxl", "周小林子", "曾雨"] + ["曾雨欣"] * 36
            for i, name in enumerate(names):
                person = Employee(employee_no=f"091{i:04d}", name=name, attraction_id=cm.attraction_id,
                                  is_active=True, hired_on="2020-01-01")
                db.add(person)
                db.flush()
                db.add(EmployeeRoleAssignment(employee_id=person.id, role_id=role.id,
                                              starts_on="2020-01-01", status="active"))
                db.add(UserAccount(employee_id=person.id, login_account=person.employee_no,
                                   password_hash=password_hash, enabled=True))
            db.commit()
        yield c


def search(c, keyword, usage="recognition", **params):
    response = c.get("/api/employee-targets", params={"usage": usage, "keyword": keyword, **params})
    assert response.status_code == 200, response.text
    return response.json()


def test_rank_and_coverage_before_limit(client):
    result = search(client, "ZXL")
    numbers = [x["employee_no"] for x in result["items"]]
    assert numbers[:2] == ["0910002", "0910003"]
    assert set(numbers[2:4]) == {"CMTEST01", "0910000"}
    assert numbers[4:] == ["0910004"]
    assert result["total"] == 5
    assert search(client, "zXl", limit=1)["total"] == 5
    large = search(client, "zy", limit=30)
    assert large["total"] == 37 and len(large["items"]) == 30
    assert large["items"][0]["name"] == "曾雨"
    assert search(client, "zhangxiaol")["items"][0]["employee_no"] == "CMTEST01"
    assert search(client, "ZhangXiaoLin")["items"] == search(client, "张小林")["items"]
    assert search(client, "sxm")["items"] == search(client, "Jack")["items"]
    assert search(client, "shanxiaomu")["items"] == search(client, "00910001")["items"]
    assert search(client, "zh")["items"]
    assert "CMTEST01" not in {x["employee_no"] for x in search(client, "z")["items"]}
    for word in ("%", "_", "z%", "zx_", "z1"):
        assert not search(client, word)["items"]


def test_names_and_eligibility_not_cached_as_results(client):
    person = search(client, "sxm")["items"][0]
    with SessionLocal() as db:
        employee = db.get(Employee, person["id"])
        account = db.query(UserAccount).filter_by(employee_id=employee.id).one()
        employee.name = "郭子涵"
        db.commit()
        try:
            assert not search(client, "sxm")["items"]
            assert search(client, "gzh")["items"][0]["id"] == employee.id
            account.enabled = False
            db.commit()
            assert search(client, "gzh")["total"] == 0
            account.enabled = True
            employee.is_active = False
            db.commit()
            assert search(client, "gzh")["total"] == 0
        finally:
            employee.is_active, employee.name, account.enabled = True, person["name"], True
            db.commit()


def test_no_pinyin_outside_target_scope_or_role(client):
    assert not search(client, "zhangxiaolin", scope="other")["items"]
    with TestClient(app) as ordinary:
        login(ordinary, "CMTEST01")
        for usage in ("recognition", "deduction", "attendance"):
            r = ordinary.get("/api/employee-targets", params={"keyword": "zxl", "usage": usage})
            assert r.status_code == 403
    with TestClient(app) as manager:
        login(manager, "GSMTEST01")
        for usage in ("poc", "loa"):
            assert search(manager, "张小林", usage)["items"]
            assert not search(manager, "zhangxiaolin", usage)["items"]
        assert search(manager, "测试主管", scope="supervisor")["items"]
        assert not search(manager, "ceshizhuguan", scope="supervisor")["items"]
        assert not search(manager, "", "deduction")["items"]


def test_pinyin_follows_circle_and_role_changes(client):
    match = search(client, "shanxiaomu")["items"][0]
    home = match["attraction_id"]
    with SessionLocal() as db:
        person = db.get(Employee, match["id"])
        role = db.query(EmployeeRoleAssignment).filter_by(employee_id=person.id).one()
        foreign = db.query(Attraction).filter_by(name="矮人迷宫").one().id
        assert foreign != home
        try:
            person.attraction_id = foreign
            db.commit()
            assert search(client, "sxm", "deduction", attraction_id=foreign)["total"] == 0
            person.attraction_id = home
            role.ends_on = "2021-01-01"
            db.commit()
            assert search(client, "sxm", "deduction")["total"] == 0
        finally:
            person.attraction_id, role.ends_on = home, None
            db.commit()
    assert search(client, "sxm", "deduction")["items"][0]["id"] == match["id"]


def test_pinyin_selection_and_numeric_selection_share_one_write(client):
    by_id = search(client, "CMTEST01")["items"][0]
    by_pinyin = search(client, "zhangxiaolin")["items"][0]
    assert by_id == by_pinyin
    options = client.get("/api/options").json()
    data = dict(recognition_date=date.today().isoformat(), content="拼音选人同键重试",
                occurred_attraction_id=next(v["id"] for v in options["recognition_venues"] if v["name"] == "热力追踪"),
                recognition_type_id=next(k["id"] for k in options["recognition_types"] if k["code"] == "SAFETY"),
                recognizer_employee_id=client.get("/api/me").json()["id"], idempotency_key="pinyin-recognition-001")
    ids = []
    for selected in (by_pinyin, by_id):
        r = client.post("/api/recognitions", data={**data, "employee_id": selected["id"]})
        assert r.status_code == 200, r.text
        ids.append(r.json()["record"]["id"])
    assert ids[0] == ids[1]
    with SessionLocal() as db:
        row = db.query(RecognitionRecord).filter_by(content=data["content"]).one()
        assert (row.employee_id, row.employee_name) == (by_id["id"], "张小林")
        account = db.query(UserAccount).filter_by(employee_id=by_id["id"]).one()
        account.enabled = False
        db.commit()
        try:
            stale = {**data, "employee_id": by_pinyin["id"], "idempotency_key": "pinyin-stale-002",
                     "content": "选中后账号已停用"}
            rejected = client.post("/api/recognitions", data=stale)
            assert rejected.status_code == 400 and "账号启用" in rejected.text
            assert not db.query(RecognitionRecord).filter_by(content=stale["content"]).first()
        finally:
            account.enabled = True
            db.commit()


def test_conversion_failure_does_not_break_literal_search(client, monkeypatch):
    from app import employee_pinyin

    def fail(_name):
        raise ValueError("invalid reading")

    monkeypatch.setattr(employee_pinyin, "_keys", fail)
    assert pinyin_rank("张小林", "zxl") is None
    assert [r["name"] for r in search(client, "ZXL")["items"]] == ["ZXL", "Xzxl"]
