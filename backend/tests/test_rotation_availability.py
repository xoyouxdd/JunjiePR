"""Live-day boundaries checked through the three rotation views and committed notices."""
import pytest

from app.rotation.models import RotationNotice
from test_rotation_forecast_api import DAY, S, F, RotationEvent, act, board, current, person, rotation


def advance(r, at):
    with r.factory() as db, S.transaction(db):
        cfg = S.load_config(db, r.attraction_id)
        S.set_sim_clock(cfg, DAY, at, paused=True)
        row = S.day_row(db, r.attraction_id, DAY)
        S.advance(db, cfg, row, S.day_state(row), at)


def observe(r, at):
    advance(r, at)
    with r.factory() as db:
        member = S.member_payload(db, r.attraction_id, '5')['person']
        screen = S.screen_payload(db, r.attraction_id)['day']['persons']
        for view in (person(r), next(p for p in screen if p['pid'] == '5')):
            assert (view['state'], view['canDepart']) == (member['state'], member['canDepart'])
        notices = [n.kind for n in db.query(RotationNotice).filter_by(employee_no='5', slot='step', status='open')]
        count = db.query(RotationEvent).filter_by(event_type='forecast_timeout').count()
        return member, notices, count


@pytest.fixture
def early(rotation):
    r = rotation
    people = {str(i): {'name': f'员工{i:02d}'} for i in range(1, 6)}
    shifts = dict.fromkeys(people, '07:00-16:00')
    shifts['5'] = '05:15-14:15'
    lines = [{'id': 'A', 'posts': [{'name': '迎宾'}, {'name': '快迎1'}]},
             {'id': 'B', 'posts': [{'name': '小C'}, {'name': '铁马入口'}]}]
    with r.factory() as db:
        with S.transaction(db):
            S.load_config(db, r.attraction_id).lines_json = S._dumps(lines)
            S.save_roster(db, r.attraction_id, {'people': people, 'days': {DAY: shifts}, 'hours': {}},
                          scope='day', file_name='模拟.xlsx', uploader_id=None, uploader_name='测试')
        for action in ('draft_generate', 'publish'):
            S.do_draft_action(db, r.attraction_id, 'test', {'action': action, 'date': DAY})
    advance(r, 410)
    for pid in '1234':
        token = person(r, pid)['confirmationTokens']['batch_check_in']
        act(r, dict(action='batch_check_in', pid=pid, confirmation_token=token))
    return r


@pytest.mark.parametrize('jump,confirm', [(False, False), (True, False), (True, True)])
def test_protected_seven_has_full_window(early, jump, confirm):
    advance(early, 417)
    act(early, dict(action='pool', pid='5', pool='rest'))
    if not jump:
        for t in (420, 432, 433, 434 + 59/60):
            p, notices, count = observe(early, t)
            assert not p['canDepart'] and not p['task'] and not count and 'depart' not in notices
        assert observe(early, 435)[0]['task']['deadlineAt'] == 436
    p, notices, count = observe(early, 435 + 59/60)
    assert p['canDepart'] and p['task']['deadlineAt'] == 436 and notices == ['depart'] and not count
    if confirm:
        act(early, dict(action='depart', pid='5', expected_line=p['assign']['line'],
                        confirmation_token=p['confirmationTokens']['depart']))
    for _ in range(2):
        p, notices, count = observe(early, 436)
        assert p['state'] == ('onpost' if confirm else 'exception')
        assert count == (0 if confirm else 1)
        assert ('resolve_exception' in notices) != confirm


@pytest.mark.parametrize('was_sick', [False, True])
def test_rest_after_return_respects_shift_end(early, was_sick):
    advance(early, 420)
    advance(early, 820)
    if was_sick:
        act(early, dict(action='sick', pid='5'))
    act(early, dict(action='pool', pid='5', pool='rest'))
    act(early, dict(action='break_time', pid='5', remaining=40))
    for t in (855, 860):
        p, notices, _ = observe(early, t)
        assert p['state'] == 'done' and not p['canDepart'] and 'depart' not in notices


@pytest.mark.parametrize('resume', [None, 610, 630, 631])
def test_line_toggle_preserves_closure(current, resume):
    def post():
        return board(current)['lines'][0]['posts'][0]
    act(current, dict(action='post', line='A', i=0, open=False, closeAt='10:30', close_mode='rest',
                      post_key=post()['key'], expected_snapshot=board(current)['forecastSnapshot']))
    if resume:
        act(current, dict(action='line', line='A', active=False))
        advance(current, resume)
        assert post()['resumeCloseMinute'] == 630
        act(current, dict(action='line', line='A', active=True))
    if not resume or resume < 630:
        advance(current, 629)
        assert post()['open'] and post()['closeAt'] == '10:30' and post()['closeMode'] == 'rest'
    for _ in range(2):
        advance(current, max(630, resume or 0))
        assert not post()['open']


@pytest.mark.parametrize('close,expected', [('10:00:30', 0), ('10:01', 0), ('10:01:01', 1)])
def test_close_excludes_timeout_but_keeps_earlier_exceptions(current, close, expected):
    with current.factory() as db, S.transaction(db):
        row = S.day_row(db, current.attraction_id, DAY)
        state = S.day_state(row)
        state['closeAt'] = close
        S.save_day(db, row, state)
    p, notices, count = observe(current, 610)
    assert count == expected
    if not expected:
        assert p['canDepart'] and p['task']['deadlineAt'] is None and 'resolve_exception' not in notices
        act(current, dict(action='depart', pid='5', expected_line=p['assign']['line'],
                          confirmation_token=p['confirmationTokens']['depart']))
        assert person(current)['state'] == 'onpost'
        with current.factory() as db:
            event = db.query(RotationEvent).filter_by(event_type='depart').one()
            assert '"closing"' in event.detail_json
            from app.rotation import analytics
            query = analytics.AnalysisRequest(period={'start': DAY, 'end': DAY})
            total = analytics.analyze(db, current.attraction_id, query)['total']
            assert total['opportunities'] == 0 and total['timeout'] == 0


def test_closing_excludes_late_staffing_gaps_and_keeps_live_handoffs():
    from app.rotation.staffing import warnings
    from test_rotation_forecast import fixture
    eng = fixture((3,), now=1140)
    for i in range(4):
        eng.P[f'new{i}'].update(state='pending', readyAt=None)
    eng.P['A0']['end'] = 1170
    assert any(row['at'] == 1170 for row in warnings(eng, 1140))
    eng.d['closeAt'] = '19:30'
    assert not any(row['at'] >= 1170 for row in warnings(eng, 1140))
    F.tick(eng, 1170)
    assert eng.d['boardingAssessmentClosed'] and eng.d['status'] == 'live'
    assert warnings(eng, 1170) == []


def test_midnight_closure_belongs_to_the_operating_day():
    from test_rotation_forecast import fixture
    eng = fixture()
    eng.d.update(openTime='08:30', closeAt='00:30')
    assert not F.after_park_close(eng, 1469 + 59/60)
    assert F.after_park_close(eng, 1470)


def test_elapsed_seconds_survive_route_changes_and_overlapping_pauses():
    from test_rotation_forecast import fixture
    eng = fixture()
    p = eng.P['new0']
    F.tick(eng, 600)
    original = p['assign']['line']
    eng.line(original)['active'] = False
    F.tick(eng, 600.25)
    assert p['assign']['line'] != original and F.deadline(eng, p, 600.25) == 601
    for line in eng.d['lines']:
        line['active'] = False
    F.tick(eng, 600.5)
    F.tick(eng, 606)
    eng.line(original)['active'] = True
    F.tick(eng, 610)
    assert F.deadline(eng, p, 610) == 610.5
    F.tick(eng, 610.5)
    assert p['state'] == 'exception'
