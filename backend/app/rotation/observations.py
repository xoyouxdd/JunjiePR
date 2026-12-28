"""Versioned rotation evidence. Background samples read only committed days."""
from collections import Counter
import hashlib
import json
import logging
import threading

from app.rotation.namespace import tables_for

logger = logging.getLogger(__name__)


def occupancy(state, minute):
    """Classify the same saved seat identically in capacity samples and review."""
    from app.rotation.engine import reserved_post_pid

    people = state['persons']
    before_start = bool(people) and minute < min(p.get('start', 0) for p in people.values())
    counts = Counter(post['occ'] for line in state['lines'] for post in line['posts'] if post.get('occ'))

    def classify(line, index, post):
        if state.get('status') == 'ended' or not line.get('active') or not post.get('open'):
            return 'closed', None
        pid = post.get('occ')
        if not pid:
            reserved = reserved_post_pid(state, line['id'], index)
            return ('planned', reserved) if reserved or before_start else ('empty', None)
        person = people.get(pid, {})
        if person.get('state') == 'notyet':
            return 'planned', pid
        if person.get('state') != 'onpost' or counts[pid] != 1 or person.get('timingUnverified'):
            return 'unknown', None
        if (person.get('lineStart') or 0) > minute:
            return 'planned', pid
        return 'occupied', pid

    return classify


def route_context(eng, person, assignment, now, kind, *, line=None, participating=None):
    """One outcome per personal opportunity. Batch and manual work are separate."""
    from app.rotation import forecast as F

    if line is None:
        line = eng.line(assignment['line'])
    personal = kind in ('confirmed', 'timeout')
    ready = F.readiness(person) if personal else None
    opening = assignment.get('notBefore', 0)
    due = F.deadline(eng, person, now, opening) if personal else None
    return {
        'version': 1, 'ruleVersion': eng.d.get('ruleVersion'), 'outcome': kind,
        'sequence': person.get('confirmationSequence', 0), 'readyAt': ready,
        'eligibleAt': max(ready, opening, due - F.BOARDING_TIMEOUT_MINUTES) if personal else None,
        'deadlineAt': due, 'windowMinutes': F.BOARDING_TIMEOUT_MINUTES,
        'shift': [person['start'], person['end']], 'purpose': assignment['kind'], 'mode': assignment.get('mode'),
        'plannedLine': (person.get('assign') or {}).get('line'),
        'participatingPosts': len(F.indexes(line, now)) if participating is None else participating,
        'walkMinutesSetting': line.get('walk') if line.get('walk') is not None else eng.S.get('walkMin'),
    }


def observe_route(eng, person, assignment, now, kind, **context):
    """Enrichment must never block a handoff, a batch or a timeout."""
    try:
        return route_context(eng, person, assignment, now, kind, **context)
    except Exception as exc:
        # Preserve only facts known from the execution path. The daily reduction
        # flags the missing timing/walk fields instead of estimating them.
        logger.warning('Incomplete rotation route observation (%s, %s)', kind, type(exc).__name__)
        return {'version': 1, 'outcome': kind, 'partial': True, 'mode': assignment.get('mode'),
                'sequence': person.get('confirmationSequence', 0)}


def collect_capacity(factory, *, formal=True):
    """Run off the scheduler and confirmation paths, with no runtime lock or shared session."""
    from app.rotation import service as S
    from app.rotation.engine import Engine

    with factory() as db:
        db.info['rotation_formal'] = formal
        Day = tables_for(db).RotationDay
        live = db.query(Day.attraction_id, Day.work_date).filter_by(status='live').all()
    for aid, date in live:
        try:
            with factory() as db:
                db.info['rotation_formal'] = formal
                day = db.query(Day).filter_by(attraction_id=aid, work_date=date, status='live')
                row = day.first()
                if row is None:
                    continue
                state = json.loads(row.state_json)
                if state.get('ruleVersion') != 2 or state.get('lastTick') is None:
                    continue
                settings = S.settings_of(S.load_config(db, aid, read_only=True))
                eng = Engine(state, settings, None)
                if not sample_capacity(db, aid, eng, state['lastTick']):
                    continue
                # Check the version after obtaining the SQLite writer. A reset,
                # closure or new execution during collection invalidates this sample.
                db.flush()
                if day.filter_by(id=row.id, version=row.version).with_entities(Day.id).first():
                    db.commit()
        except Exception as exc:
            logger.warning('Skipped rotation capacity sample for %s on %s (%s)',
                           aid, date, type(exc).__name__)


def start_capacity_worker(factory, stop):
    def run():
        while not stop.wait(5):
            try:
                collect_capacity(factory)
            except Exception:
                logger.exception('Could not read active days for rotation capacity samples')

    threading.Thread(target=run, name='rotation-capacity', daemon=True).start()


def sample_capacity(db, aid, eng, now):
    """Sample at observed times only. Clock gaps never create synthetic rows."""
    from app.rotation import forecast as F
    if (eng.d['status'] != 'live' or not eng.P or F.after_park_close(eng, now)
            or now < min(p['start'] for p in eng.P.values())):
        return
    table = tables_for(db).RotationCapacitySample
    bucket = int(now // 5)
    key = dict(attraction_id=aid, work_date=eng.d['date'], bucket=bucket)
    if any(isinstance(row, table) and all(getattr(row, k) == v for k, v in key.items()) for row in db.new):
        return
    if db.query(table.id).filter_by(**key).first():
        return
    lines = []
    classify = occupancy(eng.d, now)
    staffed = set()
    for line in eng.d['lines']:
        if not line.get('active'):
            continue
        posts = [x for x in line['posts'] if x.get('open')]
        counts = Counter()
        for index, post in enumerate(line['posts']):
            status, pid = classify(line, index, post)
            counts[status] += 1
            if status == 'occupied':
                staffed.add(pid)
        lines.append({'line': line['id'], 'open': len(posts), 'staffed': counts['occupied'],
                      'planned': counts['planned'], 'unknown': counts['unknown'], 'empty': counts['empty'],
                      'participating': len(F.indexes(line, now)),
                      'held': sum(bool(x.get('hold')) for x in posts),
                      'mode101': sum(bool((x.get('mode101') or {}).get('phase') == 'fixed'
                                          or x.get('hold101')) for x in posts)})
    supply = list(eng.meal_reserve(now))
    ready = [p['pid'] for p in eng.P.values() if F.eligible(eng, p, now) and F.readiness(p) <= now]
    paused = eng.d.get('forecastPausedAt') is not None
    with_route = []
    if not paused:
        for pid in ready:
            p = eng.P[pid]
            assignment = p.get('assign')
            if assignment and 'boardingPausedAt' not in p:
                opening = assignment.get('notBefore', 0)
                if opening <= now < F.deadline(eng, p, now, opening):
                    with_route.append(pid)
    data = {
        'version': 2, 'ruleVersion': eng.d['ruleVersion'],
        'settingsHash': hashlib.sha256(json.dumps(eng.S, sort_keys=True).encode()).hexdigest(),
        'states': Counter(p['state'] for p in eng.P.values()), 'lines': lines,
        'reserve': supply, 'reserveWithinMinutes': eng.S['mealReserveLeft'],
        'mealReserveMinimum': eng.S.get('mealReserveMinPeople'), 'ready': ready,
        'withRoute': with_route, 'paused': paused,
        'waitingRelief': [p['pid'] for p in eng.P.values() if p['pid'] in staffed
                          and (p.get('requestedExit') or p['end'] <= now)],
    }
    db.add(table(**key, minute=now, detail_json=json.dumps(data, ensure_ascii=False, separators=(',', ':'))))
    return True
