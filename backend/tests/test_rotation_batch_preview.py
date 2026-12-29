"""Batch forecasts must be cheap to read, disposable and identical to real dispatch."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import json
from math import ceil
from threading import Barrier, Event, current_thread
from time import perf_counter
from types import SimpleNamespace

import pytest

from app.rotation import batch_preview as BP, forecast as F, forecast_service as API, service as S
from app.rotation.models import RotationEvent, RotationNotice, RotationSegment
from test_rotation_forecast_api import DAY, act, rotation
from test_rotation_shift_batch import batch_fixture
from test_rotation_transaction_boundaries import formal_rotation


def roster(count, *, widths=(4, 4, 4), total=None, returning=0):
    eng = batch_fixture(widths, 0)
    template = eng.P['late00']
    for i in range(16):
        del eng.P[f'late{i:02}']
    ids = [str(9010000 + i) for i in range(count)]
    for i in range(total - sum(widths) if total else count + returning):
        pid = str(9010000 + i)
        person = eng.P[pid] = dict(template, pid=pid, name=pid, forecastOrder=pid, visited=[],
                                   absences=[], flags=[], breakKind=None, breakStart=None, arriveAnchor=None)
        if count <= i < count + returning:
            person.update(start=540, state='rest', readyAt=810, breakKind='rest', breakStart=795, arriveAnchor=795)
        elif i >= count + returning:
            person.update(start=960, end=1410)
    eng.d.update(date=DAY, lastTick=805, completedShiftBatches={}, confirmations={}, push7History={})
    return eng, ids


def seed(r, eng):
    with r.factory() as db, S.transaction(db):
        cfg = S.load_config(db, r.attraction_id)
        S.set_sim_clock(cfg, DAY, eng.d['lastTick'], paused=True)
        row = S.tables_for(db).RotationDay(attraction_id=r.attraction_id, work_date=DAY, status='live',
                                           state_json=json.dumps(eng.d), version=1)
        db.add(row)
        db.flush()
        S.advance(db, cfg, row, eng.d, eng.d['lastTick'])
    return {pid: p['confirmationTokens']['batch_check_in'] for pid, p in display(r).items() if p['canBatchCheckIn']}


def display(r, screen=False):
    with r.factory() as db:
        day = S.committed_display_payload(db, r.attraction_id, screen=screen)['day']
        return {p['pid']: p for p in day['persons']}


def phone(r, pid):
    with r.factory() as db, S.committed_read(db):
        return S.committed_member_payload(db, r.attraction_id, pid)['person']


def check_in(r, tokens, pid):
    actor = SimpleNamespace(kind='employee', member_employee_no=pid, actor_id=None, name=pid)
    return act(r, dict(action='batch_check_in', pid=pid, confirmation_token=tokens[pid]), actor=actor)


def advance(r, at):
    with r.factory() as db, S.transaction(db):
        cfg = S.load_config(db, r.attraction_id)
        S.set_sim_clock(cfg, DAY, at, paused=True)
        row = S.day_row(db, r.attraction_id, DAY)
        S.advance(db, cfg, row, S.day_state(row), at)


def settled(runtime=None):
    service = (runtime or S.RUNTIME).batch_previews
    with service.condition:
        assert service.condition.wait_for(lambda: not service.running, timeout=8)


def snapshot(r):
    with r.factory() as db:
        row = S.day_row(db, r.attraction_id, DAY)
        return row.version, row.state_json, tuple(db.query(t).count() for t in (
            RotationEvent, RotationSegment, RotationNotice))


def destination(receipt):
    return receipt.get('line'), receipt.get('postKey'), receipt.get('restUntil')


def verify_dispatch(r, workers):
    before = display(r)
    expected = {pid: destination(before[pid]['batchPreview']) for pid in workers}
    assert len(expected) == len(workers)
    advance(r, 809)
    after = display(r)
    assert {pid: destination(after[pid]['batchResult']) for pid in workers} == expected
    assert all(not after[pid]['batchPreview'] for pid in workers)
    advance(r, 809)
    advance(r, 810)
    with r.factory() as db:
        actual = db.query(RotationEvent).filter_by(work_date=DAY, event_type='depart').all()
        assert sorted(event.employee_no for event in actual) == sorted(pid for pid in workers if expected[pid][0])
    final = display(r)
    for pid in workers:
        assert final[pid]['post'] == before[pid]['batchPreview']['entryPost']
        assert final[pid]['line'] == before[pid]['batchPreview']['line']


@pytest.mark.parametrize('missing,returning', [(0, 0), (1, 0), (0, 1)])
def test_three_original_mismatches_on_phone_screen_and_board(rotation, missing, returning):
    eng, ids = roster(7, returning=returning)
    tokens = seed(rotation, eng)
    for pid in reversed(ids[missing:]):
        assert check_in(rotation, tokens, pid)['executed']
    saved = snapshot(rotation)
    settled()
    assert saved == snapshot(rotation)
    advance(rotation, 809 - 1/60)
    board, screen = display(rotation), display(rotation, True)
    workers = ids[missing:] + (['9010007'] if returning else [])
    for pid in workers:
        p = phone(rotation, pid)
        preview = p['batchPreview']
        assert preview and preview == board[pid]['batchPreview'] == screen[pid]['batchPreview']
        assert not p.get('batchResult') and not p['canDepart']
        if pid in ids:
            assert p['previewAssign'] == preview and not p['task'] and not p['assign']
        preview['line'] = 'private'
        assert phone(rotation, pid)['batchPreview']['line'] != 'private'
    if missing:
        assert not board[ids[0]]['batchPreview']
    verify_dispatch(rotation, workers)


def test_stale_projection_cannot_block_check_in_or_overwrite_a_newer_roster(rotation, monkeypatch):
    eng, ids = roster(2, widths=(3,))
    tokens = seed(rotation, eng)
    started, release = Event(), Event()
    original = BP.project
    calls = []

    def slow(*args):
        calls.append(current_thread().name)
        if len(calls) == 1:
            started.set()
            assert release.wait(8)
        return original(*args)

    monkeypatch.setattr(BP, 'project', slow)
    try:
        assert check_in(rotation, tokens, ids[0])['executed']
        assert started.wait(5)
        with ThreadPoolExecutor(1) as executor:
            assert executor.submit(check_in, rotation, tokens, ids[1]).result(timeout=3)['executed']
        assert check_in(rotation, tokens, ids[1])['duplicate']
        assert not phone(rotation, ids[0])['batchPreview']
        assert not display(rotation)[ids[0]]['previewAssign']
    finally:
        release.set()
    settled()
    assert calls == ['rotation-batch-preview'] * 2
    assert phone(rotation, ids[0])['batchPreview']['entryPost'] == 'A1'
    verify_dispatch(rotation, ids)


def test_preview_invalidated_on_hold_and_never_published_on_rollback(rotation):
    eng, ids = roster(2, widths=(2, 2))
    tokens = seed(rotation, eng)
    assert check_in(rotation, tokens, ids[0])['executed']
    settled()
    first = phone(rotation, ids[0])['batchPreview']
    assert first['entryPost'] == 'A0'
    with pytest.raises(RuntimeError, match='rollback'):
        with rotation.factory() as db, S.transaction(db):
            S.do_live_action(db, rotation.attraction_id, 'test', dict(
                action='batch_check_in', pid=ids[1], confirmation_token=tokens[ids[1]]))
            raise RuntimeError('rollback')
    assert not phone(rotation, ids[1])['batchCheckedIn']
    assert not S.RUNTIME.batch_previews.running
    assert phone(rotation, ids[0])['batchPreview'] == first
    act(rotation, dict(action='post_hold', pid='A0', line='A', i=0, on=True, reason='现场'))
    settled()
    assert phone(rotation, ids[0])['batchPreview']['entryPost'] == 'A1'
    verify_dispatch(rotation, ids[:1])


def test_signed_morning_rest_uses_final_positions_and_excludes_unsigned(rotation):
    eng, ids = roster(4, widths=(3, 3))
    eng.d['lastTick'] = 433
    for index, line in enumerate(eng.d['lines']):
        line['sortAt'] = 420 + index
    for pid in ids:
        eng.P[pid].update(start=435, end=825)
    tokens = seed(rotation, eng)
    for pid in ids[1:]:
        assert check_in(rotation, tokens, pid)['executed']
    advance(rotation, 435)
    settled()
    people = display(rotation)
    assert not people[ids[0]]['batchPreview']
    assert all(people[pid]['morningRest'] for pid in ids)
    assert [people[pid]['batchPreview']['entryPost'] for pid in ids[1:]] == ['A1', 'B0', 'A0']
    advance(rotation, 449)
    assigned = display(rotation)
    for pid in ids[1:]:
        assert assigned[pid]['batchResult']['reportAt'] == 450
        assert assigned[pid]['post'] == people[pid]['batchPreview']['entryPost']
    assert not assigned[ids[0]].get('batchResult')


def test_project_overlapping_batches_scheduled_changes_and_overflow():
    eng, ids = roster(5, widths=(2, 2))
    for i, pid in enumerate(ids):
        start = 810 if i < 4 else 815
        eng.P[pid].update(start=start, batchCheckedInFor=start)
    eng.line('A')['posts'][1].update(closeAt='13:28', closeMode=None)
    original = deepcopy(eng.d)
    starts = BP.upcoming_batches(eng.d, 805)
    assert starts == (810, 815)
    prediction = BP.project(json.dumps(eng.d), eng.S, starts)
    assert eng.d == original and not eng.h.events
    assert prediction[ids[3]]['restUntil'] == 824
    for at in (808, 809, 810, 814):
        F.tick(eng, at, advance_batches=True)
        for pid in ids:
            if eng.P[pid]['start'] - 1 == at:
                assert destination(prediction[pid]) == destination(eng.P[pid]['batchResult'])


def test_cold_read_queues_once_and_silent_clock_keeps_the_forecast(rotation, monkeypatch):
    eng, ids = roster(3, widths=(2, 1))
    tokens = seed(rotation, eng)
    for pid in ids:
        assert check_in(rotation, tokens, pid)['executed']
    settled()
    restart = S.Runtime()
    monkeypatch.setattr(S, 'RUNTIME', restart)
    calls = []
    project = BP.project

    def trace(*args):
        calls.append(current_thread().name)
        return project(*args)

    monkeypatch.setattr(BP, 'project', trace)
    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(lambda pid: phone(rotation, pid), ids * 4))
    settled()
    initial = display(rotation)
    publication = restart.version
    assert initial[ids[0]]['batchPreview']
    for t in (805.1, 806, 808.99):
        advance(rotation, t)
        assert phone(rotation, ids[0])['batchPreview'] == initial[ids[0]]['batchPreview']
    assert restart.version == publication and restart.draft_version == 0
    assert calls == ['rotation-batch-preview']


def test_live_dispatch_does_not_wait_for_projection_or_accept_a_late_result(rotation, monkeypatch):
    eng, ids = roster(2, widths=(2,))
    tokens = seed(rotation, eng)
    started, release = Event(), Event()
    original = BP.project

    def delayed(*args):
        started.set()
        assert release.wait(8)
        return original(*args)

    monkeypatch.setattr(BP, 'project', delayed)
    try:
        for pid in ids:
            assert check_in(rotation, tokens, pid)['executed']
        assert started.wait(5)
        advance(rotation, 809)
        actual = display(rotation)
        version = S.RUNTIME.version
        assert all(actual[pid]['batchResult'] and not actual[pid]['batchPreview'] for pid in ids)
    finally:
        release.set()
    settled()
    assert S.RUNTIME.version == version
    assert not S.RUNTIME.batch_previews.jobs
    assert all(not phone(rotation, pid)['batchPreview'] for pid in ids)


def test_returning_workers_are_projected_even_if_no_arrival_checks_in(rotation):
    eng, ids = roster(1, widths=(3,), returning=2)
    seed(rotation, eng)
    settled()
    assert not phone(rotation, ids[0])['batchPreview']
    verify_dispatch(rotation, ['9010001', '9010002'])


def test_registration_window_replaces_tentative_seats_and_keeps_confirmation(rotation):
    eng, ids = roster(2, widths=(2,))
    eng.d['lastTick'] = 790
    seed(rotation, eng)
    tentative = phone(rotation, ids[0])
    assert tentative['previewAssign'] and not tentative['canBatchCheckIn']
    advance(rotation, 795)
    before = phone(rotation, ids[0])
    assert before['canBatchCheckIn'] and not before['previewAssign']
    tokens = {ids[0]: before['confirmationTokens']['batch_check_in']}
    assert check_in(rotation, tokens, ids[0])['executed']
    settled()
    assert phone(rotation, ids[0])['batchPreview']
    assert not phone(rotation, ids[1])['previewAssign']
    assert check_in(rotation, tokens, ids[0])['duplicate']
    verify_dispatch(rotation, ids[:1])


def test_projection_failure_does_not_undo_check_in_or_skip_dispatch(rotation, monkeypatch, caplog):
    eng, ids = roster(2, widths=(2,))
    tokens = seed(rotation, eng)
    settled()

    def fail(*args):
        raise RuntimeError('simulated forecast failure')

    with monkeypatch.context() as patch:
        patch.setattr(BP, 'project', fail)
        assert check_in(rotation, tokens, ids[0])['executed']
        settled()
    assert 'simulated forecast failure' in caplog.text
    assert phone(rotation, ids[0])['batchCheckedIn']
    assert check_in(rotation, tokens, ids[1])['executed']
    settled()
    verify_dispatch(rotation, ids)


@pytest.mark.parametrize('reader_first', [False, True])
def test_retire_once_at_commit_even_if_replacement_fails_and_recovers(rotation, monkeypatch, reader_first):
    eng, ids = roster(3, widths=(3,))
    tokens = seed(rotation, eng)
    first = ids[0]
    check_in(rotation, tokens, first)
    settled()
    assert phone(rotation, first)['batchPreview']['entryPost'] == 'A0'
    runtime = S.RUNTIME
    old = runtime.personal_versions[first]
    began, release = Event(), Event()
    calls = []

    def fail(*args):
        calls.append(current_thread().name)
        began.set()
        assert release.wait(10)
        raise RuntimeError('projection unavailable')

    with monkeypatch.context() as patch:
        patch.setattr(BP, 'project', fail)
        if reader_first:
            # A read on a separate connection can observe SQLite's commit
            # before the writer has published personal refresh versions.
            jobs = runtime.batch_previews
            committed = jobs.committed
            observed = []

            def read_first(*args):
                observed.append(phone(rotation, first)['batchPreview'])
                return committed(*args)

            patch.setattr(jobs, 'committed', read_first)
        try:
            assert check_in(rotation, tokens, ids[1])['executed']
            retired = runtime.personal_versions[first]
            assert retired == runtime.version > old
            assert check_in(rotation, tokens, ids[2])['executed']
            assert runtime.personal_versions[first] == retired
            if reader_first:
                assert observed == [None, None]
            assert began.wait(5)
            assert not phone(rotation, first)['batchPreview']
            assert not display(rotation)[first]['batchPreview']
        finally:
            release.set()
        settled()
        assert 2 <= len(calls) <= 3
        assert runtime.personal_versions[first] == retired
    # A board read of the same paused minute must not keep a failed cached view.
    assert not display(rotation, True)[first]['batchPreview']
    settled()
    assert runtime.personal_versions[first] > retired
    assert phone(rotation, first)['batchPreview']['entryPost'] == 'A2'
    verify_dispatch(rotation, ids)


def test_transient_forecast_failure_retries_without_any_reader(rotation, monkeypatch):
    eng, ids = roster(1, widths=(2,))
    tokens = seed(rotation, eng)
    settled()
    original = BP.project
    attempts = []

    def transient(*args):
        attempts.append(current_thread().name)
        if len(attempts) == 1:
            raise RuntimeError('one failed attempt')
        return original(*args)

    monkeypatch.setattr(BP, 'project', transient)
    assert check_in(rotation, tokens, ids[0])['executed']
    saved = snapshot(rotation)
    settled()
    assert attempts == ['rotation-batch-preview'] * 2
    assert snapshot(rotation) == saved
    verify_dispatch(rotation, ids)


@pytest.mark.parametrize('recovery', ['phone', 'cached_screen', 'quiet_tick', 'cold_read'])
def test_worker_start_failure_is_nonfatal_and_recoverable(rotation, monkeypatch, recovery):
    eng, ids = roster(2, widths=(3,))
    a, b = ids
    tokens = seed(rotation, eng)
    assert check_in(rotation, tokens, a)['executed']
    settled()
    previous = S.RUNTIME.personal_versions[a]
    if recovery == 'cold_read':
        assert check_in(rotation, tokens, b)['executed']
        settled()
        monkeypatch.setattr(S, 'RUNTIME', S.Runtime())

    class UnavailableThread:
        def __init__(self, **kwargs):
            pass

        def start(self):
            raise RuntimeError('cannot start forecast worker')

    jobs = S.RUNTIME.batch_previews
    with monkeypatch.context() as patch:
        patch.setattr(BP, 'Thread', UnavailableThread)
        if recovery != 'cold_read':
            assert check_in(rotation, tokens, b)['executed']
            assert S.RUNTIME.personal_versions[a] > previous
            assert check_in(rotation, tokens, b)['duplicate']
        assert not phone(rotation, a)['batchPreview']
        assert not display(rotation)[a]['batchPreview']
        assert len(jobs.pending) == 1 and not jobs.running
    if recovery == 'quiet_tick':
        advance(rotation, 806)
    elif recovery == 'cached_screen':
        display(rotation, True)
    else:
        phone(rotation, a)
    settled()
    assert not jobs.pending
    assert phone(rotation, a)['batchPreview']['entryPost'] == 'A1'
    verify_dispatch(rotation, ids)


@pytest.mark.parametrize('break_state', ['rest', 'meal'])
def test_returning_worker_never_shows_individual_entry_while_pending(rotation, monkeypatch, break_state):
    eng, ids = roster(2, widths=(3,), returning=1)
    worker = '9010002'
    eng.P[worker].update(state=break_state, breakKind=break_state)
    tokens = seed(rotation, eng)
    settled()
    began, release = Event(), Event()
    original = BP.project

    def delayed(*args):
        began.set()
        assert release.wait(10)
        return original(*args)

    monkeypatch.setattr(BP, 'project', delayed)
    try:
        for pid in ids:
            check_in(rotation, tokens, pid)
        assert began.wait(5)
        saved = snapshot(rotation)
        # The engine still owns the original task. Only the displayed destination is hidden.
        assert json.loads(saved[1])['persons'][worker]['assign']
        with rotation.factory() as db, S.committed_read(db):
            member = S.committed_member_payload(db, rotation.attraction_id, worker)
        assert member['line'] is None
        assert not any(n['status'] == 'open' and '预计去' in n['title'] for n in member['notices'])
        for p in (member['person'], display(rotation)[worker], display(rotation, True)[worker]):
            assert p['readyAt'] == 810 and not p['canDepart']
            assert not p['assign'] and not p['task'] and not p['departureRoutes']
            assert not p['batchPreview'] and not p['previewAssign']
    finally:
        release.set()
    settled()
    assert snapshot(rotation) == saved
    with rotation.factory() as db, S.committed_read(db):
        member = S.committed_member_payload(db, rotation.attraction_id, worker)
    assert member['person']['batchPreview']['entryPost'] == 'A2'
    assert not any(n['status'] == 'open' and '预计去' in n['title'] for n in member['notices'])
    verify_dispatch(rotation, [worker, *ids])


def test_other_breaks_and_actionable_tasks_are_not_masked(rotation, monkeypatch):
    eng, ids = roster(1, widths=(3, 3), returning=2)
    ready, later = '9010001', '9010002'
    eng.P[ready]['readyAt'] = 805
    eng.P[later]['readyAt'] = 811
    tokens = seed(rotation, eng)
    settled()
    before = phone(rotation, ready)
    assert before['canDepart'] and before['task']
    monkeypatch.setattr(S.RUNTIME.batch_previews, 'delay', 1)
    check_in(rotation, tokens, ids[0])
    current = phone(rotation, ready)
    assert current['canDepart'] and current['confirmationTokens'] == before['confirmationTokens']
    assert phone(rotation, later)['assign']
    settled()


def test_pending_batch_keeps_reserved_timed_relief():
    eng, ids = roster(1, widths=(2, 2), returning=1)
    eng.P['A0']['absences'] = [dict(start=810, end=865, label='TR')]
    worker = eng.P['9010001']
    F.plan(eng, 805)
    assert F.timed_relief_owners(eng, 809) == {'A0': worker['pid']}
    eng._pending_batches = (810,)
    view = API.person_view(eng, worker, 805, personal=True, include_meal_options=False)
    assert not view['canDepart'] and view['task'] and view['assign']['target'] == 'A0'
    eng.P[ids[0]]['batchCheckedInFor'] = 810
    F.run_batch(eng, 809, 810, [eng.P[ids[0]]])
    assert worker['assign']['target'] == 'A0' and not worker.get('batchResult')


@pytest.mark.parametrize('source', ['missing', 'restart', 'stored', 'formal'])
def test_0730_relief_uses_committed_history_outside_sign_in(rotation, request, monkeypatch, source):
    """No 07:15 replacement. Same-shift peers need actual completions to break the tie."""
    r = request.getfixturevalue('formal_rotation') if source == 'formal' else rotation
    eng, ids = roster(3, widths=(1, 1))
    eng.d.update(lastTick=445)
    eng.d.pop('push7History')
    for index, line in enumerate(eng.d['lines']):
        line.update(sortAt=420 + index)
        eng.P[line['id'] + '0'].update(start=420, flags=['7点岗'], lineStart=420)
    eng.d['plan'].update(seven={'A#0': 'A0', 'B#0': 'B0'}, push7=[], push7Targets={})
    for pid in ids:
        eng.P[pid].update(start=450, end=960)
    with r.factory() as db, S.transaction(db):
        event = S.tables_for(db).RotationEvent
        for pid, day in [(ids[0], '2026-10-01'), (ids[0], '2026-10-02'), (ids[1], '2026-10-03')]:
            db.add(event(attraction_id=r.attraction_id, work_date=day, minute=434, event_type='depart',
                         employee_no=pid, actor_type='employee', actor_name='test', detail_json='{"purpose":"push7"}'))
    if source == 'stored':
        eng.d['push7History'] = {}  # An explicitly frozen empty snapshot takes precedence.
    original, calls = S.completed_push7, []

    def trace(db, aid, day):
        calls.append((current_thread().name, bool(db.info.get('rotation_formal')), aid, day))
        return original(db, aid, day)

    tokens = seed(r, eng)
    runtime = getattr(r, 'runtime', S.RUNTIME)
    settled(runtime)
    with monkeypatch.context() as patch:
        patch.setattr(S, 'completed_push7', trace)
        simultaneous_signs(r, ids, tokens)
        settled(runtime)
        if source == 'restart':
            runtime = S.Runtime()
            monkeypatch.setattr(S, 'RUNTIME', runtime)
            calls.clear()
            assert not phone(r, ids[0])['batchPreview']
            settled(runtime)
        expected = {pid: destination(phone(r, pid)['batchPreview']) for pid in ids}
        assert bool(calls) == (source != 'stored')
        assert all(call == ('rotation-batch-preview', source == 'formal', r.attraction_id, DAY) for call in calls)
    advance(r, 449)
    actual = display(r)
    assert expected == {pid: destination(actual[pid]['batchResult']) for pid in ids}
    assert [expected[pid][0] for pid in ids] == (['A', 'B', None] if source == 'stored' else [None, 'B', 'A'])


@pytest.mark.parametrize('ready', [809, 810])
@pytest.mark.parametrize('cold', [False, True])
def test_cutoff_without_dispatch_commit_masks_only_batch_return(formal_rotation, monkeypatch, ready, cold):
    from app.rotation.participation import pending_formal_steps

    r = formal_rotation
    eng, ids = roster(2, widths=(3,), returning=1)
    worker = '9010002'
    eng.P[worker]['readyAt'] = ready
    tokens = seed(r, eng)
    simultaneous_signs(r, ids, tokens)
    settled(r.runtime)
    assert phone(r, worker)['batchPreview']['entryPost'] == 'A2'
    if cold:
        from app.rotation import namespace
        monkeypatch.setattr(namespace, '_runtime', S.Runtime())
    # Readers can cross the deadline while SQLite still exposes the previous commit.
    with monkeypatch.context() as patch:
        patch.setattr(S, 'clock_now', lambda cfg: (DAY, 809))
        with r.factory() as db, S.committed_read(db):
            member = S.committed_member_payload(db, r.attraction_id, worker, todo_scopes={r.attraction_id})
            count = pending_formal_steps(db, worker, None, attraction_ids={r.attraction_id})
        assert count == member['rotation_todo_count'] == 0
        assert not member['line']
        assert not any(n['status'] == 'open' and n['kind'] in ('depart', 'rest') for n in member['notices'])
        for p in (member['person'], display(r)[worker], display(r, True)[worker]):
            assert not p['canDepart'] and 'depart' not in p['confirmationTokens']
            assert not p['task'] and not p['assign'] and not p['departureRoutes']
    advance(r, 809)
    advance(r, 809)
    assert phone(r, worker)['batchResult']['post'] == 'A2'
    with r.factory() as db:
        assert db.query(S.tables_for(db).RotationEvent).filter_by(work_date=DAY, event_type='depart').count() == 3


@pytest.mark.parametrize('cold', [False, True])
def test_window_open_retires_individual_route_even_if_trial_fails(rotation, monkeypatch, cold):
    eng, ids = roster(2, widths=(3,), returning=1)
    worker = '9010002'
    eng.d['lastTick'] = 794
    seed(rotation, eng)
    settled()
    assert phone(rotation, worker)['task']['entryPost'] == 'A0'
    if cold:
        S.RUNTIME.personal_views.clear()
    previous = S.RUNTIME.personal_versions[worker]

    def fail(*args):
        raise RuntimeError('no new projection')

    with monkeypatch.context() as patch:
        patch.setattr(BP, 'project', fail)
        advance(rotation, 795)
        version = S.RUNTIME.personal_versions[worker]
        assert version == S.RUNTIME.version > previous
        assert not phone(rotation, worker)['assign']
        for pid in ids:
            check_in(rotation, {pid: phone(rotation, pid)['confirmationTokens']['batch_check_in']}, pid)
        settled()
        assert S.RUNTIME.personal_versions[worker] == version
    phone(rotation, worker)
    settled()
    assert S.RUNTIME.personal_versions[worker] > version
    assert phone(rotation, worker)['batchPreview']['entryPost'] == 'A2'


def test_adjacent_preview_keeps_a_hold_staged_before_check_in(rotation):
    eng, ids = roster(2, widths=(3,))
    signing, later = ids
    eng.P[later].update(start=825)
    tokens = seed(rotation, eng)
    before = phone(rotation, later)['previewAssign']
    assert before['entryPost'] == 'A0'
    version = S.RUNTIME.personal_versions.get(later, 0)
    with rotation.factory() as db, S.transaction(db):
        S.do_live_action(db, rotation.attraction_id, 'test', dict(
            action='post_hold', pid='A0', line='A', i=0, on=True, reason='现场'))
        S.do_live_action(db, rotation.attraction_id, 'test', dict(
            action='batch_check_in', pid=signing, confirmation_token=tokens[signing]))
    settled()
    after = phone(rotation, later)['previewAssign']
    assert after['entryPost'] == 'A1'
    assert S.RUNTIME.personal_versions[later] > version
    assert S.RUNTIME.personal_views[(rotation.attraction_id, DAY)][later][2]['previewAssign'] == after
    verify_dispatch(rotation, [signing])


def simultaneous_signs(r, ids, tokens):
    gate = Barrier(len(ids) + 1, timeout=20)

    def sign(pid):
        gate.wait()
        start = perf_counter()
        assert check_in(r, tokens, pid)['executed']
        return (perf_counter() - start) * 1000

    with ThreadPoolExecutor(max_workers=len(ids)) as pool:
        jobs = [pool.submit(sign, pid) for pid in ids]
        start = perf_counter()
        gate.wait()
        times = [job.result(timeout=30) for job in jobs]
    return (perf_counter() - start) * 1000, sorted(times)


def test_peak_sign_ins_while_earlier_batch_waits_for_history(rotation, monkeypatch):
    """Hold the first historical lookup open and finish another 60 arrivals before releasing it."""
    eng, ids = roster(62, widths=(4, 5, 5, 5, 5, 5, 4, 4), total=168)
    eng.d.update(lastTick=445)
    eng.d.pop('push7History')
    eng.P['A0'].update(start=420, flags=['7点岗'], lineStart=420)
    eng.d['plan'].update(seven={'A#0': 'A0'}, push7=[], push7Targets={})
    for index, line in enumerate(eng.d['lines']):
        line.update(sortAt=420 + index)
    for pid in ids:
        eng.P[pid].update(start=450, end=960)
    with rotation.factory() as db, S.transaction(db):
        db.add(RotationEvent(attraction_id=rotation.attraction_id, work_date='2026-10-03', minute=434,
                             event_type='depart', employee_no=ids[0], actor_type='employee',
                             actor_name='test', detail_json='{"purpose":"push7"}'))
    tokens = seed(rotation, eng)
    entered, release = Event(), Event()
    calls = []
    original = S.completed_push7

    def slow_history(db, aid, day):
        calls.append(current_thread().name)
        if len(calls) == 1:
            entered.set()
            assert release.wait(25)
        return original(db, aid, day)

    with monkeypatch.context() as patch:
        patch.setattr(S, 'completed_push7', slow_history)
        try:
            for pid in ids[:2]:
                assert check_in(rotation, tokens, pid)['executed']
            assert entered.wait(5)
            elapsed, times = simultaneous_signs(rotation, ids[2:], tokens)
            assert calls == ['rotation-batch-preview']
            assert all(p['batchCheckedIn'] and not p['batchPreview']
                       for pid, p in display(rotation, True).items() if pid in ids)
        finally:
            release.set()
        settled()
        assert calls == ['rotation-batch-preview'] * 2
    projected = display(rotation)
    expected = {pid: destination(projected[pid]['batchPreview']) for pid in ids}
    assert sum(bool(pos[0]) for pos in expected.values()) == 37
    advance(rotation, 449)
    advance(rotation, 449)
    actual = display(rotation, True)
    assert {pid: destination(actual[pid]['batchResult']) for pid in ids} == expected
    with rotation.factory() as db:
        events = db.query(RotationEvent).filter_by(work_date=DAY)
        assert events.filter_by(event_type='batch_check_in').count() == 62
        departures = events.filter_by(event_type='depart').all()
        assert len(departures) == 37
        assert [e.employee_no for e in departures if json.loads(e.detail_json)['purpose'] == 'push7'] == [ids[1]]
    print(f'07:30 blocked history + 60 arrivals: all={elapsed:.1f}ms p95={times[56]:.1f}ms')


def test_concurrent_displays_between_batch_flush_and_commit(rotation, monkeypatch):
    """A slow writer cannot expose the individual entry post to readers at the deadline."""
    eng, ids = roster(30, widths=(4, 5, 5, 5, 5, 5, 4, 4), total=168, returning=7)
    returning = [str(9010000 + i) for i in range(30, 37)]
    for i, pid in enumerate(returning):
        eng.P[pid]['readyAt'] = 809 if i % 2 == 0 else 810
    tokens = seed(rotation, eng)
    simultaneous_signs(rotation, ids, tokens)
    settled()
    workers = returning + ids
    before = display(rotation)
    expected = {pid: destination(before[pid]['batchPreview']) for pid in workers}
    staged, release = Event(), Event()
    monkeypatch.setattr(S, 'clock_now', lambda cfg: (DAY, 809))

    def dispatch():
        with rotation.factory() as db, S.transaction(db):
            row = S.day_row(db, rotation.attraction_id, DAY)
            S.advance(db, S.load_config(db, rotation.attraction_id), row, S.day_state(row), 809)
            db.flush()
            staged.set()
            assert release.wait(25)

    def read(index):
        if index % 5 == 0:
            people = display(rotation, screen=index % 10 == 0)
            rows = [people[pid] for pid in returning]
        else:
            rows = [phone(rotation, returning[index % len(returning)])]
        for p in rows:
            assert not p['canDepart'] and 'depart' not in p['confirmationTokens']
            assert not p.get('batchResult') and not p['task'] and not p['assign']

    with ThreadPoolExecutor(13) as pool:
        writer = pool.submit(dispatch)
        try:
            assert staged.wait(8)
            list(pool.map(read, range(60)))
        finally:
            release.set()
        writer.result(timeout=10)
        views = list(pool.map(lambda pid: phone(rotation, pid), workers))
    assert {p['pid']: destination(p['batchResult']) for p in views} == expected


@pytest.mark.parametrize('count', [30, 50, 60])
def test_peak_check_in_and_shared_reads(rotation, monkeypatch, count):
    widths = (4,) * 6 if count == 50 else (4, 5, 5, 5, 5, 5, 4, 4)
    eng, ids = roster(count, widths=widths, total=168)
    tokens = seed(rotation, eng)
    original = BP.project
    calls = []

    def trace(*args):
        calls.append(current_thread().name)
        return original(*args)

    monkeypatch.setattr(BP, 'project', trace)
    elapsed, times = simultaneous_signs(rotation, ids, tokens)
    settled()
    simulations = len(calls)
    assert 0 < simulations < count and set(calls) == {'rotation-batch-preview'}
    with ThreadPoolExecutor(max_workers=8) as pool:
        views = list(pool.map(lambda pid: phone(rotation, pid), ids))
    assert all(p['batchCheckedIn'] and p['batchPreview'] and not p.get('batchResult') for p in views)
    assert sum(bool(p['batchPreview']['line']) for p in views) == min(count, sum(widths))
    assert len(calls) == simulations
    with rotation.factory() as db:
        assert db.query(RotationEvent).filter_by(event_type='batch_check_in').count() == count
        assert db.query(RotationEvent).filter_by(event_type='depart').count() == 0
    print(f'peak {count}: all={elapsed:.1f}ms p95={times[ceil(count*.95)-1]:.1f}ms trials={simulations}')
    verify_dispatch(rotation, ids)


@pytest.mark.parametrize('first,second,tentative', [(30, 0, 1), (30, 0, 30), (30, 30, 30)])
def test_adjacent_shifts_do_not_plan_inside_concurrent_check_ins(rotation, monkeypatch, first, second, tentative):
    """13:30 and 13:35 can sign together. 13:45 still has its 20-minute preview."""
    n = first + second
    eng, ids = roster(n, widths=(4, 5, 5, 5, 5, 5, 4, 4), total=168)
    for pid in ids[first:]:
        eng.P[pid].update(start=815)
    adjacent = [str(9010000 + i) for i in range(n, n + tentative)]
    for pid in adjacent:
        eng.P[pid].update(start=825)
    tokens = seed(rotation, eng)
    settled()
    before = phone(rotation, adjacent[0])
    assert not before['canBatchCheckIn'] and before['previewAssign']
    versions = {pid: S.RUNTIME.personal_versions.get(pid) for pid in adjacent}
    if tentative == 1:
        S.RUNTIME.personal_views.clear()  # A cold notification baseline must not replan either.
    calls, trials = [], []
    old, project = F.shift_previews, BP.project

    def shift(*args, **kwargs):
        calls.append(current_thread().name)
        return old(*args, **kwargs)

    def trial(*args):
        trials.append(current_thread().name)
        return project(*args)

    with monkeypatch.context() as patch:
        patch.setattr(F, 'shift_previews', shift)
        patch.setattr(BP, 'project', trial)
        elapsed, times = simultaneous_signs(rotation, ids, tokens)
        settled()
        assert not calls
        assert 0 < len(trials) < n and set(trials) == {'rotation-batch-preview'}
        with ThreadPoolExecutor(8) as readers:
            views = list(readers.map(lambda pid: phone(rotation, pid), ids))
        assert not calls and all(v['batchCheckedIn'] and v['batchPreview'] for v in views)
    assert {pid: S.RUNTIME.personal_versions.get(pid) for pid in adjacent} == versions
    assert phone(rotation, adjacent[0])['previewAssign'] == before['previewAssign']
    expected = {p['pid']: destination(p['batchPreview']) for p in views}
    for cutoff, cohort in [(809, ids[:first]), (814, ids[first:])]:
        if not cohort:
            continue
        advance(rotation, cutoff)
        advance(rotation, cutoff)
        actual = display(rotation)
        for pid in cohort:
            assert destination(actual[pid]['batchResult']) == expected[pid]
            assert not actual[pid]['batchPreview']
    with rotation.factory() as db:
        assert db.query(RotationEvent).filter_by(event_type='batch_check_in').count() == n
        assert db.query(RotationEvent).filter_by(event_type='depart').count() == n
    print(f'adjacent {first}+{second} / {tentative}: all={elapsed:.1f}ms '
          f'p95={times[ceil(n*.95)-1]:.1f}ms trials={len(trials)}')
    settled()
