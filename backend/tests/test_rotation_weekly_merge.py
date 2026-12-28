"""Weekly field edits, preserved daily decisions and overnight publication in isolated SQLite."""
from types import SimpleNamespace

import pytest

from app.rotation import daily, service as S, weekly
from app.rotation.access import RotationActor
from test_rotation_initial_posts import PREVIOUS, TODAY, roster, seed, seed_overnight, set_clock
from test_rotation_transaction_boundaries import formal_rotation, rotation


@pytest.fixture
def schedule(formal_rotation):
    aid = formal_rotation.attraction_id
    actor = RotationActor('supervisor', '主管', formal=True, member_employee_no='001')
    user = SimpleNamespace(id=8, name='主管', employee=SimpleNamespace(employee_no='001'))
    with formal_rotation.factory() as db:
        seed(db, aid, [TODAY])
        shifts = roster([TODAY], 0)
        shifts['days'][TODAY] = {str(i): '07:15-16:00' for i in range(34)}
        shifts['days'][PREVIOUS] = {'30': '20:00-01:00'}
        uid = S.save_roster(db, aid, shifts, scope='week', file_name='跨夜.xlsx',
                            uploader_id=None, uploader_name='主管').id

        def edit(day, action, **params):
            row = S.day_row(db, aid, day)
            daily.edit(db, aid, actor, day, dict(action=action, revision=row.version if row else 0, **params))

        def save(day, changes=None, restore=None):
            week = weekly.read(db, aid, PREVIOUS)
            args = dict(upload=uid, revision=week['revision'])
            token = weekly.action(db, aid, PREVIOUS, dict(args, action='lock'), user, actor)['token']
            edits = [dict(day=day, pid=pid, cell={**week['people'][pid]['cells'][day], **fields})
                     for pid, fields in (changes or {}).items()]
            return weekly.action(db, aid, PREVIOUS, dict(args, action='save', token=token,
                                 changes=edits, restore=restore), user, actor)

        def state(day):
            return S.day_state(S.day_row(db, aid, day))

        def tick(day, minute):
            set_clock(db, aid, day, minute)
            S.tick_attraction(aid, formal=True)
            db.expire_all()

        edit(TODAY, 'draft_generate')
        edit(TODAY, 'draft_swap_people', source='A1#0', target='B1#0')
        yield SimpleNamespace(db=db, aid=aid, edit=edit, save=save, state=state, tick=tick)


@pytest.mark.parametrize('live', [False, True])
def test_weekly_absence_preserves_extended_end_and_next_plan(schedule, live):
    s = schedule
    original = s.state(TODAY)
    s.edit(PREVIOUS, 'draft_generate')
    s.edit(PREVIOUS, 'draft_person', operation='shift', pid='30', start='20:00', end='03:10')
    if live:
        s.tick(PREVIOUS, 300)
    s.save(PREVIOUS, {'30': {'mark': '出圈', 'from': '21:00', 'until': '21:30', 'reason': '培训'}})
    person = s.state(PREVIOUS)['persons']['30']
    assert person['end'] == 1630 and person['absences'] == [{'start': 1260, 'end': 1290, 'label': '培训'}]
    s.save(PREVIOUS, {'30': {'from': '00:20', 'until': ''}})
    person = s.state(PREVIOUS)['persons']['30']
    assert person['absences'] == [{'start': 1460, 'end': 1630, 'label': '培训'}]
    s.save(PREVIOUS, restore=2)
    assert s.state(PREVIOUS)['persons']['30']['end'] == 1630
    s.tick(PREVIOUS, 1200)
    for minute in (60, 190 - 1/60):
        s.tick(TODAY, minute)
        for reader in (S.board_payload, S.screen_payload):
            assert reader(s.db, s.aid, committed_only=True)['day']['date'] == PREVIOUS
        assert s.state(TODAY) == original
    s.tick(TODAY, 190)
    assert s.state(TODAY)['initialDraft'] == original
    events = s.db.query(S.tables_for(s.db).RotationEvent).filter_by(work_date=TODAY, event_type='publish')
    assert events.one().minute == 190


@pytest.mark.parametrize('offset', [0, 1])
def test_weekly_shift_changes_only_written_endpoint_even_on_restore(schedule, offset):
    s = schedule
    s.edit(PREVIOUS, 'draft_generate')
    s.edit(PREVIOUS, 'draft_person', operation='shift', pid='30', start_day_offset=offset,
           start='19:15', end='03:10')

    def check(start, end):
        p = s.state(PREVIOUS)['persons']['30']
        assert (p['start'], p['end']) == (offset * 1440 + start, offset * 1440 + end)

    s.save(PREVIOUS, {'30': {'shift': '21:00-01:00'}})
    check(1260, 1630)
    s.save(PREVIOUS, restore=1)
    check(1200, 1630)
    s.edit(PREVIOUS, 'draft_person', operation='shift', pid='30', start_day_offset=offset,
           start='19:15', end='03:10')
    s.save(PREVIOUS, {'30': {'shift': '20:00-03:30'}})
    check(1155, 1650)


@pytest.mark.parametrize('live', [False, True])
@pytest.mark.parametrize('role', ['excluded', 'op'])
@pytest.mark.parametrize('legacy', [False, True])
def test_weekly_shift_does_not_use_manual_noncrew_to_fill_sick_leave(schedule, live, role, legacy):
    s = schedule
    crew = s.state(TODAY)['plan']['crew']
    a, b = crew['A1#0'], crew['B1#0']
    s.edit(TODAY, 'draft_role', pid=a, role=role)
    if legacy:
        with S.transaction(s.db):
            before = s.state(TODAY)
            before.pop('manualRoles')
            S.save_day(s.db, S.day_row(s.db, s.aid, TODAY), before)
    if live:
        s.tick(TODAY, 65)
    s.save(TODAY, {a: {'shift': '07:15-17:00'}, b: {'mark': '病假'}})
    s.tick(TODAY, 90)
    state = s.state(TODAY)
    assert state['persons'][a]['role'] == role and state['persons'][a]['end'] == 1020
    assert state['plan']['crew'] == {k:v for k,v in crew.items() if v not in (a,b)}
    for reader in (S.board_payload, S.screen_payload):
        view = reader(s.db, s.aid, committed_only=True)
        assert not view['day']['lines'][2]['posts'][0]['occ']
    s.save(TODAY, restore=1)
    assert s.state(TODAY)['persons'][a]['role'] == role
    assert s.state(TODAY)['plan']['crew']['B1#0'] == b


@pytest.mark.parametrize('new_end,expected', [('01:00',190), ('03:40',220)])
def test_reupload_uses_later_end_without_writing_stale_draft(formal_rotation, new_end, expected):
    aid = formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        tomorrow = seed_overnight(db, aid, '01:00', start=False)
        daily.edit(db, aid, '主管', PREVIOUS, dict(action='draft_generate', revision=0))
        daily.edit(db, aid, '主管', PREVIOUS, dict(action='draft_person', operation='shift', pid='night',
                   start='20:00', end='03:10', revision=S.day_row(db, aid, PREVIOUS).version))
        original = S.day_row(db, aid, PREVIOUS).state_json
        night = {'people': {'night': {'name':'晚班'}}, 'days': {PREVIOUS: {'night':'20:00-' + new_end}}}
        S.save_roster(db, aid, night, scope='day', file_name='重传.xlsx', uploader_id=None, uploader_name='主管')
        for minute in (60, expected - 1/60):
            set_clock(db, aid, TODAY, minute)
            S.tick_attraction(aid, formal=True)
            view = daily.day_payload(db, aid, TODAY)
            assert view['draft'] == tomorrow and not view['can_publish']
            with pytest.raises(S.ActionError, match='跨夜运营'):
                daily.edit(db, aid, '主管', TODAY, dict(action='publish', revision=view['revision']))
        set_clock(db, aid, TODAY, expected)
        S.tick_attraction(aid, formal=True)
        assert S.day_state(S.day_row(db, aid, TODAY))['initialDraft'] == tomorrow
        assert S.day_row(db, aid, PREVIOUS).state_json == original
        events = db.query(S.tables_for(db).RotationEvent).filter_by(work_date=TODAY, event_type='publish')
        assert events.one().minute == expected


def test_auto_op_follows_new_start_but_explicit_role_survives(schedule):
    s = schedule
    pid = '30'
    s.edit(PREVIOUS, 'draft_generate')
    s.edit(PREVIOUS, 'draft_person', operation='shift', pid=pid, start='05:00', end='14:00')
    assert s.state(PREVIOUS)['persons'][pid]['role'] == 'op'
    s.save(PREVIOUS, {pid: {'shift':'08:00-17:00'}})
    assert s.state(PREVIOUS)['persons'][pid]['role'] == 'rotation'
    s.edit(PREVIOUS, 'draft_role', pid=pid, role='rotation')
    s.save(PREVIOUS, {pid: {'shift':'05:15-14:00'}})
    assert s.state(PREVIOUS)['persons'][pid]['role'] == 'rotation'


@pytest.mark.parametrize('initial,role,start,expected', [
    ('07:15', 'rotation', '05:00', 'op'),
    ('05:00', 'op', '07:15', 'rotation'),
])
def test_weekly_end_edit_keeps_latest_daily_shift_role(schedule, initial, role, start, expected):
    s = schedule
    pid = '30'
    s.save(PREVIOUS, {pid: {'shift': initial + '-16:00'}})
    s.edit(PREVIOUS, 'draft_role', pid=pid, role=role)
    s.edit(PREVIOUS, 'draft_person', operation='shift', pid=pid, start=start, end='14:00')
    assert s.state(PREVIOUS)['persons'][pid]['role'] == expected
    s.save(PREVIOUS, {pid: {'shift': initial + '-17:00'}})
    p = s.state(PREVIOUS)['persons'][pid]
    assert (p['role'], p['end']) == (expected, 1020)


def test_weekly_end_only_preserves_checkin_for_same_start(schedule):
    s = schedule
    s.tick(TODAY, 65)
    pid = '30'
    with S.transaction(s.db):
        state = s.state(TODAY)
        state['persons'][pid]['batchCheckedInFor'] = 435
        S.save_day(s.db, S.day_row(s.db, s.aid, TODAY), state)
    s.save(TODAY, {pid: {'shift': '07:15-17:00'}})
    assert s.state(TODAY)['persons'][pid]['batchCheckedInFor'] == 435
    s.save(TODAY, {pid: {'shift': '07:30-17:00'}})
    assert 'batchCheckedInFor' not in s.state(TODAY)['persons'][pid]


def test_early_excluded_employee_not_reactivated_by_sick_leave(schedule):
    s = schedule
    pid = '30'
    s.save(PREVIOUS, {pid: {'shift':'05:00-13:00'}})
    s.edit(PREVIOUS, 'draft_role', pid=pid, role='excluded')
    s.tick(PREVIOUS, 320)
    s.save(PREVIOUS, {pid: {'mark':'病假'}})
    person = s.state(PREVIOUS)['persons'][pid]
    assert person['weeklyMark'] == '病假'
    assert person['role'] == person['state'] == 'excluded'


def test_weekly_end_change_keeps_manual_return_and_explicit_placement(schedule):
    s = schedule
    pid = s.state(TODAY)['plan']['crew']['A1#0']
    s.save(TODAY, {pid: {'mark':'出圈', 'reason':'培训'}})
    assert s.state(TODAY)['persons'][pid]['initialPool'] == 'away'
    s.edit(TODAY, 'draft_person', operation='back', pid=pid)
    s.save(TODAY, {pid: {'shift':'07:15-16:30'}})
    assert s.state(TODAY)['persons'][pid]['initialPool'] == 'rest'
    s.edit(TODAY, 'draft_set', kind='crew', key='A1#0', pid=pid)
    s.save(TODAY, {pid: {'shift':'07:15-17:00'}})
    state = s.state(TODAY)
    assert state['persons'][pid]['end'] == 1020
    assert state['plan']['crew']['A1#0'] == pid and 'initialPool' not in state['persons'][pid]


@pytest.mark.parametrize('live', [False, True])
@pytest.mark.parametrize('scenario', ['unrelated', 'replacement', 'other'])
def test_weekly_sync_respects_manual_push7_gaps_and_unassigned_people(formal_rotation, live, scenario):
    aid = formal_rotation.attraction_id
    actor = RotationActor('supervisor', '主管', formal=True, member_employee_no='001')
    user = SimpleNamespace(id=8, name='主管', employee=SimpleNamespace(employee_no='001'))
    with formal_rotation.factory() as db:
        seed(db, aid, [PREVIOUS, TODAY])
        daily.edit(db, aid, actor, TODAY, dict(action='draft_generate', revision=0))
        row = S.day_row(db, aid, TODAY)
        state = S.day_state(row)
        pids = list(state['plan']['push7'])
        available = pids[0]
        pids[0] = ''
        daily.edit(db, aid, actor, TODAY, dict(action='draft_list', kind='push7', revision=row.version,
                   pids=pids, targets=list(daily.push7_target_slots(state).values())))
        if scenario != 'unrelated':
            plan = state['plan']
            bench = set(state['persons']) - set(plan['seven'].values()) - set(plan['crew'].values()) - set(pids)
            if scenario == 'replacement':
                bench.remove(available)
            for pid in bench:
                daily.edit(db, aid, actor, TODAY, dict(action='draft_person', operation='pool', pool='other',
                           pid=pid, revision=S.day_row(db, aid, TODAY).version))
        if live:
            set_clock(db, aid, TODAY, 65)
            S.tick_attraction(aid, formal=True)
            db.expire_all()
        before = S.day_state(S.day_row(db, aid, TODAY))['plan']
        args = dict(upload=state['rosterUploadId'], revision=1)
        token = weekly.action(db, aid, PREVIOUS, dict(args, action='lock'), user, actor)['token']
        expected = dict(before['push7Targets'])
        if scenario == 'unrelated':
            edit = dict(day=TODAY, pid=before['crew']['C1#0'], cell={**weekly.EMPTY, 'shift':'07:15-17:00'})
        else:
            sick = pids[1]
            target = expected.pop(sick)
            if scenario == 'replacement':
                expected[available] = target
            edit = dict(day=TODAY, pid=sick, cell={**weekly.EMPTY, 'shift':'07:15-16:00', 'mark':'病假'})
        weekly.action(db, aid, PREVIOUS, dict(args, action='save', token=token, changes=[edit]), user, actor)
        after = S.day_state(S.day_row(db, aid, TODAY))['plan']
        assert after['push7Targets'] == expected and after['push7'] == list(expected)
