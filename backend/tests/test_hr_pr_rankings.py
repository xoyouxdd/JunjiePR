"""Real ranking/export handlers with isolated circle HR accounts and synthetic records."""
import os
import tempfile
from datetime import date
from decimal import Decimal
from io import BytesIO
import json
import time

import pytest
from openpyxl import load_workbook

os.environ['RECOGNITION_V2_DATA_DIR']=tempfile.mkdtemp(prefix='hr-pr-ranking-')
os.environ['RECOGNITION_ENABLE_TEST_ACCOUNTS']='1'
os.environ['RECOGNITION_TEST_DEFAULT_PASSWORD']='1234'
os.environ['RECOGNITION_TEST_ADMIN_PASSWORD']='HR123'

from fastapi.testclient import TestClient
from app.main import app
from app.database.connection import SessionLocal
from app.v2_crypto import hash_password
from app.activity_points_models import ActivityPointsEntry
from app.v2_models import Attraction, Employee, EmployeeRoleAssignment, Role, UserAccount, RecognitionRecord, RecognitionType, AuditLog


def test_points_board_reuses_pr_scope_and_filters_but_only_counts_earned(client):
    from datetime import timedelta
    day = date.today().isoformat()
    earlier = (date.today() - timedelta(days=1)).isoformat()
    with SessionLocal() as db:
        cm = db.query(Employee).filter_by(employee_no='9600000').one()
        lead = db.query(Employee).filter_by(employee_no='9600001').one()
        own, cm_id = cm.attraction_id, cm.id
        for employee, delta, kind, business_date in [
            (cm, 3, 'recognition', day), (cm, -1, 'recognition', day),
            (cm, 12, 'legacy_import', day), (cm, -2, 'legacy_import', day),
            (cm, -8, 'activity_spend', day), (cm, 4, 'activity_refund', day),
            (cm, 7, 'recognition', earlier), (lead, 2, 'recognition', day),
        ]:
            db.add(ActivityPointsEntry(employee_id=employee.id, revision=1, delta=delta,
                kind=kind, origin='test', business_date=business_date, detail_json='{}'))
        db.commit()
    params = dict(start_date=day, end_date=day, category='points', attraction_id=own)
    url = '/api/pr-rankings'
    for account in ['GSMTEST01', 'AMTEST01', 'OMTEST01']:
        login(client, account)
        response = client.get(url, params=params)
        assert response.status_code == 200, response.text
        row = response.json()['rows'][0]
        assert row['employee_id'] == cm_id and row['score'] == 12
    assert client.get(url, params={**params, 'keyword': '09600000', 'start_date': earlier}).json()['rows'][0]['score'] == 19
    assert client.get(url, params={**params, 'population': 'supervisor'}).json()['rows'][0]['score'] == 2
    assert client.get(url, params={**params, 'keyword': '排名合成1-CM'}).json()['total'] == 0
    assert client.get(url, params={**params, 'population': 'all'}).status_code == 400
    exported = workbook(client.get(url+'/export', params=params))
    assert exported.active['G5'].value == 12
    exported.close()
    for account in ['TAGSMTEST01', 'CMTEST01', 'HR-HEAT', 'HR01']:
        login(client, account)
        assert client.get(url, params=params).status_code == 403
        assert client.get(url+'/export', params=params).status_code == 403


def test_points_export_matches_all_circles_page_and_background_download(client):
    from urllib.parse import urlencode, unquote

    login(client, 'GSMTEST01')
    params = {**BASE, 'category': 'points', 'population': 'supervisor', 'keyword': '排名合成'}
    url = '/api/pr-rankings'
    page = client.get(url, params=params).json()
    assert {r['attraction_name'] for r in page['rows']} == {'热力追踪', '矮人迷宫', '小熊罐子'}
    response = client.get(url+'/export', params=params)
    assert '积点榜_全部景点圈_LEAD_' in unquote(response.headers['content-disposition'])
    direct = workbook(response)
    sheet = direct['积点榜']
    assert sheet.freeze_panes == 'D5'
    assert sheet.auto_filter.ref == f"A4:G{4+page['total']}"
    assert sheet['B5'].data_type == 's'
    assert sheet['G5'].data_type == 'n'
    expected = [(r['rank'], r['employee_no'], r['employee_name'], r['role_name'],
                 r['attraction_name'], r['group_label'], r['score']) for r in page['rows']]
    assert list(sheet.iter_rows(min_row=5, values_only=True)) == expected
    assert ('员工搜索', '排名合成') in list(direct['导出说明'].values)
    assert [r[0] for r in direct['导出说明'].values][-2:] == ['导出人数', '排名范围']

    circle = next(r for r in page['rows'] if r['attraction_name'] == '矮人迷宫')
    with SessionLocal() as db:
        other_circle_id = db.get(Employee, circle['employee_id']).attraction_id
    other = workbook(client.get(url+'/export', params={**params, 'attraction_id': other_circle_id}))
    assert [r[4] for r in other.active.iter_rows(min_row=5, values_only=True)] == ['矮人迷宫']
    other.close()

    empty = workbook(client.get(url+'/export', params={**params, 'keyword': '没有匹配的员工'}))
    assert empty.active['A5'].value == '当前条件下暂无排名数据'
    empty.close()

    target = url+'/export?'+urlencode(params)
    queued = client.post('/api/export-tasks', params={'target': target})
    assert queued.status_code == 202, queued.text
    job_id = queued.json()['id']
    for _ in range(200):
        job = next(r for r in client.get('/api/export-tasks').json()['items'] if r['id'] == job_id)
        if job['status'] in {'completed', 'failed'}:
            break
        time.sleep(.05)
    assert job['status'] == 'completed', job
    background = workbook(client.get(job['download_url']))
    assert list(background.active.values) == list(sheet.values)
    background.close()
    direct.close()
    login(client, 'HR-HEAT')
    assert client.post('/api/export-tasks', params={'target': target}).status_code == 403

ACCOUNTS=['HR-HEAT','HR-DWARF','HR-BEAR']
CATEGORIES=['overall','recognition','deduction','absence','leader','gsm_leader']
BASE={'start_date':date.today().replace(day=1).isoformat(),'end_date':date.today().isoformat(),'page_size':100}


def login(c,no):
    c.post('/api/logout')
    response=c.post('/api/login',json={'employee_no':no,'password':'HR123' if no=='HR01' else '1234'})
    assert response.status_code==200,response.text


@pytest.fixture(scope='module')
def client():
    with TestClient(app) as c:
        with SessionLocal() as db:
            for account in db.query(UserAccount).filter(UserAccount.login_account.in_(ACCOUNTS)):
                account.enabled=True;account.must_change_password=False;account.password_hash=hash_password('1234')
            circles=db.query(Attraction).filter_by(active=True,employee_circle=True).all()
            roles={r.code:r for r in db.query(Role)}
            kind=db.query(RecognitionType).filter_by(code='SAFETY').one()
            for i,circle in enumerate(circles):
                people={}
                for j,code in enumerate(['CM','SUPERVISOR','GSM']):
                    employee=Employee(employee_no=str(9600000+i*10+j),name=f'排名合成{i}-{code}',attraction_id=circle.id,is_active=True)
                    db.add(employee);db.flush()
                    db.add(EmployeeRoleAssignment(employee_id=employee.id,role_id=roles[code].id,starts_on='2026-01-01',status='active',assignment_type='permanent'))
                    people[code]=employee
                for recipient_code,issuer_code,score in [('CM','SUPERVISOR','0.5'),('CM','GSM','1'),('SUPERVISOR','GSM','0.5')]:
                    recipient,issuer=people[recipient_code],people[issuer_code]
                    db.add(RecognitionRecord(employee_id=recipient.id,employee_no=recipient.employee_no,employee_name=recipient.name,
                        employee_role_snapshot=roles[recipient_code].name,employee_role_code_snapshot=recipient_code,
                        home_attraction_id=circle.id,home_attraction_name=circle.name,occurred_attraction_id=circle.id,
                        recognition_date=BASE['end_date'],recognition_month=BASE['end_date'][:7],recognition_type_id=kind.id,
                        recognition_type_name=kind.name,content='范围测试',recognizer_employee_id=issuer.id,recognizer_name=issuer.name,
                        recognizer_role_snapshot=roles[issuer_code].name,recognizer_role_code_snapshot=issuer_code,
                        operator_employee_id=issuer.id,operator_name=issuer.name,operator_role_snapshot=roles[issuer_code].name,
                        operator_role_code_snapshot=issuer_code,source='manager',status='confirmed',fraction=Decimal(score),credited_fraction=Decimal(score)))
            db.commit()
        yield c


def workbook(response):
    assert response.status_code==200,response.text
    return load_workbook(BytesIO(response.content))


def test_search_retains_position_and_reuses_the_authorized_board(client, monkeypatch):
    from app.data_cache import invalidate_data_caches
    from app.routers import statistics
    login(client, "GSMTEST01")
    invalidate_data_caches()
    original = statistics.pr_ranking_payload
    calls = []

    def observed(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(statistics, "pr_ranking_payload", observed)
    for category in ("overall", "recognition", "deduction", "absence", "points"):
        params = {**BASE, "category": category}
        url = "/api/pr-rankings"
        data = client.get(url, params=params).json()
        person = next(r for r in data["rows"] if r["employee_no"].startswith("9600") and r["rank"] > 1)
        count = len(calls)
        params["keyword"] = person["employee_no"]
        result = client.get(url, params=params).json()
        assert len(calls) == count
        assert result["total"] == 1 and result["rank_total"] == data["total"]
        assert result["rows"] == [person]
        wb = workbook(client.get(url + "/export", params=params))
        assert wb.active["A5" if category == "points" else "A2"].value == person["rank"]
        wb.close()
    invalidate_data_caches()
    count = len(calls)
    assert client.get(url, params=params).status_code == 200
    assert len(calls) == count + 1


def test_absence_clips_before_summing_and_reports_monthly_basis(client, monkeypatch):
    from app.data_cache import invalidate_data_caches
    from app.v2_models import SickLeaveRecord, AttendanceMonthlyScore
    login(client, "GSMTEST01")
    url = "/api/pr-rankings"
    with SessionLocal() as db:
        eid = db.query(Employee).filter_by(employee_no="9600000").one().id
        for start, end, days, violation in [
            ("2026-04-03", "2026-04-05", 2.5, False),
            ("2026-04-16", "2026-04-16", 1, True),
            ("2026-05-01", "2026-05-02", 1, False),
        ]:
            db.add(SickLeaveRecord(employee_id=eid, attendance_month=start[:7], leave_start_date=start,
                leave_end_date=end, leave_days=days, charged_days=days, is_violation=violation,
                submitted_by=eid, submitted_by_name="隔离数据"))
        for month in ("2026-04", "2026-05"):
            db.add(AttendanceMonthlyScore(employee_id=eid, attendance_month=month, eligible=True,
                                          sick_deduction=3, final_score=9))
        db.commit()
        before = db.query(AttendanceMonthlyScore).count()
    invalidate_data_caches()

    def get(start, end, category="absence", **extra):
        result = client.get(url, params={"start_date": start, "end_date": end, "category": category,
                                          "keyword": "9600000", **extra})
        assert result.status_code == 200, result.text
        return result.json()

    row = get("2026-04-04", "2026-04-04")["rows"][0]
    assert row["registered_days"] == 2.5
    assert (row["count"], row["leave_days"], row["recent_date"]) == (1, 1, "2026-04-04")
    data = get("2026-04-05", "2026-05-02", subtype_id=1)
    row = data["rows"][0]
    assert (row["count"], row["leave_days"], row["charged_days"], row["score"]) == (2, 1.5, 1.5, 6)
    assert data["partial_month"] and "整月" in data["attendance_note"]
    assert get("2026-05-02", "2026-05-02")["rows"][0]["count"] == 0
    assert get("2026-04-01", "2026-04-30", subtype_id=2)["rows"][0]["leave_days"] == 1
    overall = get("2026-04-30", "2026-05-01", "overall")
    assert overall["attendance_months"] == ["2026-04", "2026-05"]
    assert overall["rows"][0]["attendance_score"] == 18
    common = ["排名", "员工号", "工号状态", "姓名", "角色", "小组"]
    absence_headers = common + ["缺勤类型", "登记次数", "缺勤天数", "计费天数", "扣减全勤分", "最近一次缺勤"]
    params = {"start_date": "2026-04-05", "end_date": "2026-04-05", "keyword": "9600000"}
    for category in ("overall", "absence"):
        wb = workbook(client.get(url + "/export", params={**params, "category": category}))
        assert "整月" in dict(wb["导出说明"].values)["全勤口径"]
        if category == "absence":
            assert list(next(wb.active.values)) == absence_headers + ["原单登记天数"]
            assert wb.active["I2"].value == wb.active["J2"].value == 0.5
            assert wb.active["M2"].value == 2.5
        else:
            assert list(next(wb.active.values)) == common + ["加分", "扣分", "全勤分", "综合分"]
        wb.close()
    monkeypatch.setattr("app.services.performance_rankings.acting_period_notes",
                        lambda db, ids, start, end: {eid: "含 TA 主管期间得分"})
    wb = workbook(client.get(url + "/export", params={**params, "category": "absence"}))
    assert list(next(wb.active.values)) == absence_headers + ["备注", "原单登记天数"]
    assert wb.active["M2"].value == "含 TA 主管期间得分"
    assert wb.active["N2"].value == 2.5
    wb.close()
    with SessionLocal() as db:
        assert db.query(AttendanceMonthlyScore).count() == before


@pytest.mark.parametrize('account',ACCOUNTS)
def test_hr_queries_and_exports_match_gsm_for_own_circle(client,account):
    c=client;login(c,account)
    me=c.get('/api/me').json();own=me['attraction_id']
    for population in ['frontline']:
        for category in CATEGORIES:
            params={**BASE,'population':population,'category':category}
            login(c,'GSMTEST01')
            expected=c.get('/api/pr-rankings',params={**params,'attraction_id':own})
            assert expected.status_code==200,expected.text
            gsm_wb=workbook(c.get('/api/pr-rankings/export',params={**params,'attraction_id':own}))
            login(c,account)
            actual=c.get('/api/pr-rankings',params=params)
            assert actual.status_code==200,actual.text
            expected_payload=expected.json()
            if category in {'leader','gsm_leader'}:
                expected_payload['circle_scope']='recipient'
            assert actual.json()==expected_payload
            explicit=c.get('/api/pr-rankings',params={**params,'attraction_id':own})
            assert explicit.json()==expected_payload
            hr_wb=workbook(c.get('/api/pr-rankings/export',params=params))
            if category in {'leader','gsm_leader'}:
                # Same synthetic same-circle rows; HR context explicitly restricts
                # recipients, while the manager context covers all signer venues.
                assert list(hr_wb.active.values)==list(gsm_wb.active.values)
                assert any('仅本圈CM/TR' in str(row) for row in hr_wb['导出说明'].values)
                assert [r[0] for r in hr_wb['导出说明'].values][6:12] == [
                    '导出人数', None, '被认可人群', '统计口径', '景点明细', '范围说明',
                ]
            else:
                assert [list(s.values) for s in hr_wb]==[list(s.values) for s in gsm_wb]
            assert me['employee_no'] in hr_wb.properties.description
            assert all(me['employee_no'] in s.oddHeader.center.text for s in hr_wb)
            hr_wb.close();gsm_wb.close()
    with SessionLocal() as db:
        audit=db.query(AuditLog).filter_by(action='导出PR排名',operator_id=me['id']).order_by(AuditLog.id.desc()).first()
        assert json.loads(audit.after_json)['attraction_id']==own


@pytest.mark.parametrize('account',ACCOUNTS)
def test_hr_cannot_query_export_or_enqueue_other_circles(client,account):
    from urllib.parse import urlencode
    c=client;login(c,account);me=c.get('/api/me').json()
    with SessionLocal() as db:
        other_ids=[r.id for r in db.query(Attraction).filter_by(active=True,employee_circle=True) if r.id!=me['attraction_id']]
    for other in [*other_ids,0,999999]:
        for category in CATEGORIES:
            params={**BASE,'attraction_id':other,'category':category}
            assert c.get('/api/pr-rankings',params=params).status_code==403
            assert c.get('/api/pr-rankings/export',params=params).status_code==403
            target='/api/pr-rankings/export?'+urlencode(params)
            assert c.post('/api/export-tasks',params={'target':target}).status_code==403
    # Last-value query semantics must match FastAPI's direct export route.
    params={**BASE,'attraction_id':me['attraction_id']}
    target='/api/pr-rankings/export?'+urlencode(params)+'&attraction_id='+str(other_ids[0])
    assert c.post('/api/export-tasks',params={'target':target}).status_code==403


@pytest.mark.parametrize('account',ACCOUNTS)
def test_hr_cannot_access_supervisor_performance_by_any_entry(client,account):
    from urllib.parse import urlencode
    c=client;login(c,account);own=c.get('/api/me').json()['attraction_id']
    for population in ['frontline','supervisor']:
        for category in CATEGORIES:
            if population=='frontline':continue
            params={**BASE,'attraction_id':own,'population':population,'category':category}
            assert c.get('/api/pr-rankings',params=params).status_code==403
            assert c.get('/api/pr-rankings/export',params=params).status_code==403
            assert c.post('/api/export-tasks',params={'target':'/api/pr-rankings/export?'+urlencode(params)}).status_code==403
    for suffix in ['&population=frontline&population=supervisor','&category=leader&population=supervisor','&category=gsm_leader&population=supervisor']:
        target='/api/pr-rankings/export?'+urlencode({**BASE,'attraction_id':own})+suffix
        assert c.post('/api/export-tasks',params={'target':target}).status_code==403


def test_old_supervisor_cache_cannot_bypass_current_hr_restrictions(client):
    from time import monotonic
    from app import data_cache
    c=client;login(c,'HR-HEAT');me=c.get('/api/me').json()
    board=(me['id'],('HR_CIRCLE',),0,BASE['start_date'],BASE['end_date'],'overall',None,'score',me['attraction_id'],'supervisor')
    key=(board,'',1,20)
    with data_cache._pr_ranking_cache_lock:
        data_cache._pr_ranking_response_cache[key]=(monotonic()+600,b'{"old_supervisor_data":true}')
    try:
        response=c.get('/api/pr-rankings',params={'start_date':BASE['start_date'],'end_date':BASE['end_date'],'population':'supervisor'})
        assert response.status_code==403 and 'old_supervisor_data' not in response.text
    finally:
        with data_cache._pr_ranking_cache_lock:data_cache._pr_ranking_response_cache.pop(key,None)


@pytest.mark.parametrize('category',['leader','gsm_leader'])
def test_hr_background_issuer_statistics_keep_counts_and_issued_scores(client,category):
    from urllib.parse import urlencode
    c=client;login(c,'HR-HEAT')
    params={**BASE,'category':category,'population':'frontline'}
    expected=workbook(c.get('/api/pr-rankings/export',params=params))
    response=c.post('/api/export-tasks',params={'target':'/api/pr-rankings/export?'+urlencode(params)})
    assert response.status_code==202,response.text
    jid=response.json()['id'];finished=None
    for _ in range(200):
        job=next(r for r in c.get('/api/export-tasks').json()['items'] if r['id']==jid)
        if job['status'] in {'completed','failed'}:finished=job;break
        time.sleep(.05)
    assert finished and finished['status']=='completed',finished
    actual=workbook(c.get(finished['download_url']))
    assert [list(s.values) for s in actual]==[list(s.values) for s in expected]
    headers=[cell.value for cell in actual.active[1]]
    assert '认可次数（总数）' in headers and '累计加分' in headers
    assert actual.active.max_row>1
    actual.close();expected.close()


def test_scope_is_revalidated_before_cache_and_completed_download(client):
    from urllib.parse import urlencode
    c=client;login(c,'HR-HEAT');me=c.get('/api/me').json();own=me['attraction_id']
    assert c.get('/api/pr-rankings',params=BASE).json()['attraction_id']==own
    target='/api/pr-rankings/export?'+urlencode(BASE)
    response=c.post('/api/export-tasks',params={'target':target});assert response.status_code==202,response.text
    jid=response.json()['id'];finished=None
    for _ in range(200):
        job=next(r for r in c.get('/api/export-tasks').json()['items'] if r['id']==jid)
        if job['status'] in {'completed','failed'}:finished=job;break
        time.sleep(.05)
    assert finished and finished['status']=='completed',finished
    download=finished['download_url']
    assert c.get(download).status_code==200
    # Previously completed tasks must obey the narrowed population/category rules too.
    from app.routers import export_tasks
    job=export_tasks._jobs[jid];original_target=job.target
    try:
        for suffix in ['&population=supervisor','&category=leader&population=supervisor','&category=gsm_leader&population=supervisor']:
            job.target=original_target+suffix
            assert c.get(download).status_code==403
    finally:job.target=original_target
    assert c.get(download).status_code==200
    with SessionLocal() as db:
        other=db.query(Attraction).filter(Attraction.employee_circle.is_(True),Attraction.active.is_(True),Attraction.id!=own).first().id
    try:
        for invalid_flag in ['active','employee_circle']:
            with SessionLocal() as db:
                setattr(db.get(Attraction,own),invalid_flag,False);db.commit()
            assert c.get('/api/pr-rankings',params=BASE).status_code==403
            assert c.get('/api/pr-rankings/export',params=BASE).status_code==403
            assert c.get(download).status_code==403
            with SessionLocal() as db:
                setattr(db.get(Attraction,own),invalid_flag,True);db.commit()
        with SessionLocal() as db:
            db.get(Employee,me['id']).attraction_id=other;db.commit()
        assert c.get('/api/pr-rankings',params=BASE).json()['attraction_id']==other
        assert c.get('/api/pr-rankings',params={**BASE,'attraction_id':own}).status_code==403
        assert c.get(download).status_code==403
        with SessionLocal() as db:
            db.get(Employee,me['id']).attraction_id=None;db.commit()
        assert c.get('/api/pr-rankings',params=BASE).status_code==403
        assert c.get('/api/pr-rankings/export',params=BASE).status_code==403
    finally:
        with SessionLocal() as db:
            db.get(Employee,me['id']).attraction_id=own
            circle=db.get(Attraction,own);circle.active=True;circle.employee_circle=True;db.commit()
    assert c.get(download).status_code==200
    login(c,'HR-DWARF');assert c.get(download).status_code==404


def test_other_roles_keep_existing_ranking_and_export_access(client):
    c=client
    for account in ['CMTEST01','TRTEST01','TATEST01','SUPTEST01','HR01']:
        login(c,account)
        assert c.get('/api/pr-rankings',params=BASE).status_code==403
        assert c.get('/api/pr-rankings/export',params=BASE).status_code==403
    for account in ['GSMTEST01','AMTEST01','OMTEST01','TAGSMTEST01']:
        login(c,account)
        response=c.get('/api/pr-rankings',params=BASE)
        assert response.status_code==200 and response.json()['attraction_id'] is None
        exported=c.get('/api/pr-rankings/export',params=BASE)
        assert exported.status_code==(403 if account=='TAGSMTEST01' else 200)
