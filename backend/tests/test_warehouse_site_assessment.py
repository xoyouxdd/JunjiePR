"""Focused checks for per-site rules, templates, balances and authorized stock workbooks."""
from io import BytesIO

import pytest
from fastapi import HTTPException
from openpyxl import load_workbook
from sqlalchemy import create_engine

from test_warehouse_trial import add_item, trial


def test_site_thresholds_and_workbooks(trial):
    from app.warehouse.assessment import WarehouseAlert, WarehouseThreshold, assessment_payload, sync_alerts
    from app.warehouse.export import combined_workbook
    from app.warehouse.inbound_excel import inbound_template, read_inbound_workbook
    from app.warehouse.models import WarehouseBalance, warehouse_now
    from app.warehouse.scope import WAREHOUSES, position_ids, using
    from app.warehouse.transfers import WarehouseTransfer

    clients, factory, owner, _ = trial
    item = add_item(clients["owner"], "四仓纸杯", 7)
    with factory() as db:
        with using(db, "d23"):
            db.add(WarehouseBalance(item_id=item, position_id=position_ids("d23")[0], quantity=2))
            db.flush()
            assert "E4" not in load_workbook(inbound_template(db)).active.data_validations.dataValidation[0].formula1
        for code, minimum, stock, level in [
            ("main", 10, 7, "low"), ("d23", 4, 2, "low"), ("back", 1, 0, "empty"), ("drop", None, 0, "unset"),
        ]:
            with using(db, code):
                if minimum:
                    db.add(WarehouseThreshold(item_id=item, warehouse_code=code, minimum=minimum,
                                              updated_at=warehouse_now(), updated_by=owner["id"]))
                sync_alerts(db, {item})
                db.flush()
                row = next(entry for entry in assessment_payload(db)["items"] if entry["item_id"] == item)
                assert (row["stock"], row["level"], row["minimum"]) == (stock, level, minimum)
                assert [alert.level for alert in db.query(WarehouseAlert)] == ([level] if minimum else [])
        with using(db, "drop"):
            template = load_workbook(inbound_template(db))
            template.active["A4"] = "四仓纸杯"
            template.active["C4"] = 2
            content = BytesIO()
            template.save(content)
            parsed = read_inbound_workbook(db, content.getvalue())
            assert parsed["items"][0]["locations"] == [{"position_id": position_ids("drop")[0], "quantity": 2}]
        with using(db, "main"):
            with pytest.raises(HTTPException, match="模板与当前仓库不一致"):
                read_inbound_workbook(db, content.getvalue())
            db.add(WarehouseTransfer(source="main", target="d23", item_id=item, name="四仓纸杯", unit="箱",
                                     quantity=2, remaining=2, from_position_id=1, status="transit",
                                     created_at=warehouse_now(), actor_name="测试"))
            db.flush()
            book = load_workbook(combined_workbook(db, "测试时点", ["main", "d23"]))
            assert book.sheetnames == ["库存汇总", WAREHOUSES["main"], WAREHOUSES["d23"], "在途物资"]
            assert list(book.active.values)[1] == ("四仓纸杯", "箱", 7, 2, 9, 2, 11)
            assert list(book["在途物资"].values)[1][5] == 2
            partial = load_workbook(combined_workbook(db, "测试时点", ["d23"]))
            assert WAREHOUSES["main"] not in partial.sheetnames
            assert list(partial.active.values)[1] == ("四仓纸杯", "箱", 2, 2, 0, 2)


def test_migrate_threshold_preserves_existing_rule_and_alert(trial):
    from app.warehouse.assessment import migrate_assessment
    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        run = conn.exec_driver_sql
        run("CREATE TABLE warehouse_thresholds (item_id INTEGER PRIMARY KEY, minimum, yellow_upper, lead_days, "
            "safety_days, target_days, updated_by, updated_at)")
        run("INSERT INTO warehouse_thresholds VALUES (1, 10, 12, 1, 2, 3, 4, '2026-01-01')")
        run("CREATE TABLE warehouse_alerts (id INTEGER PRIMARY KEY, item_id, status, assignee_id, closed_at, updated_at)")
        run("INSERT INTO warehouse_alerts VALUES (21, 1, 'processing', 8, NULL, '2026-01-01')")
        run("INSERT INTO warehouse_alerts VALUES (22, 2, 'pending', NULL, NULL, '2026-01-01')")
        migrate_assessment(conn)
        migrate_assessment(conn)
        assert run("SELECT warehouse_code,minimum,yellow_upper FROM warehouse_thresholds").one() == ("main", 10, 12)
        assert run("SELECT id,warehouse_code,status,assignee_id FROM warehouse_alerts WHERE closed_at IS NULL").one() == (
            21, "main", "processing", 8)
    engine.dispose()
