"""Read-only historical projection for the manager review. Never run the scheduler here."""
import base64
import json
import math
import zlib

from app.rotation.observations import occupancy
from app.rotation.namespace import tables_for


def seconds(value):
    if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValueError('Invalid workday time')
    return round(value * 60)


def positions(state, minute):
    people = state['persons']
    lines = state['lines']
    classify = occupancy(state, minute)
    result = {}
    seen = set()
    for line in lines:
        lid = line['id']
        if lid in result:
            raise ValueError('Ambiguous line')
        posts = []
        for i, post in enumerate(line['posts']):
            # Old records without a stable key cannot establish cross-line identity.
            key = post.get('key') or f"legacy:{lid}:{i}:{post['name']}"
            if key in seen:
                raise ValueError('Ambiguous post')
            seen.add(key)
            status, pid = classify(line, i, post)
            p = people.get(pid, {})
            item = {'key': key, 'name': post['name'], 'status': status, 'pid': pid}
            # Batch execution may be committed before the employee's effective
            # start. Only an already executed placement may carry this boundary.
            if status == 'planned' and post.get('occ') and p.get('state') == 'onpost' and p.get('lineStart') is not None:
                item['effectiveAt'] = seconds(p['lineStart'])
            if post.get('mode101') or post.get('hold101'):
                item['hold'] = '101 待接回' if (post.get('mode101') or {}).get('phase') == 'return' else '101'
            elif post.get('hold'):
                item['hold'] = '定岗'
            posts.append(item)
        result[lid] = posts
    return result


def event_view(row, names):
    """Expose only review fields. Do not pass through explanations, credentials or raw snapshots."""
    try:
        detail = json.loads(row.detail_json or '{}')
    except (ValueError, TypeError):
        detail = {}
    if not isinstance(detail, dict):
        detail = {}
    moves = detail.get('moves')
    movers = [m for m in moves if isinstance(m, dict)] if isinstance(moves, list) else []
    identity = detail.get('rotation_identity')
    if row.employee_no and isinstance(identity, dict) and identity.get('name'):
        names.setdefault(row.employee_no, identity['name'])
    lines = [detail.get('fromLine'), row.line, detail.get('toLine'), detail.get('target_line')]
    observation = detail.get('observation')
    if not isinstance(observation, dict):
        observation = {}
    if row.event_type == 'pool_move':
        lines.append(observation.get('fromLine'))
    involved = [row.employee_no, detail.get('with'), detail.get('swapped'), *(m.get('pid') for m in movers)]
    if row.event_type in ('depart', 'manual_forecast_complete'):
        involved.append(detail.get('target'))
    keys = [detail.get('postKey'), detail.get('key'), *(k for m in movers for k in (m.get('from'),m.get('to')))]
    return {'at': seconds(row.minute), 'type': row.event_type, 'actor': row.actor_name,
            'pid': row.employee_no, 'post': row.post or observation.get('fromPost'), 'line': row.line,
            'origin': observation.get('origin') or observation.get('outcome'),
            'mode': observation.get('mode'),
            'lines': list(dict.fromkeys(k for k in lines if isinstance(k, str) and k)),
            'people': list(dict.fromkeys(k for k in involved if isinstance(k, str) and k)),
            'purpose': detail.get('purpose'), 'pool': detail.get('pool'),
            'keys': list(dict.fromkeys(k for k in keys if isinstance(k, str) and k))}


def payload(db, aid, work_date):
    tables = tables_for(db)
    snap, event = tables.RotationSnapshot, tables.RotationEvent
    query = (db.query(snap.id, snap.minute, snap.payload)
             .filter_by(attraction_id=aid, work_date=work_date)
             .order_by(snap.minute, snap.id).yield_per(32))
    frames, names, warnings = [], {}, []
    previous, statuses = {}, {}
    last_id = 0
    ended_at = None
    for sid, minute, encoded in query:
        at = seconds(minute)
        if sid < last_id:
            warnings.append('历史时钟曾回退，相关时段请结合操作日志核实。')
        last_id = sid
        try:
            state = json.loads(zlib.decompress(base64.b64decode(encoded)))['state']
            if state.get('date') != work_date or state.get('status') not in ('live', 'ended'):
                raise ValueError('Unexpected snapshot')
            current = positions(state, minute)
            people = state['persons']
            states = {pid: p['state'] for pid, p in people.items()}
            names.update({pid: p.get('name') or pid for pid, p in people.items()})
        except (ValueError, KeyError, TypeError, AttributeError, zlib.error, OverflowError):
            frames.append({'at': at, 'missing': True})
            previous, statuses = {}, {}
            warnings.append('部分历史记录不完整，受影响时段标为待核实。')
            continue
        # Keep every saved timestamp, but send unchanged lines and people only once.
        frame = {'at': at, 'lines': {lid: posts for lid, posts in current.items() if previous.get(lid) != posts},
                 'people': {pid: status for pid, status in states.items() if statuses.get(pid) != status}}
        if list(previous) != list(current):
            frame['order'] = list(current)
        for pid in statuses.keys() - states.keys():
            frame['people'][pid] = None
        if state['status'] == 'ended':
            ended_at = at
            frame['ended'] = True
        frames.append(frame)
        previous, statuses = current, states
    events = []
    for row in db.query(event).filter_by(attraction_id=aid, work_date=work_date).order_by(
            event.minute, event.id).yield_per(100):
        entry = event_view(row, names)
        # A direct swap has two audit rows. Combine only the adjacent, matching
        # reciprocal legs for display. Neither database record is changed.
        prior = events[-1] if events else None
        if (entry['type'] == 'manual_forecast_complete' and entry['mode'] == 'swap'
                and prior and prior['type'] == 'manual_swap' and prior['at'] == entry['at']
                and prior['actor'] == entry['actor'] and prior['pid'] != entry['pid']
                and len(entry['people']) == 2 and set(prior['people']) == set(entry['people'])
                and prior['lines'] == list(reversed(entry['lines']))):
            events.pop()
            entry['type'] = 'review_exchange'
        events.append(entry)
    until = frames[-1]['at'] if frames else 0
    day = db.query(tables.RotationDay).filter_by(attraction_id=aid, work_date=work_date).first()
    if day and frames and ended_at is None:
        try:
            saved = json.loads(day.state_json)
            if day.status == 'live':
                until = max(until, seconds(saved.get('lastTick', 0)))
            elif day.status == 'ended':
                warnings.append('未保存完整的收尾画面，仅展示到最后一条快照。')
        except (ValueError, TypeError, AttributeError):
            warnings.append('末次状态待核实，仅展示已保存的快照。')
    return {'date': work_date, 'until': until, 'frames': frames, 'names': names,
            'events': events, 'warnings': list(dict.fromkeys(warnings))}
