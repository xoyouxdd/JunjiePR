"""Shared task selection for virtual queues and sequential atomic batches.

A batch already owns a private working state. Select directly against that
state instead of deep-copying every line and simulating a discarded move.
"""
from app.rotation import mode101
from app.rotation.engine import SHIFT_PREPARE_MINUTES
from app.rotation.policies import (
    EPS, PRIORITY, indexes, occupant, seven_target,
    standing_since, late_shift, returning_from_break, readiness,
    scheduled_opening, sort_time, following_post_times, off_duty_rank,
)


def demand(eng, line, at, reserved, requester=None, seven_owners=None, *, preview_shift=False, protected=()):
    """Return this line's highest eligible purpose, never a reserved person twice."""
    ix = indexes(line, at)
    if not ix:
        return None
    needs = []
    has_101_exit = False
    for i in ix:
        post = line['posts'][i]
        if mode101.returning(post):
            p = eng.P.get(occupant(eng, post, at))
            if (mode101.waiting_exit(post) and p and p['state'] == 'onpost' and p['pid'] not in reserved
                    and not has_101_exit):
                kind = 'push7' if seven_target(p) and p.get('requestedExit') != 'sick' else 'mode101_exit'
                if kind == 'push7' and seven_owners and seven_owners.get(p['pid']) not in (None, requester):
                    continue
                # Neutral tie fields: competing 101 exits compare line headers first.
                needs.append((PRIORITY['mode101_exit'], 0, 0, 0, kind, p['pid']))
                has_101_exit = True
            continue
        p = eng.P.get(occupant(eng, post, at))
        if not p or p['pid'] in reserved:
            continue
        opening_crew = preview_shift and p['state'] == 'notyet' and not (p.get('manualPaused') or p.get('initialPool'))
        if p['state'] != 'onpost' and not opening_crew:
            continue
        kind = None
        if p.get('requestedExit') == 'sick':
            kind = 'sick'
        elif seven_target(p, opening_crew=opening_crew):
            kind = 'push7'
        elif (p['end'] - at <= SHIFT_PREPARE_MINUTES and not late_shift(eng, p)):
            kind = 'off'
        elif p.get('requestedExit') == 'out':
            kind = 'out'
        else:
            for absence in p.get('absences', []):
                if not absence.get('done') and absence['start'] - eng.S['offLead'] <= at < absence['end']:
                    kind = 'out'
                    break
        if kind:
            if kind == 'push7' and seven_owners and seven_owners.get(p['pid']) not in (None, requester):
                continue
            due, started, position = off_duty_rank(p, i, at) if kind == 'off' else (at, 0, -i)
            needs.append((PRIORITY[kind], due, started, position, kind, p['pid']))
    if any(line['posts'][i].get('openRequest') and not occupant(eng, line['posts'][i], at) for i in ix):
        needs.append((PRIORITY['opening'], 0, 0, 0, 'opening', None))
    if any(not occupant(eng, line['posts'][i], at) for i in ix):
        needs.append((PRIORITY['vacancy'], 0, 0, 0, 'vacancy', None))
    if not needs and occupant(eng, line['posts'][ix[-1]], at) in protected:
        return None
    needs.append((PRIORITY['push'], 0, 0, 0, 'push', None))
    rank, due, started, pos, kind, target = min(needs)
    return {'kind': kind, 'target': target, 'priority': rank, 'due': due,
            'standingSince': started, 'position': pos}


def select_option(eng, p, at, seats, starts, max_posts, reserved, seven_owners=None, *,
                  now, preview_shift=False, protected=(), batch=False):
    options = []
    for order, real in enumerate(eng.d['lines']):
        line = seats[real['id']]
        option_at = at
        if not batch and not indexes(line, at) and line.get('active'):
            from app.rotation.engine import _m
            future = [_m(x['openAt']) for x in line['posts']
                      if scheduled_opening(x) and _m(x['openAt']) > at]
            if future:
                option_at = min(future)
        if not p.get('manualRestored') and not eng.can_board(p, max(option_at, readiness(p)), now):
            continue
        purpose = demand(eng, line, option_at, reserved, p['pid'], seven_owners, preview_shift=preview_shift, protected=protected)
        if not purpose:
            continue
        ix = indexes(line, option_at)
        if not purpose['target'] and seven_owners:
            occupied = [occupant(eng, line['posts'][i], option_at) for i in ix]
            if all(occupied) and seven_owners.get(occupied[-1], p['pid']) != p['pid']:
                continue
        if (purpose['kind'] == 'push' and not late_shift(eng, p)
                and not returning_from_break(p, option_at)
                and option_at >= max(q['end'] for q in eng.P.values()) - eng.S.get('closeStopPush', 20)):
            continue
        key = (option_at > at + EPS, purpose['priority'], purpose['due'], purpose['standingSince'], purpose['position'],
               round(sort_time(line) * 60), following_post_times(eng, line, ix, option_at, starts, max_posts),
               -len(ix), order)
        options.append((key, real, purpose, option_at))
    return min(options, key=lambda x: x[0]) if options else None


def assignment_for(p, line, purpose, at, now):
    kind = purpose['kind']
    why = {'sick': '推病假', 'mode101_exit': '101待下线', 'push7': '推7点', 'off': '推下班', 'opening': '顺推加岗',
           'vacancy': '补空岗', 'out': '推出圈', 'push': '普通顺推'}[kind]
    return {'owner': p['pid'], 'line': line['id'], 'kind': kind, 'target': purpose.get('target'),
                   'mode': 'chain' if purpose.get('target') else 'push',
                   'why': why, 'departAt': max(readiness(p), at if at > max(now, readiness(p)) else readiness(p)),
                   'allowedAt': max(readiness(p), at if at > max(now, readiness(p)) else readiness(p)),
                   'notBefore': at if at > max(now, readiness(p)) else 0, 'forecast': True}


def batch_assignment(eng, person, now, protected):
    lines = {line['id']: line for line in eng.d['lines']}
    starts = {pid: p['start'] if p['state'] == 'notyet' else standing_since(p, float('inf'))
              for pid, p in eng.P.items()}
    width = max((len(line['posts']) for line in lines.values()), default=0)
    choice = select_option(eng, person, now, lines, starts, width, set(),
                           now=now, protected=protected, batch=True)
    if choice is None:
        return None
    _, line, purpose, at = choice
    result = assignment_for(person, line, purpose, at, now)
    result.update(batchSize=1, members=[person['pid']])
    return result
