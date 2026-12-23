"""Exercise authorization boundaries with actual login roles, not mocked permission flags."""
from io import BytesIO

from openpyxl import load_workbook

from test_warehouse_trial import PREFIX, add_item, assert_json, get, line, picture, post, trial, warehouse_tasks


def test_cross_site_access_and_snapshot(trial):
    clients, _, owner, peer = trial
    hr, a, b, picker = (clients[key] for key in ("hr", "owner", "peer", "picker"))
    item = add_item(a, "多仓测试卡", 4, 2)
    assert a.get(PREFIX + "/bootstrap?warehouse=wrong").status_code == 422
    assert clients["staff"].get(PREFIX + "/bootstrap?network=true").status_code == 403
    post(hr, "/managers?warehouse=d23", {"employee_id": peer["id"]})
    assert [m["id"] for m in get(a, "/bootstrap")["managers"]] == [m["id"] for m in get(b, "/bootstrap?warehouse=d23")["managers"]]
    assert get(a, "/bootstrap?warehouse=d23")["permissions"]["manage_warehouse"] is True
    assert picker.get(PREFIX + "/inventory/export.xlsx?warehouse=d23").status_code == 403
    assert picker.get(PREFIX + "/issues?warehouse=d23").status_code == 403
    assert picker.put(PREFIX + f"/assessment/{item}?warehouse=d23", json={"minimum": 10}).status_code == 403
    move = dict(item_id=item, position_id=27, version=0, quantity=7, kind="opening", reason="隔离验收")
    assert a.post(PREFIX + "/adjustments", json=move).status_code == 422
    assert picker.post(PREFIX + "/adjustments?warehouse=d23", json=move).status_code == 403
    adjustment = post(b, "/adjustments?warehouse=d23", move)
    assert a.get(PREFIX + "/transactions/" + str(adjustment["transaction_id"])).status_code == 404
    assert_json(b.put(PREFIX + f"/assessment/{item}?warehouse=d23", json={"minimum": 7}))
    photo = picture(picker, warehouse="d23", binding="outbound:site-check:27")
    order = {"client_id": "site-check", "kind": "outbound", "lines": [line(item, 27, 1)],
             "position_versions": {27: adjustment["version"]}, "photos": [{"position_id": 27, "photo_id": photo}]}
    assert picker.post(PREFIX + "/transactions", json=order).status_code == 422
    ticket = post(picker, "/transactions?warehouse=d23", order)
    assert post(picker, "/transactions?warehouse=d23", order)["id"] == ticket["id"]
    assert [task["warehouse"] for task in warehouse_tasks(a)] == ["d23"]
    assert [task["warehouse"] for task in warehouse_tasks(b)] == ["d23"]
    assert not warehouse_tasks(picker)
    sites = get(picker, "/bootstrap?network=true")["sites"]
    assert [len(site["positions"]) for site in sites] == [25, 13, 3, 1]
    assert [site["items"][0]["total"] for site in sites] == [4, 6, 0, 0]
    assessment = get(picker, "/assessment?network=true")["sites"]
    assert [site["items"][0]["level"] for site in assessment] == ["unset", "low", "unset", "unset"]
    pos = next(row for row in sites[1]["positions"] if row["id"] == 27)
    assert b.get(pos["photo"]["url"]).status_code == 200
    assert a.get(PREFIX + "/photos/" + photo).status_code == 404
    book = load_workbook(BytesIO(a.get(PREFIX + "/inventory/export.xlsx?all_warehouses=true").content))
    assert book.sheetnames == ["库存汇总", "原有仓库", "热力追踪D23仓库", "矮人后场仓库", "矮人下客仓库", "在途物资"]
    post(hr, "/managers?warehouse=d23", {"employee_id": owner["id"]})
    assert_json(hr.delete(PREFIX + f"/managers/{peer['id']}?warehouse=d23"))
    assert not warehouse_tasks(b)
    assert warehouse_tasks(a)[0]["warehouse"] == "d23"
    assert b.get(PREFIX + "/alerts?warehouse=d23").status_code == 403
    assert not get(b, "/bootstrap")["permissions"]["manage_warehouse"]
    assert hr.delete(PREFIX + f"/managers/{owner['id']}?warehouse=back").status_code == 409


def test_catalog_photo_holds_and_transfer_reminders(trial):
    clients, _, owner, peer = trial
    hr, a, b = (clients[key] for key in ("hr", "owner", "peer"))
    target = "?warehouse=d23"
    post(hr, "/managers"+target, {"employee_id":peer["id"]})
    virgin = post(b, "/items"+target, {"name":"新档案","unit":"箱"})["id"]
    path = PREFIX + f"/items/{virgin}"
    own = {"employee_no":"SUPTEST01"}
    assert clients["picker"].post(path+"/archive",json=own).status_code == 403
    assert clients["picker"].put(path,json={"name":"错误名称","unit":"箱"}).status_code == 403
    assert b.post(path+"/pause"+target,json={"employee_no":"TATEST01"}).is_success
    assert not get(b, "/bootstrap"+target)["items"][0]["active"]
    assert get(a, "/bootstrap")["items"][0]["active"]
    assert b.post(path+"/restore-local"+target).is_success
    item = add_item(a,"调拨验证",10)
    photo = picture(b,"blue")
    wrong = PREFIX + "/positions/26/photo"+target
    assert b.put(wrong,json={"photo_id":photo}).status_code == 409
    assert b.get(PREFIX+"/photos/"+photo+target).status_code == 404
    linked = picture(b,"red",warehouse="d23",binding="position:27")
    assert b.put(wrong,json={"photo_id":linked}).status_code == 409
    assert b.put(PREFIX+"/positions/27/photo"+target,json={"photo_id":linked}).is_success
    post(hr, "/managers"+target, {"employee_id":owner["id"]})
    hold = dict(client_id="reserved",from_position_id=1,from_version=1,target="d23",quantity=8,item_id=item)
    post(a,"/transfers/reserve",hold)
    stock = next(row for row in get(a,"/bootstrap")["items"] if row["id"]==item)["locations"][0]
    assert (stock["quantity"],stock["reserved"],stock["available"]) == (10,8,2)
    post(a,"/transfers/cancel",{"client_id":"reserved"})
    tr = post(a,"/transfers",{**hold,"client_id":"dispatch","from_photo_id":picture(a,binding="transfer:dispatch:1")})
    assert get(a,"/bootstrap?network=true")["transit"] == {str(item):8}
    assert [r["warehouse"] for r in warehouse_tasks(a)] == ["d23"]
    rule = PREFIX + f"/assessment/{item}"
    assert a.put(rule,json={"minimum":1}).is_success
    assert a.put(rule+target,json={"minimum":11}).is_success
    plan = get(a,"/assessment?network=true")["plans"][str(item)]
    assert plan == {"moves":[{"source":"main","target":"d23","quantity":1}],
                    "purchase":[{"target":"d23","quantity":2}],"incoming":8}
    assert a.put(rule+target,json={}).is_success
    path = f"/transfers/{tr['id']}"+target
    post(b,path,dict(client_id="short",action="receive",quantity=0,expected_remaining=8,expected_revision=1,note="未收到"))
    assert [r["warehouse"] for r in warehouse_tasks(a)] == ["d23"]
    post(b,path,dict(client_id="refuse",action="reject",quantity=8,expected_remaining=8,expected_revision=2,note="退回"))
    assert [r["warehouse"] for r in warehouse_tasks(a)] == ["main"]
    assert get(a,"/transfers"+target)["task_ids"] == []
    assert get(a,"/transfers")["task_ids"] == [tr["id"]]


def test_pause_archive_history_and_import_guard(trial):
    from datetime import timedelta
    from app.warehouse.models import WarehouseMovement, warehouse_now
    from test_warehouse_trial import outbound

    clients, factory, _, _ = trial
    a = clients["owner"]
    item = add_item(a, "停用前消耗", 5)
    post(a, "/transactions", outbound(a, "usedall", [line(item, 1, 5)], [1]))
    with factory() as db:
        yesterday = warehouse_now() - timedelta(days=1)
        db.query(WarehouseMovement).filter_by(item_id=item).update({"usage_at": yesterday, "occurred_at": yesterday})
        db.commit()

    def history():
        result = get(a, "/assessment?network=true")
        assert str(item) not in result["plans"]
        return [sum(row[k] for site in result["sites"] for row in site["items"] if row["item_id"] == item)
                for k in ("usage_7", "usage_30")]

    assert history() == [5, 5]
    path = f"/items/{item}"
    own = {"employee_no": "SUPTEST01"}
    post(a, path + "/pause", own)
    assert history() == [5, 5]
    req = {"name": "停用前消耗", "position_id": 1, "quantity": 2}
    for body in (req, dict(req, item_id=item)):
        r = a.post(PREFIX + "/inbound/single", json=body)
        assert r.status_code in {400, 409} and "本仓已停用" in r.text
    book = load_workbook(BytesIO(a.get(PREFIX + "/inbound/template.xlsx").content))
    for j, value in enumerate(["停用前消耗", "A1", 2], 1):
        book.active.cell(4, j, value)
    stream = BytesIO()
    book.save(stream)
    r = a.post(PREFIX + "/inbound/import", files={"file": ("inbound.xlsx", stream.getvalue())})
    assert r.status_code == 400 and r.json()["detail"]["rows"][0]["row"] == 4 and "本仓已停用" in r.text
    post(a, path + "/archive", own)
    assert history() == [5, 5]
    assert a.post(PREFIX + path + "/restore-local").status_code == 409
    assert a.post(PREFIX + path + "/restore").status_code == 404
    assert a.post(PREFIX + path + "/restore-global").is_success
    assert get(a, "/bootstrap")["items"][0]["paused"]
    assert a.post(PREFIX + path + "/restore-global").status_code == 409
    assert a.post(PREFIX + path + "/restore-local").is_success
    assert history() == [5, 5]
    assert a.post(PREFIX + "/photos", files={"file": ("x.jpg", b"test")}).status_code == 422


def test_overdue_remains_actionable_until_return_and_no_unset_supply(trial):
    from datetime import timedelta
    from app.warehouse.models import warehouse_now
    from app.warehouse.transfers import WarehouseTransfer

    clients, factory, _, peer = trial
    a, b = clients["owner"], clients["peer"]
    post(clients["hr"], "/managers?warehouse=d23", {"employee_id": peer["id"]})
    item = add_item(a, "未设最低线", 8)
    rule = PREFIX + f"/assessment/{item}?warehouse=d23"
    assert b.put(rule, json={"minimum": 4}).is_success
    plan = get(a, "/assessment?network=true")["plans"][str(item)]
    assert plan["moves"] == [] and plan["purchase"] == [{"target": "d23", "quantity": 4}]
    assert b.put(rule, json={}).is_success
    tr = post(a, "/transfers", dict(client_id="delivery", item_id=item, from_position_id=1, from_version=1,
              target="d23", quantity=3, from_photo_id=picture(a, binding="transfer:delivery:1")))
    with factory() as db:
        db.get(WarehouseTransfer, tr["id"]).created_at = warehouse_now() - timedelta(hours=25)
        db.commit()
    for actor in (a, b, b):
        task, = warehouse_tasks(actor)
        assert task["strong_reminder"] and "超时" in task["title"] and task["count"] == 1
    path = "/transfers/" + str(tr["id"])
    post(b, path + "?warehouse=d23", dict(client_id="reject", action="reject", quantity=3,
                                       expected_remaining=3, expected_revision=1, note="退回"))
    # The peer also manages main. Only the source role gets a return task.
    assert [row["warehouse"] for row in warehouse_tasks(b)] == ["main"]
    assert_json(clients["hr"].delete(PREFIX + f"/managers/{peer['id']}"))
    assert not warehouse_tasks(b) and "超时" in warehouse_tasks(a)[0]["title"]
    post(a, path, dict(client_id="returned", action="return", quantity=3, expected_remaining=3, expected_revision=2,
                       position_id=1, version=2, photo_id=picture(a, "green", binding="transfer:returned:1")))
    assert not warehouse_tasks(a) and not warehouse_tasks(b)


def test_cover_is_scoped_and_versioned(trial):
    from PIL import Image
    clients, _, _, _ = trial
    owner, picker = clients["owner"], clients["picker"]
    route = PREFIX + "/cover"
    raw = BytesIO()
    Image.new("RGB", (1900, 1200), "green").save(raw, "PNG")

    def upload(client, version, code="main", data=raw.getvalue()):
        return client.put(route, params={"warehouse": code}, data={"version": version},
                          files={"file": ("cover.png", data, "image/png")})

    assert upload(picker, 0).status_code == 403
    assert upload(picker, 0, "d23").status_code == 403
    assert upload(owner, 0).json() == {"version": 1}
    first = picker.get(route)
    assert first.status_code == 200 and first.headers["content-type"] == "image/jpeg"
    assert len(first.content) <= 256 * 1024
    assert upload(owner, 0).status_code == 409
    assert upload(owner, 1, data=b"invalid").status_code >= 400
    assert picker.get(route).content == first.content
    assert upload(owner, 1).json() == {"version": 2}
    assert [row["cover_version"] for row in get(owner, "/bootstrap")["warehouses"]] == [2, 0, 0, 0]


def test_shared_managers_and_receiving_roles(trial):
    from fastapi.testclient import TestClient
    from app.main import app
    from app.warehouse.models import WarehouseOwner, seed_positions

    clients, factory, owner, peer = trial
    hr, a, b = clients["hr"], clients["owner"], clients["peer"]
    sites = {"main": 1, "d23": 26, "back": 39, "drop": 42}
    item = add_item(a, "入库权限测试")
    with factory() as session:
        session.query(WarehouseOwner).filter(WarehouseOwner.warehouse_code != "back").delete()
        seed_positions(session)
        seed_positions(session)
        assert session.query(WarehouseOwner).count() == 8
        session.commit()
    assert_json(hr.delete(PREFIX + f"/managers/{peer['id']}?warehouse=drop"))
    for code in sites:
        state = get(b, "/bootstrap?warehouse=" + code)
        assert [row["id"] for row in state["managers"]] == [owner["id"]]
        assert not state["permissions"]["manage_warehouse"] and not state["permissions"]["receive"]
    post(hr, "/managers?warehouse=back", {"employee_id": peer["id"]})
    for code in sites:
        assert get(b, "/bootstrap?warehouse=" + code)["permissions"]["manage_warehouse"]
    for role in ("GSM", "AM", "OM", "TAGSM"):
        client = TestClient(app)
        try:
            assert_json(client.post("/api/login", json={"employee_no": role+"TEST01", "password": "1234"}))
            for code, pid in sites.items():
                suffix = "?warehouse=" + code
                perms = get(client, "/bootstrap" + suffix)["permissions"]
                assert perms["receive"] == (role != "TAGSM") and not perms["manage_warehouse"]
                assert client.get(PREFIX + "/issues" + suffix).status_code == 403
                assert client.get(PREFIX + "/transfers" + suffix).status_code == 403
                assert client.get(PREFIX + "/inventory/export.xlsx" + suffix).status_code == 403
                req = dict(name="入库权限测试", position_id=pid, quantity=1, item_id=item)
                key = "receipt-" + code + role
                body = dict(kind="inbound", client_id=key, lines=[line(item, pid, 1)],
                            receipts=[dict(item_id=item, received=1, expected_unit="箱")])
                if role == "TAGSM":
                    for route, data in (("/inbound/single", req), ("/transactions", body)):
                        assert client.post(PREFIX + route + suffix, json=data).status_code == 403
                    continue
                assert client.get(PREFIX + "/inbound/template.xlsx" + suffix).is_success
                assert post(client, "/inbound/single" + suffix, req)["item_id"] == item
                photo = picture(client, warehouse=code, binding=f"inbound:{key}:{item}")
                body["photos"] = [dict(item_id=item, photo_id=photo)]
                tx = post(client, "/transactions" + suffix, body)
                assert post(client, "/transactions" + suffix, body)["id"] == tx["id"]
                assert not warehouse_tasks(client)
        finally:
            client.close()
    assert [site["items"][0]["total"] for site in get(a, "/bootstrap?network=true")["sites"]] == [3]*4



def test_rename_sites_and_keep_inbound_templates(trial):
    clients, _, _, _ = trial
    a, picker = clients["owner"], clients["picker"]
    item = add_item(a, "四仓纸杯", 5)
    old = get(a, "/bootstrap")["warehouses"]
    for row in old:
        code = row["code"]
        path = PREFIX + "/cover?warehouse=" + code
        fields = dict(original=row["name"], name="新仓 " + code, version=0)
        assert picker.put(path, data=fields).status_code == 403
        assert a.put(path, data={**fields, "name": "库存汇总"}).status_code == 422
        assert a.put(path, data=fields).is_success
        assert a.put(path, data=fields).status_code == 409
    renamed = get(a, "/bootstrap")["warehouses"]
    assert [r["name"] for r in renamed] == ["新仓 " + r["code"] for r in old]
    assert a.put(PREFIX + "/cover", data=dict(original="新仓 main", name="新仓 D23", version=0)).status_code == 409
    assert a.put(PREFIX + f"/assessment/{item}", json={"minimum": 6}).is_success
    assert warehouse_tasks(a)[0]["title"].startswith("新仓 main")
    book = load_workbook(BytesIO(a.get(PREFIX + "/inventory/export.xlsx?all_warehouses=true").content))
    assert book.sheetnames[1:5] == [r["name"] for r in renamed]
    template = load_workbook(BytesIO(a.get(PREFIX + "/inbound/template.xlsx?warehouse=drop").content))
    assert "新仓 drop" in template.active["A2"].value
    template.active["A4"] = "四仓纸杯"
    template.active["C4"] = 2
    assert a.put(PREFIX + "/cover?warehouse=drop", data=dict(original="新仓 drop", name="临时存放", version=0)).is_success
    for legacy in (False, True):
        if legacy:
            template.properties.identifier = None
            template.active["A2"] = "【矮人下客仓库】每行填一个物资货位。"
        stream = BytesIO()
        template.save(stream)
        files = {"file": ("test.xlsx", stream.getvalue())}
        assert a.post(PREFIX + "/inbound/import?warehouse=drop", files=files).is_success
        assert a.post(PREFIX + "/inbound/import", files=files).status_code == 400
    assert get(a, "/bootstrap")["items"][0]["total"] == 5
