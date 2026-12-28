"""Initial post templates are selected by work date, never by the upload or server date."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from app.rotation import daily, engine as E, service as S, weekly, weekly_plan
from app.rotation.access import RotationActor
from test_rotation_transaction_boundaries import formal_rotation, rotation


EXPECTED = {
    'A1': ['塔台', '上客1', '上协1', '下协'],
    'A2': ['饮水童车', '小C', '核销', '身高墙', '分组1'],
    'B1': ['塔台协助', '上客2', '上协2', '分组2', '快迎2'],
    'B2': ['迎宾童车', '迎宾', '豹协', '汇合', '快速汇合'],
    'C1': ['上客3', '上协3', '预演', '预演协助', '单人队末'],
    'C2': ['快迎1', '单人迎宾', '分组3', '上客4', '上协4'],
    'D1': ['铁A', '迎宾协助', '下客1', '下客2'],
    'D2': ['河马池', '铁马B', '铁马出口', '商店大出口'],
}


def roster(days, early=4):
    people = {str(i): {'name': f'测试{i}'} for i in range(42)}
    shifts = {pid: '07:00-15:30' if int(pid) < early else '07:15-16:00' for pid in people}
    return {'people': people, 'days': {day: shifts.copy() for day in days}, 'hours': {}}


def names(lines):
    return {line['id']: [p['name'] for p in line['posts']] for line in lines if line['id'] != 'E'}


def check_opening(lines):
    assert names(lines) == EXPECTED
    actual = [post for line in lines if line['id'] != 'E' for post in line['posts']]
    assert len(actual) == 37
    assert sum(bool(p['open']) for p in actual) == 34
    assert {p['name']: p.get('openAt') for p in actual if not p['open']} == {
        '快迎2': '08:30', '快速汇合': '08:30', '单人迎宾': '08:15'}


@pytest.mark.parametrize('day', ['2026-12-29', '2026-12-30', '2027-01-02'])
@pytest.mark.parametrize('early', [3, 4, 5])
def test_initial_post_template_and_early_priority(day, early):
    lines = deepcopy(E.DEFAULT_LINES)
    lines[0]['walk'] = 7
    lines[-1]['posts'][0]['name'] = '自定义待命岗'
    original = deepcopy(lines)
    draft = E.build_draft(day, roster([day], early), {'lines': lines}, E.DEFAULT_SETTINGS, {}, push7_history={})
    assert names(draft['lines']) == EXPECTED
    assert draft['lines'][0]['walk'] == 7
    assert draft['lines'][-1]['standby'] and draft['lines'][-1]['posts'][0]['name'] == '自定义待命岗'
    assert list(draft['plan']['seven']) == ['B2#1', 'C2#0', 'A2#1', 'D2#2'][:early]
    assert not any(a.startswith(E.SEVEN_CONFIGURATION_ALERT) for a in draft['draftAlerts'])
    assert len(draft['plan']['crew']) + len(draft['plan']['seven']) == 34
    assert not {'B1#4', 'B2#4', 'C2#1'} & draft['plan']['crew'].keys()
    assert lines == original


def test_only_old_standard_layout_is_replaced():
    lines = deepcopy(E.DEFAULT_LINES)
    lines[0]['posts'][0]['name'] = '独立模板'
    assert E.initial_lines_for_date(lines, '2026-12-29') == lines
    new = E.initial_lines_for_date(E.DEFAULT_LINES, '2026-12-29')
    assert E.initial_lines_for_date(new, '2026-12-30') == new


def seed(db, aid, days):
    with S.transaction(db):
        cfg = S.load_config(db, aid)
        S.set_sim_clock(cfg, '2026-12-27', 240, paused=True)
        S.update_config(cfg, deepcopy(E.DEFAULT_LINES), None, None)
    S.save_roster(db, aid, roster(days), scope='week', file_name='隔离班表.xlsx',
                  uploader_id=None, uploader_name='本地测试')


def test_future_daily_and_weekly_generation_preserve_history_and_manual_plan(formal_rotation):
    aid = formal_rotation.attraction_id
    before, start, later = '2026-12-28', '2026-12-29', '2026-12-30'
    with formal_rotation.factory() as db:
        seed(db, aid, [before, start, later])
        config = S.load_config(db, aid).lines_json
        for day in (before, start):
            daily.edit(db, aid, '测试', day, {'action': 'draft_generate', 'revision': 0})
        prior = S.day_row(db, aid, before).state_json
        assert names(daily.day_payload(db, aid, before)['day']['lines']) == names(E.DEFAULT_LINES)
        payload = daily.day_payload(db, aid, start)
        check_opening(payload['day']['lines'])
        daily.edit(db, aid, '测试', start, {'action': 'draft_rename_post', 'post': 'D1#0',
                                          'expected_name': '铁A', 'name': '现场调整', 'revision': payload['revision']})
        with pytest.raises(S.ConfirmationConflict):
            daily.edit(db, aid, '测试', start, {'action': 'draft_generate', 'revision': payload['revision']})
        with S.transaction(db):
            cfg = S.load_config(db, aid)
            weekly_plan.refresh(db, aid, later, [], cfg, None, '测试', minute=0)
            S.set_sim_clock(cfg, start, 60, paused=True)
        check_opening(daily.day_payload(db, aid, later)['day']['lines'])
        for read in (S.board_payload, S.screen_payload):
            assert names(read(db, aid)['day']['lines'])['D1'][0] == '现场调整'
        assert S.day_row(db, aid, before).state_json == prior
        assert S.load_config(db, aid).lines_json == config


def test_automatic_opening_and_screen_use_same_template(rotation):
    day, aid = '2026-12-29', rotation.attraction_id
    with rotation.factory() as db:
        seed(db, aid, [day])
        with S.transaction(db):
            S.set_sim_clock(S.load_config(db, aid), day, 60, paused=True)
        board = S.board_payload(db, aid)
        assert names(board['lines']) == EXPECTED
        check_opening(board['day']['lines'])
        check_opening(S.screen_payload(db, aid)['day']['lines'])
        assert all(p['state'] == 'notyet' for p in board['day']['persons'])
        assert all(post.get('since') is None for line in board['day']['lines'] for post in line['posts'])


def test_custom_times_follow_the_post_across_lines_and_renames():
    day = '2026-12-29'
    lines = deepcopy(E.DEFAULT_LINES)
    old = {p['name']: p for line in lines for p in line['posts']}
    old['塔台']['closeAt'] = '16:30'
    old['下客2'].update(openAt='09:00', closeAt='19:00')
    old['铁马A']['draftClosed'] = True
    old['大出口商店']['openAt'] = '09:15'
    old['铁马出口']['closeAt'] = '14:00'
    original = deepcopy(lines)
    draft = E.build_draft(day, roster([day]), {'lines': lines}, E.DEFAULT_SETTINGS, {}, push7_history={})
    posts = {p['name']: p for line in draft['lines'] for p in line['posts']}
    assert posts['塔台']['closeAt'] == '16:30'
    assert (posts['下客2']['openAt'], posts['下客2']['closeAt']) == ('09:00', '19:00')
    assert posts['铁A']['draftClosed'] and posts['铁A']['openAt'] is None
    assert posts['商店大出口']['openAt'] == '09:15'
    assert posts['铁马出口']['closeAt'] == '14:00' and posts['铁马出口']['seven'] == 4
    assert not {'D1#0', 'D1#3', 'D2#3'} & draft['plan']['crew'].keys()
    assert lines == original


@pytest.mark.parametrize('line,slot', [('D2', 3), ('D1', 0), ('D2', 1)])
def test_ordinary_rename_does_not_switch_to_six_early_slots(line, slot):
    day = '2026-12-29'
    lines = E.initial_lines_for_date(deepcopy(E.DEFAULT_LINES), day)
    people = roster([day], 5)
    people['days'][day] = {k: v for k, v in people['days'][day].items() if int(k) < 15}
    post = next(l for l in lines if l['id'] == line)['posts'][slot]
    post['name'] = '普通岗改名'
    draft = E.build_draft(day, people, {'lines': lines}, E.DEFAULT_SETTINGS, {}, push7_history={})
    assert list(draft['plan']['seven']) == ['B2#1', 'C2#0', 'A2#1', 'D2#2']
    assert all(draft['persons'][pid]['start'] != 420 for pid in draft['plan']['crew'].values())
    assert not any(a.startswith(E.SEVEN_CONFIGURATION_ALERT) for a in draft['draftAlerts'])


def old_draft(db, aid, day, *, edit=None, weekly=False, regenerate=False):
    # Create a real saved draft with the pre-change template. Restore the cut-off
    # before the first read, tick or edit that is being tested.
    with patch.object(E, 'POST_TEMPLATE_DATE', '2099-01-01'), patch.object(S, 'save_generated_draft', S.save_day):
        actor = RotationActor('supervisor', '测试', formal=True, member_employee_no='001')
        if weekly:
            with S.transaction(db):
                weekly_plan.refresh(db, aid, day, [], S.load_config(db, aid), None, '测试', minute=0)
        else:
            daily.edit(db, aid, actor, day, {'action': 'draft_generate', 'revision': 0})
        if regenerate:
            daily.edit(db, aid, actor, day, {'action': 'draft_generate', 'revision': S.day_row(db, aid, day).version})
        if edit:
            daily.edit(db, aid, actor, day, {**edit, 'revision': S.day_row(db, aid, day).version})
        row = S.day_row(db, aid, day)
        assert len(S.day_state(row)['lines'][0]['posts']) == 5
        return row.version, S.day_state(row)


@pytest.mark.parametrize('via', ['daily', 'automatic', 'weekly'])
def test_existing_unedited_draft_switches_only_once(formal_rotation, via):
    day, aid = '2026-12-29', formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        seed(db, aid, [day])
        revision, original = old_draft(db, aid, day, weekly=via == 'weekly')
        assert original['dailyAutoStart']
        if via == 'daily':
            with pytest.raises(S.ConfirmationConflict):
                daily.edit(db, aid, '测试', day, {'revision': revision, 'action': 'draft_close', 'close': '20:00'})
            first = daily.day_payload(db, aid, day)
            check_opening(first['day']['lines'])
            assert first['revision'] == revision + 1
            assert first['draft']['confirmationEpoch'] != original['confirmationEpoch']
            assert first['draft']['persons'] == original['persons']
            again = daily.day_payload(db, aid, day)
            assert again['draft'] == first['draft'] and again['revision'] == first['revision']
            with pytest.raises(S.ConfirmationConflict):
                daily.edit(db, aid, '测试', day, {'revision': revision, 'action': 'draft_close', 'close': '20:00'})
        if via == 'weekly':
            with S.transaction(db):
                weekly_plan.refresh(db, aid, day, [], S.load_config(db, aid), original['rosterUploadId'],
                                    '测试', minute=0)
            assert names(S.day_state(S.day_row(db, aid, day))['lines']) == EXPECTED
        with S.transaction(db):
            S.set_sim_clock(S.load_config(db, aid), day, 59, paused=True)
        assert S.board_payload(db, aid)['day'] is None
        with S.transaction(db):
            S.set_sim_clock(S.load_config(db, aid), day, 60, paused=True)
        for reader in (S.screen_payload, S.board_payload):
            check_opening(reader(db, aid)['day']['lines'])
        active = S.day_state(S.day_row(db, aid, day))
        assert names(active['initialDraft']['lines']) == EXPECTED
        assert active['initialDraft']['rosterUploadId'] == original['rosterUploadId']
        assert active['initialDraft']['openingOp'] == original['openingOp']
        assert list(active['plan']['seven']) == ['B2#1', 'C2#0', 'A2#1', 'D2#2']


@pytest.mark.parametrize('edit', [
    {'action': 'draft_swap_people', 'source': 'A1#0', 'target': 'B1#0'},
    {'action': 'draft_rename_post', 'post': 'D1#0', 'expected_name': '铁马C', 'name': '已调整'},
    {'action': 'draft_close', 'close': '20:00'},
    {'action': 'draft_post', 'post': 'A1#4', 'change': 'close', 'cancel_opening': True},
])
def test_edited_legacy_draft_is_preserved_through_automatic_start(formal_rotation, edit):
    day, aid = '2026-12-30', formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        seed(db, aid, [day])
        revision, original = old_draft(db, aid, day, edit=edit)
        before = S.day_row(db, aid, day).state_json
        assert daily.day_payload(db, aid, day)['revision'] == revision
        assert S.day_row(db, aid, day).state_json == before
        with S.transaction(db):
            S.set_sim_clock(S.load_config(db, aid), day, 60, paused=True)
        S.board_payload(db, aid)
        assert S.day_state(S.day_row(db, aid, day))['initialDraft'] == original


def test_history_and_superseded_roster_are_never_rewritten(formal_rotation):
    aid, history, day = formal_rotation.attraction_id, '2026-12-28', '2026-12-29'
    with formal_rotation.factory() as db:
        seed(db, aid, [history, day])
        for date in (history, day):
            old_draft(db, aid, date)
        before = {date: S.day_row(db, aid, date).state_json for date in (history, day)}
        daily.day_payload(db, aid, history)
        daily.day_payload(db, aid, day, at='07:00')
        S.save_roster(db, aid, roster([day]), scope='day', file_name='更新.xlsx', uploader_id=None, uploader_name='测试')
        with S.transaction(db):
            S.set_sim_clock(S.load_config(db, aid), day, 60, paused=True)
        assert daily.day_payload(db, aid, day)['roster_changed']
        assert S.board_payload(db, aid)['day'] is None
        for date in (history, day):
            assert S.day_row(db, aid, date).state_json == before[date]


def test_template_switch_rolls_back_then_manual_publish_uses_reviewed_plan(formal_rotation):
    day, aid = '2026-12-29', formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        seed(db, aid, [day])
        with S.transaction(db):
            S.set_sim_clock(S.load_config(db, aid), day, 60, paused=True)
        revision, original = old_draft(db, aid, day)
        assert not original['dailyAutoStart']
        version = formal_rotation.runtime.version
        with pytest.raises(S.ConfirmationConflict):
            S.do_draft_action(db, aid, '测试', {'action': 'publish', 'date': day})
        with patch.object(db, 'commit', side_effect=RuntimeError('commit failed')):
            with pytest.raises(RuntimeError, match='commit failed'):
                daily.day_payload(db, aid, day)
        row = S.day_row(db, aid, day)
        assert row.version == revision and formal_rotation.runtime.version == version
        assert S.day_state(row) == original == S.day_state(row, use_cache=False)
        assert S.board_payload(db, aid)['day'] is None
        reviewed = daily.day_payload(db, aid, day)
        check_opening(reviewed['day']['lines'])
        daily.edit(db, aid, '测试', day, {'action': 'publish', 'revision': reviewed['revision']})
        published = S.day_state(S.day_row(db, aid, day))
        assert published['status'] == 'live'
        assert published['initialDraft']['plan'] == reviewed['draft']['plan']


def test_renaming_an_ordinary_post_in_the_daily_editor_preserves_early_staff(formal_rotation):
    day, aid = '2026-12-29', formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        seed(db, aid, [day])
        S.save_roster(db, aid, roster([day], 5), scope='day', file_name='五名早班.xlsx',
                      uploader_id=None, uploader_name='测试')
        daily.edit(db, aid, '测试', day, {'action': 'draft_generate', 'revision': 0})
        before = daily.day_payload(db, aid, day)
        daily.edit(db, aid, '测试', day, {'action': 'draft_rename_post', 'post': 'D2#3',
                                          'expected_name': '商店大出口', 'name': '大出口',
                                          'revision': before['revision']})
        after = daily.day_payload(db, aid, day)['draft']
        assert after['plan'] == before['draft']['plan']
        assert not any(a.startswith(E.SEVEN_CONFIGURATION_ALERT) for a in after['draftAlerts'])


def set_clock(db, aid, day, minute):
    with S.transaction(db):
        S.set_sim_clock(S.load_config(db, aid), day, minute, paused=True)


@pytest.mark.parametrize('edit', [
    None,
    {'action': 'draft_swap_people', 'source': 'A1#0', 'target': 'B1#0'},
    {'action': 'draft_close', 'close': '19:30'},
    {'action': 'draft_post', 'post': 'A1#4', 'change': 'close', 'cancel_opening': True},
])
def test_unmarked_regeneration_checks_the_current_run_before_automatic_switch(formal_rotation, edit):
    day, aid = '2026-12-29', formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        seed(db, aid, [day])
        revision, before = old_draft(db, aid, day, regenerate=True, edit=edit)
        assert revision >= 4 and 'generatedRevision' not in before
        set_clock(db, aid, day, 60)
        actual = S.board_payload(db, aid)['day']
        saved = S.day_state(S.day_row(db, aid, day))['initialDraft']
        if edit:
            assert saved == before
        else:
            check_opening(actual['lines'])
            assert names(saved['lines']) == EXPECTED


@pytest.mark.parametrize('via', ['read', 'tick', 'weekly'])
def test_unlogged_old_edits_cannot_be_mistaken_for_a_clean_regeneration(formal_rotation, via):
    aid = formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        seed(db, aid, [TODAY])
        revision, original = old_draft(db, aid, TODAY, regenerate=True)
        assert original['plan']['crew']['A1#0']
        # 旧服务使用字符串操作人时没有单独的编辑事件。覆盖奇数、偶数两种额外版本。
        with patch.object(E, 'POST_TEMPLATE_DATE', '2099-01-01'):
            daily.edit(db, aid, '旧版', TODAY, {'action': 'draft_set', 'kind': 'crew',
                                               'key': 'A1#0', 'pid': None, 'revision': revision})
            if via != 'read':
                daily.edit(db, aid, '旧版', TODAY, {'action': 'draft_close', 'close': '19:30',
                                                   'revision': S.day_row(db, aid, TODAY).version})
        row = S.day_row(db, aid, TODAY)
        before = S.day_state(row)
        event = S.tables_for(db).RotationEvent
        assert db.query(event).filter_by(work_date=TODAY).order_by(event.id.desc()).first().event_type == 'draft_regenerate'
        assert not before['plan']['crew'].get('A1#0')
        if via == 'read':
            assert daily.day_payload(db, aid, TODAY)['draft'] == before
        if via == 'weekly':
            with S.transaction(db):
                weekly_plan.refresh(db, aid, TODAY, [], S.load_config(db, aid), before['rosterUploadId'], '周表', minute=0)
            assert S.day_state(S.day_row(db, aid, TODAY)) == before
        set_clock(db, aid, TODAY, 60)
        S.tick_attraction(aid, formal=True)
        assert S.day_state(S.day_row(db, aid, TODAY))['initialDraft'] == before


@pytest.mark.parametrize('edited', [False, True])
def test_new_generation_revision_does_not_depend_on_log_or_absolute_version(rotation, edited):
    day, aid = '2026-12-29', rotation.attraction_id
    with rotation.factory() as db:
        seed(db, aid, [day])
        with patch.object(E, 'POST_TEMPLATE_DATE', '2099-01-01'):
            for _ in range(3):
                row = S.day_row(db, aid, day)
                daily.edit(db, aid, '测试', day, {'action': 'draft_generate', 'revision': row.version if row else 0})
            if edited:
                daily.edit(db, aid, '测试', day, {'action': 'draft_close', 'close': '19:00',
                                                  'revision': S.day_row(db, aid, day).version})
        row = S.day_row(db, aid, day)
        original = S.day_state(row)
        assert (original['generatedRevision'] == row.version) == (not edited)
        current = daily.day_payload(db, aid, day)
        if edited:
            assert current['draft'] == original
        else:
            check_opening(current['day']['lines'])


@pytest.mark.parametrize('edited', [False, True])
def test_old_regeneration_distinguishes_imported_op_from_later_weekly_edit(formal_rotation, edited):
    aid = formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        seed(db, aid, [PREVIOUS, TODAY])
        people = roster([PREVIOUS, TODAY])
        people['days'][TODAY].update({'31': '05:00-14:00', '32': '05:15-14:00'})
        uid = S.save_roster(db, aid, people, scope='week', file_name='早班.xlsx',
                            uploader_id=None, uploader_name='测试').id
        _, generated = old_draft(db, aid, TODAY, regenerate=True)
        assert generated['openingCleared'] == []
        if edited:
            user = SimpleNamespace(id=8, name='主管', employee=SimpleNamespace(employee_no='001'))
            actor = RotationActor('supervisor', user.name, formal=True, member_employee_no='001')
            args = {'upload': uid, 'revision': 1}
            token = weekly.action(db, aid, PREVIOUS, {**args, 'action': 'lock'}, user, actor)['token']
            cell = {**weekly.EMPTY, 'shift': '05:00-14:00', 'opDuty': generated['openingOp']['32']}
            with patch.object(E, 'POST_TEMPLATE_DATE', '2099-01-01'):
                weekly.action(db, aid, PREVIOUS, {**args, 'action': 'save', 'token': token,
                              'changes': [{'day': TODAY, 'pid': '31', 'cell': cell}]}, user, actor)
        before = S.day_state(S.day_row(db, aid, TODAY))
        current = daily.day_payload(db, aid, TODAY)
        if edited:
            assert before['openingOp'] != generated['openingOp']
            assert current['draft'] == before
        else:
            check_opening(current['day']['lines'])
            assert current['draft']['openingOp'] == generated['openingOp']


@pytest.mark.parametrize('change', ['病假', '改班', '早班病假', '首班已开始', '补齐第四岗'])
def test_weekly_replacement_respects_four_morning_slots(formal_rotation, change):
    anchor, day, aid = '2026-12-28', '2026-12-29', formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        seed(db, aid, [anchor, day])
        people = roster([anchor, day], 3 if change == '补齐第四岗' else 5)
        if change == '首班已开始':
            people['people']['op'] = {'name': '晨班'}
            people['days'][day]['op'] = '05:00-14:00'
        uid = S.save_roster(db, aid, people, scope='week', file_name='五名早班.xlsx',
                            uploader_id=None, uploader_name='测试').id
        daily.edit(db, aid, '测试', day, {'action': 'draft_generate', 'revision': 0})
        if change == '首班已开始':
            set_clock(db, aid, day, 330)
            S.board_payload(db, aid)
        before = S.day_state(S.day_row(db, aid, day))
        if change == '首班已开始':
            assert before['status'] == 'live' and not daily.prestart(before, 330)
        kind = 'seven' if change == '早班病假' else 'crew'
        key, pid = next(iter(before['plan'][kind].items()))
        if change == '补齐第四岗':
            key = 'D2#2'
            pid = before['plan']['crew'][key]
        user = SimpleNamespace(id=8, name='主管', employee=SimpleNamespace(employee_no='001'))
        actor = RotationActor('supervisor', user.name, formal=True, member_employee_no='001')
        args = {'upload': uid, 'revision': 1}
        token = weekly.action(db, aid, anchor, {**args, 'action': 'lock'}, user, actor)['token']
        changed_shift = change in ('改班', '补齐第四岗')
        cell = {**weekly.EMPTY, 'shift': '07:15-16:00' if kind == 'crew' and not changed_shift else '07:00-15:30',
                'mark': '' if changed_shift else '病假'}
        weekly.action(db, aid, anchor, {**args, 'action': 'save', 'token': token,
                      'changes': [{'day': day, 'pid': pid, 'cell': cell}]}, user, actor)
        updated = S.day_state(S.day_row(db, aid, day))
        if change == '补齐第四岗':
            assert updated['plan']['seven'][key] == pid
        else:
            assert updated['plan'][kind][key] != pid
        assert all(updated['persons'][p]['start'] != 420 for p in updated['plan']['crew'].values())
        assert len(updated['plan']['seven']) == len(updated['plan']['push7']) == 4
        set_clock(db, aid, day, 420)
        S.tick_attraction(aid, formal=True)
        active = S.day_state(S.day_row(db, aid, day))
        assert sum('7点岗' in p['flags'] for p in active['persons'].values()) == 4


@pytest.mark.parametrize('close,staffed', [('07:10', False), ('07:15', False), ('07:16', True), ('16:30', True)])
def test_scheduled_closure_must_be_after_assigned_shift_start(close, staffed):
    day = '2026-12-29'
    lines = deepcopy(E.DEFAULT_LINES)
    lines[0]['posts'][0]['closeAt'] = close
    result = E.build_draft(day, roster([day]), {'lines': lines}, E.DEFAULT_SETTINGS, {}, push7_history={})
    assert ('A1#0' in result['plan']['crew']) is staffed
    assert not daily.opening_conflicts(result)
    assert any('塔台' in alert and close in alert for alert in result['draftAlerts']) is not staffed
    assert result['lines'][0]['posts'][0]['closeAt'] == close


def test_timed_post_can_take_a_qualified_earlier_starter():
    day = '2026-12-29'
    lines = deepcopy(E.DEFAULT_LINES)
    lines[0]['posts'][0]['closeAt'] = '07:10'
    shifts = roster([day])
    shifts['days'][day]['15'] = '07:05-16:00'
    result = E.build_draft(day, shifts, {'lines': lines}, E.DEFAULT_SETTINGS, {}, push7_history={})
    assert result['plan']['crew']['A1#0'] == '15'
    assert not daily.opening_conflicts(result)


PREVIOUS, TODAY = '2026-12-28', '2026-12-29'


@pytest.mark.parametrize('method', ['set', 'batch', 'clear_empty', 'live', 'legacy', 'retry'])
def test_weekly_retry_only_for_untouched_vacancies(formal_rotation, method):
    aid = formal_rotation.attraction_id
    user = SimpleNamespace(id=8, name='主管', employee=SimpleNamespace(employee_no='001'))
    actor = RotationActor('supervisor', user.name, formal=True, member_employee_no='001')
    with formal_rotation.factory() as db:
        seed(db, aid, [PREVIOUS, TODAY])
        people = roster([PREVIOUS, TODAY], 0)
        people['days'][TODAY] = {k:v for k,v in people['days'][TODAY].items() if int(k) < 34}
        uid = S.save_roster(db, aid, people, scope='week', file_name='满岗.xlsx',
                            uploader_id=None, uploader_name='测试').id

        def current():
            return S.day_state(S.day_row(db, aid, TODAY))

        def edit(action, **kwargs):
            row = S.day_row(db, aid, TODAY)
            daily.edit(db, aid, actor, TODAY, dict(action=action, revision=row.version if row else 0, **kwargs))

        def change(revision, pid, shift, mark):
            args = {'upload': uid, 'revision': revision}
            token = weekly.action(db, aid, PREVIOUS, {**args, 'action': 'lock'}, user, actor)['token']
            cell = {**weekly.EMPTY, 'shift': shift, 'mark': mark}
            return weekly.action(db, aid, PREVIOUS, {**args, 'action': 'save', 'token': token,
                                 'changes': [{'day': TODAY, 'pid': pid, 'cell': cell}]}, user, actor)

        edit('draft_generate')
        a, b, c = (current()['plan']['crew'][key] for key in ('A1#0', 'B1#0', 'C1#0'))
        change(1, a, '07:15-16:00', '病假')
        assert len(current()['weeklyVacancies']) == 1
        if method == 'live':
            set_clock(db, aid, TODAY, 60)
            S.tick_attraction(aid, formal=True)
            assert current()['status'] == 'live'
        if method == 'batch':
            edit('draft_batch', changes=[{'action': 'place', 'pid': b, 'post': 'A1#0'}])
        elif method in ('set', 'live'):
            edit('draft_set', kind='crew', key='A1#0', pid=b)
        else:
            edit('draft_set', kind='crew', key='B1#0', pid=None)
        if method == 'legacy':
            with S.transaction(db):
                st = current()
                st.pop('weeklyVacanciesTracked')
                S.save_day(db, S.day_row(db, aid, TODAY), st)
        elif method != 'retry':
            edit('draft_set', kind='crew', key='A1#0', pid=None)
            assert current()['weeklyVacancies'] == []
        before = current()['plan']['crew']
        assert 'A1#0' not in before and 'B1#0' not in before
        change(2, c, '07:15-17:00', '')
        expected = {**before, 'A1#0': b} if method == 'retry' else before
        assert current()['plan']['crew'] == expected
        set_clock(db, aid, TODAY, 90)
        S.tick_attraction(aid, formal=True)
        assert current()['status'] == 'live' and current()['plan']['crew'] == expected


def test_regeneration_confirmation_bound_to_effective_upload(formal_rotation):
    aid = formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        original = seed_overnight(db, aid)
        set_clock(db, aid, TODAY, 65)
        shown = daily.day_payload(db, aid, TODAY)
        body = dict(action='draft_generate', revision=shown['revision'], plan_revision=shown['plan_revision'],
                    confirm_regenerate=True, roster_revision=shown['roster']['revision'])
        for _ in range(2):
            upload = S.save_roster(db, aid, roster([TODAY]), scope='day', file_name='相同文件名.xlsx',
                                   uploader_id=None, uploader_name='测试')
            latest = daily.day_payload(db, aid, TODAY)
            assert latest['revision'] == shown['revision'] and latest['roster_changed']
            assert latest['roster']['revision'] != body['roster_revision']
            with pytest.raises(S.ConfirmationConflict, match='名单已更新'):
                daily.edit(db, aid, '主管', TODAY, body)
            assert S.day_state(S.day_row(db, aid, TODAY)) == original
            body['roster_revision'] = latest['roster']['revision']
        daily.edit(db, aid, '主管', TODAY, body)
        assert S.day_state(S.day_row(db, aid, TODAY))['rosterUploadId'] == upload.id


def seed_overnight(db, aid, end='02:30', *, start=True):
    seed(db, aid, [TODAY])
    night = {'people': {'night': {'name': '晚班'}}, 'days': {PREVIOUS: {'night': '20:00-' + end}}}
    S.save_roster(db, aid, night, scope='day', file_name='跨夜.xlsx', uploader_id=None, uploader_name='测试')
    daily.edit(db, aid, '测试', TODAY, {'action': 'draft_generate', 'revision': 0})
    daily.edit(db, aid, '测试', TODAY, {'action': 'draft_swap_people', 'source': 'A1#0',
                                      'target': 'B1#0', 'revision': S.day_row(db, aid, TODAY).version})
    if start:
        set_clock(db, aid, PREVIOUS, 1200)
        assert S.board_payload(db, aid)['day']['date'] == PREVIOUS
    return S.day_state(S.day_row(db, aid, TODAY))


@pytest.mark.parametrize('version', [1, None])
@pytest.mark.parametrize('running', [True, False])
def test_legacy_overnight_waits_for_actual_end_without_rewriting_history(formal_rotation, version, running):
    aid = formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        original = seed_overnight(db, aid, start=running)
        if not running:
            daily.edit(db, aid, '测试', PREVIOUS, {'action': 'draft_generate', 'revision': 0})
        with S.transaction(db):
            old = S.day_row(db, aid, PREVIOUS)
            state = S.day_state(old)
            if version is None:
                state.pop('ruleVersion')
            else:
                state['ruleVersion'] = version
            if running:
                state['persons']['night']['end'] = 1440 + 190  # 现场延长，晚于原名单
            else:
                state['persons'] = {}  # 缺失旧班次，从该日绑定的名单取末班
            S.save_day(db, old, state, notify=False)
            frozen = old.version, old.state_json
        end = 190 if running else 150
        for minute in (60, end - 1/60):
            set_clock(db, aid, TODAY, minute)
            S.tick_attraction(aid, formal=True)
            view = daily.day_payload(db, aid, TODAY)
            assert not view['can_publish'] and view['draft'] == original
            with pytest.raises(S.ActionError):
                daily.edit(db, aid, '测试', TODAY, {'action': 'publish', 'revision': view['revision']})
            for reader in (S.board_payload, S.screen_payload):
                displayed = reader(db, aid)['day']
                if running:
                    assert displayed['date'] == PREVIOUS and displayed['readOnly']
                else:
                    assert displayed is None
            assert S.day_state(S.day_row(db, aid, TODAY)) == original
        set_clock(db, aid, TODAY, end)
        S.tick_attraction(aid, formal=True)
        S.tick_attraction(aid, formal=True)
        board = S.board_payload(db, aid, committed_only=True)
        assert board['day']['date'] == S.screen_payload(db, aid, committed_only=True)['day']['date'] == TODAY
        assert [d['date'] for d in board['days'] if d['status'] == 'live'] == [TODAY]
        month = daily.month_payload(db, aid, TODAY[:7])
        assert [d['date'] for d in month['days'] if d['status'] == 'live'] == [TODAY]
        assert S.day_state(S.day_row(db, aid, TODAY))['initialDraft'] == original
        old = S.day_row(db, aid, PREVIOUS)
        assert (old.version, old.state_json) == frozen
        assert db.query(S.tables_for(db).RotationEvent).filter_by(work_date=TODAY, event_type='publish').one().minute == end


@pytest.mark.parametrize('source', ['live', 'draft', 'legacy', 'jump'])
def test_two_midnights_share_one_publication_boundary(formal_rotation, source):
    aid, target = formal_rotation.attraction_id, '2026-12-30'
    actor = RotationActor('supervisor', '主管', formal=True, member_employee_no='001')
    with formal_rotation.factory() as db:
        middle = seed_overnight(db, aid, start=source != 'draft')
        S.save_roster(db, aid, roster([target]), scope='day', file_name='后天.xlsx',
                      uploader_id=None, uploader_name='测试')
        daily.edit(db, aid, actor, target, dict(action='draft_generate', revision=0))
        daily.edit(db, aid, actor, target, dict(action='draft_swap_people', source='A1#0', target='B1#0',
                                               revision=S.day_row(db, aid, target).version))
        original = S.day_state(S.day_row(db, aid, target))
        shift = dict(pid='night', start_day_offset=1, start='20:00', end='02:30')
        if source == 'draft':
            daily.edit(db, aid, actor, PREVIOUS, dict(action='draft_generate', revision=0))
            daily.edit(db, aid, actor, PREVIOUS, dict(action='draft_person', operation='shift', **shift,
                                                     revision=S.day_row(db, aid, PREVIOUS).version))
        else:
            with S.transaction(db):
                S.do_live_action(db, aid, actor, dict(action='shift', **shift))
            if source == 'legacy':
                with S.transaction(db):
                    old = S.day_row(db, aid, PREVIOUS)
                    state = S.day_state(old)
                    state.pop('ruleVersion')
                    S.save_day(db, old, state, notify=False)
        for date, minute in ((TODAY, 60), (target, 60), (target, 150 - 1/60)):
            set_clock(db, aid, date, minute)
            S.tick_attraction(aid, formal=True)
            view = daily.day_payload(db, aid, date)
            assert not view['can_publish']
            with pytest.raises(S.ActionError):
                daily.edit(db, aid, actor, date, dict(action='publish', revision=view['revision']))
            assert S.day_state(S.day_row(db, aid, TODAY)) == middle
            assert S.day_state(S.day_row(db, aid, target)) == original
            for reader in (S.board_payload, S.screen_payload):
                board = reader(db, aid, committed_only=True)
                assert (board['day'] or {}).get('date') == (None if source == 'draft' else PREVIOUS)
        set_clock(db, aid, target, 175 if source == 'jump' else 150)
        S.tick_attraction(aid, formal=True)
        S.tick_attraction(aid, formal=True)
        assert S.board_payload(db, aid, committed_only=True)['day']['date'] == target
        assert S.screen_payload(db, aid, committed_only=True)['day']['date'] == target
        assert S.day_state(S.day_row(db, aid, TODAY)) == middle
        assert S.day_state(S.day_row(db, aid, target))['initialDraft'] == original
        event = S.tables_for(db).RotationEvent
        assert db.query(event).filter_by(work_date=target, event_type='publish').one().minute == 150


@pytest.mark.parametrize('source', ['tick', 'screen', 'member', 'extended'])
def test_overnight_switch_is_atomic_across_readers_and_keeps_manual_seats(formal_rotation, source):
    aid = formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        original = seed_overnight(db, aid)
        def clock(minute):
            if source == 'extended':
                set_clock(db, aid, PREVIOUS, S.DAY_END + minute)
            else:
                set_clock(db, aid, TODAY, minute)

        for minute in (60, 150 - 1/60):
            clock(minute)
            S.tick_attraction(aid, formal=True)
            for reader in (S.board_payload, S.screen_payload):
                view = reader(db, aid, committed_only=True)
                assert view['clock']['date'] == view['day']['date'] == PREVIOUS
                assert view['day']['status'] == 'live'
            assert S.day_state(S.day_row(db, aid, TODAY)) == original
            assert not daily.day_payload(db, aid, TODAY)['can_publish']
        clock(150)
        if source == 'screen':
            assert S.screen_payload(db, aid)['day']['date'] == TODAY
        elif source == 'member':
            assert S.member_payload(db, aid, '1')['clock']['date'] == TODAY
        else:
            S.tick_attraction(aid, formal=True)
        assert S.day_row(db, aid, PREVIOUS).status == 'ended'
        assert S.day_state(S.day_row(db, aid, PREVIOUS))['lastTick'] == 1590
        for reader in (S.board_payload, S.screen_payload):
            view = reader(db, aid, committed_only=True)
            assert view['clock']['date'] == view['day']['date'] == TODAY
            assert view['clock']['minute'] == 150
            assert view['day']['status'] == 'live'
            check_opening(view['day']['lines'])
            assert all(p['state'] == 'notyet' for p in view['day']['persons'])
        assert S.day_state(S.day_row(db, aid, TODAY))['initialDraft'] == original
        S.tick_attraction(aid, formal=True)
        tables = S.tables_for(db)
        events = db.query(tables.RotationEvent).filter_by(attraction_id=aid, work_date=TODAY, event_type='publish')
        assert events.one().minute == 150
        assert min(r.minute for r in db.query(tables.RotationSnapshot).filter_by(work_date=TODAY)) == 150


@pytest.mark.parametrize('end,start', [('00:30', 60), ('01:00', 60), ('01:01', 61)])
def test_no_running_day_uses_roster_end_and_never_starts_early(formal_rotation, end, start):
    aid = formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        original = seed_overnight(db, aid, end, start=False)
        set_clock(db, aid, TODAY, start - 1/60)
        assert S.board_payload(db, aid)['day'] is None
        if start > 60:
            current = daily.day_payload(db, aid, TODAY)
            assert not current['can_publish']
            with pytest.raises(S.ActionError, match='跨夜运营'):
                daily.edit(db, aid, '测试', TODAY, {'action': 'publish', 'revision': current['revision']})
        set_clock(db, aid, TODAY, start)
        assert S.board_payload(db, aid)['day']['date'] == TODAY
        assert S.day_state(S.day_row(db, aid, TODAY))['initialDraft'] == original


def test_extended_shift_and_failed_overnight_publish_retry_together(formal_rotation):
    aid = formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        original = seed_overnight(db, aid, '01:15')
        with S.transaction(db):
            row = S.day_row(db, aid, PREVIOUS)
            state = S.day_state(row)
            state['persons']['night']['end'] = 1605
            S.save_day(db, row, state)
        set_clock(db, aid, TODAY, 75)
        S.tick_attraction(aid, formal=True)
        assert S.day_row(db, aid, PREVIOUS).status == 'live'
        assert S.day_row(db, aid, TODAY).status == 'draft'
        set_clock(db, aid, TODAY, 170)
        with patch.object(E.Engine, 'publish', side_effect=RuntimeError('publish failed')):
            with pytest.raises(RuntimeError, match='publish failed'):
                S.tick_attraction(aid, formal=True)
        assert S.day_row(db, aid, PREVIOUS).status == 'live'
        assert S.day_state(S.day_row(db, aid, TODAY)) == original
        S.tick_attraction(aid, formal=True)
        assert S.day_row(db, aid, PREVIOUS).status == 'ended'
        assert S.day_row(db, aid, TODAY).status == 'live'
        events = db.query(S.tables_for(db).RotationEvent).filter_by(work_date=TODAY, event_type='publish')
        assert events.one().minute == 165
