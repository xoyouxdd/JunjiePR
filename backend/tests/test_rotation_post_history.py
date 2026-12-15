import base64
import json
import zlib

from app.rotation.post_history import occupancy
from app.rotation.request_lanes import request_lane


def snapshot(minute, pid=None, since=None, line='A', name='分组1'):
    post = dict(key='slot', name=name, occ=pid, since=since, entrySortAt=300)
    people = {pid: dict(name=pid, state='onpost')} if pid else {}
    state = dict(persons=people, lines=[dict(id=line, posts=[post])])
    return minute, base64.b64encode(zlib.compress(json.dumps(dict(state=state)).encode()))


def test_batch_effective_time_rename_transfer_and_unknown_end():
    assert request_lane('/api/rotation-board/records/posts', 'GET') == 'history'
    result = occupancy([snapshot(500), snapshot(510, '甲', 510), snapshot(539, '乙', 540),
                        snapshot(545, '乙', 540, name='分组一'), snapshot(550, '乙', 540, line='B'),
                        snapshot(560, '丙', 560, line='B')], None)
    rows = result['rows']
    assert [(r['line'], r['name'], r['start'], r['end']) for r in rows] == [
        ('A', '甲', 510, 540), ('A', '乙', 540, 545), ('A', '乙', 545, 550),
        ('B', '乙', 550, 560), ('B', '丙', 560, None)]
    assert rows[1]['post'] == '分组1' and rows[1]['renamedEnd']
    assert rows[2]['post'] == '分组一' and rows[2]['renamed']
    assert not rows[-1]['ongoing']


def test_damaged_gap_and_same_instant_replacement():
    result = occupancy([snapshot(500, '甲', 450), (510, 'bad'), snapshot(515, '乙', 500),
                        snapshot(539, '丙', 540), snapshot(539, '丁', 540)], 570)
    assert result['incomplete']
    first, second, last = result['rows']
    assert not first['known'] and first['end'] is None
    assert first['lastSeen'] == 500
    assert not second['known'] and second['start'] == 515
    assert last['name'] == '丁' and last['ongoing']


def test_pending_batch_does_not_hide_current_occupant():
    result = occupancy([snapshot(500), snapshot(510, '甲', 510), snapshot(539, '乙', 540)], 539.5)
    row, = result['rows']
    assert row['name'] == '甲' and row['ongoing'] and row['end'] is None


def test_batch_moves_are_reconciled_with_final_snapshot():
    def move(source, target, stamp):
        return 539, json.dumps(dict(effectiveAt=stamp, moves=[
            dict(pid=source, **{'from': 'slot', 'to': None}),
            dict(pid=target, **{'from': None, 'to': 'slot'})]))

    records = [snapshot(500), snapshot(510, '甲', 510), snapshot(539, '丁', 540)]
    events = [move('甲', '乙', 539.5), move('乙', '丙', 540), move('丙', '丁', 540)]
    result = occupancy(records, 550, events)
    assert not result['incomplete']
    assert [(r['name'], r['start'], r['end']) for r in result['rows']] == [
        ('甲', 510, 539.5), ('乙', 539.5, 540), ('丙', 540, 540), ('丁', 540, None)]
    assert result['rows'][2]['instant']
    assert occupancy(records, 550, [move('错', '丁', 540)])['incomplete']


def test_rewind_removes_superseded_intervals():
    result = occupancy([snapshot(500), snapshot(510, '甲', 510), snapshot(550, '乙', 550),
                        snapshot(520, '丙', 520), snapshot(530, '丁', 530)], 560)
    assert result['incomplete']
    assert [r['name'] for r in result['rows']] == ['甲', '丙', '丁']
    assert result['rows'][0]['cutoff'] == 520
    assert [r['name'] for r in result['rows'] if r['ongoing']] == ['丁']


def test_second_rewind_does_not_extend_first_cutoff():
    result = occupancy([snapshot(500), snapshot(510, '甲', 510), snapshot(550, '乙', 550),
                        snapshot(520, '丙', 520), snapshot(545, '丁', 545),
                        snapshot(530, '戊', 530)], 560)
    assert [(r['name'], r.get('cutoff')) for r in result['rows']] == [
        ('甲', 520), ('丙', 530), ('戊', None)]
