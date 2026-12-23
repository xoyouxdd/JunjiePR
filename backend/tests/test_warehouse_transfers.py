"""Cross-warehouse stock conservation and permission checks on the trial SQLite fixture."""
from concurrent.futures import ThreadPoolExecutor

from test_warehouse_trial import (
    PREFIX, add_item, get, item_stock, line, outbound, picture, post, trial, versions,
)


def test_direct_move_is_atomic_and_scoped(trial):
    clients, factory, owner, peer = trial
    a, b, hr = clients["owner"], clients["peer"], clients["hr"]
    item = add_item(a, "调拨物资", 8)
    target = get(a, "/bootstrap?warehouse=d23")["positions"][0]
    post(hr, "/managers?warehouse=d23", {"employee_id": peer["id"]})
    direct = dict(client_id="direct", item_id=item, quantity=3, from_position_id=1, from_version=versions(a, 1)[1],
                  target="d23", to_position_id=target["id"], to_version=target["version"],
                  from_photo_id=picture(a,binding="transfer:direct:1"), to_photo_id=picture(a, "green", warehouse="d23",binding=f"transfer:direct:{target['id']}"))
    url = PREFIX + "/transfers"
    assert clients["picker"].get(url).status_code == 403
    assert clients["picker"].post(url, json=direct).status_code == 403
    assert a.post(url, json=direct).json()["detail"]["code"] == "HOLD_EXPIRED"
    post(hr, "/managers?warehouse=d23", {"employee_id": owner["id"]})
    reservation = {k: direct[k] for k in ("client_id", "from_position_id", "from_version", "quantity", "item_id", "target")}
    assert post(a, "/transfers/reserve", reservation)["expires_at"]
    assert a.post(url, json={**direct, "to_version": 999}).status_code == 409
    assert a.post(url, json={**direct, "to_position_id": 1}).status_code == 422
    assert a.post(url, json={**direct, "to_photo_id": direct["from_photo_id"]}).status_code == 409
    assert a.post(url, json={**direct, "quantity": 9}).status_code == 409
    assert item_stock(a, item)["total"] == 8
    assert get(a, "/transfers")["transfers"] == []
    assert post(a, "/transfers/reserve", reservation) == post(a, "/transfers/reserve", reservation)
    assert b.post(url + "/reserve", json={**reservation, "client_id": "other", "quantity": 6}).status_code == 409
    assert post(a, "/transfers/cancel", {"client_id": "direct"})["ok"]
    assert a.post(url,json=direct).status_code == 409
    assert a.post(url+"/reserve",json=reservation).status_code == 409
    assert post(b, "/transfers/reserve", {**reservation, "client_id": "other", "quantity": 6})["expires_at"]
    assert a.post(url, json=direct).status_code == 409
    from app.warehouse.transfers import TransferReservation
    from datetime import datetime
    with factory() as db:
        db.query(TransferReservation).update({"expires_at": datetime(2020, 1, 1)})
        db.commit()
    reservation["client_id"] = direct["client_id"] = "fresh"
    direct.update(from_photo_id=picture(a,binding="transfer:fresh:1"),
                  to_photo_id=picture(a,"green",warehouse="d23",binding=f"transfer:fresh:{target['id']}"))
    assert post(a, "/transfers/reserve", reservation)["expires_at"]
    assert 0 < get(a, "/bootstrap")["hold_ms"] <= 600000
    with factory() as db:
        db.query(TransferReservation).update({"expires_at": datetime(2020, 1, 1)})
        db.commit()
    assert get(a, "/bootstrap")["hold_ms"] is None
    assert item_stock(a, item)["locations"][0]["available"] == 8
    expired = a.post(url, json=direct)
    assert expired.status_code == 409 and expired.json()["detail"]["code"] == "HOLD_EXPIRED"
    assert post(a, "/transfers/reserve", reservation)["expires_at"]
    result = post(a, "/transfers", direct)
    assert result["status"] == "completed" and result["remaining"] == 0
    assert post(a, "/transfers", direct) == result
    assert a.post(url, json={**direct, "quantity": 1}).status_code == 409
    assert item_stock(a, item)["total"] == 5
    assert get(b, "/bootstrap?warehouse=d23")["items"][0]["total"] == 3
    from app.warehouse.models import WarehouseMovement, WarehousePosition
    from app.warehouse.scope import using

    with factory() as db:
        for code, pid, expected in [("main", 1, direct["from_photo_id"]), ("d23", target["id"], direct["to_photo_id"])]:
            with using(db, code):
                assert db.get(WarehousePosition, pid).latest_photo_id == expected
                assert all(row.usage_delta == 0 for row in db.query(WarehouseMovement))
    held = post(a, "/transactions", outbound(a, "pending", [line(item, 1, 9)], [1], hold=True))
    assert held["status"] == "pending"
    blocked = a.post(url, json=dict(client_id="pending-test", item_id=item, quantity=1, from_position_id=1,
                                    from_version=versions(a, 1)[1], target="d23", from_photo_id=picture(a, "brown", binding="transfer:pending-test:1")))
    assert blocked.status_code == 409 and "待补记" in blocked.text


def test_transit_partial_duplicate_return_and_loss(trial):
    from app.warehouse.models import WarehouseMovement, WarehousePhoto
    from app.warehouse.transfers import TransferEvent

    clients, factory, _, peer = trial
    a, b, hr = clients["owner"], clients["peer"], clients["hr"]
    item = add_item(a, "运输物资", 10)
    post(hr, "/managers?warehouse=drop", {"employee_id": peer["id"]})

    def dispatch(key, color):
        row = post(a, "/transfers", dict(client_id=key, from_position_id=1, item_id=item, quantity=4, target="drop",
                                         from_version=versions(a, 1)[1], from_photo_id=picture(a, color,binding=f"transfer:{key}:1")))
        assert row["status"] == "transit" and row["remaining"] == 4
        return f"/transfers/{row['id']}"

    def receive(key, color):
        pos = get(b, "/bootstrap?warehouse=drop")["positions"][0]
        return dict(client_id=key, action="receive", expected_remaining=4, expected_revision=1, quantity=2, photo_id=picture(b, color, warehouse="drop",binding=f"transfer:{key}:42"),
                    position_id=pos["id"], version=pos["version"], note="少两箱")

    path = dispatch("send", "green")
    assert item_stock(a, item)["total"] == 6
    assert a.get(PREFIX + "/transfers?warehouse=drop").is_success
    assert clients["picker"].get(PREFIX + "/transfers?warehouse=drop").status_code == 403
    first = receive("first", "white")
    assert a.post(PREFIX + path, json=first).status_code == 403
    assert b.post(PREFIX + path + "?warehouse=drop", json={**first, "note": ""}).status_code == 422
    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = list(pool.map(lambda body: b.post(PREFIX + path + "?warehouse=drop", json=body),
                                 [first, {**first, "client_id": "second"}]))
    assert sorted(r.status_code for r in attempts) == [200, 409]
    assert get(b, "/transfers?warehouse=drop")["transfers"][0]["status"] == "difference"
    reject = dict(client_id="reject", action="reject", expected_remaining=2, expected_revision=2, quantity=2, note="原仓退回")
    assert post(b, path + "?warehouse=drop", reject)["status"] == "returning"
    returned = dict(client_id="return", action="return", expected_remaining=2, expected_revision=3, quantity=2, photo_id=picture(a, "red",binding="transfer:return:1"),
                    position_id=1, version=versions(a, 1)[1])
    assert post(a, path, returned)["status"] == "returned"
    assert post(a, path, returned)["remaining"] == 0
    assert item_stock(a, item)["total"] == 8
    path = dispatch("send2", "blue")
    loss = dict(client_id="loss", action="loss", expected_remaining=2, expected_revision=2, quantity=2, note="确认运输损耗")
    assert a.post(PREFIX + path, json=loss).status_code == 409
    assert post(b, path + "?warehouse=drop", receive("third", "purple"))["remaining"] == 2
    assert post(a, path, loss)["status"] == "lost"
    assert item_stock(a, item)["total"] == 4
    assert get(b, "/bootstrap?warehouse=drop")["items"][0]["total"] == 4
    # A shipment initially reported as entirely missing can still arrive later.
    path = dispatch("send3", "orange")
    missing = dict(client_id="missing", action="receive", expected_remaining=4, expected_revision=1, quantity=0, note="尚未送达")
    assert post(b, path + "?warehouse=drop", missing)["status"] == "difference"
    assert get(b, "/bootstrap?warehouse=drop")["items"][0]["total"] == 4
    assert post(b, path + "?warehouse=drop", missing)["revision"] == 2
    endpoint = PREFIX + path + "?warehouse=drop"
    stale = {**receive("final", "pink"), "quantity": 4, "note": ""}
    with factory() as db:
        moves = db.query(WarehouseMovement).count()
        events = db.query(TransferEvent).count()
    for body in (stale, {**reject, "client_id": "old", "quantity": 4, "expected_remaining": 4,
                         "expected_revision": 1}, {k: v for k, v in stale.items() if k != "expected_revision"}):
        response = b.post(endpoint, json=body)
        assert response.status_code == 409
        current = response.json()["detail"]["transfer"]
        assert (current["revision"], current["remaining"], current["status"], current["note"]) == (
            2, 4, "difference", "尚未送达")
    assert get(b, "/bootstrap?warehouse=drop")["items"][0]["total"] == 4
    with factory() as db:
        assert db.query(WarehouseMovement).count() == moves
        assert db.query(TransferEvent).count() == events
        assert db.get(WarehousePhoto, stale["photo_id"]).attached_at is None
    final = {**stale, "expected_revision": 2}
    assert post(b, path + "?warehouse=drop", final)["status"] == "completed"
    assert post(b, path + "?warehouse=drop", final)["remaining"] == 0
    assert item_stock(a, item)["total"] == 0
    assert get(b, "/bootstrap?warehouse=drop")["items"][0]["total"] == 8
    with factory() as db:
        assert db.query(WarehouseMovement).count() == moves + 1
        assert db.query(TransferEvent).count() == events + 1
        assert db.get(WarehousePhoto, stale["photo_id"]).attached_at is not None


def test_transfer_revision_upgrade_preserves_existing_rows():
    from sqlalchemy import create_engine
    from app.warehouse.scope import migrate_warehouses

    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE warehouse_transfers (id INTEGER PRIMARY KEY, status TEXT, remaining INTEGER)")
        conn.exec_driver_sql("INSERT INTO warehouse_transfers VALUES (7, 'difference', 4), (8, 'completed', 0)")
    migrate_warehouses(engine)
    with engine.begin() as conn:
        conn.exec_driver_sql("UPDATE warehouse_transfers SET revision=3 WHERE id=7")
    migrate_warehouses(engine)
    with engine.connect() as conn:
        assert conn.exec_driver_sql("SELECT * FROM warehouse_transfers ORDER BY id").all() == [
            (7, "difference", 4, 3), (8, "completed", 0, 1)]
