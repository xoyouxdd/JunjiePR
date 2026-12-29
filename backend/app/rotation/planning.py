"""Shared task selection for virtual queues and sequential atomic batches.

A batch already owns a private working state. Select directly against that
state instead of deep-copying every line and simulating a discarded move.
"""
from app.rotation import mode101
from app.rotation.routing import route
from app.rotation.engine import SHIFT_PREPARE_MINUTES
from app.rotation.policies import (
    EPS, PRIORITY, RELIEF_SHIFT, handoff_indexes, indexes, occupant, seven_target, tower_relief_kind,
    standing_since, late_shift, returning_from_break, readiness,
    scheduled_opening, sort_time, following_post_times, off_duty_rank, eligible,
)


def timed_relief_owners(eng, now):
    """Keep an actionable scheduled relief with its assignee through replans and confirmation."""
    owners = {}
    for p in eng.P.values():
        task = p.get('assign')
        if not task or task.get('kind') != 'out':
            continue
        target = eng.P.get(task.get('target'))
        if not target or target['state'] != 'onpost' or target.get('requestedExit') == 'sick':
            continue
        at = max(now, readiness(p), task.get('notBefore', 0))
        absence = eng.scheduled_exit(target, at)
        if absence and at <= max(now, absence['start']) and eligible(eng, p, at):
            line, i = eng.find_post(target['pid'])
            if (line and i in indexes(line, at) and not line['posts'][i].get('closeAfterRelief')
                    and not mode101.returning(line['posts'][i])):
                owners.setdefault(target['pid'], p['pid'])
    return owners


def demand(eng, line, at, reserved, requester=None, seven_owners=None, *, preview_shift=False, protected=(),
           timed_owners=None, now=None, open_indexes=None):
    """Return this line's highest eligible purpose, never a reserved person twice."""
    if open_indexes is None:
        open_indexes = indexes(line, at, relief_people=eng.P)
    ix = [i for i in open_indexes if not line['posts'][i].get('closeAfterRelief')]
    if not ix:
        return None
    needs = []
    has_101_exit = False
    opening = vacancy = False
    for i in ix:
        post = line['posts'][i]
        pid = occupant(eng, post, at)
        if not pid:
            vacancy = True
            if post.get('openRequest') or scheduled_opening(post):
                opening = True
        p = eng.P.get(pid)
        if post.get('mode101'):
            if not p or p['pid'] in reserved:
                continue
            kind = tower_relief_kind(eng, post, p, at)
            if not kind:
                continue
            if kind == 'push7' and seven_owners and seven_owners.get(pid) not in (None, requester):
                continue
            if kind == 'sick':
                needs.append((PRIORITY['sick'], at, 0, -i, kind, pid))
            elif mode101.leaving_shift(eng, post, p, at):
                needs.append((PRIORITY['mode101_off'], *off_duty_rank(p, i, at), kind, pid))
            elif mode101.waiting_exit(post):
                # The first waiting seat on each line competes by line clock.
                if not has_101_exit:
                    needs.append((PRIORITY['mode101_exit'], 0, 0, 0, kind, pid))
                    has_101_exit = True
            else:
                needs.append((PRIORITY[kind], at, 0, -i, kind, pid))
            continue
        if not p or p['pid'] in reserved:
            continue
        opening_crew = preview_shift and p['state'] == 'notyet' and not (p.get('manualPaused') or p.get('initialPool'))
        if p['state'] != 'onpost' and not opening_crew:
            continue
        absence = eng.scheduled_exit(p, at)
        timed_owner = (timed_owners or {}).get(p['pid'])
        if timed_owner and timed_owner != requester:
            continue
        due_exit = absence and absence['start'] <= at
        seven_owner = (seven_owners or {}).get(p['pid'])
        opening_exit = due_exit and absence['start'] <= RELIEF_SHIFT and seven_target(p, opening_crew=opening_crew)
        if p.get('requestedExit') == 'sick':
            kind = 'sick'
        elif opening_exit:
            # A timed departure on a seven o'clock seat uses its one direct handoff.
            kind = 'push7'
        elif absence and (due_exit or timed_owner):
            kind = 'out'
        elif seven_target(p, opening_crew=opening_crew):
            kind = 'push7'
        elif (p['end'] - at <= SHIFT_PREPARE_MINUTES and not late_shift(eng, p)):
            kind = 'off'
        elif p.get('requestedExit') == 'out' or absence:
            kind = 'out'
        else:
            kind = None
        if kind:
            if kind == 'push7' and seven_owner not in (None, requester) and not (
                    seven_owner is False and opening_exit and now is not None and at <= now):
                continue
            due, started, position = off_duty_rank(p, i, at) if kind == 'off' else (at, 0, -i)
            rank = PRIORITY['timed_out_due'] if opening_exit and kind == 'push7' else PRIORITY[kind]
            if kind == 'out' and absence:
                due = absence['start']
                if timed_owner:
                    rank = -1  # The reserved employee confirms this target even if other posts open.
                elif due_exit:
                    rank = PRIORITY['timed_out_due']
            needs.append((rank, due, started, position, kind, p['pid']))
    if opening:
        needs.append((PRIORITY['opening'], 0, 0, 0, 'opening', None))
    if vacancy:
        needs.append((PRIORITY['vacancy'], 0, 0, 0, 'vacancy', None))
    if not needs:
        available = handoff_indexes(eng, line, ix, at)
        if not available or occupant(eng, line['posts'][available[-1]], at) in protected:
            return None
    needs.append((PRIORITY['push'], 0, 0, 0, 'push', None))
    rank, due, started, pos, kind, target = min(needs)
    return {'kind': kind, 'target': target, 'priority': rank, 'due': due,
            'standingSince': started, 'position': pos}


def select_option(eng, p, at, seats, starts, max_posts, reserved, seven_owners=None, *,
                  now, preview_shift=False, protected=(), batch=False, timed_owners=None, line_demands=None,
                  batch_reliefs=()):
    best = None
    # The candidate cannot move during this pass. Lines opening at a
    # different time still need their own eligibility decision.
    eligible_at = {}
    ready = readiness(p)
    push_cutoff = None
    for order, real in enumerate(eng.d['lines']):
        line = seats[real['id']]
        saved = line_demands.get(line['id']) if line_demands is not None else None
        if saved is not None and (saved[0] != at or not saved[4].isdisjoint(reserved)):
            saved = None
        if saved is None:
            option_at = at
            open_indexes = indexes(line, at, relief_people=eng.P, exclude_keys=batch_reliefs)
            if not batch and line.get('active') and not any(
                    not line['posts'][i].get('closeAfterRelief') for i in open_indexes):
                from app.rotation.engine import _m
                future = [_m(x['openAt']) for x in line['posts']
                          if scheduled_opening(x) and _m(x['openAt']) > at]
                if future:
                    option_at = min(future)
                    open_indexes = indexes(line, option_at, relief_people=eng.P)
        else:
            _, option_at, purpose, ix, _ = saved
        if not p.get('manualRestored'):
            arrival = max(option_at, ready)
            if arrival not in eligible_at:
                eligible_at[arrival] = eng.can_board(p, arrival, now)
            if not eligible_at[arrival]:
                continue
        if saved is None:
            purpose = demand(eng, line, option_at, reserved, p['pid'], seven_owners, preview_shift=preview_shift,
                             protected=protected, timed_owners=timed_owners, now=now, open_indexes=open_indexes)
            ix = handoff_indexes(eng, line, open_indexes, option_at, purpose['target'], batch=batch) if purpose else None
            if line_demands is not None:
                # Only an occupant of this exact line can acquire a new
                # reservation that changes demand. Include closed and future
                # positions as well. Keep recalculating the route and rank.
                occupants = {post.get('occ') for post in line['posts']} - reserved
                line_demands[line['id']] = (at, option_at, purpose, ix, occupants)
        if not purpose:
            continue
        if seven_owners:
            waiting = set()
            for i in ix:
                pid = occupant(eng, line['posts'][i], option_at)
                if pid not in seven_owners or seven_owners[pid] == p['pid'] or pid == purpose['target']:
                    continue
                absence = eng.next_absence(eng.P[pid], now)
                if absence and absence['start'] <= RELIEF_SHIFT:
                    waiting.add(pid)
            if waiting:
                # Another confirmation can move a reserved person in the middle of a chain.
                moves = route(eng, {**purpose, 'owner': p['pid'], 'line': line['id']}, option_at, line=line)
                if any(move['pid'] in waiting for move in moves):
                    continue
        if not purpose['target'] and (seven_owners or timed_owners):
            occupied = [occupant(eng, line['posts'][i], option_at) for i in ix]
            if all(occupied) and any(owners and owners.get(occupied[-1], p['pid']) != p['pid']
                                     for owners in (seven_owners, timed_owners)):
                continue
        if purpose['kind'] == 'push' and not late_shift(eng, p) and not returning_from_break(p, option_at):
            if push_cutoff is None:
                push_cutoff = max(q['end'] for q in eng.P.values()) - eng.S.get('closeStopPush', 20)
            if option_at >= push_cutoff:
                continue
        prefix = (option_at > at + EPS, purpose['priority'], purpose['due'], purpose['standingSince'],
                  purpose['position'], round(sort_time(line) * 60))
        # The remaining fields only decide ties. Keep the original complete
        # tuple for the selected option, including the stable real line order.
        if best is not None and prefix > best_prefix:
            continue
        key = (*prefix, following_post_times(eng, line, ix, option_at, starts, max_posts), -len(ix), order)
        if best is None or key < best[0]:
            best_prefix = prefix
            best = (key, real, purpose, option_at)
    return best


def assignment_for(p, line, purpose, at, now):
    kind = purpose['kind']
    why = {'sick': '推病假', 'mode101_exit': '101待下线', 'push7': '推7点', 'off': '推下班', 'opening': '顺推加岗',
           'vacancy': '补空岗', 'out': '推出圈', 'push': '普通顺推'}[kind]
    return {'owner': p['pid'], 'line': line['id'], 'kind': kind, 'target': purpose.get('target'),
                   'mode': 'chain' if purpose.get('target') else 'push',
                   'why': why, 'departAt': max(readiness(p), at if at > max(now, readiness(p)) else readiness(p)),
                   'allowedAt': max(readiness(p), at if at > max(now, readiness(p)) else readiness(p)),
                   'notBefore': at if at > max(now, readiness(p)) else 0, 'forecast': True}


def batch_assignment(eng, person, start, protected, *, now, reserved=(), timed_owners=None, batch_reliefs=()):
    lines = {line['id']: line for line in eng.d['lines']}
    starts = {pid: p['start'] if p['state'] == 'notyet' else standing_since(p, float('inf'))
              for pid, p in eng.P.items()}
    width = max((len(line['posts']) for line in lines.values()), default=0)
    choice = select_option(eng, person, start, lines, starts, width, reserved,
                           now=now, protected=protected, batch=True, timed_owners=timed_owners,
                           batch_reliefs=batch_reliefs)
    if choice is None:
        return None
    _, line, purpose, at = choice
    result = assignment_for(person, line, purpose, at, now)
    result.update(batchSize=1, members=[person['pid']])
    return result
