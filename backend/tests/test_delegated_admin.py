"""Isolated delegated ADMIN lifecycle, scope, revocation and rollback."""
from datetime import date

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from app.database.connection import Base, get_db, sqlite_pragmas
from app.database.reference_data import seed_reference_data
from app.routers.v2 import router
from app.v2_crypto import hash_password
from app.v2_models import Employee, AdminGrant, AuditLog, UserAccount, EmployeeRoleAssignment, Role
from app.admin_policy import MENUS


@pytest.fixture
def isolated(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path/'admin.db').as_posix()}", connect_args={"check_same_thread":False})
    event.listen(engine, "connect", sqlite_pragmas)
    Base.metadata.create_all(engine)
    sessions = sessionmaker(engine, autoflush=False)
    app = FastAPI()
    app.include_router(router)

    def local_db():
        with sessions() as db:
            yield db

    app.dependency_overrides[get_db] = local_db
    with sessions() as db:
        seed_reference_data(db)
        root = Employee(employee_no="HR01", name="合成系统管理员",is_active=True)
        db.add(root)
        db.flush()
        db.add(EmployeeRoleAssignment(employee_id=root.id,role_id=db.query(Role).filter_by(code="SYSTEM_ADMIN").one().id,
                                      starts_on=date.today().isoformat()))
        db.add(UserAccount(employee_id=root.id,login_account=root.employee_no,
                           password_hash=hash_password("fixture-admin-only"),credential_initialized=True))
        db.commit()
    try:
        yield app, sessions
    finally:
        engine.dispose()


PREFIX = "/api/admin/delegated-accounts"


def ok(r):
    assert r.status_code == 200, r.text[:500]
    return r.json()


def login(c, no="HR01", password="fixture-admin-only"):
    ok(c.post("/api/login", json=dict(employee_no=no, password=password)))


def create(c, no, role="ADMIN", **kw):
    return c.post("/api/hr/employees", json=dict(employee_no=no, name="测试"+no, role_code=role, **kw))


def test_delegated_stock_restores_only_the_main_warehouse(isolated):
    app, _ = isolated
    with TestClient(app) as hr, TestClient(app) as admin:
        login(hr)
        ok(create(hr, "9234100", admin_grant=dict(features=["stock"], circles=None)))
        login(admin, "9234100", "4100")
        ok(admin.post("/api/password", json=dict(current_password="4100", new_password="Test-4100!",
                                                 confirm_password="Test-4100!")))
        base = "/api/warehouse"
        assert ok(admin.get("/api/me"))["admin_features"] == ["stock"]
        assert ok(admin.get(base + "/bootstrap"))["permissions"]["manage_warehouse"]
        item = ok(admin.post(base + "/items", json=dict(name="委托主仓测试", unit="箱")))["id"]
        url = f"{base}/items/{item}"
        ok(admin.post(url + "/archive", json=dict(employee_no="9234100")))
        assert admin.post(url + "/restore-global?warehouse=d23", json={}).status_code == 403
        assert ok(admin.post(url + "/restore-global", json={})) == {"restored":"global"}
        assert admin.post(url + "/restore-global", json={}).status_code == 409


def test_lifecycle(isolated):
    app, SessionLocal = isolated
    with TestClient(app) as root:
        login(root)
        assert ok(root.get("/api/me"))["role_code"] == "SYSTEM_ADMIN"
        ids = [x["id"] for x in ok(root.get("/api/options"))["employee_circles"]]
        grant = dict(features=["staff"], circles=ids[:2])
        for bad in [dict(features=["SYSTEM_ADMIN"], circles=None), dict(features=[], circles=[]), dict(features=[], circles=[-1])]:
            assert create(root,"9234100", admin_grant=bad).status_code == 400
        with SessionLocal() as db:
            assert not db.query(Employee).filter_by(employee_no="9234100").first()
        row = ok(create(root,"9234100", admin_grant=grant))["employee"]
        url = PREFIX+"/"+str(row["id"])
        assert create(root,"9234100", admin_grant=grant).status_code == 400
        overview = ok(root.get(PREFIX))
        assert overview["items"][0]["features"] == ["staff"]
        assert overview["items"][0]["employee_active"] is True
        assert set(ids) <= {c["id"] for c in overview["active_circles"]}
        c = TestClient(app)
        login(c,"9234100","4100")
        assert c.get("/api/options").status_code == 403
        ok(c.post("/api/password",json=dict(current_password="4100",new_password="Test-4100!",confirm_password="Test-4100!")))
        me = ok(c.get("/api/me"))
        assert me["role_code"] == "ADMIN" and "SYSTEM_ADMIN" not in me["permissions"]
        assert set(me["admin_circles"]) == set(ids[:2])
        assert c.get(PREFIX).status_code == c.get("/api/admin/circle-hr-accounts").status_code == 403
        assert create(c,"9234101","CM").status_code == 403
        assert all(x["attraction_id"] in ids[:2] for x in ok(c.get("/api/hr/employees")))
        ok(c.get("/api/hr/organization"))
        assert c.put(url,json=dict(action="grant",revision=1,**grant)).status_code == 403
        ok(root.put(url,json=dict(action="grant",revision=1,features=[],circles=None)))
        assert c.get("/api/hr/employees").status_code == 403
        assert ok(c.get("/api/me"))["admin_features"] == []
        assert root.put(url,json=dict(action="disable",revision=1)).status_code == 409
        ok(root.put(url,json=dict(action="grant",revision=2,features=list(MENUS),circles=None)))
        assert "SYSTEM_ADMIN" not in ok(c.get("/api/me"))["permissions"]
        assert c.get(PREFIX).status_code == 403
        assert create(c,"9234101",admin_grant=grant).status_code == 403
        assert c.put("/api/hr/employees/"+str(row["id"]),json=dict(role_code="CM")).status_code == 403
        ok(root.put(url,json=dict(action="disable",revision=3)))
        assert c.get("/api/me").status_code == 401
        ok(root.put(url,json=dict(action="reset",revision=4)))
        assert not ok(root.get(PREFIX))["items"][0]["enabled"]
        ok(root.put(url,json=dict(action="enable",revision=5)))
        assert c.get("/api/me").status_code == 401
        login(c,"9234100","4100")
        assert ok(c.get("/api/me"))["must_change_password"]
        target = ok(create(root,"9234102","CM",attraction_id=ids[0]))["employee"]
        base = "/api/hr/employees/"+str(target["id"])
        ok(root.put(base,json=dict(role_code="ADMIN",admin_grant=grant)))
        with SessionLocal() as db:
            assert db.get(AdminGrant,target["id"])
            assert db.query(UserAccount).filter_by(employee_id=target["id"]).count() == 1
            assert db.query(AuditLog).filter_by(entity_type="admin_grant").count() >= 7

def test_separate_accounts_scope_and_rollback(isolated):
    app, SessionLocal = isolated
    with TestClient(app) as root:
        login(root)
        ids = [x["id"] for x in ok(root.get("/api/options"))["employee_circles"]]
        people = [ok(create(root, f"92342{i}1", "CM", attraction_id=aid))["employee"] for i,aid in enumerate(ids)]
        grant = dict(features=["plus","create","edit","data","password","loa","absence"], circles=ids[:2])
        admin = ok(create(root,"9234202", admin_grant=grant))["employee"]
        url = PREFIX+"/"+str(admin["id"])
        c = TestClient(app)
        login(c,"9234202","4202")
        ok(c.post("/api/password",json=dict(current_password="4202",new_password="Test-4202!",confirm_password="Test-4202!")))
        options = ok(c.get("/api/options"))
        assert {r["id"] for r in options["employee_circles"]} == set(ids[:2])
        assert not {"SYSTEM_ADMIN","ADMIN","HR_CIRCLE"} & {r["code"] for r in options["roles"]}
        result = ok(c.get("/api/employee-targets",params={"usage":"recognition","keyword":"92342"}))
        assert {r["id"] for r in result["items"]} == {r["id"] for r in people[:2]}
        pinyin = ok(c.get("/api/employee-targets",params={"usage":"recognition","keyword":"ceshi"}))
        assert pinyin["total"] == 2 and pinyin["items"] == result["items"]
        assert c.get("/api/employee-targets",params={"usage":"deduction","keyword":"ceshi"}).status_code == 403
        assert c.get("/api/employee-targets",params={"usage":"recognition","keyword":"ceshi","attraction_id":ids[2]}).status_code == 403
        assert c.get("/api/employee-targets",params={"usage":"deduction","keyword":"92342"}).status_code == 403
        assert c.get("/api/employee-targets",params={"usage":"recognition","keyword":"92342","attraction_id":ids[2]}).status_code == 403
        assert c.get("/api/sta-periods").status_code == 403
        assert c.get("/api/loa-periods?period_type=STA").status_code == 409
        assert c.get("/api/hr/account-status").status_code == 403
        assert c.get("/api/statistics/export?month=2026-10").status_code == 403
        assert c.get("/api/statistics",params={"month":"2026-10","attraction_id":ids[2]}).status_code == 403
        assert c.get("/api/rotation-board/whoami").status_code == 403
        assert c.post("/api/accounts/reset-password",json=dict(employee_id=people[2]["id"])).status_code == 403
        assert c.post("/api/accounts/reset-password",json=dict(employee_id=admin["id"])).status_code == 403
        target = "/api/hr/employees/"+str(people[0]["id"])
        assert c.put(target,json=dict(role_code="ADMIN",admin_grant=grant)).status_code == 403
        assert c.put(target,json=dict(role_code="SYSTEM_ADMIN")).status_code == 403
        assert c.put(target,json=dict(account_enabled=False)).status_code == 403
        assert c.put(target,json=dict(attraction_id=ids[2])).status_code == 403
        assert create(c,"9234203","CM",attraction_id=ids[2]).status_code == 403
        ok(create(c,"9234203","CM",attraction_id=ids[1]))
        assert root.put(target,json=dict(role_code="ADMIN",admin_grant={"features":["SYSTEM_ADMIN"],"circles":None})).status_code == 400
        with SessionLocal() as db:
            from app.services.identity import base_role_at
            assert base_role_at(db,people[0]["id"]).code == "CM"
            assert db.get(AdminGrant,people[0]["id"]) is None
            assert db.query(UserAccount).filter_by(employee_id=people[0]["id"]).one().enabled
        ok(root.put(url,json=dict(action="grant",revision=1,features=["data"],circles=[ids[2]])))
        assert c.get("/api/employee-targets",params={"usage":"recognition","keyword":"ceshi"}).status_code == 403
        assert c.get("/api/statistics",params={"month":"2026-10","attraction_id":ids[0]}).status_code == 403
        assert c.get("/api/hr/organization").status_code == 403
        assert ok(c.get("/api/me"))["admin_circles"] == [ids[2]]
        ok(root.put(url,json=dict(action="grant",revision=2,features=["export"],circles=[ids[2]])))
        for target_path in (f"/api/statistics/export?month=2026-10&attraction_id={ids[0]}",
                            "/api/pr-rankings/export?start_date=2026-10-01&end_date=2026-10-31"):
            assert c.post("/api/export-tasks",params={"target":target_path}).status_code == 403


def test_catalog_has_only_real_routes():
    from app.admin_policy import ROUTES, PERMISSIONS, CATALOG, SPECIAL_MODULES
    from app.routers.v2 import router
    from app.database.reference_data import ROLE_PERMISSION_CODES
    assert not ROLE_PERMISSION_CODES["ADMIN"]
    assert len(MENUS) == len(CATALOG)
    assert not any("SYSTEM_ADMIN" in ps for ps in PERMISSIONS.values())
    assert set(MENUS) == set.union(*ROUTES.values())
    mounted = {(r.endpoint.__module__, r.endpoint.__name__) for r in router.routes if hasattr(r,"endpoint")}
    routes = {(SPECIAL_MODULES.get(module,"app.routers."+module), name) for module,name in ROUTES}
    assert routes <= mounted, routes - mounted

def test_two_highest_accounts_and_conversion_transaction(isolated, monkeypatch):
    from datetime import timedelta
    from app.services.identity import base_role_at
    from app.routers import employees
    from app.rotation.participation import account_issues
    from fastapi import HTTPException

    app, SessionLocal = isolated
    with TestClient(app) as primary:
        login(primary)
        first = ok(primary.get("/api/me"))
        employee = ok(create(primary,"9234301","CM"))["employee"]
        yesterday = (date.today()-timedelta(days=1)).isoformat()
        with SessionLocal() as db:
            role = db.query(Role).filter_by(code="SYSTEM_ADMIN").one()
            second = Employee(employee_no="HR-SECOND", name="合成最高管理员",is_active=True)
            db.add(second)
            db.flush()
            db.add(EmployeeRoleAssignment(employee_id=second.id,role_id=role.id,starts_on=yesterday))
            db.add(UserAccount(employee_id=second.id,login_account=second.employee_no,
                password_hash=hash_password("fixture-second"),credential_initialized=True))
            db.query(EmployeeRoleAssignment).filter_by(employee_id=employee["id"]).one().starts_on=yesterday
            db.commit()
        secondary = TestClient(app)
        login(secondary,"HR-SECOND","fixture-second")
        other = ok(secondary.get("/api/me"))
        assert first["permissions"] == other["permissions"] and first["id"] != other["id"]
        c = TestClient(app)
        login(c,"9234301","4301")
        ok(c.post("/api/password",json=dict(current_password="4301",new_password="Test-4301!",confirm_password="Test-4301!")))
        grant = dict(features=["password","edit","delete","status","number"], circles=None)
        url = "/api/hr/employees/"+str(employee["id"])
        payload = dict(role_code="ADMIN", admin_grant=grant)
        with monkeypatch.context() as m:
            def reject(_):
                raise HTTPException(409, "模拟身份保存冲突")
            m.setattr(employees,"apply_employee_edit",reject)
            assert secondary.put(url,json=payload).status_code == 409
        assert ok(c.get("/api/me"))["base_role_code"] == "CM"
        with SessionLocal() as db:
            assert not db.get(AdminGrant,employee["id"])
        ok(secondary.put(url,json=payload))
        assert c.get("/api/me").status_code == 401
        login(c,"9234301","Test-4301!")
        assert ok(c.get("/api/me"))["role_code"] == "ADMIN"
        for root in (first,other):
            assert c.post("/api/accounts/reset-password",json={"employee_id":root["id"]}).status_code == 403
            assert c.put("/api/hr/employees/"+str(root["id"]),json={"account_enabled":False}).status_code == 403
            assert primary.put("/api/hr/employees/"+str(root["id"]),json=payload).status_code == 403
        assert ok(primary.get("/api/me"))["permissions"] == first["permissions"]
        assert ok(secondary.get("/api/me"))["permissions"] == other["permissions"]
        with SessionLocal() as db:
            assert base_role_at(db,employee["id"],yesterday).code == "CM"
            assert base_role_at(db,employee["id"]).code == "ADMIN"
            with pytest.raises(HTTPException) as denied:
                account_issues(db,db.get(Employee,employee["id"]))
            assert denied.value.status_code == 403
