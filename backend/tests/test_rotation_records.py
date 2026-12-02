"""Read-only rotation record queries against an isolated SQLite database."""
import json
import pytest

from app.rotation import records, service as S
from app.rotation.access import RotationActor
from app.rotation.namespace import tables_for
from app.v2_models import Employee
from test_rotation_transaction_boundaries import DAY, formal_rotation, rotation
from test_rotation_forecast_api import act, current


def write_event(db, aid, typ, pid, minute, *, actor='系统', kind='system', actor_id=None, data=None, work_date=DAY):
    event = tables_for(db).RotationEvent(attraction_id=aid, work_date=work_date, minute=minute, actor_type=kind,
                                         actor_id=actor_id, actor_name=actor, event_type=typ, employee_no=pid,
                                         detail_json=json.dumps(data) if data else None)
    db.add(event)
    db.flush()
    return event.id


def test_operator_search_and_cursor_keep_account_and_subject_separate(formal_rotation):
    with formal_rotation.factory() as db:
        aid = formal_rotation.attraction_id
        one = Employee(employee_no='0000101', name='同名', attraction_id=aid)
        two = Employee(employee_no='0000202', name='同名', attraction_id=aid)
        db.add_all([one, two])
        db.flush()
        def op(account, pid, **options):
            return write_event(db, aid, 'pool_move', pid, 600, actor=account.name, kind='employee',
                               actor_id=account.id, **options)
        original = op(one, '2')
        op(two, '1')
        op(one, '1', data={'rotation_actor_no':'0000999'})
        write_event(db, aid, 'workflow_checkpoint', '1', 600, actor='同名', kind='employee', actor_id=one.id)
        write_event(db, aid, 'forecast_timeout', '1', 601)
        op(two, '2', work_date='2026-10-05')
        write_event(db, aid + 100, 'other', '1', 603, actor='别圈', kind='employee', actor_id=two.id)
        hits = records.actors(db, aid, DAY, '同名')
        assert len(hits) == 2 and len({r['key'] for r in hits}) == 2
        assert records.actors(db, aid, DAY, '%') == []
        assert records.actors(db, aid, DAY, '别圈') == []
        choice = records.actors(db, aid, DAY, '999')[0]
        page = records.event_page(db, aid, DAY, 'account', choice['key'], '', None, 1)
        item = page['items'][0]
        assert item['actor_no'] == '0000999' and item['employee_no'] == '1' and item['recorded_at']
        older = records.event_page(db, aid, DAY, 'account', choice['key'], '', page['next_before_id'], 1)
        assert older['next_before_id'] is None
        assert [(r['id'], r['actor_no'], r['employee_no']) for r in older['items']] == [(original, '0000101', '2')]
        assert len(records.event_page(db, aid, DAY, 'account', '', '', None, 20)['items']) == 3
        assert len(records.event_page(db, aid, DAY, 'all', '', '1', None, 20)['items']) == 3


def test_cross_day_operator_activity_uses_real_time_then_id(formal_rotation):
    from datetime import datetime
    with formal_rotation.factory() as db:
        aid = formal_rotation.attraction_id
        older_day = '2026-10-03'
        event = tables_for(db).RotationEvent
        ids = []
        for typ, day, hour in [('manual_swap', DAY, 14), ('post_schedule', older_day, 15),
                               ('mode101_start', DAY, 13), ('mode101_target', older_day, 15)]:
            key = write_event(db, aid, typ, '1', 500, actor='甲主管', kind='employee', actor_id=97, work_date=day)
            db.get(event, key).created_at = datetime(2026, 10, 5, hour)
            ids.append(key)
        write_event(db, aid + 1, 'post_schedule', '1', 600, actor='别圈', kind='employee', actor_id=97)
        db.flush()
        actor = records.actors(db, aid, None, '甲')[0]['key']
        first = records.event_page(db, aid, None, 'account', actor, '', None, 2)
        second = records.event_page(db, aid, None, 'account', actor, '', first['next_before_id'], 2)
        assert [r['id'] for r in first['items'] + second['items']] == [ids[3], ids[1], ids[0], ids[2]]
        assert first['items'][0]['work_date'] == older_day and second['next_before_id'] is None


def test_temporary_actor_is_never_assumed_to_be_the_affected_employee(formal_rotation):
    with formal_rotation.factory() as db:
        aid = formal_rotation.attraction_id
        hooks = S.DbHooks(db, aid, DAY)
        actor = RotationActor('member', '临时员工', member_employee_no='9001001', formal=True, temporary=True)
        hooks.log('depart', actor, '9001002', 'A', '入口', {})
        write_event(db, aid, 'pool_move', '9001002', 600, kind='temporary', actor='旧账号')
        db.flush()
        items = records.event_page(db, aid, DAY, 'account', '', '', None, 20)['items']
        assert [(r['actor_no'], r['employee_no']) for r in items] == [(None,'9001002'),('9001001','9001002')]
        assert records.actors(db, aid, DAY, '9001002') == []


def test_exceptions_link_exact_occurrence_across_midnight_and_keep_resolution_evidence(formal_rotation):
    with formal_rotation.factory() as db:
        aid = formal_rotation.attraction_id
        T = tables_for(db)
        sample = {'pid':'1','at':1420,'name':'员工1','line':'A','reason':'迟到',
                  'reportedAt':1428,'status':'manager_resolved','resolvedAt':1444}
        rows = [sample, {'pid':'1','at':1452,'name':'员工1','status':'pending'}]
        db.add(T.RotationDay(attraction_id=aid, work_date=DAY, status='ended',
                             state_json=json.dumps({'exceptionReports':rows})))
        write_event(db, aid, 'forecast_timeout', '1', 1420,
                    data={'at':1420,'allowedAt':1419,'deadlineAt':1420,'assignment':{'line':'A','why':'顺推加岗'}})
        write_event(db, aid, 'exception_report', '1', 1428, actor='员工1', kind='temporary',
                    data={**sample,'status':'reported','resolvedAt':None})
        write_event(db, aid, 'pool_move', '1', 1444, actor='主管', kind='employee',
                    data={'rotation_actor_no':'1000000','endedException':{'at':1420},'pool':'away'})
        write_event(db, aid, 'forecast_timeout', '1', 1452, data={'at':1452,'assignment':{}})
        write_event(db, aid, 'exception_report', '2', 1445, actor='员工2', kind='temporary',
                    data={'at':1442,'reason':'已到岗','status':'self_resolved','reportedAt':1445,'resolvedAt':1445})
        first = records.exception_page(db, aid, DAY, '', '', 0, 1)
        assert (first['total'],first['people_count'],first['next_offset']) == (3,2,1)
        grouped = records.exception_page(db, aid, DAY, '', '', 0, 1, group_people=True)
        assert [p['pid'] for p in grouped['choices']] == ['1','2']
        assert [i['at'] for i in grouped['items'][0]['incidents']] == [1452,1420]
        assert grouped['next_offset'] == 1 and grouped['people_count'] == 2
        assert first['items'][0]['resolved_at'] is None and first['items'][0]['at'] == 1452
        old = records.exception_page(db, aid, DAY, '1', 'manager_resolved', 0, 20)['items'][0]
        assert (old['reason'],old['resolved_at'],old['handler_no'],old['resolution']) == ('迟到',1444,'1000000','移至圈外')
        assert old['deadline_at'] == 1420 and old['description'] == '顺推加岗' and old['line'] == 'A'
        own = records.exception_page(db, aid, DAY, '', 'self_resolved', 0, 20)['items'][0]
        assert own['handler_no'] == '2' and own['handler'] == '员工2'


def test_older_task_timeout_cases_only_list_verified_roots_and_times(formal_rotation):
    with formal_rotation.factory() as db:
        aid = formal_rotation.attraction_id
        write_event(db, aid, 'task_timeout', '1', 600, data={'task':'a'})
        write_event(db, aid, 'timeout_case_open', '2', 604, data={'case':'old','people':['2','3']})
        write_event(db, aid, 'timeout_case_open', '2', 606, data={'case':'old','people':['2','3','4']})
        write_event(db, aid, 'timeout_case_resolved', None, 615, actor='老主管', kind='employee', data={'case':'old'})
        page = records.exception_page(db, aid, DAY, '', '', 0, 20)
        assert [(r['employee_no'],r['at'],r['resolved_at'],r['status']) for r in page['items']] == [
            ('2',604,615,'manager_resolved'),('1',600,None,'unknown')]
        assert records.exception_page(db, aid, DAY, '2', '', 0, 20)['items'][0]['handler'] == '老主管'


def test_repeated_resets_preserve_only_proven_account_operations_and_stable_ids(formal_rotation):
    aid = formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        manager = RotationActor('supervisor', '主管', formal=True, member_employee_no='9000011')
        generate = {'action': 'draft_generate', 'date': DAY}
        S.do_draft_action(db, aid, manager, generate)
        with S.transaction(db):
            swap = write_event(db, aid, 'draft_set', '1', 250, actor='旧主管', kind='supervisor',
                               data={'rotation_actor_no':'9000022','involved_people':['1','12']})
            write_event(db, aid, 'automatic', '2', 253)
            write_event(db, aid, 'workflow_checkpoint', '1', 254, actor='旧主管', kind='supervisor')
        S.do_draft_action(db, aid, manager, generate)
        S.do_draft_action(db, aid, manager, {'action':'publish', 'date':DAY})
        with pytest.raises(S.ActionError):
            S.do_draft_action(db, aid, manager, generate)
        S.do_draft_action(db, aid, manager, {**generate, 'force':True, 'restore_initial':True}, audit_minute=1470)
        S.do_draft_action(db, aid, manager, generate)
        all_account = records.event_page(db, aid, DAY, 'account', '', '', None, 40)['items']
        kinds = [r['type'] for r in all_account]
        assert kinds.count('draft_generate') == 1 and kinds.count('draft_regenerate') == 2
        reopen, = [r for r in all_account if r['type'] == 'draft_reopen']
        assert reopen['minute'] == 1470 and reopen['actor_no'] == '9000011'
        assert 'automatic' not in kinds and 'workflow_checkpoint' not in kinds
        live_events = records.event_page(db, aid, DAY, 'all', '', '', None, 40)['items']
        assert [r['type'] for r in live_events] == ['draft_regenerate']
        choice, = records.actors(db, aid, DAY, '0022')
        record, = records.event_page(db, aid, DAY, 'account', choice['key'], '12', None, 40)['items']
        assert record['id'] == swap and record['employee_no'] == '1'
        assert record['archived_run'] and not all_account[0]['archived_run']
        assert not records.event_page(db, aid, DAY, 'account', choice['key'], '2', None, 40)['items']
        ids, before = [], None
        while True:
            page = records.event_page(db, aid, DAY, 'account', '', '', before, 2)
            ids.extend(r['id'] for r in page['items'])
            before = page['next_before_id']
            if before is None:
                break
        assert ids == sorted(set(ids), reverse=True) == [r['id'] for r in all_account]
        # A failed commit must roll back the marker, archive copy, and operational reset together.
        with pytest.raises(RuntimeError):
            with S.transaction(db):
                S.do_draft_action(db, aid, manager, generate)
                raise RuntimeError('transaction aborted')
        assert records.event_page(db, aid, DAY, 'account', '', '', None, 40)['items'] == all_account
        assert records.event_page(db, aid, DAY, 'all', '', '', None, 40)['items'] == live_events


def test_timeout_then_sick_leave_retains_the_entry_post_and_manager_resolution(current):
    aid = current.attraction_id
    with current.factory() as db, S.transaction(db):
        S.set_sim_clock(S.load_config(db, aid), DAY, 601, paused=True)
    S.tick_attraction(aid)
    actor = RotationActor('supervisor', '值班主管', member_employee_no='9000011', formal=True)
    act(current, {'action':'sick','pid':'5'}, actor)
    with current.factory() as db:
        item, = records.exception_page(db, aid, DAY, '5', '', 0, 20)['items']
        assert item['at'] == item['resolved_at'] == 601 and item['post']
        assert (item['status'],item['handler_no'],item['resolution']) == ('manager_resolved','9000011','安排病假')


@pytest.mark.parametrize('regenerator', ['manual', 'system'])
def test_discard_archives_only_abandoned_draft_edits(formal_rotation, regenerator):
    aid = formal_rotation.attraction_id
    with formal_rotation.factory() as db:
        manager = RotationActor('supervisor', '主管', formal=True, member_employee_no='9000011')
        generate = {'action':'draft_generate','date':DAY}
        S.do_draft_action(db, aid, manager, generate)
        with S.transaction(db):
            write_event(db, aid, 'draft_person', '1', 250, actor='编辑人', kind='employee', actor_id=11)
            write_event(db, aid, 'roster_upload', None, 250, actor='导入人', kind='employee', actor_id=22)
        S.do_draft_action(db, aid, manager, {'action':'draft_discard','date':DAY})
        def events(scope):
            return records.event_page(db, aid, DAY, scope, '', '', None, 20)['items']
        assert [r['type'] for r in events('all')] == ['draft_discard','roster_upload']
        history = {r['type']: r['archived_run'] for r in events('account')}
        assert history == dict(draft_discard=False,roster_upload=False,draft_person=True,draft_generate=True)
        S.do_draft_action(db, aid, manager if regenerator == 'manual' else 'system', generate)
        assert [r['type'] for r in events('all')] == ['draft_generate','roster_upload']
        assert next(r for r in events('account') if r['type'] == 'draft_discard')['archived_run']
        assert len([r for r in events('account') if r['type'] == 'draft_generate']) == (2 if regenerator == 'manual' else 1)
