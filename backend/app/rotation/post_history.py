"""Reconcile one day's saved occupancies and ordered, effective movement times."""
import base64
from collections import defaultdict
import json
import math
import zlib

from app.rotation.namespace import tables_for


def post_history(db, aid, day, as_of):
    tables = tables_for(db)
    status = db.query(tables.RotationDay.status).filter_by(attraction_id=aid, work_date=day).scalar()
    snapshot = tables.RotationSnapshot
    records = (db.query(snapshot.minute, snapshot.payload)
               .filter_by(attraction_id=aid, work_date=day)
               .order_by(snapshot.id).yield_per(32))
    event = tables.RotationEvent
    events = (db.query(event.minute, event.detail_json)
              .filter_by(attraction_id=aid, work_date=day)
              .filter(event.event_type.in_(['depart', 'manual_forecast_complete', 'post_close']))
              .order_by(event.id))
    live = status == 'live' and day == as_of[0]
    return occupancy(records, as_of[1] if live else None, events)


def movement_index(events):
    changes = defaultdict(list)
    damaged = False
    for minute, raw in events:
        try:
            detail = json.loads(raw or '{}')
            stamp = detail.get('effectiveAt', minute)
            if not math.isfinite(stamp):
                raise ValueError
            moves = detail.get('moves', [])
            outgoing = {m['from']: m['pid'] for m in moves if m.get('from')}
            incoming = {m['to']: m['pid'] for m in moves if m.get('to')}
            for key in outgoing.keys() | incoming.keys():
                changes[minute, key].append((outgoing.get(key), incoming.get(key), stamp))
        except (ValueError, KeyError, AttributeError, TypeError):
            damaged = True
    return changes, damaged


def read_slots(raw):
    state = json.loads(zlib.decompress(base64.b64decode(raw)))['state']
    slots = {}
    for line in state['lines']:
        for post in line['posts']:
            pid = post.get('occ')
            if not pid:
                continue
            person = state['persons'][pid]
            if person.get('state') == 'onpost':
                key = (line['id'], post.get('key') or post['name'])
                slots[key] = (pid, post['name'], post.get('since'))
    return slots, state['persons']


def occupancy(records, now, events=()):
    changes, incomplete = movement_index(events)
    rows = []
    active = {}
    previous = None

    def replace(key, pid, name, stamp, *, renamed=False, logged=False):
        old = active.pop(key, None)
        if old:
            stamp = max(stamp, old['start'])
            old['end'] = stamp
            if renamed:
                old['renamedEnd'] = True
        if pid:
            person = people.get(pid, {})
            row = dict(line=key[0], post=name, pid=pid, name=person.get('name') or pid,
                       start=stamp, end=None, ongoing=False, renamed=renamed, logged=logged,
                       known=(logged or previous is not None) and not person.get('timingUnverified'))
            rows.append(row)
            active[key] = row

    for minute, raw in records:
        if previous is not None and minute < previous:
            # Prefer the later revision. Cut off superseded coverage at the rewind.
            incomplete = True
            rows = [r for r in rows if r['start'] < minute]
            for row in rows:
                if row['end'] is not None and row['end'] > minute:
                    row['end'] = None
                if row['end'] is None:
                    row['lastSeen'] = min(row.get('lastSeen', minute), minute)
                    row['cutoff'] = min(row.get('cutoff', minute), minute)
            active.clear()
            previous = None
        try:
            slots, people = read_slots(raw)
        except (ValueError, TypeError, KeyError, AttributeError, zlib.error):
            incomplete = True
            for row in active.values():
                row['lastSeen'] = max(row['start'], previous)
            active.clear()
            previous = None
            continue

        for key in list(active) + [k for k in slots if k not in active]:
            old = active.get(key)
            pid, name, since = slots.get(key, (None, None, None))
            chain = changes.get((minute, key[1]))
            if chain and (not old or old['post'] == name or not pid):
                # Some commits contain several pushes but only one final snapshot.
                # Consume only a continuous chain ending at the saved occupant.
                current = old['pid'] if old else None
                count = 0
                for index, (source, target, stamp) in enumerate(chain):
                    if source != current or (index and stamp < chain[index-1][2]):
                        break
                    current = target
                    if current == pid:
                        count = index + 1
                if count:
                    for _, target, stamp in chain[:count]:
                        replace(key, target, name or old['post'], stamp, logged=True)
                    del chain[:count]
                    continue
            if old and old['pid'] == pid:
                if old['post'] != name:
                    replace(key, pid, name, minute, renamed=True)
                continue
            start = minute
            if isinstance(since, (int, float)) and math.isfinite(since):
                if since >= minute or (previous is not None and previous < since):
                    start = since
            replace(key, pid, name, start)
        previous = minute

    for row in active.values():
        row['lastSeen'] = max(row['start'], previous)
        row['ongoing'] = now is not None and row['start'] <= now
    output = []
    for row in rows:
        if now is not None and row['start'] > now:
            continue
        if row['end'] == row['start']:
            if not row['logged']:
                continue
            row['instant'] = True
        if now is not None and row['end'] is not None and row['end'] > now:
            row.update(end=None, ongoing=True)
        output.append(row)
    output.sort(key=lambda row: row['start'])
    return {'rows': output, 'incomplete': incomplete or any(changes.values()), 'asOf': now}
