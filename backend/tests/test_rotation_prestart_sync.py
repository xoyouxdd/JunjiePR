"""Cross-surface prestart changes use disposable SQLite fixtures, never 8011."""
from copy import deepcopy

import pytest

from test_rotation_daily import (
    rotation, DAY, FUTURE, D, S, Hooks, live, prepare, read, daily_edit_today,
)


@pytest.mark.parametrize('initial', ['sick', 'away', 'rest'])
@pytest.mark.parametrize('future,path', [
    (False, 'daily_swap'), (False, 'daily_set'), (False, 'board'),
    (True, 'daily_swap'), (True, 'daily_set'),
])
def test_explicit_prestart_placement_replaces_starting_pool(rotation, initial, path, future):
    day = FUTURE if future else DAY
    prepare(rotation) if future else live(rotation)
    before = read(rotation, day)
    pid = before['draft']['plan']['crew']['A#0']
    if initial == 'rest':
        with rotation.factory() as db:
            D.edit(db, rotation.attraction_id, 'test', day, {
                'action': 'draft_person', 'pid': pid, 'operation': 'away',
                'revision': before['revision'], 'plan_revision': before['plan_revision'],
            })
        before = read(rotation, day)
    with rotation.factory() as db:
        D.edit(db, rotation.attraction_id, 'test', day, {
            'action': 'draft_person', 'pid': pid,
            'operation': {'sick': 'sick', 'away': 'away', 'rest': 'back'}[initial],
            'revision': before['revision'], 'plan_revision': before['plan_revision'],
        })
    # A deferred duration must not survive the explicit placement either.
    with rotation.factory() as db, S.transaction(db):
        row = S.day_row(db, rotation.attraction_id, day)
        state = S.day_state(row)
        state['persons'][pid]['initialPoolRemaining'] = 9
        state['persons'][pid]['manualPaused'] = True
        S.save_day(db, row, state)
    before = read(rotation, day)
    with rotation.factory() as db:
        if path == 'board':
            S.do_live_action(db, rotation.attraction_id, 'test', {
                'action': 'move', 'pid': pid, 'line': 'A', 'i': 0,
                'expected_snapshot': before['day']['forecastSnapshot'],
            })
        else:
            action = ({'action': 'draft_swap_people', 'source': 'person:' + pid, 'target': 'A#0'}
                      if path == 'daily_swap' else
                      {'action': 'draft_set', 'kind': 'crew', 'key': 'A#0', 'pid': pid})
            D.edit(db, rotation.attraction_id, 'test', day, {
                **action, 'revision': before['revision'], 'plan_revision': before['plan_revision'],
            })
    after = read(rotation, day)
    state = deepcopy(after['draft'])
    assert state['plan']['crew']['A#0'] == pid
    assert 'initialPool' not in state['persons'][pid]
    assert 'initialPoolRemaining' not in state['persons'][pid]
    assert not state['persons'][pid]['manualPaused']
    assert all(post.get('since') is None for line in state['lines'] for post in line['posts'])
    assert all(line.get('sortAt', 0) == 0 for line in state['lines'])
    eng = S.E.Engine(state, dict(S.E.DEFAULT_SETTINGS), Hooks({}))
    if future:
        eng.publish(240, 'test')
    eng.tick(435)
    assert eng.P[pid]['state'] == 'onpost'
    assert eng.line('A')['posts'][0]['occ'] == pid
    assert eng.P[pid]['continuousStart'] == 435


@pytest.mark.parametrize('field,value', [
    ('initialPool', 'away'), ('initialPoolRemaining', 9), ('manualPaused', True),
])
def test_stale_prestart_edit_cannot_overwrite_starting_pool_change(rotation, field, value):
    live(rotation)
    before = read(rotation, DAY)
    used = set(before['draft']['plan']['crew'].values())
    pid = next(pid for pid in before['draft']['persons'] if pid not in used)
    with rotation.factory() as db, S.transaction(db):
        row = S.day_row(db, rotation.attraction_id, DAY)
        state = S.day_state(row)
        state['persons'][pid][field] = value
        S.save_day(db, row, state)
    changed = read(rotation, DAY)
    assert changed['plan_revision'] != before['plan_revision']
    with pytest.raises(S.ConfirmationConflict, match='班表已更新'):
        daily_edit_today(rotation, before, action='draft_person', pid=pid, operation='back')
    after = read(rotation, DAY)
    assert after['draft'] == changed['draft']
    assert after['revision'] == changed['revision']


def test_failed_placement_keeps_sickness_and_original_plan(rotation):
    live(rotation)
    pid = read(rotation, DAY)['draft']['plan']['crew']['A#0']
    daily_edit_today(rotation, action='draft_person', pid=pid, operation='sick')
    # Cancel the target so validation fails after the explicit recovery step.
    daily_edit_today(rotation, action='draft_post', post='A#0', change='close')
    before = read(rotation, DAY)
    with pytest.raises(S.ActionError):
        daily_edit_today(rotation, before, action='draft_swap_people', source='person:' + pid, target='A#0')
    after = read(rotation, DAY)
    assert after['draft'] == before['draft']
    assert after['revision'] == before['revision']


def test_plan_validation_rejects_occupancy_with_starting_pool(rotation):
    live(rotation)
    state = deepcopy(read(rotation, DAY)['draft'])
    pid = state['plan']['crew']['A#0']
    state['persons'][pid]['initialPool'] = 'sick'
    with pytest.raises(S.ActionError, match='起始区域'):
        D.validate_plan(state)


def test_daily_response_version_matches_its_read_snapshot(rotation):
    live(rotation)
    before = read(rotation, DAY)
    daily_edit_today(rotation, action='draft_swap_people', source='A#0', target='B#0')
    after = read(rotation, DAY)
    with rotation.factory() as db:
        runtime = S.runtime_for(db)
        assert after['version'] == runtime.version > before['version']
        assert after['syncEpoch'] == before['syncEpoch'] == runtime.sync_epoch
    assert read(rotation, DAY)['version'] == after['version']
