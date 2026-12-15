"""Ordering and stale-drag guards, using disposable state/SQLite fixtures."""
from copy import deepcopy

import pytest

from app.rotation import forecast as F, service as S
from app.rotation.models import RotationEvent
from test_rotation_forecast import fixture
from test_rotation_forecast_api import current, act, person
from test_rotation_transaction_boundaries import rotation, DAY


@pytest.mark.parametrize('left,right,target', [
    ({'end': 625, 'continuousStart': 450}, {'end': 610, 'continuousStart': 500}, 'A3'),
    ({'end': 610, 'continuousStart': 450}, {'end': 610, 'continuousStart': 500}, 'A2'),
    ({'end': 610, 'continuousStart': None, 'lineStart': 450},
     {'end': 610, 'continuousStart': 500, 'lineStart': 400}, 'A2'),
    ({'end': 610, 'continuousStart': None, 'lineStart': None},
     {'end': 610, 'continuousStart': None, 'lineStart': None}, 'A3'),
    ({'end': 610, 'continuousStart': 590, 'lineStart': 400},
     {'end': 610, 'continuousStart': 580, 'lineStart': 500}, 'A3'),
    ({'end': 610, 'continuousStart': None, 'lineStart': None},
     {'end': 610, 'continuousStart': 500}, 'A3'),
])
def test_withdrawal_and_normal_push_share_off_duty_priority(left, right, target):
    eng = fixture((4,))
    eng.S['lateShiftsByDay'] = {eng.d['date']: []}
    eng.P['A2'].update(left)
    eng.P['A3'].update(right)
    line = eng.line('A')
    demand = F.demand(eng, line, 600, set())
    closure = F.closure_plan(eng, line, 0, 600, 'push_off')
    assert demand['target'] == closure['target'] == target
    assert closure['updateSortTime'] is (target == 'A3')
    F.withdraw_post(eng, line, 0, 600, 'test', 'push_off', closure)
    assert eng.P[target]['state'] == 'done'
    assert line['sortAt'] == (600 if target == 'A3' else 435)
    assert eng.P['A0']['continuousStart'] == 420
    assert len({post['occ'] for post in line['posts'] if post['occ']}) == 3


def pool_context(p):
    return {'date': DAY, 'state': p['state'], 'readyAt': p.get('readyAt'),
            'sequence': p.get('confirmationSequence', 0), 'line': None, 'postIndex': None}


def stored_state(r):
    with r.factory() as db:
        row = S.day_row(db, r.attraction_id, DAY)
        return row.state_json, row.version, db.query(RotationEvent).count()


def test_pool_drag_rejects_another_work_date_without_writes(current):
    context = pool_context(person(current))
    context['date'] = '2026-10-03'
    before = stored_state(current)
    with pytest.raises(S.ConfirmationConflict, match='人员状态或岗位已变化'):
        act(current, {'action': 'pool', 'pid': '5', 'pool': 'other', 'person_context': context})
    assert stored_state(current) == before


@pytest.mark.parametrize('context', [1, True, 'invalid', []])
def test_pool_drag_rejects_invalid_context_without_writes(current, context):
    before = stored_state(current)
    with pytest.raises(S.ActionError, match='人员状态信息无效'):
        act(current, {'action': 'pool', 'pid': '5', 'pool': 'other', 'person_context': context})
    assert stored_state(current) == before


@pytest.mark.parametrize('dated', [False, True])
def test_pool_drag_accepts_matching_context_with_legacy_compatibility(current, dated):
    context = pool_context(person(current))
    if not dated:
        context.pop('date')
    act(current, {'action': 'pool', 'pid': '5', 'pool': 'other', 'person_context': context})
    assert person(current)['state'] == 'other'


def test_saved_pool_context_cannot_override_a_new_post(current):
    p = person(current)
    context = deepcopy(pool_context(p))
    act(current, {'action': 'depart', 'pid': '5', 'expected_line': p['assign']['line'],
                  'confirmation_token': p['confirmationTokens']['depart']})
    before = stored_state(current)
    with pytest.raises(S.ConfirmationConflict):
        act(current, {'action': 'pool', 'pid': '5', 'pool': 'rest', 'person_context': context})
    assert stored_state(current) == before
    assert person(current)['state'] == 'onpost'


def test_saved_pool_context_cannot_cancel_a_new_sick_request(current):
    p = person(current, '1')
    context = {**pool_context(p), 'line': p['line'], 'postIndex': p['postIndex'],
               'requestedExit': p.get('requestedExit')}
    act(current, {'action': 'sick', 'pid': '1'})
    assert person(current, '1')['state'] == 'onpost'
    before = stored_state(current)
    with pytest.raises(S.ConfirmationConflict):
        act(current, {'action': 'pool', 'pid': '1', 'pool': 'rest', 'person_context': context})
    assert stored_state(current) == before
    assert person(current, '1')['requestedExit'] == 'sick'
