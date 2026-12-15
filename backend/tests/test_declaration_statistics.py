from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal
from io import BytesIO
from hashlib import sha256
import os
from pathlib import Path
import tempfile
import pytest
from urllib.parse import unquote

TEST_DATA_DIR = Path(tempfile.mkdtemp(prefix="recognition-declaration-statistics-"))
os.environ["RECOGNITION_V2_DATA_DIR"] = str(TEST_DATA_DIR)
os.environ["RECOGNITION_ENABLE_TEST_ACCOUNTS"] = "1"
os.environ["RECOGNITION_TEST_DEFAULT_PASSWORD"] = "1234"
os.environ["RECOGNITION_TEST_ADMIN_PASSWORD"] = "HR123"

from fastapi.testclient import TestClient  # noqa: E402
import fitz  # noqa: E402
from openpyxl import load_workbook  # noqa: E402

from app.main import app  # noqa: E402
from app.database.connection import FILE_DIR, SessionLocal
from app.database.reference_data import ROLE_PERMISSION_CODES
from app.v2_crypto import hash_password  # noqa: E402
from app.v2_models import Attraction, AuditLog, DeductionLevel, DeductionRecord, DeductionType, DeductionUpgradeRequest, Employee, EmployeeRoleAssignment, Role, StoredFile, UserAccount  # noqa: E402


def login(client: TestClient, account: str, password: str = "1234") -> None:
    response = client.post("/api/login", json={"employee_no": account, "password": password})
    assert response.status_code == 200, response.text


def test_lead_disclosure_across_statistics_workbooks_and_files():
    import time
    from app.score_queries import employee_month_scores
    from app.v2_models import DeductionOriginalUpgrade
    from datetime import datetime

    month = "2025-08"
    with TestClient(app) as client, SessionLocal() as db:
        person = db.query(Employee).filter_by(employee_no="CMTEST01").one()
        author = db.query(Employee).filter_by(employee_no="SUPTEST01").one()
        manager = db.query(Employee).filter_by(employee_no="GSMTEST01").one()
        kind = db.query(DeductionType).first()
        levels = {item.code: item for item in db.query(DeductionLevel)}
        def add(code, marker, role=None):
            path = FILE_DIR / (marker + ".pdf")
            path.parent.mkdir(parents=True, exist_ok=True)
            with fitz.open() as document:
                document.new_page().insert_text((50, 50), marker)
                document.save(path)
            stored = StoredFile(storage_key=path.name, original_filename=path.name, extension=".pdf",
                                mime_type="application/pdf", file_size=path.stat().st_size,
                                sha256=sha256(path.read_bytes()).hexdigest(), uploaded_by=author.id, status="active")
            db.add(stored)
            db.flush()
            record = DeductionRecord(employee_id=person.id, employee_no=person.employee_no, employee_name=person.name,
                employee_role_snapshot="CM", attraction_id_snapshot=person.attraction_id, deduction_type_id=kind.id,
                deduction_type_name=kind.name, deduction_level_id=levels[code].id, deduction_level_name=levels[code].name,
                points=levels[code].points, occurred_on=month+"-11", deduction_month=month, description=marker,
                document_file_id=stored.id, submitter_id=author.id, submitter_name=author.name,
                submitter_role_snapshot="主管", permission_scope_snapshot="test", status="active", upgrade_role=role)
            db.add(record)
            db.flush()
            return record

        first = add("STATEMENT", "shared-first", "source_first")
        second = add("STATEMENT", "shared-second", "source_second")
        protected = [add("MEMO", "private-memo", "result"), add("WARNING_1", "private-warning-one"),
                     add("WARNING_2", "private-warning-two")]
        inplace = add("WARNING_1", "shared-before-inplace")
        inplace.incident_on, inplace.occurred_on, inplace.deduction_month = "2025-06-12", "2025-07-03", "2025-07"
        db.add(DeductionOriginalUpgrade(record_id=inplace.id, original_month="2025-06",
            original_level_id=levels["STATEMENT"].id, original_level_name="声明", original_points=1,
            result_level_name="一级警告", result_points=5, decided_by=manager.id, decided_by_name=manager.name,
            decided_at=datetime(2025, 7, 3), mod_name=manager.name, mod_confirmed_on="2025-07-03",
            reason="private-inplace-decision"))
        work = DeductionUpgradeRequest(employee_id=person.id, deduction_type_id=kind.id, first_deduction_id=first.id,
            second_deduction_id=second.id, reviewer_id=manager.id, reviewer_name=manager.name, status="approved",
            handling_note="private-manager-decision", result_level_id=levels["MEMO"].id,
            result_deduction_id=protected[0].id, submitted_by=author.id, submitted_by_name=author.name)
        db.add(work)
        db.flush()
        first.upgrade_request_id = second.upgrade_request_id = work.id
        first.upgrade_state, second.upgrade_state = "source_first", "source_second"
        db.commit()
        before = employee_month_scores(db, month, [person.id])
        counts = {"MEMO": 1, "WARNING_1": 1, "WARNING_2": 1}
        target = "/api/declaration-statistics"
        for account in ("SUPTEST01", "TATEST01"):
            login(client, account)
            prior = client.get(target, params={"month":"2025-06", "keyword":"#"+str(inplace.id)})
            original, = prior.json()["detail_records"]
            assert original["level_code"] == "STATEMENT" and original["handling_status"] == "已处理"
            assert original["occurred_on"] == "2025-06-12" and "private-inplace" not in prior.text
            for scope_month, expected in [("2025-06", True), ("2025-07", False)]:
                entries = client.get("/api/my-entries", params={"scope":"supervisors", "month":scope_month}).json()["items"]
                matches = [entry for entry in entries if entry.get("id") == inplace.id and entry["record_type"] == "deduction"]
                assert bool(matches) == expected
                if expected:
                    assert matches[0]["deduction_level"] == "声明" and matches[0]["status_name"] == "已处理"
            assert client.get(f"/api/files/{inplace.document_file_id}").status_code == 200  # Original PDF.
            for keyword in ("", person.employee_no, "不存在的员工", "#"+str(protected[0].id)):
                result = client.get(target, params={"month": month, "keyword": keyword})
                assert result.status_code == 200
                data = result.json()
                assert data["protected_counts"] == counts and data["related_records"] == []
                assert "private-" not in result.text
                if keyword in ("", person.employee_no):
                    assert {row["id"] for row in data["detail_records"]} == {first.id, second.id}
                    assert all(row["handling_status"] == "已处理" and not row["upgrade_links"] for row in data["detail_records"])
                else:
                    assert not data["detail_records"]
            for record in protected:
                assert client.get(target, params={"month": month, "level_id": record.deduction_level_id}).json()["detail_records"] == []
                for preview in ("false", "true"):
                    assert client.get(f"/api/files/{record.document_file_id}", params={"preview": preview}).status_code == 403
                assert client.get(f"/api/deductions/{record.id}/material-status").status_code == 403
            assert client.get(f"/api/files/{first.document_file_id}").status_code == 200
            shared = client.get("/api/my-entries", params={"month": month, "scope": "supervisors", "record_type": "deduction"})
            assert "shared-first" in shared.text and "private-" not in shared.text
            assert client.get("/api/member-records", params={"month": month, "record_type": "deduction"}).json() == []
            roster = client.get("/api/member-score-summary", params={"month": month}).json()
            assert roster["recognition_only"]
            assert all("total_score" not in row and "details" not in row for row in roster["rows"])
            for row in roster["rows"]:
                if row["employee_id"] == person.id:
                    assert all(row["notes"][code] == count for code, count in counts.items())
            direct = client.get(target+"/export", params={"month": month})
            queued = client.post("/api/export-tasks", params={"target": target+"/export?month="+month})
            assert queued.status_code == 202, queued.text
            key = queued.json()["id"]
            for _ in range(200):
                job = next(j for j in client.get("/api/export-tasks").json()["items"] if j["id"] == key)
                if job["status"] in {"completed", "failed"}:
                    break
                time.sleep(.05)
            assert job["status"] == "completed", job
            for download in (direct, client.get(job["download_url"])):
                assert download.status_code == 200
                book = load_workbook(BytesIO(download.content))
                details = list(book["逐条明细"].values)
                assert {row[6] for row in details[1:]} == {"shared-first", "shared-second"}
                assert "private-" not in str([list(sheet.values) for sheet in book])
                assert {row[1]: row[2] for row in book.worksheets[0].values if row[0]=="当前月份及景点圈"} == {
                    levels[code].name: count for code, count in counts.items()}
        login(client, "GSMTEST01")
        full = client.get(target, params={"month": month}).json()
        assert {row["description"] for row in full["detail_records"]} >= {row.description for row in protected}
        assert client.get(f"/api/files/{protected[1].document_file_id}").status_code == 200
        assert employee_month_scores(db, month, [person.id]) == before


def test_admin_corrects_only_standalone_open_record_level() -> None:
    from app.v2_models import MonthClosure
    with TestClient(app) as client:
        with SessionLocal() as db:
            employee = db.query(Employee).filter_by(employee_no="CMTEST02").one()
            levels = {x.code: x.id for x in db.query(DeductionLevel).all()}
            file = StoredFile(storage_key="test/level.pdf", original_filename="level.pdf", extension=".pdf", mime_type="application/pdf", file_size=1, sha256="1"*64, uploaded_by=employee.id, status="active")
            db.add(file); db.flush()
            row = DeductionRecord(employee_id=employee.id, employee_no=employee.employee_no, employee_name=employee.name,
                employee_role_snapshot="CM", attraction_id_snapshot=employee.attraction_id,
                deduction_type_id=db.query(DeductionType).first().id, deduction_type_name="测试",
                deduction_level_id=levels['STATEMENT'], deduction_level_name="声明", points=Decimal('1'),
                occurred_on="2025-02-10", deduction_month="2025-02", description="原始内容", document_file_id=file.id,
                submitter_id=employee.id, submitter_name="原登记人", submitter_role_snapshot="CM", permission_scope_snapshot="test", status="active", material_status="ready")
            db.add(row); db.commit(); rid=row.id; circle=employee.attraction_id; fid=file.id
        url=f'/api/deductions/{rid}/level'
        body={'level_id':levels['MEMO'],'expected_level_id':levels['STATEMENT'],'reason':'更正登记级别'}
        login(client, 'GSMTEST01')
        assert client.patch(url, json=body).status_code == 409  # A formal GSM must confirm the current preview.
        for account in ('SUPTEST01','CMTEST01'):
            login(client,account)
            assert client.patch(url,json=body).status_code==403
        login(client,'HR01','HR123')
        assert client.patch(url,json={**body,'reason':''}).status_code==400
        assert client.patch(url,json={**body,'level_id':999999}).status_code==400
        assert client.patch(url,json=body).status_code==200
        with SessionLocal() as db:
            assert db.get(DeductionRecord,rid).points==Decimal('3')
        assert client.patch(url,json=body).status_code==409
        for code, previous in [('WARNING_1','MEMO'),('WARNING_2','WARNING_1'),('STATEMENT','WARNING_2')]:
            assert client.patch(url,json={**body,'level_id':levels[code],'expected_level_id':levels[previous]}).status_code==200
            with SessionLocal() as db:
                assert db.get(DeductionRecord,rid).points==db.get(DeductionLevel,levels[code]).points
        with SessionLocal() as db:
            row=db.get(DeductionRecord,rid)
            assert row.points==Decimal('1') and row.status=='active'
            assert row.description=='原始内容' and row.document_file_id==fid and row.submitter_name=='原登记人'
            assert db.query(AuditLog).filter_by(action='修改处分级别',entity_id=str(rid)).count()==4
            row.upgrade_role='source_first';db.commit()
        assert client.patch(url,json=body).status_code==400
        with SessionLocal() as db:
            row=db.get(DeductionRecord,rid);row.upgrade_role=None;row.status='void';db.commit()
        assert client.patch(url,json=body).status_code==400
        with SessionLocal() as db:
            row=db.get(DeductionRecord,rid);row.status='active'
            db.add(MonthClosure(closure_month='2025-02',attraction_id=circle,status='closed',closed_by=row.employee_id));db.commit()
        assert client.patch(url,json=body).status_code==423


def test_role_matrix_and_cross_circle_read_export() -> None:
    allowed = {"TA_SUPERVISOR", "SUPERVISOR", "TA_GSM", "GSM", "AM", "OM", "HR_ADMIN", "HR_CIRCLE", "SYSTEM_ADMIN"}
    for code, permissions in ROLE_PERMISSION_CODES.items():
        assert ("DECLARATION_STATS_VIEW" in permissions) == (code in allowed)
        assert ("DECLARATION_STATS_EXPORT" in permissions) == (code in allowed)
    with TestClient(app) as client:
        month = date.today().strftime("%Y-%m")
        for account in ("TATEST01", "SUPTEST01", "TAGSMTEST01", "GSMTEST01", "AMTEST01", "OMTEST01"):
            login(client, account)
            assert client.get("/api/declaration-statistics", params={"month": month}).status_code == 200
            assert client.get("/api/declaration-statistics/export", params={"month": month}).status_code == 200
            client.post("/api/logout")
        with SessionLocal() as db:
            scoped_hr = db.query(Employee).filter_by(employee_no="HR-HEAT").one()
            scoped_account = db.query(UserAccount).filter_by(employee_id=scoped_hr.id).one()
            scoped_account.password_hash = hash_password("1234")
            scoped_account.must_change_password = False
            scoped_account.enabled = True
            om = db.query(Employee).filter_by(employee_no="OMTEST01").one()
            hr_admin = db.query(Role).filter_by(code="HR_ADMIN").one()
            assignment = db.query(EmployeeRoleAssignment).filter_by(employee_id=om.id, status="active").one()
            assignment.role_id = hr_admin.id
            db.commit()
        for account in ("HR-HEAT", "OMTEST01"):
            login(client, account)
            assert client.get("/api/declaration-statistics", params={"month": month}).status_code == 200
            assert client.get("/api/declaration-statistics/export", params={"month": month}).status_code == 200
            client.post("/api/logout")
        login(client, "HR01", "HR123")
        assert client.get("/api/declaration-statistics").status_code == 200
        assert client.get("/api/declaration-statistics/export").status_code == 200
        client.post("/api/logout")
        login(client, "CMTEST01")
        assert client.get("/api/declaration-statistics").status_code == 403
        assert client.get("/api/declaration-statistics/export").status_code == 403


def test_event_snapshot_status_upgrade_and_export_match() -> None:
    with TestClient(app) as client:
        with SessionLocal() as db:
            employee = db.query(Employee).filter_by(employee_no="CMTEST01").one()
            circles = db.query(Attraction).filter(Attraction.employee_circle.is_(True)).order_by(Attraction.id).all()
            other_circle = next(row for row in circles if row.id != employee.attraction_id)
            level_statement = db.query(DeductionLevel).filter_by(code="STATEMENT").one()
            level_memo = db.query(DeductionLevel).filter_by(code="MEMO").one()
            dtype = db.query(DeductionType).first()
            file_row = StoredFile(storage_key="test/not-present.pdf", original_filename="测试.pdf", extension=".pdf", mime_type="application/pdf", file_size=1, sha256="0" * 64, uploaded_by=employee.id, status="active")
            db.add(file_row)
            db.flush()
            today = date.today().isoformat()

            def add(status: str, level=level_statement, upgrade_role=None):
                row = DeductionRecord(employee_id=employee.id, employee_no=employee.employee_no, employee_name=employee.name,
                    employee_role_snapshot="CM", attraction_id_snapshot=other_circle.id,
                    deduction_type_id=dtype.id, deduction_type_name=dtype.name,
                    deduction_level_id=level.id, deduction_level_name=level.name, points=Decimal("1.00"),
                    occurred_on=today, deduction_month=today[:7], description="统计测试", document_file_id=file_row.id,
                    submitter_id=employee.id, submitter_name="测试登记人", submitter_role_snapshot="CM",
                    permission_scope_snapshot="test", status=status, material_status="ready", upgrade_role=upgrade_role)
                db.add(row)
                db.flush()
                return row

            first = add("active", upgrade_role="source_first")
            second = add("active", upgrade_role="source_second")
            result = add("active", level_memo, "result")
            add("pending_material")
            add("pending_upgrade")
            add("void")
            upgrade = DeductionUpgradeRequest(employee_id=employee.id, deduction_type_id=dtype.id,
                first_deduction_id=first.id, second_deduction_id=second.id, reviewer_id=employee.id,
                reviewer_name="审核人", status="approved", result_level_id=level_memo.id,
                result_deduction_id=result.id, submitted_by=employee.id, submitted_by_name="测试登记人")
            db.add(upgrade)
            db.commit()
            first_id, second_id, result_id, file_id = first.id, second.id, result.id, file_row.id
            other_circle_id, other_circle_name = other_circle.id, other_circle.name
            employee_no, employee_attraction_id = employee.employee_no, employee.attraction_id
            memo_level_id = level_memo.id

        login(client, "TAGSMTEST01")
        params = {"month": date.today().strftime("%Y-%m"), "attraction_id": other_circle_id}
        response = client.get("/api/declaration-statistics", params=params)
        assert response.status_code == 200, response.text
        body = response.json()
        assert body["total_records"] == 5
        assert body["employee_count"] == 1
        assert {row["id"] for row in body["records"]}.isdisjoint({second_id})
        detail = {row["id"]: row for row in body["detail_records"]}
        assert len(detail) == 6 and detail[second_id]["actual_points"] == 0
        assert detail[second_id]["score_status"] == "第二次声明 · 未扣分"
        assert detail[second_id]["counted_in_statistics"] is False
        assert detail[result_id]["upgrade_links"][0]["role"] == "result"
        assert {item["id"] for item in detail[result_id]["upgrade_links"][0]["records"]} == {first_id, second_id, result_id}
        assert result_id in {row["id"] for row in body["records"]}
        assert {row["attraction_id"] for row in body["records"]} == {other_circle_id}
        assert body["statuses"] == {"已生效": 2, "待补材料": 1, "审核中": 1, "已作废": 1}
        assert sum(row["count"] for row in body["levels"]) == 5
        assert body["circles"][0]["attraction_name"] == other_circle_name
        assert client.get("/api/declaration-statistics", params={**params, "status": "已作废"}).json()["total_records"] == 1
        assert client.get("/api/declaration-statistics", params={**params, "level_id": memo_level_id}).json()["total_records"] == 1
        assert client.get("/api/declaration-statistics", params={**params, "keyword": employee_no[-4:]}).json()["total_records"] == 5
        # Page default excludes void rows while legacy callers (including HR)
        # retain the unfiltered default. Query and Excel share the same filter.
        current_params = {**params, "status": "current", "keyword": employee_no[-4:].lower()}
        current = client.get("/api/declaration-statistics", params=current_params).json()
        assert current["total_records"] == 4
        assert current["statuses"] == {"已生效": 2, "待补材料": 1, "审核中": 1, "已作废": 0}
        assert len(current["detail_records"]) == 5
        assert all(row["raw_status"] != "void" for row in current["detail_records"])
        name_piece = body["records"][0]["employee_name"][-2:]
        assert client.get("/api/declaration-statistics", params={**current_params, "keyword": name_piece}).json()["total_records"] == 4
        current_export = client.get("/api/declaration-statistics/export", params=current_params)
        assert current_export.status_code == 200
        current_book = load_workbook(BytesIO(current_export.content))
        assert current_book.worksheets[0]["B2"].value == 4
        assert current_book.worksheets[1].max_row - 1 == 4
        assert {row[11] for row in current_book.worksheets[1].iter_rows(min_row=2, values_only=True)} == {"已生效", "待补材料", "审核中"}
        assert client.get("/api/declaration-statistics", params={"month": params["month"], "attraction_id": employee_attraction_id}).json()["total_records"] == 0
        assert client.get("/api/files/" + str(file_id), params={"preview": "true"}).status_code == 404  # authorized; test file has no disk bytes
        exported = client.get("/api/declaration-statistics/export", params=params)
        assert exported.status_code == 200, exported.text
        workbook = load_workbook(BytesIO(exported.content))
        assert workbook.sheetnames == ["景点圈与等级汇总", "逐条明细"]
        assert workbook.worksheets[0]["B2"].value == body["total_records"]
        assert workbook.worksheets[1].max_row - 1 == body["total_records"]
        assert {workbook.worksheets[1].cell(row, 2).value for row in range(2, workbook.worksheets[1].max_row + 1)} == {employee_no}
        with SessionLocal() as db:
            assert db.query(AuditLog).filter_by(action="导出声明登记统计").count() >= 1


def test_direct_material_download_uses_event_snapshot_name_and_keeps_authorization() -> None:
    with TestClient(app) as client:
        document = fitz.open()
        document.new_page().insert_text((50, 50), "Declaration material")
        content = document.tobytes()
        document.close()
        path = FILE_DIR / "declaration-download-test.pdf"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        with SessionLocal() as db:
            employee = db.query(Employee).filter_by(employee_no="CMTEST01").one()
            dtype = db.query(DeductionType).first()
            level = db.query(DeductionLevel).filter_by(code="STATEMENT").one()
            stored = StoredFile(storage_key=path.name, original_filename="原始材料.pdf", extension=".pdf",
                mime_type="application/pdf", file_size=len(content), sha256=sha256(content).hexdigest(),
                uploaded_by=employee.id, status="active")
            db.add(stored)
            db.flush()
            db.add(DeductionRecord(employee_id=employee.id, employee_no=employee.employee_no,
                employee_name="凌元富", employee_role_snapshot="CM", attraction_id_snapshot=employee.attraction_id,
                deduction_type_id=dtype.id, deduction_type_name="考勤-未打卡", deduction_level_id=level.id,
                deduction_level_name=level.name, points=Decimal("1.00"), occurred_on="2026-09-24",
                deduction_month="2026-09", description="下载命名测试", document_file_id=stored.id,
                submitter_id=employee.id, submitter_name=employee.name, submitter_role_snapshot="CM",
                permission_scope_snapshot="test", status="active", material_status="ready"))
            db.commit()
            file_id = stored.id
        login(client, "TATEST01")
        response = client.get(f"/api/files/{file_id}")
        assert response.status_code == 200, response.text
        disposition = unquote(response.headers["content-disposition"])
        assert disposition == "attachment; filename*=UTF-8''2026-09-24_凌元富_考勤-未打卡.pdf"
        downloaded = fitz.open(stream=response.content, filetype="pdf")
        assert "TATEST01" in "".join(page.get_text() for page in downloaded)
        downloaded.close()
        preview = client.get(f"/api/files/{file_id}", params={"preview": "true"})
        assert preview.status_code == 200
        assert unquote(preview.headers["content-disposition"]) == "inline; filename*=UTF-8''原始材料.pdf"
        with SessionLocal() as db:
            assert db.get(StoredFile, file_id).original_filename == "原始材料.pdf"
            assert db.query(AuditLog).filter_by(action="下载带水印材料", entity_id=file_id).count() >= 1
        client.post("/api/logout")
        login(client, "CMTEST02")
        assert client.get(f"/api/files/{file_id}").status_code == 403


def test_material_download_filename_removes_path_and_control_characters() -> None:
    from app.routers.files import deduction_download_name
    row = DeductionRecord(occurred_on="2026-09-24", employee_name="姓名/测试", deduction_type_name='类型:未打卡\\测试\n')
    name = deduction_download_name(row, ".pdf")
    assert name == "2026-09-24_姓名-测试_类型-未打卡-测试-.pdf"


@pytest.mark.parametrize("result_code,month", [("MEMO", "2024-05"), ("WARNING_1", "2024-08")])
def test_card_links_cross_filters_keep_scores_and_statistics(result_code, month) -> None:
    from app.deduction_policy import deduction_counts_for_score
    with TestClient(app) as client:
        with SessionLocal() as db:
            employee = db.query(Employee).filter_by(employee_no="CMTEST02").one()
            levels = {row.code: row for row in db.query(DeductionLevel).all()}
            dtype = db.query(DeductionType).first()
            material = StoredFile(storage_key=f"test/association-{month}.pdf", original_filename="材料.pdf",
                extension=".pdf", mime_type="application/pdf", file_size=1, sha256="2"*64,
                uploaded_by=employee.id, status="active")
            db.add(material); db.flush()
            def add(day, status="active", role=None, code="STATEMENT", points="1"):
                level = levels[code]
                row = DeductionRecord(employee_id=employee.id, employee_no=employee.employee_no,
                    employee_name=employee.name, employee_role_snapshot="CM", attraction_id_snapshot=employee.attraction_id,
                    deduction_type_id=dtype.id, deduction_type_name=dtype.name, deduction_level_id=level.id,
                    deduction_level_name=level.name, points=Decimal(points), occurred_on=day, deduction_month=day[:7],
                    description="关联卡片测试", document_file_id=material.id, submitter_id=employee.id, submitter_name="登记人",
                    submitter_role_snapshot="CM", permission_scope_snapshot="test", status=status,
                    material_status="missing" if status=="pending_material" else "ready", upgrade_role=role,
                    void_reason="填写错误" if status=="void" else None)
                db.add(row); db.flush()
                return row
            first=add("2024-03-01", role="source_first")
            second=add(month+"-01", role="source_second", points="7")  # legacy nonzero stored points still do not score
            result=add(month+"-02", role="result", code=result_code, points=str(levels[result_code].points))
            pending=add(month+"-03", status="pending_material")
            failed=add(month+"-04", status="material_failed")
            processing=add(month+"-05", status="material_processing")
            reviewing=add(month+"-06", status="pending_upgrade", role="source_second")
            void=add(month+"-07", status="void")
            ordinary=add(month+"-08", code="MEMO", points="1.5")
            direct=add(month+"-09", code="WARNING_2", points="10")
            work=DeductionUpgradeRequest(employee_id=employee.id, deduction_type_id=dtype.id,
                first_deduction_id=first.id, second_deduction_id=second.id, reviewer_id=employee.id,
                reviewer_name="审核人", status="approved", result_level_id=levels[result_code].id,
                result_deduction_id=result.id, submitted_by=employee.id, submitted_by_name="登记人")
            db.add(work); db.flush()
            first.upgrade_request_id=second.upgrade_request_id=work.id
            # Result intentionally has no request ID (legacy production shape).
            ids={name:row.id for name,row in locals().copy().items() if isinstance(row,DeductionRecord)}
            all_ids=set(ids.values())
            db.commit()
            original={row.id:(row.status,row.points,row.upgrade_role) for row in db.query(DeductionRecord).filter(DeductionRecord.id.in_(all_ids))}
            score_before=sum(row.points for row in db.query(DeductionRecord).filter(DeductionRecord.id.in_(all_ids)) if deduction_counts_for_score(row))
            statement_level=levels["STATEMENT"].id
        login(client,"TAGSMTEST01")
        params={"month":month,"keyword":"CMTEST02"}
        data=client.get('/api/declaration-statistics',params=params).json()
        cards={r['id']:r for r in data['detail_records']}
        assert len(cards)==9 and data['total_records']==8
        assert cards[ids['second']]['actual_points']==0
        assert cards[ids['ordinary']]['actual_points']==1.5
        assert cards[ids['direct']]['actual_points']==10 and cards[ids['direct']]['upgrade_links']==[]
        for name in ('pending','failed','processing','reviewing','void'):
            assert cards[ids[name]]['actual_points']==0
        assert cards[ids['void']]['score_status']=='已作废 · 不计分'
        assert cards[ids['void']]['void_reason']=='填写错误'
        current=client.get('/api/declaration-statistics',params={**params,'status':'current'}).json()
        assert {r['id'] for r in current['detail_records']} == set(cards)-{ids['void']}
        assert current['statuses']['待补材料']==3  # missing, failed and processing
        assert current['total_records']==data['total_records']-1
        linked={r['id']:r for r in data['related_records']}
        assert set(linked)=={ids['first'],ids['second'],ids['result']}
        for rid in linked:
            assert {r['id'] for r in linked[rid]['upgrade_links'][0]['records']}==set(linked)
        for filters in ({'level_id':statement_level,'status':'已生效'}, {'status':'待补材料'}):
            filtered=client.get('/api/declaration-statistics',params={**params,**filters}).json()
            assert all(r['business_status']==filters['status'] for r in filtered['detail_records'])
            if 'level_id' in filters:
                assert ids['result'] not in {r['id'] for r in filtered['detail_records']}
                assert set(linked)=={r['id'] for r in filtered['related_records']}
        # Only the second source is visible: still available even with zero summary records.
        filtered=client.get('/api/declaration-statistics',params={**params,'level_id':statement_level,'status':'已生效'}).json()
        assert filtered['total_records']==0 and len(filtered['detail_records'])==1
        exported=client.get('/api/declaration-statistics/export',params=params)
        assert exported.status_code==200
        wb=load_workbook(BytesIO(exported.content))
        assert wb.worksheets[0]['B2'].value==8 and wb.worksheets[1].max_row-1==8
        with SessionLocal() as db:
            after={row.id:(row.status,row.points,row.upgrade_role) for row in db.query(DeductionRecord).filter(DeductionRecord.id.in_(all_ids))}
            assert after==original
            assert sum(row.points for row in db.query(DeductionRecord).filter(DeductionRecord.id.in_(all_ids)) if deduction_counts_for_score(row))==score_before
        client.post('/api/logout'); login(client,'CMTEST02')
        assert client.get('/api/declaration-statistics',params=params).status_code==403


@pytest.mark.parametrize(("ready", "first_day", "second_day", "label"), [
    (False, "2025-03-31", "2025-04-01", "待材料就绪"),
    (True, "2025-05-31", "2025-06-01", "材料已就绪 · 待重新指派"),
])
def test_cross_month_link_matches_recovery_work_status(ready, first_day, second_day, label):
    with TestClient(app) as client:
        with SessionLocal() as db:
            employee = db.query(Employee).filter_by(employee_no="CMTEST02").one()
            registrar = db.query(Employee).filter_by(employee_no="TATEST01").one()
            statement = db.query(DeductionLevel).filter_by(code="STATEMENT").one()
            kind = db.query(DeductionType).first()
            pdf = StoredFile(storage_key=f"test/recovery-{second_day}.pdf", original_filename="声明材料.pdf",
                             extension=".pdf", mime_type="application/pdf", file_size=1,
                             sha256="2"*64, uploaded_by=registrar.id, status="active")
            db.add(pdf)
            db.flush()
            common = dict(employee_id=employee.id, employee_no=employee.employee_no, employee_name=employee.name,
                          employee_role_snapshot="CM", attraction_id_snapshot=employee.attraction_id,
                          deduction_type_id=kind.id, deduction_type_name=kind.name,
                          deduction_level_id=statement.id, deduction_level_name=statement.name,
                          description="跨月关联状态", document_file_id=pdf.id, submitter_id=registrar.id,
                          submitter_name=registrar.name, submitter_role_snapshot="TA主管", permission_scope_snapshot="test")
            first = DeductionRecord(**common, occurred_on=first_day, deduction_month=first_day[:7],
                                    points=Decimal("1"), status="active", material_status="ready", upgrade_role="source_first")
            second = DeductionRecord(**common, occurred_on=second_day, deduction_month=second_day[:7],
                                     points=Decimal("0"), status="pending_upgrade" if ready else "pending_material",
                                     material_status="ready" if ready else "missing",
                                     upgrade_state="awaiting_reviewer" if ready else "awaiting_material",
                                     upgrade_role="source_second")
            db.add_all([first, second])
            db.flush()
            work = DeductionUpgradeRequest(employee_id=employee.id, deduction_type_id=kind.id,
                                           first_deduction_id=first.id, second_deduction_id=second.id,
                                           reviewer_id=employee.id, reviewer_name="已失效审核人",
                                           submitted_by=registrar.id, submitted_by_name=registrar.name,
                                           status="awaiting_material")
            db.add(work)
            db.flush()
            first.upgrade_request_id = second.upgrade_request_id = work.id
            first_id, second_id, work_id = first.id, second.id, work.id
            db.commit()

        login(client, "TATEST01")
        recovery = client.get("/api/deduction-upgrades/recovery")
        assert recovery.status_code == 200, recovery.text
        task = next(row for row in recovery.json()["items"] if row["id"] == work_id)
        assert task["status_name"] == label
        login(client, "GSMTEST01")
        for day, expected_id in ((first_day, first_id), (second_day, second_id)):
            params = {"month": day[:7], "keyword": "CMTEST02"}
            response = client.get("/api/declaration-statistics", params=params)
            assert response.status_code == 200, response.text
            data = response.json()
            assert data["total_records"] == 1 and [row["id"] for row in data["detail_records"]] == [expected_id]
            linked = {row["id"]: row for row in data["related_records"]}
            assert set(linked) == {first_id, second_id}
            for row in linked.values():
                link, = row["upgrade_links"]
                assert (link["request_id"], link["status"], link["status_name"]) == (work_id, "awaiting_material", label)
            assert linked[first_id]["actual_points"] == 1 and linked[second_id]["actual_points"] == 0
            assert bool(linked[second_id]["document_url"]) == ready
            exported = client.get("/api/declaration-statistics/export", params=params)
            assert exported.status_code == 200, exported.text
            workbook = load_workbook(BytesIO(exported.content))
            assert workbook.worksheets[0]["B2"].value == 1 and workbook.worksheets[1].max_row - 1 == 1


def test_upgrade_slot_only_for_unused_statements_in_current_window(monkeypatch):
    from app.score_queries import employee_month_scores
    from app.services import declaration_statistics
    from app.services.identity import base_role_at, role_at
    from app.services.scoring_policies import category
    from app.v2_models import EmployeeActingDuty

    today = date(2026, 11, 10)

    class FixedDate(date):
        @classmethod
        def today(cls):
            return today

    monkeypatch.setattr(declaration_statistics, "date", FixedDate)
    with TestClient(app) as client:
        with SessionLocal() as db:
            employee = db.query(Employee).filter_by(employee_no="CMTEST02").one()
            registrar = db.query(Employee).filter_by(employee_no="TATEST01").one()
            assert employee.attraction_id == registrar.attraction_id
            employee_id = employee.id
            # Seed the base role before the fixed scoring dates used by this test.
            assignment = db.query(EmployeeRoleAssignment).filter_by(employee_id=employee_id).one()
            assignment.starts_on = "2026-08-01"
            employee.hired_on = assignment.starts_on
            repeat = db.query(DeductionType).filter_by(code="SICK_LEAVE_VIOLATION").one()
            repeat_id = repeat.id
            standalone = next(kind for kind in db.query(DeductionType).filter_by(active=True)
                              if category(db, "deduction", "all", kind.code, "2026-11-10")["repeat"] == "sum")
            levels = {level.code: level for level in db.query(DeductionLevel)}
            pdf = StoredFile(storage_key="test/upgrade-slot.pdf", original_filename="声明.pdf", extension=".pdf",
                             mime_type="application/pdf", file_size=1, sha256="2"*64,
                             uploaded_by=employee.id, status="active")
            db.add(pdf)
            db.flush()

            def add(day, kind=repeat, level=levels["STATEMENT"], **overrides):
                values = dict(status="active", material_status="ready")
                values.update(overrides)
                row = DeductionRecord(employee_id=employee.id, employee_no=employee.employee_no,
                    employee_name=employee.name, employee_role_snapshot="CM", attraction_id_snapshot=employee.attraction_id,
                    deduction_type_id=kind.id, deduction_type_name=kind.name, deduction_level_id=level.id,
                    deduction_level_name=level.name, points=Decimal("1"), occurred_on=day, deduction_month=day[:7],
                    description="三个月升级提示", document_file_id=pdf.id, submitter_id=employee.id,
                    submitter_name=employee.name, submitter_role_snapshot="CM", permission_scope_snapshot="test", **values)
                db.add(row)
                db.flush()
                return row.id

            edge = add("2026-08-10")
            outside = add("2026-08-09")
            inactive = add("2026-08-11", status="void")
            occupied = add("2026-08-12", upgrade_role="source_first", upgrade_state="pending")
            legacy = add("2026-08-13", legacy_upgrade_excluded=True)
            other_type = add("2026-08-14", kind=standalone)
            memo = add("2026-08-15", level=levels["MEMO"])
            pending = add("2026-08-16", status="pending_material", material_status="missing")
            db.commit()
            deduction_score = employee_month_scores(db, "2026-08", [employee_id])[0]["deduction_score"]

        login(client, "TATEST01")
        def statistics():
            response = client.get("/api/declaration-statistics", params={"month":"2026-08", "keyword":"CMTEST02"})
            assert response.status_code == 200, response.text
            return response.json()

        baseline = statistics()
        cards = {row["id"]: row for row in baseline["detail_records"]}
        assert cards[edge]["upgrade_slot_open"]
        assert cards[edge]["actual_points"] == cards[edge]["registered_points"] == 1
        assert memo not in cards and baseline["protected_counts"]["MEMO"] >= 1
        for record_id in (outside, inactive, occupied, legacy, other_type, pending):
            assert not cards[record_id]["upgrade_slot_open"]

        with SessionLocal() as db:
            employee = db.get(Employee, employee_id)
            account = db.query(UserAccount).filter_by(employee_id=employee_id).one()
            supervisor = db.query(Role).filter_by(code="SUPERVISOR").one()
            promotion = EmployeeRoleAssignment(employee_id=employee_id, role_id=supervisor.id,
                                               starts_on="2026-11-10", status="cancelled")
            db.add(promotion)
            db.commit()
            try:
                for scenario, active, enabled, promotion_status in (
                    ("账号停用", True, False, "cancelled"),
                    ("员工离职", False, True, "cancelled"),
                    ("当前角色改为主管", True, True, "active"),
                ):
                    employee.is_active = active
                    account.enabled = enabled
                    promotion.status = promotion_status
                    db.commit()
                    data = statistics()
                    card = next(row for row in data["detail_records"] if row["id"] == edge)
                    assert card == {**cards[edge], "upgrade_slot_open": False}, scenario
                    for key in ("total_records", "employee_count", "statuses", "circles"):
                        assert data[key] == baseline[key], scenario
                    employee.is_active = True
                    account.enabled = True
                    promotion.status = "cancelled"
                    db.commit()
                    assert statistics() == baseline, scenario
            finally:
                employee.is_active = True
                account.enabled = True
                db.delete(promotion)
                db.commit()

        with SessionLocal() as db:
            acting_role = db.query(Role).filter_by(code="TA_SUPERVISOR").one()
            db.add(EmployeeActingDuty(employee_id=employee_id, role_id=acting_role.id,
                                      starts_on=today.isoformat(), status="active"))
            db.commit()
            assert role_at(db, employee_id, today).code == "TA_SUPERVISOR"
            assert base_role_at(db, employee_id, today).code in {"CM", "TR"}
            assert employee_month_scores(db, "2026-08", [employee_id])[0]["deduction_score"] == deduction_score

        def preview():
            response = client.get("/api/deduction-upgrades/preview", params={
                "employee_id": employee_id, "deduction_type_id": repeat_id, "occurred_on": today.isoformat(),
            })
            assert response.status_code == 200, response.text
            return response.json()

        assert statistics() == baseline
        assert preview()["first_record"]["id"] == edge

        today += timedelta(days=1)
        expired = next(row for row in statistics()["detail_records"] if row["id"] == edge)
        assert expired == {**cards[edge], "upgrade_slot_open": False}
        assert not preview()["eligible"]
