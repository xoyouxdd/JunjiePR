"""Disposable real API fixture for daily-plan browser regression."""
import os
from pathlib import Path
import sys
from datetime import date
from io import BytesIO

root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(root))
os.environ['RECOGNITION_V2_DATA_DIR'] = str(Path(sys.argv[1]).resolve() / 'data')
os.environ['RECOGNITION_ENABLE_TEST_ACCOUNTS'] = '1'
os.environ['RECOGNITION_TEST_DEFAULT_PASSWORD'] = 'daily-fixture-2026'
os.environ['RECOGNITION_TEST_ADMIN_PASSWORD'] = 'daily-fixture-admin-2026'
os.environ['RECOGNITION_ENVIRONMENT'] = 'test'
from app.main import app
from app.rotation import service as S
from app.routers.rotation_board import actor, board_attraction_id, call, formal_db, manager
from app.runtime_environment import require_test_initialization
from fastapi import Depends
from fastapi.testclient import TestClient
from openpyxl import Workbook


require_test_initialization()
BOARD = '/api/rotation-board'
CLOCK = '/__fixture/rotation-clock'


@app.post(CLOCK, include_in_schema=False)
def fixture_clock(payload: dict, db=Depends(formal_db), user=Depends(manager)):
    attraction_id = board_attraction_id(db, user)
    with S.transaction(db):
        cfg = S.load_config(db, attraction_id)
        if payload['action'] == 'set':
            day = date.fromisoformat(payload['date']).isoformat()
            minute = S.action_time(payload['time'])
        else:
            assert payload['action'] == 'jump'
            clock = S.clock_state(cfg)
            assert clock['mode'] == 'sim'
            day, minute = clock['date'], clock['minute'] + float(payload['minutes'])
        S.set_sim_clock(cfg, day, minute, paused=True)
        S.mark_changed(db)
    S.tick_attraction(attraction_id, formal=True)
    return {'ok': True}


@app.post('/__fixture/rotation-draft', include_in_schema=False)
def fixture_reset_draft(payload: dict, db=Depends(formal_db), user=Depends(manager)):
    day = date.fromisoformat(payload['date']).isoformat()
    call(S.do_draft_action, db, board_attraction_id(db, user), actor(user),
         {'action': 'draft_generate', 'date': day, 'force': True})
    return {'ok': True}


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def edit_daily(client, day, action):
    url = f'{BOARD}/daily/{day}'
    revision = ok(client.get(url))['revision']
    ok(client.post(url, json={'action': action, 'revision': revision}))


with TestClient(app) as client:
    ok(client.post('/api/login', json={'employee_no': 'GSMTEST01', 'password': 'daily-fixture-2026'}))
    # Seed and publish before the automatic 01:00 start can race the setup.
    ok(client.post(CLOCK, json={'action': 'set', 'date': '2026-10-04', 'time': '00:30'}))
    lines = [
        {'id': 'A', 'posts': [{'name': '入口分组'}, {'name': '安全观察'}, {'name': '出口协助'}]},
        {'id': 'B', 'posts': [{'name': '排队引导'}, {'name': '通道管理'}, {'name': '游客协助'}]},
    ]
    if os.environ.get('ROTATION_STANDBY_E_FIXTURE') == '1':
        from app.rotation.engine import DEFAULT_E_LINE
        lines.append(DEFAULT_E_LINE)
    ok(client.put(f'{BOARD}/config', json={'lines': lines}))
    wb = Workbook()
    wb.active.append(['工号', '姓名', '日期', '班次', '备注'])
    for day in ('2026-10-04', '2026-10-06'):
        for i, name in enumerate(['陈予安', '林知夏', '周明远', '许念初', '江云舟', '苏景和', '长姓名测试 Alexander', '午班测试']):
            wb.active.append([str(9100000+i), name, day, '07:15-16:15' if i < 7 else '12:00-21:00', ''])
    if os.environ.get('ROTATION_OP_FIXTURE') == '1':
        for i in range(8):
            wb.active.append([str(9200000+i), f'早班{i}', '2026-10-06', '05:15-14:00' if i%2 else '05:00-14:00', ''])
    if os.environ.get('ROTATION_ROLE_FIXTURE') == '1':
        for i in range(23):
            wb.active.append([str(9300000+i), f'角色测试{i}', '2026-10-06', '13:15-21:00', ''])
    if os.environ.get('ROTATION_SICK_FIXTURE') == '1':
        wb.active.append(['9100008', '班次病假测试', '2026-10-06', '07:15-16:15', 'SL'])
        wb.active.append(['9100009', '仅病假标记测试', '2026-10-06', '病假', ''])
    if os.environ.get('ROTATION_EARLY_POST_FIXTURE') == '1':
        wb.active.append(['9100008', '早班测试', '2026-10-06', '07:00-16:00', ''])
    def upload_roster(workbook):
        buf = BytesIO()
        workbook.save(buf)
        files = {'file': ('回归班表.xlsx', buf.getvalue(), 'application/octet-stream')}
        upload = f'{BOARD}/roster/upload'
        preview = ok(client.post(upload, files=files, data={'scope': 'week', 'preview': 'true'}))
        ok(client.post(upload, files=files, data={'scope': 'week', 'expected_digest': preview['digest'],
                                                 'confirm_exceptions': 'true'}))

    upload_roster(wb)
    if os.environ.get('ROTATION_REUPLOAD_FIXTURE') == '1':
        wb.save(Path(sys.argv[1]) / 'reupload.xlsx')
    edit_daily(client, '2026-10-04', 'draft_generate')
    edit_daily(client, '2026-10-04', 'publish')
    ok(client.post(CLOCK, json={'action': 'set', 'date': '2026-10-04', 'time': '07:30'}))
    ok(client.get(f'{BOARD}/board'))
    if os.environ.get('ROTATION_FORECAST_FIXTURE') != '1':
        ok(client.post(CLOCK, json={'action': 'set', 'date': '2026-10-05', 'time': '03:30'}))
        ok(client.get(f'{BOARD}/board'))
    if os.environ.get('ROTATION_INITIAL_POSTS_FIXTURE') == '1':
        from unittest.mock import patch
        from rotation_legacy_posts import onsite_lines
        ok(client.post(CLOCK, json={'action': 'set', 'date': '2026-12-28', 'time': '00:30'}))
        ok(client.put(f'{BOARD}/config', json={'lines': onsite_lines()}))
        week = Workbook()
        week.active.append(['工号', '姓名', '日期', '班次', '备注'])
        for day in ('2026-12-28', '2026-12-29', '2026-12-30'):
            for i in range(41):
                shift = '07:00-15:30' if i < 3 else '07:15-13:45' if i < 23 else '07:15-16:00'
                if day == '2026-12-28' and i == 40:
                    shift = '18:45-02:30'
                week.active.append([str(9500000+i), f'示例{i+1:02}', day, shift, ''])
        upload_roster(week)
        edit_daily(client, '2026-12-28', 'draft_generate')
        edit_daily(client, '2026-12-29', 'draft_generate')
        # 另存一份切换前已手调的草稿，首次读取时由正式日表逻辑迁移。
        with patch.object(S.E, 'POST_TEMPLATE_DATE', '2099-01-01'):
            edit_daily(client, '2026-12-30', 'draft_generate')
            url = f'{BOARD}/daily/2026-12-30'
            for i, key in enumerate(('D1#0', 'D2#0', 'D2#1', 'D2#3'), 36):
                old = ok(client.get(url))
                assert sum(len(l['posts']) for l in old['draft']['lines'] if l['id'] != 'E') == 39
                ok(client.post(url, json={'action': 'draft_set', 'kind': 'crew', 'key': key,
                                          'pid': str(9500000+i), 'revision': old['revision']}))
            # 两个河马池分属 D1 和 D2。把保留岗移出 D2，同时制造合线后的同名冲突。
            old = ok(client.get(url))
            d2 = next(line for line in old['draft']['lines'] if line['id'] == 'D2')
            ok(client.post(url, json={'action': 'draft_rename_post', 'post': 'D2#3', 'expected_name': '铁马A',
                                      'name': '下客1', 'revision': old['revision']}))
            ok(client.post(url, json={'action': 'draft_post_transfer', 'line': 'D2', 'post_key': d2['posts'][0]['key'],
                                      'target_line': 'C2', 'target_i': 2, 'revision': ok(client.get(url))['revision']}))

import uvicorn
uvicorn.run(app, host='127.0.0.1', port=int(sys.argv[2]), log_level='warning')
