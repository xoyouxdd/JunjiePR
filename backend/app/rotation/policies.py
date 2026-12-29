"""Authoritative rotation timing, attendance and post-participation rules.

Explicit business time only; no persistence or presentation dependencies.
"""
from collections import Counter
import math

from app.rotation import mode101
from app.rotation.engine import SHIFT_FINISH_MINUTES
from app.rotation.opening_op import STARTS as EARLY_PENDING_SHIFTS

EPS = 1e-8
SHIFT_PREVIEW_MINUTES = 20
MEAL_TO_REST_MINUTES = 20
BATCH_CHECK_IN_MINUTES = 15
BATCH_LEAD_MINUTES = 1
LEGACY_BATCH_LEAD_MINUTES = 3
SEVEN_CHECK_IN_LEAD_MINUTES = 3
BOARDING_TIMEOUT_MINUTES = 1
LEGACY_BOARDING_TIMEOUT_MINUTES = 3
SEVEN_SHIFT = 420
RELIEF_SHIFT = 435
MORNING_REST_END = 450
PRIORITY = {'sick': 0, 'mode101_off': 0.25, 'mode101_exit': 0.5, 'timed_out_due': 0.75, 'push7': 1, 'off': 2, 'opening': 3, 'vacancy': 3, 'out': 4, 'push': 5}
POOLS = {'pending', 'rest', 'meal', 'away', 'other'}
WITHDRAWAL_PUSH_MODES = ('push', 'push_off', 'push_open', 'push_sick')
WITHDRAWAL_MODES = (*WITHDRAWAL_PUSH_MODES, 'rest')
WAITING_TO_REST = {'pending', 'walkback', 'op'}


def shift_counts(eng):
    if not hasattr(eng, '_forecast_shift_counts'):
        eng._forecast_shift_counts = Counter(round(p['start'] * 60) for p in eng.P.values())
    return eng._forecast_shift_counts

def default_late_shifts(counts):
    return sorted(start for start, count in counts.items() if count >= 2)[-3:]

def late_shift(eng, p):
    selected = eng.S.get('lateShiftsByDay', {}).get(eng.d['date'])
    if selected is None:
        selected = default_late_shifts(shift_counts(eng))
    return round(p['start'] * 60) in selected

def finishes_on_exit(eng, p, now):
    return p['end'] <= now or (not late_shift(eng, p) and p['end'] - now <= SHIFT_FINISH_MINUTES)

def returning_from_break(p, at):
    started = p.get('breakStart')
    return (started is not None and p.get('state') in ('rest', 'meal', 'ready')
            and started <= at
            and 0 < p['end'] - at <= SHIFT_FINISH_MINUTES)

def sort_time(line):
    # Older live states retain the real time separately from the tie-breaking seconds.
    return line.get('sortBase', line.get('sortAt', 0))

def set_sort_time(line, value, *, record_same=False):
    previous = sort_time(line)
    if record_same or previous != value:
        line['previousSortAt'] = previous
    line['sortAt'] = value
    line.pop('sortBase', None)

def batch_shift(start):
    return start > RELIEF_SHIFT

def batch_dispatch_at(start):
    return start - BATCH_LEAD_MINUTES


def batch_check_in_deadline(start):
    if start == SEVEN_SHIFT:
        return start - SEVEN_CHECK_IN_LEAD_MINUTES
    return batch_dispatch_at(start)


def opening_absence(p):
    return next((a for a in p.get('absences', ()) if not a.get('done')
                 and a['start'] <= p['start'] < a['end']), None)

def fixed_away(absence):
    return {'reason': absence.get('label') or '出圈',
            'until': absence.get('returnAt', absence['end']), 'fixed': True}

def batch_member(p):
    return (p['state'] == 'notyet' and p['role'] == 'rotation' and not p.get('manualPaused')
            and not p.get('initialPool') and not opening_absence(p) and batch_shift(p['start']))

def attendance_candidate(p):
    return (p['state'] in ('notyet', 'onpost') and p['role'] in ('rotation', 'op')
            and not p.get('manualPaused') and p.get('initialPool') not in ('sick', 'away')
            and not opening_absence(p))

def can_check_in_for_day(state, p, now):
    return (state['status'] == 'live' and attendance_candidate(p)
            and p['start'] - BATCH_CHECK_IN_MINUTES <= now < batch_check_in_deadline(p['start']))

def can_check_in(eng, p, now):
    return can_check_in_for_day(eng.d, p, now)

def checked_in(p):
    return p.get('batchCheckedInFor') == p['start']

def attendance_recorded(p):
    return checked_in(p) or p.get('batchCheckInCorrectionFor') == p['start']

def missed_check_in(p, now, *, assigned_post=False):
    start = p['start']
    track_seven = start == SEVEN_SHIFT and not p.get('sevenReplaced')
    track_relief = start == RELIEF_SHIFT and (assigned_post or p['state'] == 'onpost')
    return ((track_seven or track_relief) and attendance_candidate(p) and not attendance_recorded(p)
            and now >= batch_check_in_deadline(start))

def morning_rest(p):
    return (p['start'] == RELIEF_SHIFT and p['role'] == 'rotation' and p['state'] in ('rest', 'ready')
            and p.get('breakStart') == RELIEF_SHIFT and p.get('readyAt') == MORNING_REST_END)

def scheduled_opening(post):
    return bool(post.get('openAt') and not post.get('opened')
                and (not post.get('manual') or post.get('resumeScheduled')))

def indexes(line, at, *, include_fixed=(), relief_people=None, exclude_keys=()):
    from app.rotation.engine import _m
    result = []
    for i, post in enumerate(line['posts']):
        opened = post.get('open') or (scheduled_opening(post) and _m(post['openAt']) <= at + EPS)
        if (line.get('active') and opened and not post.get('hold')
                and (not mode101.fixed(post) or post['key'] in include_fixed
                     or relief_people is not None and mode101.requested_out(post, relief_people.get(post.get('occ'))))
                and not (post.get('closeAt') and not post.get('closeAfterRelief') and _m(post['closeAt']) <= at + EPS)):
            result.append(i)
    if exclude_keys:
        return [i for i in result if line['posts'][i]['key'] not in exclude_keys]
    return result

def sort_time_advances(line, assignment, moves, at, *, closing=False, participants=None):
    """One pre-move decision shared by forecasts, execution and closures.

    A due-to-close seat still counts as a real tail until it is actually closed.
    Active fixed seats do not rotate; returning seats still contain real workers.
    """
    if mode101.exits_waiting_worker(line, moves, assignment['kind']):
        return False
    ix = ([i for i, post in enumerate(line['posts'])
           if line.get('active') and post.get('open') and not post.get('hold') and not mode101.fixed(post)]
          if closing else participants if participants is not None else indexes(line, at))
    if not ix:
        return False
    if closing or mode101.returned_index(line, moves) is not None:
        tail = line['posts'][ix[-1]]
        return any(move['to'] is None and move['from'] == tail['key'] for move in moves)
    return assignment['kind'] != 'opening' and (
        not assignment.get('target') or line['posts'][ix[-1]].get('occ') == assignment['target'])

def eligible(eng, p, at):
    return (p.get('state') in ('rest', 'meal', 'ready') and not p.get('exception')
            and not p.get('manualPaused') and p.get('role') in ('rotation', 'op')
            and (p.get('manualRestored') or p['start'] <= at < p['end'])
            and (p.get('manualRestored') or eng.can_board(p, at, at)))

def readiness(p):
    return float(p.get('readyAt') if p.get('readyAt') is not None else p['start'])

def park_close_minute(eng):
    from app.rotation.engine import _m
    close = _m(eng.d.get('closeAt'))
    opening = _m(eng.d.get('openTime') or eng.S.get('lineOpenAt'))
    # Roster hours are wall-clock strings, including overnight 00:xx closures.
    return close + 1440 if close is not None and opening is not None and close < opening else close


def after_park_close(eng, now):
    """Closing work continues, but personal boarding is no longer assessed."""
    close = park_close_minute(eng)
    return bool(eng.d.get('closed') or (close is not None and now + EPS >= close))


def boarding_time_reached(p, assignment, now):
    """Compare the rest and assignment limits consistently across clock calculations."""
    return now + EPS >= max(readiness(p), assignment.get('notBefore', 0))

def can_resolve_exception(eng, p, now):
    entered = (p.get('exception') or {}).get('at')
    return (eng.d.get('status') == 'live' and p.get('state') == 'exception'
            and isinstance(entered, (int, float)) and entered <= now
            and not (p.get('weeklyMark') and p.get('initialPool')=='away')
            and p['start'] <= now < p['end']
            and not any(not a.get('done') and a['start'] <= now < a['end'] for a in p.get('absences', [])))

def save_boarding_deadline(p, value):
    p.pop('boardingPausedAt', None)
    p.update(timeoutAt=value, timeoutWindowMinutes=BOARDING_TIMEOUT_MINUTES)

def awaiting_shift_entry(p):
    return p['state'] == 'ready' and p.get('directShiftEntry') == p['start']


def deadline(eng, p, now, not_before=0):
    value = p.get('timeoutAt')
    if value is None and awaiting_shift_entry(p):
        return max(now, readiness(p), not_before) + BOARDING_TIMEOUT_MINUTES
    if value is None:
        value = readiness(p) + BOARDING_TIMEOUT_MINUTES
    else:
        # Deadlines saved before this policy include the original window and any accrued pauses.
        value = float(value) + BOARDING_TIMEOUT_MINUTES - p.get('timeoutWindowMinutes', LEGACY_BOARDING_TIMEOUT_MINUTES)
    paused = p.get('boardingPausedAt', eng.d.get('forecastPausedAt'))
    if paused is not None:
        value += max(0, max(now, not_before) - max(paused, readiness(p)))
    return value

def occupant(eng, post, at):
    pid = post.get('occ')
    p = eng.P.get(pid)
    return None if p and p.get('state') == 'notyet' and p['start'] > at + EPS else pid

def handoff_indexes(eng, line, ix, at, target=None, *, batch=False):
    """A due timed exit keeps its actual seat until the task relieving it executes."""
    result = []
    for i in ix:
        post = line['posts'][i]
        pid = post.get('occ')
        if (post.get('mode101') and pid != target
                and (mode101.fixed(post) or target or dedicated_relief(eng, post, eng.P.get(pid), at))):
            continue
        # Only an intermediate relay to the worker holding this closure open is valid.
        if post.get('closeAfterRelief') and (not result or post['closeAfterRelief'] != target):
            continue
        person = eng.P.get(pid)
        # An earlier sick handoff must not move the seven o'clock worker away
        # from the post used by the final batch receipt and the completion log.
        if (batch and target and pid != target and person and seven_target(person)
                and person.get('requestedExit') != 'sick'):
            continue
        if pid != target and person and person['state'] == 'onpost' and person.get('absences'):
            absence = eng.next_absence(person, at)
            if absence and absence['start'] <= at < person['end']:
                continue
        result.append(i)
    return result

def seven_target(p, *, opening_crew=False):
    return (p['state'] == 'onpost' or opening_crew) and p['start'] == 420 and not p.get('sevenReplaced')


def tower_relief_kind(eng, post, person, at):
    """The next task at the real tower seat, independent of the outgoing destination."""
    if not post.get('mode101') or not person or person['state'] != 'onpost':
        return None
    requested = mode101.requested_out(post, person)
    if not mode101.returning(post) and not requested:
        return None
    if person.get('requestedExit') == 'sick':
        return 'sick'
    if seven_target(person):
        return 'push7'
    if mode101.leaving_shift(eng, post, person, at):
        return 'off'
    if requested:
        return 'out'
    return 'mode101_exit' if mode101.waiting_exit(post) else None


def dedicated_relief(eng, post, person, at):
    """Ordinary waiting exits can still be reached by a supervisor's push from another post."""
    kind = tower_relief_kind(eng, post, person, at)
    return None if kind == 'mode101_exit' else kind


def standing_since(p, at):
    start = p.get('continuousStart')
    if start is None:
        start = p.get('lineStart')
    return min(at, start) if start is not None else math.inf

def off_duty_rank(person, index, at):
    """Earlier shift end, then longer continuous work, then existing post order."""
    return person['end'], standing_since(person, at), -index


def following_post_times(eng, line, positions, at, starts, width):
    times = tuple(starts.get(occupant(eng, line['posts'][i], at), math.inf) for i in positions[1:])
    return times + (math.inf,) * (width - len(positions))

def exit_outcome(eng, p, move, at):
    outcome = move.get('outcome', 'rest')
    if outcome == 'rest' and not p.get('manualRestored') and finishes_on_exit(eng, p, at):
        return 'done'
    return outcome
