"""Daily plans: real isolated SQLite transactions, history and concurrent edit guards."""
from copy import deepcopy
from io import BytesIO
from types import SimpleNamespace

import pytest
from openpyxl import Workbook
from openpyxl.cell.rich_text import CellRichText, TextBlock
from openpyxl.cell.text import InlineFont
from openpyxl.styles import Font

from rotation_display_assertions import expected_manager_lines
from test_rotation_transaction_boundaries import formal_rotation, rotation, DAY, draft, live
from app.database.migrations.rotation import ensure_heat_pursuit_post_template_1126
from app.rotation import service as S
from app.rotation import daily as D
from app.rotation import forecast
from app.rotation.manual import Hooks
from app.rotation.models import RotationDay, RotationDuty, RotationSegment, RotationNotice, RotationSnapshot
from app.rotation.roster import parse_any
from app.v2_models import Attraction

FUTURE = '2026-10-05'


@pytest.mark.parametrize('identified', [True, False])
def test_mixed_opening_op_labels_and_tr_designation(rotation, identified):
    from app.v2_models import Employee, EmployeeRoleAssignment, Role
    aid = rotation.attraction_id
    set_clock(rotation, DAY, 280)
    members = [str(9910000+i) for i in range(8)]
    shifts = {pid: ('05:00' if i % 2 else '05:15')+'-14:00' for i, pid in enumerate(members)}
    shifts['other'] = '06:00-14:00'
    with rotation.factory() as db:
        if identified:
            role = Role(code='TR', name='培训员', rank=2)
            trainer = Employee(employee_no=members[0], name='当班培训员', attraction_id=aid, is_active=True, hired_on=DAY)
            db.add_all([role, trainer])
            db.flush()
            db.add(EmployeeRoleAssignment(employee_id=trainer.id, role_id=role.id, starts_on=DAY,
                                          assignment_type='permanent', status='active'))
            db.commit()
        S.save_roster(db, aid, {'people': {pid: {'name':pid} for pid in shifts}, 'days':{DAY:shifts}},
                      scope='day', file_name='opening.xlsx', uploader_id=None, uploader_name='test')
        S.do_draft_action(db,aid,'test',{'action':'draft_generate','date':DAY})
        payload = D.day_payload(db,aid,DAY)
        duties = payload['draft']['openingOp']
        assert set(duties) == set(members)
        assert {v for v in duties.values() if v.startswith('OP')} == {f'OP{i}' for i in range(1,8)}
        projected = {p['pid']: p.get('opDuty', '') for p in payload['day']['persons'] if p['pid'] in members}
        assert projected == duties
        if identified:
            assert duties[members[0]]=='TR' and not payload['op_tr_candidates']
        else:
            assert len(payload['op_tr_candidates'])==8 and 'TR' not in duties.values()
            D.edit(db,aid,'test',DAY,{'action':'opening_tr','pid':members[0],'revision':payload['revision']})
        S.do_draft_action(db,aid,'test',{'action':'publish','date':DAY})
        set_clock(rotation, DAY, 300)
        S.tick_attraction(aid)
        board = S.board_payload(db,aid)['day']
        selected = next(p for p in board['persons'] if p['pid']==members[0])
        assert selected['state']=='notyet' and selected['opDuty']=='TR'
        set_clock(rotation, DAY, 315)
        S.tick_attraction(aid)
        board = S.board_payload(db,aid)['day']
        people = {p['pid']:p for p in board['persons']}
        assert people[members[0]]['state']=='away' and people[members[0]]['away']['reason']=='TR'
        assert not people['other'].get('opDuty')
        p = people[members[1]]
        S.do_live_action(db,aid,'test',{'action':'arrive','pid':p['pid'],'confirmation_token':p['confirmationTokens']['arrive']})
        saved = S.day_state(S.day_row(db,aid,DAY))['persons']
        assert saved[p['pid']]['state']=='rest' and not saved[p['pid']].get('opDuty')
        assert all(saved[pid]['opDuty']==people[pid]['opDuty'] for pid in members if pid!=p['pid'])


def test_board_and_screen_prearrange_at_exactly_0100_without_early_staffing(rotation):
    with rotation.factory() as db,S.transaction(db):
        cfg=S.load_config(db,rotation.attraction_id)
        S.set_sim_clock(cfg,DAY,60-1/60,paused=True)
    with rotation.factory() as db:
        assert S.board_payload(db,rotation.attraction_id)['day'] is None
        assert S.screen_payload(db,rotation.attraction_id)['day'] is None
        assert S.day_row(db,rotation.attraction_id,DAY) is None
    with rotation.factory() as db,S.transaction(db):
        S.set_sim_clock(S.load_config(db,rotation.attraction_id),DAY,60,paused=True)
    with rotation.factory() as db:
        board=S.board_payload(db,rotation.attraction_id)['day']
        screen=S.screen_payload(db,rotation.attraction_id)['day']
        plan = S.day_state(S.day_row(db, rotation.attraction_id, DAY))['plan']
        assert board['status']=='live'
        assert board['lines'] == expected_manager_lines(screen['lines'], plan)
        assert all(p['state']=='notyet' and p.get('continuousStart') is None for p in board['persons'])
        assert all(line['sortAt']==0 for line in board['lines'])
        assert db.query(RotationSegment).count()==0
        row=S.day_row(db,rotation.attraction_id,DAY)
        assert S.day_state(row)['lastTick']==60


def test_0100_future_prearrangement_preserves_manual_plan(rotation):
    prepare(rotation)
    edit(rotation,action='draft_swap_people',source='A#0',target='B#0')
    expected=deepcopy(read(rotation)['draft']['plan'])
    with rotation.factory() as db,S.transaction(db):
        cfg=S.load_config(db,rotation.attraction_id);S.set_sim_clock(cfg,FUTURE,60,paused=True)
    with rotation.factory() as db:
        data=S.screen_payload(db,rotation.attraction_id)['day']
        assert data['status']=='live'
        assert S.day_state(S.day_row(db,rotation.attraction_id,FUTURE))['plan']==expected
        assert all(p['state']=='notyet' for p in data['persons'])


def test_roster_sick_leave_appears_in_board_and_screen_without_entering_rotation(rotation):
    workbook = Workbook()
    sheet = workbook.active
    sheet.append(['工号', '姓名', '日期', '班次', '备注'])
    strike = InlineFont(strike=True)
    rows = [
        ('21', '班表病假', 'sl', ''),
        ('22', '备注病假', '07:15-16:15', '(SL)'),
        ('23', '正常班次', '07:15-16:15', ''),
        ('24', '公休', 'OFF', ''),
        ('25', '培训病假', '09:30-18:00\nZPD 22sl', ''),
        ('26', '划掉两个时间', CellRichText(TextBlock(strike, '09:30'), '-',
                                       TextBlock(strike, '18:00'), '\nZPD 22'), ''),
        ('27', '整格划掉', '09:30－18:00', ''),
        ('28', '仅划掉备注', CellRichText('09:30-18:00\n', TextBlock(strike, 'SLIDE')), ''),
    ]
    for pid, name, shift, note in rows:
        sheet.append([pid, name, FUTURE, shift, note])
        if pid == '27':
            sheet.cell(sheet.max_row, 4).font = Font(strike=True)
    data = BytesIO()
    workbook.save(data)
    parsed = parse_any(data)
    with rotation.factory() as db:
        S.save_roster(db, rotation.attraction_id, parsed, scope='day', file_name='病假.xlsx',
                      uploader_id=None, uploader_name='测试')
        with S.transaction(db):
            S.set_sim_clock(S.load_config(db, rotation.attraction_id), FUTURE, 180, paused=True)
        for payload in (S.board_payload, S.screen_payload):
            day = payload(db, rotation.attraction_id)['day']
            assert {p['pid'] for p in day['persons']} == {'23', '28'}
            assert {p['pid']: p['label'] for p in day['off']} == {
                '21': '病假', '22': '病假', '24': 'OFF', '25': '病假', '26': '病假', '27': '病假',
            }
            assert {p['pid']: (p['start'], p['end']) for p in day['off'] if p['pid'] in ('25', '26', '27')} == {
                '25': (570, 1080), '26': (570, 1080), '27': (570, 1080),
            }
            assert next(p for p in day['off'] if p['pid'] == '22') == {
                'pid': '22', 'name': '备注病假', 'label': '病假', 'start': 435, 'end': 975,
            }

        with S.transaction(db):
            row = S.day_row(db, rotation.attraction_id, FUTURE)
            state = S.day_state(row)
            sick = next(p for p in state['off'] if p['pid'] == '22')
            sick.pop('start')
            sick.pop('end')
            S.save_day(db, row, state)
        day = S.board_payload(db, rotation.attraction_id)['day']
        assert next(p for p in day['off'] if p['pid'] == '22')['end'] == 975
        assert 'end' not in next(p for p in S.day_state(row)['off'] if p['pid'] == '22')


def test_excluded_board_person_keeps_the_imported_roster_notes(rotation):
    roster = {
        'people': {'21': {'name': '培训员工'}, '22': {'name': '轮岗员工'}},
        'days': {FUTURE: {'21': '07:15-16:15\n不轮岗 培训', '22': '07:15-16:15'}},
        'name_remarks': {FUTURE: {'21': '新人评估', '22': '新人复训'}},
    }
    with rotation.factory() as db:
        aid = rotation.attraction_id
        S.save_roster(db, aid, roster, scope='day', file_name='培训.xlsx',
                      uploader_id=None, uploader_name='测试')
        with S.transaction(db):
            S.set_sim_clock(S.load_config(db, aid), FUTURE, 180, paused=True)
        for payload in (S.board_payload, S.screen_payload):
            people = {p['pid']: p for p in payload(db, aid)['day']['persons']}
            assert people['21']['role'] == 'excluded' and people['21']['label'] == '不轮岗 培训'
            assert people['21']['rosterNameRemark'] == '新人评估'
            assert 'rosterNameRemark' not in people['22']


def test_correcting_imported_sick_leave_moves_the_same_person_without_rewriting_the_roster(formal_rotation):
    rotation = formal_rotation
    cells = {'21': 'SL', '22': '07:15-16:15\n病假', '23': '07:15-16:15', '24': 'OFF', '25': '08:00-11:00 SL'}
    parsed = {'people': {pid: {'name': f'员工{pid}'} for pid in cells}, 'days': {FUTURE: cells}, 'hours': {}}
    with rotation.factory() as db:
        S.save_roster(db, rotation.attraction_id, parsed, scope='day', file_name='病假.xlsx',
                      uploader_id=None, uploader_name='测试')
        with S.transaction(db):
            S.set_sim_clock(S.load_config(db, rotation.attraction_id), FUTURE, 600, paused=True)
        initial = S.board_payload(db, rotation.attraction_id)['day']
        roster = S.roster_summary(db, rotation.attraction_id, FUTURE)

        def move(pid, pool, actor='测试', **shift):
            return S.do_live_action(db, rotation.attraction_id, actor, {
                'action': 'pool', 'pid': pid, 'pool': pool,
                'roster_sick': {'date': FUTURE, **shift},
            })

        with pytest.raises(S.ActionError, match='缺少参数'):
            move('21', 'meal')
        with pytest.raises(S.ActionError, match='用餐工时'):
            move('25', 'meal')
        with pytest.raises(S.ConfirmationConflict, match='日期'):
            move('22', 'rest', date=DAY)
        with pytest.raises(S.ConfirmationConflict, match='病假名单'):
            move('24', 'rest')
        with pytest.raises(S.ActionError, match='休息室大屏只可'):
            move('22', 'rest', actor=SimpleNamespace(kind='screen'))
        assert [p['pid'] for p in S.board_payload(db, rotation.attraction_id)['day']['persons']] == ['23']

        move('22', 'rest')
        move('21', 'meal', start='07:30', end='16:30')
        with pytest.raises(S.ConfirmationConflict, match='状态'):
            move('22', 'meal')

        for payload in (S.board_payload, S.screen_payload):
            day = payload(db, rotation.attraction_id)['day']
            people = {p['pid']: p for p in day['persons']}
            assert (people['22']['state'], people['22']['start'], people['22']['end'], people['22']['readyAt']) == ('rest', 435, 975, 615)
            assert (people['21']['state'], people['21']['start'], people['21']['end'], people['21']['readyAt']) == ('meal', 450, 990, 645)
            assert all(not people[pid]['manualPaused'] for pid in ('21', '22'))
            assert {l['id']: (l['sortAt'], [p['occ'] for p in l['posts']]) for l in day['lines']} == {
                l['id']: (l['sortAt'], [p['occ'] for p in l['posts']]) for l in initial['lines']
            }
        assert S.roster_summary(db, rotation.attraction_id, FUTURE) == roster


def test_moving_prescheduled_sick_person_clears_the_pending_sick_marker(rotation):
    live(rotation)
    with rotation.factory() as db:
        daily = D.day_payload(db, rotation.attraction_id, DAY)
        D.edit(db, rotation.attraction_id, '测试', DAY, {
            'action': 'draft_person', 'pid': '1', 'operation': 'sick', 'plan_revision': daily['plan_revision'],
        })
        day = S.board_payload(db, rotation.attraction_id)['day']
        assert next(p for p in day['persons'] if p['pid'] == '1')['initialPool'] == 'sick'
        S.do_live_action(db, rotation.attraction_id, '测试', {'action': 'pool', 'pid': '1', 'pool': 'rest'})
        day = S.board_payload(db, rotation.attraction_id)['day']
        p = next(p for p in day['persons'] if p['pid'] == '1')
        assert (p['state'], p['initialPool'], p['readyAt']) == ('notyet', 'rest', None)
        with S.transaction(db):
            S.set_sim_clock(S.load_config(db, rotation.attraction_id), DAY, 435, paused=True)
        S.tick_attraction(rotation.attraction_id)
        day = S.board_payload(db, rotation.attraction_id)['day']
        p = next(p for p in day['persons'] if p['pid'] == '1')
        assert (p['state'], p['breakStart'], p['readyAt']) == ('rest', 435, 450)
        assert 'initialPool' not in p


def prepare(rotation):
    with rotation.factory() as db:
        parsed = {'people': {str(i): {'name': f'测试员工{i}', 'type': '', 'mark': ''} for i in range(1, 6)},
                  'days': {FUTURE: {str(i): '07:15-16:15' for i in range(1, 6)}}, 'hours': {}}
        S.save_roster(db, rotation.attraction_id, parsed, scope='day', file_name='明日.xlsx', uploader_id=None, uploader_name='测试')
        before = D.day_payload(db, rotation.attraction_id, FUTURE)
        assert before['revision'] == 0 and before['can_generate'] and before['day'] is None
        assert db.query(RotationDay).count() == 0  # GET never generates or starts anything.
        D.edit(db, rotation.attraction_id, '测试', FUTURE, {'action': 'draft_generate', 'revision': 0})


def read(rotation, day=FUTURE, at=None):
    with rotation.factory() as db:
        return D.day_payload(db, rotation.attraction_id, day, at)


@pytest.mark.parametrize('fixture', ['rotation', 'formal_rotation'])
def test_discard_rebuild_never_reuses_old_daily_edits(request, fixture):
    r = request.getfixturevalue(fixture)
    prepare(r)

    def submit(revision, action, **values):
        with r.factory() as db:
            D.edit(db, r.attraction_id, 'test', FUTURE, dict(action=action, revision=revision, **values))
        return read(r)

    before = submit(read(r)['revision'], 'draft_close', close='20:10')
    for close in ('20:15', '20:20'):
        assert submit(before['revision'], 'draft_discard')['revision'] == 0
        rebuilt = submit(0, 'draft_generate')
        assert rebuilt['revision'] > before['revision']
        current = submit(rebuilt['revision'], 'draft_close', close=close)
        for change in (
            dict(action='draft_close', close='22:00', plan_revision=before['plan_revision']),
            dict(action='draft_discard'),
            dict(action='draft_generate'),
            dict(action='draft_batch', changes=[dict(action='draft_swap_people', source='A#0', target='B#0')]),
        ):
            with pytest.raises(S.ConfirmationConflict):
                submit(before['revision'], **change)
        with r.factory() as db, pytest.raises(S.ConfirmationConflict):
            D.draft_transfer_preview(db, r.attraction_id, FUTURE, {'revision': before['revision']})
        after = read(r)
        assert after['version'] == current['version']
        assert after['revision'] == current['revision'] and after['draft'] == current['draft']
        assert after['draft']['closeAt'] == close
        before = after


@pytest.mark.parametrize('legacy', [False, True])
def test_failed_rebuild_keeps_discard_version_for_retry(formal_rotation, monkeypatch, legacy):
    from test_rotation_transaction_boundaries import fail_commit
    r = formal_rotation
    prepare(r)
    old = read(r)
    with r.factory() as db:
        D.edit(db, r.attraction_id, 'test', FUTURE, {'action': 'draft_discard', 'revision': old['revision']})
        if legacy:
            event = S.tables_for(db).RotationEvent
            marker = db.query(event).filter_by(work_date=FUTURE, event_type='draft_discard').one()
            marker.detail_json = '{"previous_status":"draft"}'
            db.commit()
    rebuild = {'action': 'draft_generate', 'revision': 0}
    version = r.runtime.draft_version
    with r.factory() as db:
        fail_commit(db, monkeypatch)
        with pytest.raises(RuntimeError, match='injected commit failure'):
            D.edit(db, r.attraction_id, 'test', FUTURE, rebuild)
    assert r.runtime.draft_version == version and read(r)['revision'] == 0
    with r.factory() as db:
        D.edit(db, r.attraction_id, 'test', FUTURE, rebuild)
    replacement = read(r)
    assert old['revision'] < replacement['revision'] < 2**53
    with r.factory() as db, pytest.raises(S.ConfirmationConflict):
        D.edit(db, r.attraction_id, 'test', FUTURE, {
            'action': 'draft_close', 'close': '22:00',
            'revision': replacement['revision'], 'plan_revision': old['plan_revision'],
        })


def test_prestart_revision_survives_ticks_but_not_an_identical_replacement(rotation):
    live(rotation)
    before = read(rotation, DAY)
    with rotation.factory() as db, S.transaction(db):
        row = S.day_row(db, rotation.attraction_id, DAY)
        state = S.day_state(row)
        state['confirmationEpoch'] = 'another-run'
        S.save_day(db, row, state)
    current = read(rotation, DAY)
    assert current['plan_revision'] != before['plan_revision']
    with pytest.raises(S.ConfirmationConflict):
        daily_edit_today(rotation, before, action='draft_close', close='20:10')
    with rotation.factory() as db, S.transaction(db):
        row = S.day_row(db, rotation.attraction_id, DAY)
        S.save_day(db, row, S.day_state(row))
    daily_edit_today(rotation, current, action='draft_close', close='20:15')
    assert read(rotation, DAY)['draft']['closeAt'] == '20:15'


@pytest.mark.parametrize(('relief_end', 'candidate'), [('16:00', '2'), ('07:40', None)])
def test_reading_future_draft_recommends_only_eligible_0715_relief(formal_rotation, relief_end, candidate):
    rotation = formal_rotation
    aid = rotation.attraction_id
    shifts = {'1': '07:00-15:30', '2': f'07:15-{relief_end}', '3': '09:00-17:00', '4': '13:30-22:15'}
    parsed = {'people': {pid: {'name': f'员工{pid}'} for pid in shifts}, 'days': {FUTURE: shifts}, 'hours': {}}
    with rotation.factory() as db:
        with S.transaction(db):
            cfg = S.load_config(db, aid)
            lines = S.lines_of(cfg)
            lines[0]['posts'][0]['seven'] = 1
            S.update_config(cfg, lines, None, None)
        S.save_roster(db, aid, parsed, scope='day', file_name='次日班表.xlsx',
                      uploader_id=None, uploader_name='测试')
        D.edit(db, aid, '测试', FUTURE, {'action': 'draft_generate', 'revision': 0})
        payload = D.day_payload(db, aid, FUTURE)
        assert payload['draft']['status'] == 'draft'
        assert 'state' not in payload['draft']['persons']['2']
        assert payload['push7_recommendations'] == [{'target': '1', 'candidate': candidate}]


def test_upgraded_heat_pursuit_template_applies_to_new_rosters_only(formal_rotation):
    rotation = formal_rotation
    aid = rotation.attraction_id
    with rotation.factory() as db:
        cfg = S.load_config(db, aid)
        old_lines = [{'id': 'A1', 'group': 'A', 'walk': 7, 'posts': [{'name': '旧岗位'}]}]
        S.update_config(cfg, old_lines, {'breakMin': 20}, None)
        other = Attraction(name='另一个景点')
        db.add(other)
        db.flush()
        other_id = other.id
        S.update_config(S.load_config(db, other_id), old_lines, None, None)
        db.commit()
    live(rotation)

    with rotation.factory() as db:
        saved = S.day_row(db, aid, DAY).state_json
        cfg = S.load_config(db, aid)
        settings, clock = cfg.settings_json, cfg.clock_json
        ensure_heat_pursuit_post_template_1126(db)
        db.commit()
        assert S.day_row(db, aid, DAY).state_json == saved
        assert (cfg.settings_json, cfg.clock_json) == (settings, clock)
        assert S.lines_of(S.load_config(db, other_id)) == old_lines

    prepare(rotation)
    with rotation.factory() as db:
        lines = S.day_state(S.day_row(db, aid, FUTURE))['lines']
        assert [line['id'] for line in lines] == [line['id'] for line in S.E.DEFAULT_LINES]
        for actual, expected in zip(lines, S.E.DEFAULT_LINES):
            assert actual['standby'] == expected.get('standby', False)
            for field in ('name', 'openAt', 'seven'):
                assert [post.get(field) for post in actual['posts']] == [post.get(field) for post in expected['posts']]
        assert lines[0]['walk'] == 7

    with rotation.factory() as db, S.transaction(db):
        cfg = S.load_config(db, aid)
        S.set_sim_clock(cfg, FUTURE, 240, paused=True)
        S.ensure_prearranged_day(db, cfg, aid, FUTURE, 240)
        state = S.day_state(S.day_row(db, aid, FUTURE))
        assert state['status'] == 'live'
        standby = state['lines'][-1]
        assert not standby['active'] and all(not post['open'] for post in standby['posts'])


def test_v2_daily_person_shift_sick_and_return_preserve_import_and_configuration(rotation):
    prepare(rotation)
    before = read(rotation)
    pid = next(iter(before['draft']['persons']))
    with rotation.factory() as db:
        cfg = S.load_config(db, rotation.attraction_id)
        config = (cfg.lines_json, cfg.settings_json)
    edit(rotation, action='draft_person', pid=pid, operation='shift', start='08:00', end='00:30')
    changed = read(rotation)['draft']
    assert changed['persons'][pid]['start'] == 480 and changed['persons'][pid]['end'] == 1470
    edit(rotation, action='draft_person', pid=pid, operation='sick')
    view = read(rotation)
    changed = view['draft']
    assert changed['persons'][pid]['initialPool'] == 'sick'
    assert next(p for p in view['day']['persons'] if p['pid'] == pid)['initialPool'] == 'sick'
    assert all(pid not in changed['plan'][kind].values() for kind in ('crew', 'seven'))
    edit(rotation, action='draft_person', pid=pid, operation='back')
    state = deepcopy(read(rotation)['draft'])
    engine = S.E.Engine(state, dict(S.E.DEFAULT_SETTINGS), Hooks({}))
    engine.publish(240, 'test')
    engine.tick(480)
    assert engine.P[pid]['state'] == 'rest' and engine.P[pid]['readyAt'] == 495
    with rotation.factory() as db:
        cfg = S.load_config(db, rotation.attraction_id)
        assert (cfg.lines_json, cfg.settings_json) == config
    assert before['roster'] == read(rotation)['roster']


@pytest.mark.parametrize('lid',['D2','E'])
def test_future_standby_line_can_enable_assign_and_disable_without_starting_timers(rotation,lid):
    with rotation.factory() as db,S.transaction(db):
        cfg=S.load_config(db,rotation.attraction_id)
        cfg.lines_json=S._dumps(S.lines_of(cfg)+[{'id':lid,'standby':True,'posts':[{'name':'备用'+str(i)} for i in range(5)]}])
        configured=cfg.lines_json
    prepare(rotation);before=read(rotation);original=deepcopy(before['draft']['plan'])
    board=S.E.Engine(deepcopy(before['draft']),dict(S.E.DEFAULT_SETTINGS),Hooks({}));forecast.initialize(board);board.publish(240,'board')
    board.act_line(lid,True,240,'board')
    edit(rotation,action='draft_line',line=lid,active=True)
    opened=read(rotation);line=next(l for l in opened['draft']['lines'] if l['id']==lid)
    assert not line['standby'] and len(line['posts']) == 5
    assert all(post['open'] for post in line['posts'])
    assert next(l for l in opened['day']['lines'] if l['id']==lid)['active']
    assigned=set(original['crew'].values())|set(original['seven'].values())
    pid=next(pid for pid in opened['draft']['persons'] if pid not in assigned)
    edit(rotation,action='draft_swap_people',source='person:'+pid,target=lid+'#4')
    board.act_plan_place(pid,lid,4,240,'board')
    assert board.d['plan']==read(rotation)['draft']['plan']
    assert read(rotation)['draft']['plan']['crew'][lid+'#4']==pid
    edit(rotation,action='draft_line',line=lid,active=False)
    board.act_line(lid,False,240,'board')
    closed=read(rotation)['draft'];assert closed['plan']==original
    assert board.d['plan']==closed['plan']
    assert next(l for l in closed['lines'] if l['id']==lid)['standby']
    with rotation.factory() as db:
        assert S.load_config(db,rotation.attraction_id).lines_json==configured
        assert db.query(RotationSegment).count()==0
        row=S.day_row(db,rotation.attraction_id,FUTURE);assert row.status=='draft'
        assert not S.day_state(row).get('confirmations')


def test_prearranged_line_enable_survives_publish_but_not_global_template(rotation):
    with rotation.factory() as db,S.transaction(db):
        cfg=S.load_config(db,rotation.attraction_id)
        cfg.lines_json=S._dumps(S.lines_of(cfg)+[{'id':'D2','standby':True,'posts':[{'name':'铁马A'}]}])
    prepare(rotation);edit(rotation,action='draft_line',line='D2',active=True)
    with rotation.factory() as db,S.transaction(db):S.set_sim_clock(S.load_config(db,rotation.attraction_id),FUTURE,240,paused=True)
    edit(rotation,action='publish')
    with rotation.factory() as db:
        state=S.day_state(S.day_row(db,rotation.attraction_id,FUTURE))
        assert next(l for l in state['lines'] if l['id']=='D2')['active']
        assert all(p.get('continuousStart') is None for p in state['persons'].values())
        assert db.query(RotationSegment).count()==0
        assert next(l for l in S.lines_of(S.load_config(db,rotation.attraction_id)) if l['id']=='D2')['standby']


def test_prearranged_line_disable_keeps_other_early_relief_pair(rotation):
    prepare(rotation)
    with rotation.factory() as db,S.transaction(db):
        row=S.day_row(db,rotation.attraction_id,FUTURE);state=S.day_state(row)
        state['persons']['6']={**deepcopy(state['persons']['5']),'pid':'6'}
        for lid in ['A','B']:
            key=lid+'#0';pid=state['plan']['crew'].pop(key)
            state['persons'][pid]['start']=420;D.slot(state,key)[0]['posts'][0]['seven']=1 if lid=='A' else 2
            state['plan']['seven'][key]=pid
        targets=dict(zip(['5','6'],state['plan']['seven'].values()))
        state['plan']['push7']=['5','6'];S.save_day(db,row,state)
    edit(rotation,action='draft_line',line='A',active=False)
    state=read(rotation)['draft']
    assert state['plan']['push7']==['6'] and state['plan']['push7Targets']=={'6':targets['6']}
    assert not any(key.startswith('A#') for kind in ('crew','seven') for key in state['plan'][kind])


@pytest.mark.parametrize('line,active',[('missing',True),('A','true'),('A',1),(None,True)])
def test_prearranged_line_rejects_invalid_or_stale_changes(rotation,line,active):
    prepare(rotation);before=read(rotation)
    with pytest.raises(S.ActionError):edit(rotation,action='draft_line',line=line,active=active)
    assert read(rotation)['draft']==before['draft']
    with rotation.factory() as db,pytest.raises(S.ConfirmationConflict):
        D.edit(db,rotation.attraction_id,'测试',FUTURE,{'action':'draft_line','line':'A','active':False,'revision':0})


def test_post_menu_saves_only_the_selected_day_and_activates_at_the_planned_times(rotation):
    prepare(rotation)
    original = read(rotation)['draft']
    pid = original['plan']['crew']['A#0']
    edit(rotation, action='draft_post', post='A#0', change='hold', reason='现场任务')
    for op in ('sick', 'away', 'back', 'shift'):
        with pytest.raises(S.ActionError, match='预予定岗'):
            edit(rotation, action='draft_person', operation=op, pid=pid)
    with pytest.raises(S.ActionError, match='预予定岗'):
        edit(rotation, action='draft_swap_people', source='A#0', target='B#0')
    with pytest.raises(S.ActionError, match='取消定岗'):
        edit(rotation, action='draft_post', post='A#0', change='close')
    edit(rotation, action='draft_post', post='B#0', change='close')
    assert 'B#0' not in read(rotation)['draft']['plan']['crew']
    edit(rotation, action='draft_post', post='B#0', change='open', time='08:00')
    edit(rotation, action='draft_post', post='B#0', change='close', time='09:00')
    edit(rotation, action='draft_post', post='B#0', change='cancel_close')
    assert not read(rotation)['draft']['lines'][1]['posts'][0]['closeAt']
    edit(rotation, action='draft_post', post='B#0', change='close', time='09:00')
    edit(rotation, action='draft_post', post='A#1', change='close')
    planned = read(rotation)['draft']
    assert planned['lines'][0]['posts'][0]['draftHold']['pid'] == pid
    with rotation.factory() as db:
        assert db.query(RotationSegment).count() == 0
        cfg = S.load_config(db, rotation.attraction_id)
        assert not S.lines_of(cfg)[0]['posts'][0].get('draftHold')
        assert not S.lines_of(cfg)[1]['posts'][0].get('openAt')
    engine = S.E.Engine(deepcopy(planned), dict(S.E.DEFAULT_SETTINGS), Hooks({}))
    engine.publish(240, 'test')
    assert not engine.held(pid) and engine.P[pid]['state'] == 'notyet'
    assert not engine.line('B')['posts'][0]['open']
    assert not engine.line('A')['posts'][1]['open']
    engine.tick(435)
    assert engine.held(pid) and engine.P[pid]['continuousStart'] == 435
    engine.tick(480)
    assert engine.line('B')['posts'][0]['open']
    engine.tick(540)
    assert not engine.line('B')['posts'][0]['open']


def test_draft_insert_and_delete_empty_post_keeps_workers_bound_to_original_posts(rotation):
    prepare(rotation)
    with rotation.factory() as db, S.transaction(db):
        row = S.day_row(db, rotation.attraction_id, FUTURE)
        state = S.day_state(row)
        line = state['lines'][0]
        slot = f"{line['id']}#0"
        early = state['plan']['crew'].pop(slot)
        seated = set(state['plan']['crew'].values()) | {early}
        relief = next(pid for pid in state['persons'] if pid not in seated)
        state['persons'][early]['start'] = 420
        line['posts'][0]['seven'] = 1
        state['plan'].update(seven={slot: early}, push7=[relief], push7Targets={relief: early})
        S.save_day(db, row, state)
    before = read(rotation)['draft']
    line = before['lines'][0]
    prior = S.E.post_plan_by_key(before)
    edit(rotation, action='draft_post_create', line=line['id'], i=0, name='新入口', time='08:05')
    after = read(rotation)['draft']
    posts = after['lines'][0]['posts']
    assert posts[0]['name'] == '新入口' and posts[0]['openAt'] == '08:05'
    assert [post['key'] for post in posts[1:]] == [post['key'] for post in line['posts']]
    assert S.E.post_plan_by_key(after) == prior
    assert after['plan']['push7'] == before['plan']['push7']
    assert after['plan']['push7Targets'] == {relief: early}
    day = read(rotation)['day']
    assert day['lines'][0]['posts'][0]['canDeletePost'] and not day['lines'][0]['posts'][1]['canDeletePost']
    with pytest.raises(S.ActionError, match='只可删除'):
        edit(rotation, action='draft_post_delete', post=f"{line['id']}#1")
    edit(rotation, action='draft_post_delete', post=f"{line['id']}#0")
    restored = read(rotation)['draft']
    assert restored['lines'] == before['lines'] and restored['plan'] == before['plan']


def edit(rotation, **body):
    data = read(rotation)
    with rotation.factory() as db:
        D.edit(db, rotation.attraction_id, '测试', FUTURE, {'revision': data['revision'], **body})


def test_future_post_rename_preserves_plan_and_rejects_invalid_or_stale_edits(rotation):
    prepare(rotation)
    with rotation.factory() as db,S.transaction(db):
        row=S.day_row(db,rotation.attraction_id,FUTURE);state=S.day_state(row)
        state['lines'][0]['posts'][0]['name']='塔台';S.save_day(db,row,state)
    before=read(rotation);original=before['draft']['lines'][0]['posts'][0]['name']
    edit(rotation,action='draft_rename_post',post='A#0',expected_name=original,name='新入口')
    after=read(rotation)
    assert after['draft']['lines'][0]['posts'][0]['name']=='新入口'
    assert after['draft']['plan']==before['draft']['plan']
    assert after['draft']['persons']==before['draft']['persons']
    for name in ('', ' '*3, '字'*41, 123, after['draft']['lines'][0]['posts'][1]['name']):
        with pytest.raises(S.ActionError):edit(rotation,action='draft_rename_post',post='A#0',expected_name='新入口',name=name)
        assert read(rotation)['draft']==after['draft']
    with pytest.raises(S.ConfirmationConflict):edit(rotation,action='draft_rename_post',post='A#0',expected_name=original,name='旧页面改名')
    with rotation.factory() as db,pytest.raises(S.ConfirmationConflict):
        D.edit(db,rotation.attraction_id,'测试',FUTURE,{'revision':before['revision'],'action':'draft_rename_post','post':'A#0','expected_name':original,'name':'旧版本'})
    edit(rotation,action='draft_swap_posts',source='A#0',target='A#1')
    assert read(rotation)['draft']['lines'][0]['posts'][1]['name']=='新入口'
    assert read(rotation)['draft']['lines'][0]['posts'][1]['key']==after['draft']['lines'][0]['posts'][0]['key']


def test_prestart_rename_syncs_live_board_and_frozen_day_is_readonly(rotation):
    live(rotation);before=read(rotation,DAY);old=before['draft']['lines'][0]['posts'][0]['name']
    daily_edit_today(rotation,before,action='draft_rename_post',post='A#0',expected_name=old,name='开班前改名')
    after=read(rotation,DAY)
    with rotation.factory() as db:board=S.board_payload(db,rotation.attraction_id)['day']
    assert board['lines'][0]['posts'][0]['name']=='开班前改名'
    assert after['draft']['plan']==before['draft']['plan']
    assert all(p['state']=='notyet' and p['lineStart'] is None for p in after['day']['persons'])
    set_clock(rotation,DAY,435);frozen=read(rotation,DAY)
    assert frozen['frozen'] and frozen['day']['lines'][0]['posts'][0]['name']=='开班前改名'
    with pytest.raises(S.ActionError,match='已固定'):
        daily_edit_today(rotation,action='draft_rename_post',post='A#0',expected_name='开班前改名',name='不能覆盖历史')
    assert read(rotation,DAY)['day']==frozen['day']


def test_future_preview_swap_and_stale_revision_are_atomic(rotation):
    prepare(rotation)
    before = read(rotation)
    assert before['draft']['dailyAutoStart'] and before['can_edit']
    with rotation.factory() as db:
        assert all(db.query(model).count() == 0 for model in (RotationDuty, RotationSegment, RotationNotice, RotationSnapshot))
        assert S.clock_now(S.load_config(db, rotation.attraction_id))[0] == DAY
    edit(rotation, action='draft_swap_people', source='A#0', target='B#0')
    after = read(rotation)
    assert after['draft']['plan']['crew']['A#0'] == before['draft']['plan']['crew']['B#0']
    assert after['draft']['plan']['crew']['B#0'] == before['draft']['plan']['crew']['A#0']
    with rotation.factory() as db, pytest.raises(S.ConfirmationConflict):
        D.edit(db, rotation.attraction_id, '测试', FUTURE, {'revision': before['revision'], 'action': 'draft_swap_people', 'source': 'A#0', 'target': 'B#0'})
    assert read(rotation)['draft'] == after['draft']
    edit(rotation, action='draft_swap_posts', source='A#0', target='A#1')
    swapped = read(rotation)['draft']
    assert swapped['lines'][0]['posts'][0]['name'] == after['draft']['lines'][0]['posts'][1]['name']
    assert swapped['plan']['crew']['A#0'] == after['draft']['plan']['crew']['A#1']
    for body in ({'action': 'draft_swap_posts', 'source': 'A#0', 'target': 'B#0'},
                 {'action': 'draft_swap_people', 'source': 'A#-1', 'target': 'B#0'},
                 {'action': 'publish'}, {'action': 'draft_generate', 'force': True}):
        with pytest.raises(S.ActionError): edit(rotation, **body)
        assert read(rotation)['draft'] == swapped
    edit(rotation, action='draft_set', kind='crew', key='B#1', pid='')
    edit(rotation, action='draft_swap_people', source='A#0', target='B#1')
    assert 'A#0' not in read(rotation)['draft']['plan']['crew']


def test_draft_post_only_swap_and_transfer_keep_planned_people_and_no_clocks(rotation):
    prepare(rotation)
    edit(rotation, action='draft_rename_post', post='A#0', expected_name=read(rotation)['draft']['lines'][0]['posts'][0]['name'], name='移动测试岗')
    before = read(rotation)['draft']
    edit(rotation, action='draft_swap_posts', source='A#0', target='A#1', swapMode='posts')
    after = read(rotation)['draft']
    assert after['plan'] == before['plan']
    assert after['lines'][0]['posts'][1]['name'] == '移动测试岗'
    key = after['lines'][0]['posts'][1]['key']
    move = dict(action='draft_post_transfer', line='A', post_key=key, target_line='B', target_i=0)
    for change in [dict(move, target_i=-1), dict(move, target_line='A'), dict(move, post_key='stale'),
                   dict(action='draft_swap_posts', source='A#0', target='A#1', swapMode='bad')]:
        with pytest.raises(S.ActionError):
            edit(rotation, **change)
        assert read(rotation)['draft'] == after
    edit(rotation, **move)
    moved = read(rotation)['draft']
    assert moved['lines'][1]['posts'][0]['key'] == key
    assert moved['plan']['crew']['B#0'] == after['plan']['crew']['A#1']
    assert moved['plan']['crew']['B#1'] == after['plan']['crew']['B#0']
    assert moved['status'] == 'draft'
    with rotation.factory() as db:
        assert not any(db.query(model).count() for model in (RotationDuty, RotationSegment, RotationNotice, RotationSnapshot))


def test_draft_timed_transfer_keeps_schedule_and_rejects_stale_or_late_swaps(rotation):
    prepare(rotation)
    edit(rotation, action='draft_post_create', line='A', i=0, name='预约入口', time='09:30')
    before = read(rotation)
    post = before['draft']['lines'][0]['posts'][0]
    with pytest.raises(S.ActionError, match='加岗时间'):
        edit(rotation, action='draft_swap_posts', source='A#0', target='A#1', swapMode='posts')
    assert read(rotation)['draft'] == before['draft']
    move = dict(action='draft_post_transfer', line='A', post_key=post['key'], target_line='B', target_i=1)
    edit(rotation, **move)
    after = read(rotation)
    assert after['draft']['lines'][1]['posts'][1] == post
    with pytest.raises(S.ConfirmationConflict):
        edit(rotation, revision=before['revision'], **move)
    assert read(rotation)['draft'] == after['draft']


def test_draft_post_only_swap_preserves_early_worker_and_rejects_holds(rotation):
    prepare(rotation)
    with rotation.factory() as db, S.transaction(db):
        row = S.day_row(db, rotation.attraction_id, FUTURE)
        state = S.day_state(row)
        early = state['plan']['crew'].pop('A#0')
        state['persons'][early]['start'] = 420
        state['lines'][0]['posts'][0]['seven'] = 1
        state['plan']['seven']['A#0'] = early
        S.save_day(db,row,state)
    swap = dict(action='draft_swap_posts', source='A#0', target='A#1', swapMode='posts')
    edit(rotation, **swap)
    assert read(rotation)['draft']['plan']['crew']['A#0'] == early
    edit(rotation, **swap)
    assert read(rotation)['draft']['plan']['seven']['A#0'] == early
    edit(rotation, action='draft_post', post='A#0', change='hold')
    before = read(rotation)['draft']
    for mode in ('posts','with_people'):
        with pytest.raises(S.ActionError):
            edit(rotation, **dict(swap, swapMode=mode))
    assert read(rotation)['draft'] == before


def test_future_plan_starts_only_on_its_day_preserving_edits(rotation):
    prepare(rotation)
    edit(rotation, action='draft_swap_people', source='A#0', target='B#0')
    plan = deepcopy(read(rotation)['draft']['plan'])
    with rotation.factory() as db, S.transaction(db):
        cfg = S.load_config(db, rotation.attraction_id)
        S.ensure_prearranged_day(db, cfg, rotation.attraction_id, DAY, 240)
        assert S.day_row(db, rotation.attraction_id, FUTURE).status == 'draft'
        S.set_sim_clock(cfg, FUTURE, 240, paused=True)
        S.ensure_prearranged_day(db, cfg, rotation.attraction_id, FUTURE, 240)
    after = read(rotation)
    assert after['day']['status'] == 'live' and after['can_edit'] and after['prestart_live']
    assert after['day']['plan'] == plan
    assert after['times'] and after['as_of'] == S.PREARRANGE_MINUTE


def test_historical_reads_are_readonly_and_quiet_ticks_do_not_add_snapshots(rotation, monkeypatch):
    live(rotation)
    with rotation.factory() as db, S.transaction(db):
        cfg = S.load_config(db, rotation.attraction_id)
        row = S.day_row(db, rotation.attraction_id, DAY)
        S.advance(db, cfg, row, S.day_state(row), 241)
    first = read(rotation, DAY)
    assert first['as_of'] == 240
    with rotation.factory() as db, S.transaction(db):
        cfg = S.load_config(db, rotation.attraction_id)
        row = S.day_row(db, rotation.attraction_id, DAY)
        state = S.day_state(row)
        state['lines'][0]['posts'][0]['name'] = '后续变更岗位'
        state['lastTick'] = 242
        S.save_day(db, row, state)
    latest = read(rotation, DAY)
    historical = read(rotation, DAY, '04:01')
    assert len(latest['times']) == len(first['times']) + 1
    assert historical['day']['lines'][0]['posts'][0]['name'] != '后续变更岗位'
    assert latest['day']['lines'][0]['posts'][0]['name'] == '后续变更岗位'
    assert read(rotation, DAY, '03:59')['day'] is None
    with rotation.factory() as db:
        version, count = S.day_row(db, rotation.attraction_id, DAY).version, db.query(RotationSnapshot).count()
    set_clock(rotation, DAY, 435)

    def unexpected_advance(*args):
        pytest.fail('查询指定时间的回放不能推进正在运行的班次')

    monkeypatch.setattr(S, 'advance', unexpected_advance)
    historical = read(rotation, DAY, '04:01')
    with rotation.factory() as db:
        assert S.day_row(db, rotation.attraction_id, DAY).version == version
        assert db.query(RotationSnapshot).count() == count
        assert S.clock_now(S.load_config(db, rotation.attraction_id)) == (DAY, 435)
    assert historical['as_of'] == 240 and historical['day']['readOnly']
    assert not historical['can_edit'] and not historical['can_generate']
    assert all(not p['canDepart'] and not p['canArrive'] and 'confirmationTokens' not in p for p in historical['day']['persons'])


def test_legacy_missing_history_is_explicit_and_past_edits_rejected(rotation):
    live(rotation)
    with rotation.factory() as db, S.transaction(db):
        db.query(RotationSnapshot).delete()
        S.set_sim_clock(S.load_config(db, rotation.attraction_id), FUTURE, 240, paused=True)
    result = read(rotation, DAY)
    assert result['legacy_history'] and result['day'] and not result['can_edit']
    assert read(rotation, DAY, '07:30')['day'] is None
    with rotation.factory() as db, pytest.raises(S.ActionError, match='往日班表只读'):
        D.edit(db, rotation.attraction_id, '测试', DAY, {'revision': result['revision'], 'action': 'draft_generate'})


def test_month_validation_roster_replacement_and_manual_draft_compatibility(rotation):
    prepare(rotation)
    with rotation.factory() as db:
        month = D.month_payload(db, rotation.attraction_id, '2026-10')
        assert len(month['days']) == 31
        assert month['days'][4]['status'] == 'draft' and month['days'][4]['has_roster']
        for bad in ('2026-13', '2026-1', 'oops', '0000-01'):
            with pytest.raises(S.ActionError): D.month_payload(db, rotation.attraction_id, bad)
        parsed = {'people': {'1': {'name': '调整班次', 'type': '', 'mark': ''}}, 'days': {FUTURE: {'1': '08:00-16:00'}}, 'hours': {}}
        S.save_roster(db, rotation.attraction_id, parsed, scope='day', file_name='修订.xlsx', uploader_id=None, uploader_name='测试')
    assert read(rotation)['roster_changed']
    with rotation.factory() as db, S.transaction(db):
        cfg = S.load_config(db, rotation.attraction_id)
        S.set_sim_clock(cfg, FUTURE, 240, paused=True)
        S.ensure_prearranged_day(db, cfg, rotation.attraction_id, FUTURE, 240)
        assert S.day_row(db, rotation.attraction_id, FUTURE).status == 'draft'
    with pytest.raises(S.ActionError, match='上传班表已更新'): edit(rotation, action='publish')
    with rotation.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, rotation.attraction_id), DAY, 240, paused=True)
    draft(rotation)
    with rotation.factory() as db, S.transaction(db):
        cfg = S.load_config(db, rotation.attraction_id)
        S.ensure_prearranged_day(db, cfg, rotation.attraction_id, DAY, 240)
        assert S.day_row(db, rotation.attraction_id, DAY).status == 'draft'


def test_seven_post_accepts_another_shift_and_post_swap_carries_assignment(rotation):
    prepare(rotation)
    with rotation.factory() as db, S.transaction(db):
        row = S.day_row(db, rotation.attraction_id, FUTURE)
        state = S.day_state(row)
        pid = state['plan']['crew'].pop('A#0')
        state['persons'][pid]['start'] = 420
        state['lines'][0]['posts'][0]['seven'] = 1
        state['plan']['seven']['A#0'] = pid
        S.save_day(db, row, state)
    before = read(rotation)
    later=before['draft']['plan']['crew']['B#0']
    edit(rotation, action='draft_swap_people', source='A#0', target='B#0')
    swapped=read(rotation)['draft']
    assert swapped['plan']['crew']['A#0']==later and swapped['plan']['crew']['B#0']==pid
    assert 'A#0' not in swapped['plan']['seven']
    edit(rotation, action='draft_swap_posts', source='A#0', target='A#1')
    after = read(rotation)['draft']
    assert after['plan']['crew']['A#1'] == later
    assert after['plan']['crew']['A#0'] == before['draft']['plan']['crew']['A#1']
    assert after['lines'][0]['posts'][1]['seven'] == 1
    for bad in ([], {}, None):
        with pytest.raises(S.ActionError): edit(rotation, action=bad)


def confirm_later_shift_entry(engine, pid, start):
    from app.rotation import forecast

    person = engine.P[pid]
    assert forecast.awaiting_shift_entry(person)
    assert person['continuousStart'] is None and engine.find_post(pid)[0] is None
    projected, _ = forecast.confirmation_plan(engine, pid, start)
    assert projected is not None
    assert forecast.execute(engine, pid, start, 'test', projected['line'])['executed']



@pytest.mark.parametrize('post_name',['小C','迎宾','快迎1'])
@pytest.mark.parametrize('shift_start',[435,540])
def test_other_shift_on_early_post_keeps_own_clock_and_is_not_push7_target(rotation,post_name,shift_start):
    prepare(rotation)
    with rotation.factory() as db,S.transaction(db):
        row=S.day_row(db,rotation.attraction_id,FUTURE);state=S.day_state(row)
        early=state['plan']['crew'].pop('A#0');later=state['plan']['crew']['B#0']
        state['persons'][early]['start']=420;state['persons'][later]['start']=shift_start
        state['lines'][0]['posts'][0].update(name=post_name,seven=1)
        state['plan']['seven']['A#0']=early
        state['plan']['push7']=['relief']
        state['persons']['relief']={**deepcopy(state['persons'][later]),'pid':'relief','start':435}
        S.save_day(db,row,state)
    edit(rotation,action='draft_swap_people',source='A#0',target='B#0')
    saved=read(rotation)['draft']
    assert saved['lines'][0]['posts'][0]['seven']==1
    assert saved['persons'][later]['start']==shift_start and saved['persons'][early]['start']==420
    assert saved['plan']['crew']['A#0']==later and saved['plan']['seven']=={}
    assert saved['plan']['push7']==[]
    eng=S.E.Engine(deepcopy(saved),dict(S.E.DEFAULT_SETTINGS),Hooks({}));forecast.initialize(eng)
    eng.publish(419,'test');eng.tick(420)
    assert eng.P[later]['state']=='notyet' and eng.P[later]['continuousStart'] is None
    eng.tick(shift_start)
    if shift_start > 435:
        confirm_later_shift_entry(eng, later, shift_start)
    assert eng.P[later]['state']=='onpost' and eng.P[later]['continuousStart']==shift_start
    assert '7点岗' not in eng.P[later]['flags'] and not forecast.seven_target(eng.P[later])


def test_early_post_dropdown_and_pool_replacements_do_not_duplicate_slot(rotation):
    prepare(rotation)
    with rotation.factory() as db,S.transaction(db):
        row=S.day_row(db,rotation.attraction_id,FUTURE);state=S.day_state(row)
        early=state['plan']['crew'].pop('A#0');later=state['plan']['crew']['B#0']
        state['persons'][early]['start']=420;state['lines'][0]['posts'][0]['seven']=1
        state['plan']['seven']['A#0']=early;S.save_day(db,row,state)
    edit(rotation,action='draft_set',kind='seven',key='A#0',pid=later)
    current=read(rotation)['draft']
    assert current['plan']['crew']['A#0']==later and 'A#0' not in current['plan']['seven']
    edit(rotation,action='draft_swap_people',source='person:'+early,target='A#0')
    current=read(rotation)['draft']
    assert current['plan']['seven']['A#0']==early and 'A#0' not in current['plan']['crew']
    assert all(later not in current['plan'][k].values() for k in ('seven','crew'))


@pytest.mark.parametrize('source_seated',[True,False])
@pytest.mark.parametrize('timed',[True,False])
def test_same_prestart_person_change_matches_daily_board_and_published_plan(rotation,source_seated,timed):
    prepare(rotation)
    with rotation.factory() as db,S.transaction(db):
        row=S.day_row(db,rotation.attraction_id,FUTURE);state=S.day_state(row)
        early=state['plan']['crew'].pop('A#0');later=state['plan']['crew']['B#0']
        state['persons'][early]['start']=420;state['persons'][later]['start']=540
        state['lines'][0]['posts'][0].update(seven=1,openAt='09:00' if timed else None)
        state['plan']['seven']['A#0']=early
        if not source_seated:state['plan']['crew'].pop('B#0')
        S.save_day(db,row,state)
    before=read(rotation)['draft'];board=S.E.Engine(deepcopy(before),dict(S.E.DEFAULT_SETTINGS),Hooks({}));forecast.initialize(board);board.publish(419,'board')
    board.act_plan_place(later,'A',0,419,'board')
    edit(rotation,action='draft_swap_people',source='B#0' if source_seated else 'person:'+later,target='A#0')
    daily=read(rotation)
    assert board.d['plan']==daily['draft']['plan']
    actual_lines=S.lines_view(board)
    for lines in [actual_lines,daily['day']['lines']]:
        post=next(line for line in lines if line['id']=='A')['posts'][0]
        assert post['occ']==later and post['prearranged']
        assert post['open'] is (not timed) and post['since'] is None
        assert sum(p['occ']==later for line in lines for p in line['posts'])==1
    assert board.P[later]['continuousStart'] is None
    board.tick(540)
    confirm_later_shift_entry(board, later, 540)
    assert board.P[later]['state']=='onpost' and board.P[later]['continuousStart']==540
    assert '7点岗' not in board.P[later]['flags']


@pytest.mark.parametrize('target',[('A',1),('B',0)])
@pytest.mark.parametrize('second_seven',[False,True])
def test_prestart_swap_only_posts_keeps_staff_and_does_not_transfer_seven_duty(rotation,target,second_seven):
    prepare(rotation)
    state=read(rotation)['draft']
    target_line,target_index=target
    target_key=f'{target_line}#{target_index}'
    other_key='B#1'
    early,later,unaffected,old_relief,other_relief=list(state['persons'])[:5]
    for pid in (early,unaffected):state['persons'][pid]['start']=420
    state['persons'][later]['start']=420 if second_seven else 540
    state['lines'][0]['posts'][0]['seven']=1
    state['lines'][1]['posts'][1]['seven']=2
    state['plan'].update(seven={'A#0':early,other_key:unaffected},
        crew={target_key:later},push7=[old_relief,other_relief],lost=[])
    if second_seven:
        target_post=next(line for line in state['lines'] if line['id']==target_line)['posts'][target_index]
        target_post['seven']=3
        state['plan']['seven'][target_key]=state['plan']['crew'].pop(target_key)
    state['plan'].pop('push7Targets',None)
    board=S.E.Engine(state,dict(S.E.DEFAULT_SETTINGS),Hooks({}))
    forecast.initialize(board)
    board.publish(419,'board')
    board.act_post_order('A',0,target_index,419,'board',swap_mode='posts',target_lid=target_line)
    if second_seven:
        assert state['plan']['crew']=={}
        assert state['plan']['seven']=={'A#0':early,target_key:later,other_key:unaffected}
        assert state['plan']['push7Targets']=={old_relief:early,other_relief:unaffected}
        assert state['plan']['push7']==[old_relief,other_relief]
    else:
        assert state['plan']['crew']=={'A#0':early,target_key:later}
        assert state['plan']['seven']=={other_key:unaffected}
        assert state['plan']['push7Targets']=={other_relief:unaffected}
        assert state['plan']['push7']==[other_relief]
    assert board.post('A',0)[2]['occ']==early
    assert board.post(target_line,target_index)[2]['occ']==later
    assert board.post(target_line,target_index)[2]['seven']==1
    assert board.P[later]['continuousStart'] is None
    start=state['persons'][later]['start']
    board.tick(start)
    if not second_seven:
        confirm_later_shift_entry(board, later, start)
    assert board.P[later]['continuousStart']==start
    assert ('7点岗' in board.P[later]['flags']) is second_seven


def test_seven_post_replacement_preserves_other_eligible_relief_workers(rotation):
    prepare(rotation)
    with rotation.factory() as db,S.transaction(db):
        row=S.day_row(db,rotation.attraction_id,FUTURE);state=S.day_state(row)
        prototype=deepcopy(state['persons']['5'])
        state['persons']['6']={**prototype,'pid':'6'}
        state['plan']['crew']={};state['plan']['seven']={}
        state['lines'][0]['posts'].append({**deepcopy(state['lines'][0]['posts'][0]),
            'name':'第三7点岗位','key':'extra-seven-test','occ':None,'since':None})
        for i,pid in enumerate(['1','2','3']):
            state['persons'][pid]['start']=420
            state['lines'][0]['posts'][i]['seven']=i+1
            state['plan']['seven']['A#'+str(i)]=pid
        state['plan']['push7']=['4','5','6'];S.save_day(db,row,state)
    edit(rotation,action='draft_swap_people',source='person:4',target='A#0')
    state=read(rotation)['draft']
    assert state['plan']['crew']['A#0']=='4'
    assert state['plan']['seven']=={'A#1':'2','A#2':'3'}
    assert state['plan']['push7']==['5','6']


@pytest.mark.parametrize('index',[0,1,2])
@pytest.mark.parametrize('entry',['pool','dropdown','swap'])
def test_replacing_any_early_post_preserves_other_relief_targets(rotation,index,entry):
    prepare(rotation)
    with rotation.factory() as db,S.transaction(db):
        row=S.day_row(db,rotation.attraction_id,FUTURE);state=S.day_state(row)
        prototype=deepcopy(state['persons']['5'])
        for pid in ['6','7']:state['persons'][pid]={**deepcopy(prototype),'pid':pid}
        state['persons']['7']['start']=540
        state['lines'][0]['posts'].append({**deepcopy(state['lines'][0]['posts'][0]),'name':'第三7点岗位','key':'third-early','occ':None,'since':None})
        state['plan']['crew']={'B#0':'7'} if entry=='swap' else {}
        state['plan']['seven']={}
        for i,pid in enumerate(['1','2','3']):
            state['persons'][pid]['start']=420;state['lines'][0]['posts'][i]['seven']=i+1
            state['plan']['seven']['A#'+str(i)]=pid
        state['plan']['push7']=['4','5','6'];S.save_day(db,row,state)
    key='A#'+str(index)
    if entry=='dropdown':edit(rotation,action='draft_set',kind='seven',key=key,pid='7')
    else:edit(rotation,action='draft_swap_people',source='B#0' if entry=='swap' else 'person:7',target=key)
    saved=read(rotation)['draft'];expected={relay:target for i,(relay,target) in enumerate(zip(['4','5','6'],['1','2','3'])) if i!=index}
    assert saved['plan']['push7Targets']==expected
    assert saved['plan']['push7']==list(expected)
    assert saved['plan']['crew'][key]=='7' and saved['persons']['7']['start']==540
    eng=S.E.Engine(deepcopy(saved),dict(S.E.DEFAULT_SETTINGS),Hooks({}));forecast.initialize(eng)
    candidates = forecast.opening_push7_candidates(eng, planned=True)
    assert candidates == (expected if entry != 'swap' else {**expected, str(index + 4): str(index + 1)})
    eng.publish(419,'test');eng.tick(435)
    assert eng.P['7']['state']=='notyet' and eng.P['7']['continuousStart'] is None
    # Adding the original early worker back must not silently retarget peers.
    if entry!='swap':
        edit(rotation,action='draft_swap_people',source='person:'+str(index+1),target=key)
        restored=read(rotation)['draft']
        assert restored['plan']['push7Targets']==expected
        slots=['1','2','3'];selected=[expected.get(relay) and relay or '' for relay in ['4','5','6']]
        edit(rotation,action='draft_list',kind='push7',pids=selected,targets=slots)
        assert read(rotation)['draft']['plan']['push7Targets']==expected
        before_bad=read(rotation)['draft']
        with pytest.raises(S.ConfirmationConflict):
            edit(rotation,action='draft_list',kind='push7',pids=selected,targets=list(reversed(slots)))
        assert read(rotation)['draft']==before_bad
        edit(rotation,action='draft_list',kind='push7',pids=['4','5','6'])
        manual=read(rotation)['draft']
        assert 'push7Targets' not in manual['plan']
        assert D.seven_relief_slots(manual) == {'A#0': '4', 'A#1': '5', 'A#2': '6'}


def test_snapshot_write_rolls_back_with_failed_commit(rotation, monkeypatch):
    live(rotation)
    before = read(rotation, DAY)
    with rotation.factory() as db:
        def failed_commit(): raise RuntimeError('injected commit failure')
        monkeypatch.setattr(db, 'commit', failed_commit)
        with pytest.raises(RuntimeError, match='injected'):
            with S.transaction(db):
                row = S.day_row(db, rotation.attraction_id, DAY)
                state = S.day_state(row)
                state['lines'][0]['posts'][0]['name'] = '不得留下此状态'
                state['lastTick'] = 250
                S.save_day(db, row, state)
    after = read(rotation, DAY)
    assert after['revision'] == before['revision'] and after['times'] == before['times']
    assert after['day'] == before['day']


def set_clock(rotation, day, minute):
    with rotation.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, rotation.attraction_id), day, minute, paused=True)


def daily_edit_today(rotation, data=None, **body):
    data = data or read(rotation, DAY)
    with rotation.factory() as db:
        D.edit(db, rotation.attraction_id, '测试', DAY,
               {'revision':data['revision'], 'plan_revision':data['plan_revision'], **body})


def test_today_published_prestart_plan_and_board_edit_same_arrangement(rotation):
    live(rotation)
    before = read(rotation, DAY)
    assert before['can_edit'] and before['prestart_live'] and not before['frozen']
    daily_edit_today(rotation, before, action='draft_swap_people', source='A#0', target='B#0')
    after = read(rotation, DAY)
    with rotation.factory() as db:
        board = S.board_payload(db, rotation.attraction_id)['day']
    assert after['day'] == board
    assert after['draft']['plan']['crew']['A#0'] == before['draft']['plan']['crew']['B#0']
    pid = after['draft']['plan']['crew']['A#0']
    with rotation.factory() as db:
        S.do_live_action(db, rotation.attraction_id, 'test', {'action':'move', 'pid':pid, 'line':'B', 'i':0})
    restored = read(rotation, DAY)
    assert restored['draft']['plan'] == before['draft']['plan']
    assert all(p['state']=='notyet' and p['lineStart'] is None for p in restored['day']['persons'])


def test_opening_freezes_whole_day_once_and_later_board_changes_do_not_touch_it(rotation):
    live(rotation)
    daily_edit_today(rotation, action='draft_swap_people', source='A#0', target='B#0')
    with rotation.factory() as db, S.transaction(db):
        row=S.day_row(db,rotation.attraction_id,DAY);state=S.day_state(row)
        state['persons']['5']['start']=720;S.save_day(db,row,state)
    before = read(rotation, DAY)
    set_clock(rotation, DAY, 435)
    opening = read(rotation, DAY)
    assert opening['frozen'] and not opening['can_edit'] and opening['opening_source']=='opening'
    assert opening['as_of']==435
    assert expected_manager_lines(opening['day']['lines'], before['draft']['plan']) == before['day']['lines']
    with rotation.factory() as db, S.transaction(db):
        row=S.day_row(db,rotation.attraction_id,DAY);state=S.day_state(row)
        state['lines'][0]['posts'][0]['name']='运行后的调整'
        state['persons']['5']['start']=780
        S.save_day(db,row,state)
    assert read(rotation, DAY)['day']==opening['day']
    with pytest.raises(S.ActionError,match='已固定'):
        daily_edit_today(rotation, action='draft_swap_people', source='A#0', target='B#0')
    set_clock(rotation,FUTURE,240)
    historical=read(rotation,DAY)
    assert historical['day']==opening['day'] and not historical['can_edit']
    assert historical['opening_source']=='opening'


def test_prestart_editor_ignores_quiet_clock_but_rejects_real_plan_change(rotation):
    live(rotation)
    before=read(rotation,DAY)
    set_clock(rotation,DAY,241)
    read(rotation,DAY)
    daily_edit_today(rotation,before,action='draft_swap_people',source='A#0',target='B#0')
    with pytest.raises(S.ConfirmationConflict):
        daily_edit_today(rotation,before,action='draft_swap_people',source='A#0',target='B#0')


def test_prestart_pool_person_and_cross_line_posts_update_board_without_timers(rotation):
    live(rotation)
    before=read(rotation,DAY)
    used=set(before['draft']['plan']['crew'].values())|set(before['draft']['plan']['seven'].values())
    pid=next(pid for pid in before['draft']['persons'] if pid not in used)
    daily_edit_today(rotation,action='draft_swap_people',source='person:'+pid,target='A#0')
    after=read(rotation,DAY)
    assert after['draft']['plan']['crew']['A#0']==pid
    daily_edit_today(rotation,action='draft_swap_posts',source='A#0',target='B#0')
    after=read(rotation,DAY)
    assert after['draft']['plan']['crew']['B#0']==pid
    assert after['day']['lines'][1]['posts'][0]['occ']==pid
    assert all(p['lineStart'] is None for p in after['day']['persons'])


def test_opening_snapshot_rollback_does_not_leave_frozen_state(rotation,monkeypatch):
    live(rotation)
    with rotation.factory() as db:
        def fail():raise RuntimeError('opening commit failed')
        monkeypatch.setattr(db,'commit',fail)
        with pytest.raises(RuntimeError,match='opening commit'):
            with S.transaction(db):
                row=S.day_row(db,rotation.attraction_id,DAY)
                S.advance(db,S.load_config(db,rotation.attraction_id),row,S.day_state(row),435)
    with rotation.factory() as db:
        assert 'dailyOpening' not in S.day_state(S.day_row(db,rotation.attraction_id,DAY))


def test_legacy_opening_falls_back_to_saved_plan_without_rewriting_history(rotation):
    live(rotation)
    with rotation.factory() as db, S.transaction(db):
        row=S.day_row(db,rotation.attraction_id,DAY);state=S.day_state(row)
        original=state['initialDraft']['lines'][0]['posts'][0]['name']
        state['lines'][0]['posts'][0]['name']='后来的现场岗位'
        S.save_day(db,row,state)
        S.set_sim_clock(S.load_config(db,rotation.attraction_id),FUTURE,240,paused=True)
    first=read(rotation,DAY);second=read(rotation,DAY)
    assert first['opening_source']=='initial_draft' and first['frozen'] and not first['can_edit']
    assert first['day']['lines'][0]['posts'][0]['name']==original
    assert first['revision']==second['revision'] and first['day']==second['day']


def test_opening_preview_hides_unused_spares_without_changing_timed_replay(rotation):
    live(rotation)
    set_clock(rotation, DAY, 435)
    read(rotation, DAY)
    aid = rotation.attraction_id
    with rotation.factory() as db, S.transaction(db):
        row = S.day_row(db, aid, DAY)
        state = S.day_state(row)
        opening = state['dailyOpening']['state']
        posts = opening['lines'][0]['posts']
        posts.extend([
            {'name': '备用', 'key': 'scheduled', 'openAt': '10:00'},
            {'name': '备用', 'key': 'unused', 'draftClosed': True},
        ])
        S.save_day(db, row, state, notify=False)
        D.capture_snapshot(db, aid, opening, {}, 435)
        saved = row.state_json
    with rotation.factory() as db:
        opening = D.day_payload(db, aid, DAY)
        assert opening['opening_source'] == 'opening'
        assert opening['day']['lines'][0]['posts'][-1]['key'] == 'scheduled'
        assert D.day_payload(db, aid, DAY, '07:15')['day']['lines'][0]['posts'][-1]['key'] == 'unused'
        assert S.day_row(db, aid, DAY).state_json == saved


def test_late_publish_labels_actual_capture_instead_of_claiming_earlier_snapshot(rotation):
    draft(rotation)
    set_clock(rotation,DAY,600)
    with rotation.factory() as db:
        S.do_draft_action(db,rotation.attraction_id,'test',{'action':'publish','date':DAY})
    result=read(rotation,DAY)
    assert result['frozen'] and not result['can_edit']
    assert result['opening_source']=='late_publish' and result['as_of']==600


def test_replaced_roster_can_be_regenerated_and_manually_published_after_first_shift(rotation):
    day = '2026-11-17'
    aid = rotation.attraction_id
    set_clock(rotation, '2026-11-16', 21 * 60)
    with rotation.factory() as db:
        def upload(pid):
            parsed = {'people': {pid: {'name': f'测试员工{pid}'}},
                      'days': {day: {pid: '05:00-15:30'}}, 'hours': {}}
            return S.save_roster(db, aid, parsed, scope='week', file_name='同名班表.xlsx',
                                 uploader_id=None, uploader_name='测试').id

        first_upload = upload('101')
        D.edit(db, aid, 'test', day, {'action': 'draft_generate', 'revision': 0})
        original = D.day_payload(db, aid, day)
        assert original['draft']['rosterUploadId'] == first_upload
        assert original['draft']['dailyAutoStart']
        new_upload = upload('102')

    now = 7 * 60 + 11 + 2 / 60
    set_clock(rotation, day, now)
    with rotation.factory() as db:
        for payload in (S.board_payload, S.screen_payload):
            assert payload(db, aid)['day'] is None
        assert S.board_payload(db, aid)['roster_changed']
        stale = D.day_payload(db, aid, day)
        assert stale['roster_changed'] and stale['can_edit'] and stale['can_generate']
        assert not stale['can_publish'] and not stale['frozen']
        assert stale['first_start'] == 300
        assert set(stale['draft']['persons']) == {'101'}
        assert not stale['times']
        with pytest.raises(S.ActionError, match='旧预排已过期'):
            D.edit(db, aid, 'test', day, {'action': 'publish', 'revision': stale['revision']})
        with pytest.raises(S.ActionError, match='旧预排已过期'):
            S.do_draft_action(db, aid, 'test', {'action': 'publish', 'date': day})
        D.edit(db, aid, 'test', day, {'action': 'draft_generate', 'revision': stale['revision']})

    with rotation.factory() as db:
        current = D.day_payload(db, aid, day)
        assert current['can_edit'] and current['can_publish'] and not current['roster_changed']
        assert current['draft']['rosterUploadId'] == new_upload
        assert set(current['draft']['persons']) == {'102'}
        assert not current['draft']['dailyAutoStart']
        assert S.board_payload(db, aid)['day'] is None
        D.edit(db, aid, 'test', day, {'action': 'publish', 'revision': current['revision']})
        active = S.board_payload(db, aid)['day']
        assert active['status'] == 'live'
        assert {p['pid'] for p in active['persons']} == {'102'}
        published = D.day_payload(db, aid, day)
        assert published['frozen'] and not published['can_edit']
        assert published['opening_source'] == 'late_publish'
        assert published['as_of'] == pytest.approx(now)


@pytest.mark.parametrize('status', ['draft', 'live', 'ended'])
def test_old_placeholders_are_trimmed_only_from_active_plans(rotation, status):
    prepare(rotation)
    with rotation.factory() as db, S.transaction(db):
        row = S.day_row(db, rotation.attraction_id, FUTURE)
        state = S.day_state(row)
        state['status'] = status
        trailing = {'name': '备用', 'key': 'unused-legacy', 'draftClosed': True}
        scheduled = {'name': '备用', 'key': 'scheduled-legacy', 'openAt': '10:00'}
        state['lines'][0]['posts'].extend([scheduled, trailing])
        before_plan = deepcopy(state['plan'])
        S.save_day(db, row, state, notify=False)
        version = row.version
    with rotation.factory() as db:
        row = S.day_row(db, rotation.attraction_id, FUTURE)
        normalized = S.day_state(row)
        posts = normalized['lines'][0]['posts']
        assert posts[-1]['key'] == ('unused-legacy' if status == 'ended' else 'scheduled-legacy')
        assert normalized['plan'] == before_plan and row.version == version
        assert 'unused-legacy' in row.state_json


def test_short_lines_stay_short_through_generation_and_publication(rotation):
    with rotation.factory() as db:
        S.do_draft_action(db, rotation.attraction_id, 'test', {'action': 'draft_generate', 'date': DAY})
        before = S.day_state(S.day_row(db, rotation.attraction_id, DAY))['lines']
        S.do_draft_action(db, rotation.attraction_id, 'test', {'action': 'publish', 'date': DAY})
        after = S.day_state(S.day_row(db, rotation.attraction_id, DAY))['lines']
    assert [len(line['posts']) for line in after] == [len(line['posts']) for line in before]


def test_saved_draft_changes_identify_the_operator_and_affected_posts(formal_rotation):
    from app.rotation import records
    from app.rotation.access import RotationActor

    fixture = formal_rotation
    aid = fixture.attraction_id
    actor = RotationActor('supervisor', '预排主管', member_employee_no='9000123', formal=True)
    with fixture.factory() as db:
        def submit(action, **changes):
            row = S.day_row(db, aid, DAY)
            D.edit(db, aid, actor, DAY, {'revision': row.version if row else 0, 'action': action, **changes})

        submit('draft_generate')
        submit('draft_set', kind='crew', key='A#0', pid='1')
        submit('draft_set', kind='crew', key='B#0', pid='2')
        submit('draft_swap_people', source='A#0', target='B#0')
        submit('draft_close', close='22:30')
        submit('draft_role', pid='5', role='excluded')
        submit('draft_list', kind='lost', pids=['3','4'])
        with pytest.raises(S.ActionError):
            submit('draft_close', close='99:99')
        submit('draft_discard')
        page = records.event_page(db, aid, DAY, 'account', '', '', None, 30)['items']
        edits = [item for item in page if item['actor_no'] == '9000123']
        by_type = {item['type']:item for item in edits}
        swap = by_type['draft_swap_people']
        assert swap['minute'] == 240 and swap['detail']['involved_people'] == ['1','2']
        assert swap['detail']['source_label'] == 'A · 入口' and swap['detail']['target_label'] == 'B · 入口'
        assert by_type['draft_role']['employee_no'] == '5'
        assert by_type['draft_list']['detail']['after'] == ['3','4']
        assert by_type['draft_set']['post'] == '入口' and by_type['draft_discard']['actor'] == '预排主管'
        assert [r['detail']['after'] for r in edits if r['type'] == 'draft_close'] == ['22:30']


def test_opening_conflict_all_placement_routes(rotation):
    prepare(rotation)
    edit(rotation, action='draft_post_create', line='A', i=0, name='晚开', time='09:30')
    before = read(rotation)
    state = before['draft']
    pid = state['plan']['crew']['A#1']
    move = dict(action='draft_swap_people', source='A#1', target='A#0')
    waiting = next(no for no in state['persons'] if no not in state['plan']['crew'].values())
    for body in (move, dict(move, source='person:'+waiting),
                 dict(action='draft_set', kind='crew', key='A#0', pid=waiting),
                 dict(action='draft_batch', changes=[dict(action='draft_post_create', line='B', i=0, name='临时'), move])):
        with pytest.raises(S.ActionError, match='加岗时间不能晚于'):
            edit(rotation, **body)
        assert read(rotation)['revision'] == before['revision']
    board = S.E.Engine(deepcopy(state), dict(S.E.DEFAULT_SETTINGS), Hooks({}))
    forecast.initialize(board)
    board.publish(419, 'board')
    with pytest.raises(S.ActionError, match='加岗时间不能晚于'):
        board.act_plan_place(pid, 'A', 0, 419, 'board')
    edit(rotation, action='draft_person', pid=pid, operation='shift', start='09:30', end='17:30')
    edit(rotation, **move)
    with pytest.raises(S.ActionError, match='加岗时间不能晚于'):
        edit(rotation, action='draft_person', pid=pid, operation='shift', start='09:29', end='17:30')


def test_daily_status_transitions_and_reason(rotation):
    prepare(rotation)
    def change(op, **kw):
        edit(rotation, action='draft_person', pid='1', operation=op, **kw)
    with pytest.raises(S.ActionError, match='回圈'):
        change('back')
    with pytest.raises(S.ActionError, match='500'):
        change('away', reason='长'*501)
    change('away', reason=' 会议 ')
    state = read(rotation)['draft']
    assert state['persons']['1']['initialAway']['manual']['reason'] == '会议'
    board = S.E.Engine(deepcopy(state), dict(S.E.DEFAULT_SETTINGS), Hooks({}))
    forecast.initialize(board)
    board.publish(419, 'board')
    board.tick(435)
    assert board.P['1']['away']['manual']['reason'] == '会议'
    assert 'initialAway' not in board.P['1']
    with pytest.raises(S.ActionError, match='回圈'):
        change('away')
    change('sick')
    for op in ('away', 'sick'):
        with pytest.raises(S.ActionError, match='回圈'):
            change(op)
    change('back')
    p = read(rotation)['draft']['persons']['1']
    assert p['initialPool'] == 'rest' and 'initialAway' not in p


def test_plan_seconds_and_pool_changes(rotation):
    prepare(rotation)
    edit(rotation, action='draft_post_create', line='A', i=2, name='临时', time='07:10:30')
    edit(rotation, action='draft_post', post='A#2', change='close', time='10:00:30')
    edit(rotation, action='draft_post', post='A#2', change='open', time='07:12:45')
    state = read(rotation)['draft']
    post = state['lines'][0]['posts'][2]
    assert (post['openAt'], post['closeAt']) == ('07:12:45', '10:00:30')
    pid = state['plan']['crew']['A#0']
    for pool in ('rest', 'meal', 'pending', 'away', 'other'):
        edit(rotation, action='draft_person', operation='pool', pid=pid, pool=pool)
        state = read(rotation)['draft']
        assert state['persons'][pid].get('initialPool') == (None if pool == 'other' else pool)
        assert pid not in state['plan']['crew'].values()
    with pytest.raises(S.ActionError):
        edit(rotation, action='draft_post', post='A#2', change='open', time='07:12', day_offset=3)


def test_daily_standby_scheduling_and_next_day(rotation):
    prepare(rotation)
    edit(rotation, action='draft_line', line='A', active=False)
    edit(rotation, action='draft_post', post='A#0', change='open', time='07:14:30')
    state = read(rotation)['draft']
    assert state['lines'][0]['standby'] and state['lines'][0]['posts'][0]['openAt'] == '07:14:30'
    edit(rotation, action='draft_post', post='A#1', change='open')
    assert not read(rotation)['draft']['lines'][0]['standby']
    edit(rotation, action='draft_person', operation='shift', pid='1', start='16:30', end='01:30')
    edit(rotation, action='draft_post', post='A#0', change='close', time='00:30:20', day_offset=1)
    assert read(rotation)['draft']['lines'][0]['posts'][0]['closeAt'] == '24:30:20'
    edit(rotation, action='draft_person', operation='pool', pool='meal', pid='1')
    with pytest.raises(S.ActionError, match='用餐工时'):
        edit(rotation, action='draft_person', operation='shift', pid='1', start='16:30', end='18:30')


def test_daily_standby_transfer_unassigns_and_keeps_times(rotation):
    prepare(rotation)
    state = read(rotation)['draft']
    post = state['lines'][0]['posts'][0]
    pid = state['plan']['crew']['A#0']
    edit(rotation, action='draft_rename_post', post='A#0', expected_name=post['name'], name='单独调动')
    edit(rotation, action='draft_post', post='A#0', change='close', time='10:00')
    edit(rotation, action='draft_line', line='B', active=False)
    edit(rotation, action='draft_post_transfer', line='A', post_key=post['key'], target_line='B', target_i=0)
    data = read(rotation)
    moved = data['draft']['lines'][1]['posts'][0]
    assert moved['key'] == post['key'] and moved['closeAt'] == '10:00'
    assert pid not in data['draft']['plan']['crew'].values()
    assert data['day']['lines'][1]['posts'][0]['occ'] is None
    edit(rotation, action='draft_post_delete', post='B#0')
    assert post['key'] not in [p['key'] for p in read(rotation)['draft']['lines'][1]['posts']]


def test_daily_close_conflict_for_time_assignment_and_shift(rotation):
    prepare(rotation)
    before = read(rotation)
    pid = before['draft']['plan']['crew']['A#0']
    for time in ('07:05', '07:15'):
        with pytest.raises(S.ActionError, match='撤岗时间须晚于预排'):
            edit(rotation, action='draft_post', post='A#0', change='close', time=time)
    assert read(rotation)['revision'] == before['revision']
    edit(rotation, action='draft_post', post='A#0', change='close', time='07:15:01')
    with pytest.raises(S.ActionError, match='撤岗时间须晚于预排'):
        edit(rotation, action='draft_person', operation='shift', pid=pid, start='07:16', end='16:15')
    edit(rotation, action='draft_set', key='A#0', kind='crew', pid='')
    edit(rotation, action='draft_post', post='A#0', change='close', time='07:05')
    for body in (dict(action='draft_set', key='A#0', kind='crew', pid=pid),
                 dict(action='draft_swap_people', source='person:'+pid, target='A#0')):
        with pytest.raises(S.ActionError, match='撤岗时间须晚于预排'):
            edit(rotation, **body)


def test_seven_slot_shift_round_trip_preserves_worker(rotation):
    prepare(rotation)
    with rotation.factory() as db, S.transaction(db):
        row = S.day_row(db, rotation.attraction_id, FUTURE)
        state = S.day_state(row)
        pid = state['plan']['crew'].pop('A#0')
        state['persons'][pid]['start'] = 420
        state['lines'][0]['posts'][0]['seven'] = 1
        state['plan']['seven']['A#0'] = pid
        S.save_day(db, row, state)
    for start, group in [('07:15', 'crew'), ('07:00', 'seven')]:
        edit(rotation, action='draft_person', operation='shift', pid=pid, start=start, end='16:15')
        state = read(rotation)['draft']
        D.validate_plan(state)
        assert state['plan'][group]['A#0'] == pid


def test_scheduled_post_blank_withdrawal_requires_explicit_cancellation(rotation):
    prepare(rotation)
    edit(rotation, action='draft_post_create', line='A', i=2, name='预约新增', time='07:10')
    edit(rotation, action='draft_swap_people', source='A#0', target='A#2')
    before = read(rotation)['draft']
    assert before['plan']['crew']['A#2']
    with pytest.raises(S.ActionError, match='请选择撤岗时间'):
        edit(rotation, action='draft_post', post='A#2', change='close', time='')
    assert read(rotation)['draft'] == before
    edit(rotation, action='draft_post', post='A#2', change='close', time='', cancel_opening=True)
    after = read(rotation)['draft']
    assert 'A#2' not in after['plan']['crew']
    assert not after['lines'][0]['posts'][2]['openAt']


def test_draft_transfer_preview_is_read_only_and_rejects_stale_revision(rotation):
    prepare(rotation)
    before = read(rotation)
    post = before['draft']['lines'][0]['posts'][0]
    body = dict(line='A', post_key=post['key'], target_line='B', target_i=1, revision=before['revision'])
    with rotation.factory() as db, pytest.raises(S.ActionError, match='同名'):
        D.draft_transfer_preview(db, rotation.attraction_id, FUTURE, body)
    edit(rotation, action='draft_rename_post', post='A#0', name='独立入口', expected_name=post['name'])
    before = read(rotation)
    body['revision'] = before['revision']
    with rotation.factory() as db:
        result = D.draft_transfer_preview(db, rotation.attraction_id, FUTURE, body)
    assert result['effect']['workerOutcome'] == 'reserved' and result['selectedIndex'] == 1
    assert read(rotation)['draft'] == before['draft']
    edit(rotation, action='draft_post_transfer', **body)
    after = read(rotation)
    assert after['draft']['lines'][1]['posts'][1]['key'] == post['key']
    with rotation.factory() as db, pytest.raises(S.ConfirmationConflict):
        D.draft_transfer_preview(db, rotation.attraction_id, FUTURE, body)
    assert read(rotation)['revision'] == after['revision']
