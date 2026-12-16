from __future__ import annotations
from datetime import date
import os
from pathlib import Path
import tempfile
from io import BytesIO
import json
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime

os.environ["RECOGNITION_V2_DATA_DIR"] = tempfile.mkdtemp(prefix="hr-report-test-")
os.environ["RECOGNITION_ENABLE_TEST_ACCOUNTS"] = "1"
os.environ["RECOGNITION_TEST_DEFAULT_PASSWORD"] = "1234"
os.environ["RECOGNITION_TEST_ADMIN_PASSWORD"] = "HR123"

from fastapi.testclient import TestClient
from app.main import app
from app.hr_monthly_pptx import NS, ROOT
from app.hr_monthly_report import REPORT_ROLES
from app.database.reference_data import ROLE_PERMISSION_CODES
from app.hr_monthly_pptx import build_pptx


REPORT_TEST_MONTH = date.today().strftime("%Y-%m")
from app.routers.hr_monthly_reports import digest


def login(client, name="GSMTEST01", password="1234"):
    response = client.post("/api/login", json={"employee_no": name, "password": password})
    assert response.status_code == 200, response.text


def test_permission_mapping_explicit():
    assert {r for r, p in ROLE_PERMISSION_CODES.items() if "HR_MONTHLY_REPORT" in p} == REPORT_ROLES


def test_preview_digest_encodes_production_datetime_values():
    report = {
        "generated_at": "volatile-preview-time",
        "summary": {"month_closed_at": datetime(2026, 9, 30, 8, 45, 12), "employee_count": 46},
    }
    encoded_report = {
        "generated_at": "different-preview-time",
        "summary": {"month_closed_at": "2026-09-30T08:45:12", "employee_count": 46},
    }
    assert digest(report) == digest(encoded_report)


def test_preview_and_export_all_templates():
    with TestClient(app) as client:
        login(client)
        options = client.get("/api/hr-monthly-reports/options")
        assert options.status_code == 200, options.text
        assert len(options.json()["templates"]) == 3
        response = client.get("/api/hr-monthly-reports/preview?month=2026-09")
        assert response.status_code == 200, response.text
        preview = response.json()
        data = preview["report"]
        assert data["summary"]["employee_count"] == sum(r["employee_count"] for r in data["circles"])
        for template in ("forest", "minimal", "warm"):
            result = client.post("/api/hr-monthly-reports/export", data={"config": json.dumps({"month": "2026-09", "template": template, "preview_digest": preview["digest"]})})
            assert result.status_code == 200, result.text[:300] if result.status_code != 200 else ""
            with zipfile.ZipFile(BytesIO(result.content)) as archive:
                slide_names = [n for n in archive.namelist() if n.startswith("ppt/slides/report") and n.endswith(".xml")]
                assert slide_names
                text = "".join(archive.read(n).decode() for n in slide_names)
                assert "示例" not in text and "9000001" not in text
                assert "960 条" not in text
                assert "CONFIDENTIAL" in text
                assert all("FZ TEAM WORKBENCH" in archive.read(n).decode() for n in slide_names)
                assert not any("notesSlide" in n for n in archive.namelist())
                assert not any(n.startswith("ppt/slides/slide") and n.endswith(".xml") for n in archive.namelist())
                assert str(data["summary"]["employee_count"]) + " 人" in text
                for n in archive.namelist():
                    if n.endswith(".xml") or n.endswith(".rels"):
                        ET.fromstring(archive.read(n))


def test_scope_validation_and_stale_preview():
    with TestClient(app) as client:
        login(client)
        assert client.get("/api/hr-monthly-reports/preview?month=2026-13").status_code == 400
        assert client.get("/api/hr-monthly-reports/preview?month=2026-09&attraction_id=99999").status_code == 400
        assert client.post("/api/hr-monthly-reports/export", data={"config": json.dumps({"month": "2026-09", "preview_digest": "stale"})}).status_code == 409
        assert client.post("/api/hr-monthly-reports/export", content=b"", headers={"Content-Length": str(33 * 1024 * 1024)}).status_code == 413
        for circle in client.get("/api/hr-monthly-reports/options").json()["attractions"]:
            response = client.get("/api/hr-monthly-reports/preview", params={"month": "2026-07", "attraction_id": circle["id"]})
            assert response.status_code == 200, response.text
            assert len(response.json()["report"]["circles"]) == 1


def test_plan_matches_export_and_ignores_unselected_historical_changes():
    from app.database.connection import SessionLocal
    from app.v2_models import MonthClosure

    prefix = "/api/hr-monthly-reports"
    with TestClient(app) as client:
        login(client)
        config = {"month": "2026-01", "template": "forest", "sections": ["overview", "notes", "birthdays"], "notes": "本月演练总结"}
        response = client.post(f"{prefix}/plan", json=config)
        assert response.status_code == 200, response.text
        plan = response.json()
        assert [page["section"] for page in plan["pages"]] == ["cover", "overview", "notes"]
        assert [row["section"] for row in plan["skipped"]] == ["birthdays"]
        summary = plan["report"]["summary"]
        overview = plan["pages"][1]
        assert overview["title"] == f'本月确认认可{summary["recognition_count"]}条'
        assert f'{summary["employee_count"]} 人' in overview["text"]["metrics"]
        config["plan_digest"] = plan["digest"]
        with SessionLocal() as db:
            db.add(MonthClosure(closure_month="2025-12", status="closed"))
            db.commit()
        response = client.post(f"{prefix}/export", data={"config": json.dumps(config)},
                               files={"photos": ("excluded.png", b"not an image", "image/png")})
        assert response.status_code == 200, response.text if not response.is_success else ""
        with zipfile.ZipFile(BytesIO(response.content)) as archive:
            slides = sorted(n for n in archive.namelist() if n.startswith("ppt/slides/report") and n.endswith(".xml"))
            assert len(slides) == len(plan["pages"])
            slide = ET.fromstring(archive.read(slides[1]))
            runs = [element.text for element in slide.findall(".//a:t", NS)]
            assert overview["title"] in runs
            assert overview["text"]["metrics"].splitlines()[0] in runs
            assert "本月演练总结".encode() in archive.read(slides[-1])
        config["notes"] = "更新后的演练总结"
        assert client.post(f"{prefix}/export", data={"config": json.dumps(config)}).status_code == 409
        config["notes"] = "本月演练总结"
        with SessionLocal() as db:
            db.add(MonthClosure(closure_month="2026-01", status="closed"))
            db.commit()
        assert client.post(f"{prefix}/export", data={"config": json.dumps(config)}).status_code == 409
        refreshed = client.post(f"{prefix}/plan", json=config).json()
        assert refreshed["digest"] != plan["digest"]
        assert refreshed["report"]["scoring_closed"]


def test_meeting_brief_defaults_for_ui_and_exports_six_editable_pages():
    prefix = "/api/hr-monthly-reports"
    with TestClient(app) as client:
        login(client)
        assert client.get(f"{prefix}/options").json()["default_mode"] == "brief"
        config = {"mode": "brief", "month": "2026-11", "meeting_notes": "完成本月遗留事项\n核对下月出勤资料"}
        plan = client.post(f"{prefix}/plan", json=config).json()
        assert [p["title"] for p in plan["pages"]] == [
            "HR 月报", "本月速览", "人员与出勤", "认可与宾客反馈", "待处理事项", "下月安排",
        ]
        result = client.post(f"{prefix}/export", data={"config": json.dumps({**config, "plan_digest": plan["digest"]})})
        assert result.status_code == 200
        with zipfile.ZipFile(BytesIO(result.content)) as archive:
            pages = [n for n in archive.namelist() if n.startswith("ppt/slides/report") and n.endswith(".xml")]
            assert len(pages) == 6
            text = [n.text for n in ET.fromstring(archive.read("ppt/slides/report6.xml")).findall(".//a:t", NS)]
            assert "完成本月遗留事项" in text and "核对下月出勤资料" in text
        too_many_lines = {**config, "meeting_notes": "待办\n" * 5}
        assert client.post(f"{prefix}/plan", json=too_many_lines).status_code == 400


def test_month_end_roster_cutoff_and_missing_hire_date(monkeypatch):
    from app.database.connection import SessionLocal
    from app.hr_monthly_report import report_data
    from app.services import hr_report_insights
    from app.v2_models import Attraction, Employee

    monkeypatch.setattr(hr_report_insights, "business_today", lambda: date(2026, 12, 4))
    with TestClient(app) as client:
        login(client)
        with SessionLocal() as db:
            circle = db.query(Attraction).filter_by(employee_circle=True).first()
            names = {circle.id: circle.name}
            october = hr_report_insights.personnel_rows(db, "2026-10", names)[0]
            december_before = hr_report_insights.personnel_rows(db, "2026-12", names)[0]
            db.add_all([
                Employee(employee_no="AUDIT_LATE", name="后补档案", attraction_id=circle.id,
                         created_at=datetime(2026, 11, 2)),
                Employee(employee_no="AUDIT_REHIRED", name="复聘员工", attraction_id=circle.id, is_active=False,
                         hired_on="2026-10-05", terminated_on="2026-11-15", employment_history=json.dumps([
                             {"hired_on": "2026-01-01", "terminated_on": "2026-03-01", "attraction_id": circle.id},
                         ])),
                Employee(employee_no="AUDIT_FUTURE", name="未到入职日", attraction_id=circle.id,
                         hired_on="2026-12-20", created_at=datetime(2026, 12, 1)),
            ])
            db.commit()
            corrected = hr_report_insights.personnel_rows(db, "2026-10", names)[0]
            assert corrected["closing"] == october["closing"] + 1
            assert corrected["hired"] == october["hired"] + 1
            assert corrected["closing_unverified"] == october["closing_unverified"]
            november = hr_report_insights.personnel_rows(db, "2026-11", names)[0]
            assert november["closing_unverified"] > corrected["closing_unverified"]
            december = report_data(db, "2026-12", circle.id, with_trend=False)
            assert december["data_cutoff"] == "2026-12-04"
            assert december["period_elapsed"] is False and december["attendance"][0]["perfect"] is None
            assert december["personnel"][0]["hired"] == december_before["hired"]
            assert december["personnel"][0]["closing"] == december_before["closing"]
        assert client.post("/api/hr-monthly-reports/plan", json={"month": "2027-01", "mode": "brief"}).status_code == 400


def test_backlog_cutoff_and_replayed_archive_revision(monkeypatch):
    from app.database.connection import SessionLocal
    from app.services import hr_report_insights
    from app.v2_models import (Announcement, AnnouncementDelivery, AnnouncementTrainingConfig, AnnouncementVersion,
                               Attraction, DeductionLevel, DeductionRecord, DeductionType, Employee,
                               HRMonthlyReportArchive, MonthClosure, StoredFile)

    monkeypatch.setattr(hr_report_insights, "business_today", lambda: date(2026, 12, 4))
    prefix = "/api/hr-monthly-reports"
    with TestClient(app) as client:
        login(client)
        with SessionLocal() as db:
            actor = db.query(Employee).filter_by(employee_no="GSMTEST01").one()
            employee = db.query(Employee).filter_by(employee_no="CMTEST01").one()
            circle = db.query(Attraction).filter_by(employee_circle=True).first()
            config = {"month": "2026-11", "attraction_id": circle.id, "mode": "brief", "archive_version": 0}
            material = StoredFile(storage_key="hr-review/material.pdf", original_filename="测试材料.pdf", extension=".pdf",
                                  mime_type="application/pdf", file_size=1, sha256="1"*64, uploaded_by=actor.id, status="active")
            kind, level = db.query(DeductionType).first(), db.query(DeductionLevel).first()
            db.add(material)
            db.flush()
            pending = DeductionRecord(employee_id=employee.id, employee_no=employee.employee_no, employee_name=employee.name,
                                      employee_role_snapshot="CM", attraction_id_snapshot=circle.id, deduction_type_id=kind.id,
                                      deduction_type_name=kind.name, deduction_level_id=level.id, deduction_level_name=level.name,
                                      points=1, occurred_on="2026-10-18", deduction_month="2026-10", description="待补材料样例",
                                      document_file_id=material.id, submitter_id=actor.id, submitter_name=actor.name,
                                      submitter_role_snapshot="GSM", permission_scope_snapshot="test", status="pending_material",
                                      material_status="missing", submitted_at=datetime(2026, 10, 18))
            announcement = Announcement(publisher_id=actor.id, owner_id=actor.id, request_key="hr-p1-training", payload_digest="a"*64,
                                        status="published", published_at=datetime(2026, 10, 8), current_version=2)
            db.add_all([pending, announcement])
            db.flush()
            for number, published, due in [(1, datetime(2026, 10, 8), "2026-10-24"), (2, datetime(2026, 12, 2), "2026-12-09")]:
                version = AnnouncementVersion(announcement_id=announcement.id, number=number, title="培训样例", body="测试", category="training",
                                              scope_kind="circle", attraction_ids_json=json.dumps([circle.id]), tiers_json="[]",
                                              confirmation_level=3, effective_on=published.date().isoformat(), due_on=due,
                                              request_key=f"hr-p1-training-{number}", payload_digest="b"*64, created_by=actor.id, created_at=published)
                db.add(version)
                db.flush()
                db.add(AnnouncementTrainingConfig(version_id=version.id, trainer_scope="all", circle_id=circle.id))
                db.add(AnnouncementDelivery(version_id=version.id, employee_id=employee.id, employee_no=employee.employee_no,
                                            employee_name=employee.name, attraction_id=circle.id, role_label="CM", due_on=due,
                                            delivered_at=published, status="superseded" if number == 1 else "pending"))
            closure = MonthClosure(closure_month="2026-11", attraction_id=circle.id, status="closed", closed_at=datetime(2026, 12, 1))
            db.add(closure)
            db.commit()

            def preview(**overrides):
                response = client.post(f"{prefix}/plan", json={**config, **overrides})
                assert response.is_success, response.text
                return response.json()

            original = preview()
            assert original["data_cutoff"] == "2026-11-30" and original["can_archive"]
            assert original["pages"][4]["rows"][0][1:] == ["1 条", "本月 0 · 前期 1"]
            assert original["pages"][4]["rows"][2][1:] == ["1 项", "本月 0 · 前期 1"]
            december = preview(month="2026-12")
            assert december["data_cutoff"] == "2026-12-04"
            assert december["pages"][4]["rows"][2][1] == "0 项"
            first = {**config, "plan_digest": original["digest"], "expected_archive_version": 0}
            response = client.post(f"{prefix}/archive", json=first)
            assert response.status_code == 201, response.text
            assert client.post(f"{prefix}/archive", json=first).status_code == 409
            sealed = preview(archive_version=None)
            assert sealed["archive_version"] == 1
            assert sealed["archive_review"]["open"] == sealed["archive_review"]["resealed"] == []
            compare = {"month": config["month"], "attraction_id": circle.id, "archive_version": 1}
            from app import hr_monthly_report
            reads = []
            original_scores = hr_monthly_report.report_scores

            def observe_scores(db, month, *args, **kwargs):
                reads.append(month)
                return original_scores(db, month, *args, **kwargs)

            with monkeypatch.context() as patch:
                patch.setattr(hr_monthly_report, "report_scores", observe_scores)
                preview(archive_version=1)
                assert reads == []
                unchanged = client.get(f"{prefix}/compare", params=compare)
                assert reads == ["2026-11"]
            assert unchanged.status_code == 200, unchanged.text
            assert unchanged.json()["changes"] == []
            assert client.get(f"{prefix}/compare", params={**compare, "archive_version": 99}).status_code == 404
            assert client.get(f"{prefix}/compare", params={**compare, "archive_version": 0}).status_code == 422

            pending.status = "active"
            pending.material_status = "ready"
            pending.material_uploaded_at = datetime(2026, 12, 2)
            db.commit()
            assert preview()["pages"][4]["rows"][0][1] == "1 条"
            assert preview(month="2026-12")["pages"][4]["rows"][0][1] == "0 条"

            pending.material_uploaded_at = datetime(2026, 11, 27)
            db.commit()
            assert client.post(f"{prefix}/export", data={"config": json.dumps(first)}).status_code == 409
            updated = preview()
            assert updated["pages"][4]["rows"][0][1] == "0 条"
            revision = {**config, "plan_digest": updated["digest"], "expected_archive_version": 1}
            assert client.post(f"{prefix}/archive", json=revision).status_code == 400
            response = client.post(f"{prefix}/archive", json={**revision, "revision_reason": "补录11月材料接收时间"})
            assert response.status_code == 201, response.text
            assert preview(archive_version=None)["archive_version"] == 2
            restored = preview(archive_version=1)
            assert restored["archive_review"]["latest"] == 2
            differences = client.get(f"{prefix}/compare", params=compare).json()
            assert {"label": "前期待补材料", "before": 1, "after": 0} in differences["changes"]
            assert restored["pages"][4]["rows"][0][1] == "1 条"
            assert restored["pages"][4]["rows"][2][1] == "1 项"
            download = client.post(f"{prefix}/export", data={"config": json.dumps({**config, "archive_version": 1, "plan_digest": restored["digest"]})})
            assert download.is_success and "_v1.pptx" in download.headers["content-disposition"]
            with zipfile.ZipFile(BytesIO(download.content)) as archive:
                assert len([name for name in archive.namelist() if name.startswith("ppt/slides/report") and name.endswith(".xml")]) == 6

            closure.status = "open"
            db.commit()
            assert preview()["can_archive"] is False
            reopened = preview(archive_version=1)
            assert reopened["digest"] == restored["digest"]
            assert reopened["archive_review"]["open"] == [circle.name]
            assert not client.get(f"{prefix}/compare", params=compare).json()["scoring_closed"]
            stale_revision = {**revision, "expected_archive_version": 2, "revision_reason": "月结已重开"}
            assert client.post(f"{prefix}/archive", json=stale_revision).status_code == 409
            assert db.query(HRMonthlyReportArchive).filter_by(month="2026-11", scope_key=str(circle.id)).count() == 2
            from datetime import timedelta
            closure.status = "closed"
            closure.closed_at = datetime.now() + timedelta(seconds=1)
            db.commit()
            resealed = preview(archive_version=1)
            assert resealed["archive_review"]["resealed"] == [circle.name]
            assert resealed["digest"] == restored["digest"]
            client.post("/api/logout")
            login(client, "CMTEST01")
            assert client.get(f"{prefix}/compare", params=compare).status_code == 403


def test_comparison_detects_compensating_score_changes_and_personnel_changes():
    from app.hr_monthly_report import report_difference
    def snapshot(rows):
        return {"summary": {"total_score": 10}, "rankings": [{"rows": [
            {"employee_id": eid, "total_score": score} for eid, score in rows]}],
            "archive_version": 1, "scoring_closed": True}
    diff = report_difference(snapshot([(1, 6), (2, 4), (3, 0)]), snapshot([(1, 4), (2, 6), (4, 0)]))
    assert (diff["added"], diff["removed"], diff["changed"], diff["changes"]) == (1, 1, 2, [])


def test_recognition_coverage_deduplicates_people_and_shows_count_gap():
    from types import SimpleNamespace
    from app.hr_monthly_report import recognition_metrics

    records = [SimpleNamespace(employee_id=eid, home_attraction_id=cid)
               for eid, cid in [(1, 10), (1, 10), (1, 10), (2, 10), (3, 10)]]
    metrics = recognition_metrics(records, {1: 10, 2: 20}, strict_circle=True)
    assert metrics["recognition_coverage"] == 50
    assert metrics["recognitions_per_employee"] == 1.5
    assert metrics["scoring_recognition_count"] == 3
    assert metrics["recognitions_outside_population"] == 2
    assert recognition_metrics(records, {1: 10, 2: 20})["recognition_coverage"] == 100


def test_unauthorized_endpoints():
    with TestClient(app) as client:
        assert client.get("/api/hr-monthly-reports/options").status_code == 401
        login(client, "CMTEST01")
        assert client.get("/api/hr-monthly-reports/options").status_code == 403
        assert client.get("/api/hr-monthly-reports/preview?month=2026-09").status_code == 403
        assert client.post("/api/hr-monthly-reports/export", data={"config": '{"month":"2026-09"}'}).status_code == 403


def test_all_role_guards():
    with TestClient(app) as client:
        for account, password, allowed in (("AMTEST01", "1234", True), ("OMTEST01", "1234", True), ("HR01", "HR123", True), ("TAGSMTEST01", "1234", False), ("SUPTEST01", "1234", False)):
            login(client, account, password)
            assert client.get("/api/hr-monthly-reports/options").status_code == (200 if allowed else 403)


def test_authorized_roles_can_export_each_new_direction():
    with TestClient(app) as client:
        for account, password in (("GSMTEST01", "1234"), ("AMTEST01", "1234"), ("OMTEST01", "1234"), ("HR01", "HR123")):
            login(client, account, password)
            options = client.get("/api/hr-monthly-reports/options").json()
            assert [r["name"] for r in options["templates"]] == ["管理纪要", "数据简报", "团队月刊"]
            preview = client.get("/api/hr-monthly-reports/preview?month=2026-09").json()
            for template in ("forest", "minimal", "warm"):
                result = client.post("/api/hr-monthly-reports/export", data={"config": json.dumps({"month": "2026-09", "template": template, "sections": ["overview"], "preview_digest": preview["digest"]})})
                assert result.status_code == 200
                with zipfile.ZipFile(BytesIO(result.content)) as archive:
                    assert len([n for n in archive.namelist() if n.startswith('ppt/slides/report') and n.endswith('.xml')]) == 2


def test_photos_choose_encoding_and_strip_metadata():
    from PIL import Image
    from app.routers.hr_monthly_reports import prepare_photo
    raw = BytesIO()
    Image.effect_noise((1200, 800), 70).convert('RGB').save(raw, 'PNG')
    photo = prepare_photo(raw.getvalue(), (1000, 700))
    assert photo['extension'] == 'jpg'
    assert len(photo['bytes']) < len(raw.getvalue()) / 2
    with Image.open(BytesIO(photo['bytes'])) as image:
        assert image.size == (1000, 667)
        assert not image.getexif()
    transparent = BytesIO()
    Image.new('RGBA', (100, 80), (0, 120, 180, 80)).save(transparent, 'PNG')
    assert prepare_photo(transparent.getvalue())['content_type'] == 'image/png'
    opaque = BytesIO()
    Image.effect_noise((600, 400), 60).convert('RGBA').save(opaque, 'PNG')
    assert prepare_photo(opaque.getvalue())['content_type'] == 'image/jpeg'


def test_chart_ticks_distinguish_small_counts_and_negative_fractional_scores():
    from app.hr_monthly_layouts import LayoutReport
    report = LayoutReport('minimal', 'CONFIDENTIAL', '2026-09')
    _, rels = report.add('classification', '有效次数')
    report.chart(rels, ['安全'], [('CM/TR', [1])])
    _, rels = report.add('group-chart', '小组分排名')
    report.chart(rels, ['甲组', '乙组'], [('平均分', [-.25, .4])], '0.00', True)
    with zipfile.ZipFile(BytesIO(report.finish())) as archive:
        count = ET.fromstring(archive.read('ppt/charts/report1.xml'))
        assert float(count.find('.//c:valAx/c:majorUnit', NS).get('val')) >= 1
        score = ET.fromstring(archive.read('ppt/charts/report2.xml'))
        assert float(score.find('.//c:valAx/c:scaling/c:min', NS).get('val')) <= -.25
        assert float(score.find('.//c:valAx/c:scaling/c:max', NS).get('val')) >= .4
        fmt = score.find('.//c:valAx/c:numFmt', NS)
        assert fmt.get('sourceLinked') == '0' and '.' in fmt.get('formatCode')


def test_long_content_chart_clones_and_photo_reuse():
    from copy import deepcopy
    from openpyxl import load_workbook
    from app.routers.hr_monthly_reports import prepare_photo
    from PIL import Image
    with TestClient(app) as client:
        login(client)
        data = client.get('api/hr-monthly-reports/preview?month=2026-09').json()['report']
    data = deepcopy(data)
    long_name = '测试用超长中文与English姓名需要完整保留不能截断'
    data['rankings'] = [{'category': 'CM', 'attraction_name': '跨景点模拟范围', 'rows': [{'rank': i + 1, 'employee_name': long_name, 'employee_no': str(700000 + i), 'recognition_score': 1, 'deduction_score': 2, 'attendance_score': 12, 'total_score': 11} for i in range(31)]}]
    data['recognitions'] = [{'attraction_name': '模拟景点圈', 'category': 'CM', 'type': f'类型{i:02d}', 'count': i + 1} for i in range(15)]
    data['groups'] = [{'name': '特别长的小组名字用于确认完整分页而非缩小字体', 'attraction_name': '跨景点模拟范围', 'employee_count': 12, 'average': 23.45}]
    photo = BytesIO()
    Image.new('RGB', (800, 400), 'navy').save(photo, 'PNG')
    for theme in ('forest', 'minimal', 'warm'):
        content = build_pptx(data, theme, {'recognitions', 'rankings', 'groups', 'photos'}, set(), '', '', [prepare_photo(photo.getvalue())] * 12, '模拟测试', 'CONFIDENTIAL')
        with zipfile.ZipFile(BytesIO(content)) as archive:
            roots = [ET.fromstring(archive.read(n)) for n in archive.namelist() if n.startswith('ppt/slides/report') and n.endswith('.xml')]
            rank_rows = [row for root in roots if 'PR排名：CM' in ''.join(root.itertext()) for row in root.findall('.//a:tbl/a:tr', NS)[1:]]
            assert len(rank_rows) == 31
            for row in rank_rows:
                assert ''.join(t.text or '' for t in row.findall('a:tc', NS)[1].findall('.//a:t', NS)) == long_name
                assert min(int(s.get('sz')) for s in row.findall('.//a:rPr', NS)) >= 1800
            for root in roots:
                for frame in root.findall('.//p:graphicFrame', NS):
                    if frame.find('.//a:tbl', NS) is not None:
                        y = int(frame.find('p:xfrm/a:off', NS).get('y'))
                        h = int(frame.find('p:xfrm/a:ext', NS).get('cy'))
                        assert (y + h) / 9525 <= 610
            charts = [ET.fromstring(archive.read(n)) for n in archive.namelist() if n.startswith('ppt/charts/report') and n.endswith('.xml')]
            assert len(charts) == 3
            assert sum(len(c.findall('.//c:ser', NS)[0].findall('c:cat/c:strRef/c:strCache/c:pt', NS)) for c in charts) == 15
            assert len([n for n in archive.namelist() if n.startswith('ppt/media/activity-')]) == 1
            assert len([p for root in roots for p in root.findall('.//p:pic', NS) if p.find('p:nvPicPr/p:cNvPr', NS).get('name') == '活动照片']) == 12
            for name in [n for n in archive.namelist() if n.endswith('.xlsx')]:
                book = load_workbook(BytesIO(archive.read(name)))
                assert not any(c.data_type == 'f' for row in book.active for c in row)


def test_native_charts_tables_pagination_and_photos(tmp_path):
    from PIL import Image
    from openpyxl import load_workbook
    from app.hr_monthly_layouts import export_report
    from app.routers.hr_monthly_reports import prepare_photo
    with TestClient(app) as client:
        login(client)
        data = client.get(f"/api/hr-monthly-reports/preview?month={REPORT_TEST_MONTH}").json()["report"]
    data["deductions"] = [{"attraction_name": data["circles"][0]["name"], "category": "CM", "type": "安全", "count": 11}]
    data["recognitions"] = [
        {"attraction_name": data["circles"][0]["name"], "category": "TR", "type": "服务", "count": 29},
        {"attraction_name": data["circles"][0]["name"], "category": "CM", "type": "品质", "count": 9},
    ]
    data["trend"] = [{"month": month, "rate": rate, "draft": False, "circles": []}
                     for month, rate in [("2026-07", 45), ("2026-08", None), ("2026-09", 80)]]
    candidate = data["candidates"][0]
    row = {**candidate, "employee_name": "测试员工", "employee_no": "1234567", "recognition_score": 1,
           "deduction_score": 2, "attendance_score": 12, "total_score": 11}
    data["rankings"] = [{"category": "CM", "attraction_name": "测试景点圈",
                         "rows": [{**row, "employee_id": candidate["employee_id"] + i, "rank": i + 1} for i in range(19)]}]
    photo = BytesIO()
    Image.new("RGB", (800, 400), (80, 140, 80)).save(photo, "PNG")
    nominees = {candidate["employee_id"]}
    notes = "这是测试工作说明。\n" * 12
    birthday = "这是测试生日祝福。\n" * 10
    for theme in ("forest", "minimal", "warm"):
        sections = {"overview", "deductions", "recognitions", "recognition_stats", "rankings", "photos", "notes", "birthdays", "excellent", "closing"}
        content = build_pptx(data, theme, sections, nominees, notes, birthday,
                             [prepare_photo(photo.getvalue())] * 5, "测试活动", "CONFIDENTIAL TEST")
        plan = export_report(data, theme, sections, nominees, notes, birthday,
                             list(range(5)), "测试活动", "", preview=True)
        chart_plan = {f"ppt/embeddings/report{index}.xlsx": page["chart"]
                      for index, page in enumerate(plan, 1) if "chart" in page}
        target = tmp_path / f"{theme}.pptx"
        target.write_bytes(content)
        with zipfile.ZipFile(BytesIO(content)) as archive:
            slides = [ET.fromstring(archive.read(n)) for n in archive.namelist() if n.startswith("ppt/slides/report") and n.endswith(".xml")]
            ranks = [s for s in slides if "PR排名：CM" in ''.join(t.text or '' for t in s.findall('.//a:t', NS))]
            assert all("CONFIDENTIAL TEST" in ''.join(t.text or '' for t in s.findall('.//a:t', NS)) for s in slides)
            assert "示例" not in ''.join(t.text or '' for s in slides for t in s.findall('.//a:t', NS))
            assert len(ranks) == 4  # Six readable 18pt rows per page, no shrinking.
            assert sum(len(s.findall('.//a:tbl/a:tr', NS)) - 1 for s in ranks) == 19
            pics = [p for s in slides for p in s.findall('.//p:pic', NS) if p.find('p:nvPicPr/p:cNvPr', NS).get('name') == '活动照片']
            assert len(pics) == 5
            for pic in pics:
                ext = pic.find('p:spPr/a:xfrm/a:ext', NS)
                assert int(ext.get('cx')) == int(ext.get('cy')) * 2
                assert int(ext.get('cy')) > 1000000
            books = [n for n in archive.namelist() if n.endswith('.xlsx')]
            charts = [n for n in archive.namelist() if n.startswith('ppt/charts/report') and n.endswith('.xml')]
            assert len(books) == len(charts) == 4  # Overview + two classifications + trend.
            assert set(books) == chart_plan.keys()
            for name, preview in chart_plan.items():
                workbook = load_workbook(BytesIO(archive.read(name)))
                assert not any('示例' in str(c.value) for row in workbook.active for c in row)
                for index, (label, values) in enumerate(preview["series"]):
                    category_col, value_col = 2 * index + 1, 2 * index + 2
                    assert workbook.active.cell(1, value_col).value == label
                    assert [workbook.active.cell(i, category_col).value for i in range(2, len(values) + 2)] == preview["categories"]
                    assert [workbook.active.cell(i, value_col).value for i in range(2, len(values) + 2)] == list(values)
    # Optionally retain an isolated synthetic report for visual QA, never real staff.
    if os.environ.get("HR_REPORT_QA_DIR"):
        destination = Path(os.environ["HR_REPORT_QA_DIR"])
        destination.mkdir(parents=True, exist_ok=True)
        for theme in ("forest", "minimal", "warm"):
            (destination / f"{theme}.pptx").write_bytes((tmp_path / f"{theme}.pptx").read_bytes())


def test_history_loa_credited_scores_and_read_only():
    from app.database.connection import SessionLocal
    from app.v2_models import Employee, Attraction, RecognitionRecord, EmployeeMonthOrganizationSnapshot, EmployeeLOAPeriod, AttendanceMonthlyScore, GroupMembership
    from app.hr_monthly_report import report_data
    month = REPORT_TEST_MONTH
    with TestClient(app):
        with SessionLocal() as db:
            employee = db.query(Employee).filter_by(employee_no="CMTEST01").one()
            actor = db.query(Employee).filter_by(employee_no="GSMTEST01").one()
            circles = db.query(Attraction).filter(Attraction.employee_circle.is_(True)).order_by(Attraction.id).all()
            original, historical = circles[:2]
            member = db.query(GroupMembership).filter_by(employee_id=employee.id).first()
            db.add(EmployeeMonthOrganizationSnapshot(employee_id=employee.id, score_month=month, attraction_id=historical.id, attraction_name=historical.name, group_id=member.group_id, group_name="封存小组", leader_name="历史组长"))
            db.add(RecognitionRecord(employee_id=employee.id, employee_no=employee.employee_no, employee_name=employee.name, employee_role_snapshot="CM", home_attraction_id=original.id, occurred_attraction_id=original.id, recognition_date=f"{month}-01", recognition_month=month, recognition_type_id=1, recognition_type_name="安全", content="测试", recognizer_employee_id=actor.id, recognizer_name=actor.name, recognizer_role_snapshot="GSM", operator_employee_id=actor.id, operator_name=actor.name, source="manager", fraction=7, credited_fraction=2, status="confirmed"))
            db.commit()
            attendance_before = db.query(AttendanceMonthlyScore).count()
            report = report_data(db, month, historical.id)
            assert report["summary"]["recognition_score"] == 2  # Not raw seven points.
            assert any(r["name"] == "封存小组" for r in report["groups"])
            assert report["summary"]["recognition_count"] == 0  # Event snapshot remains original circle.
            assert report_data(db, month, original.id)["summary"]["recognition_count"] == 1
            assert db.query(AttendanceMonthlyScore).count() == attendance_before
            db.add(EmployeeLOAPeriod(employee_id=employee.id, starts_on=f"{month}-01", ends_on=None, created_by=actor.id, created_by_name=actor.name))
            db.commit()
            report = report_data(db, month, historical.id)
            assert report["summary"]["recognition_score"] == 0
            assert report["loa_count"] == 1
            assert not any(r["employee_id"] == employee.id for group in report["rankings"] for r in group["rows"])
            assert report_data(db, month, original.id)["summary"]["recognition_count"] == 1
            assert db.query(AttendanceMonthlyScore).count() == attendance_before
