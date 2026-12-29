"""Shared physical position writes and pre-move decisions for forecasts and execution."""
from dataclasses import dataclass
import math

from app.rotation import mode101
from app.rotation.policies import exit_outcome, fixed_away, indexes, set_sort_time, sort_time_advances


@dataclass(frozen=True, slots=True)
class RouteChange:
    line: dict
    assignment: dict
    moves: list
    at: float
    participants: list
    advances_clock: bool


def prepare_change(line, assignment, moves, at, *, batch_reliefs=()):
    participants = indexes(line, at, exclude_keys=batch_reliefs)
    return RouteChange(line, assignment, moves, at, participants,
                       sort_time_advances(line, assignment, moves, at, participants=participants))


def apply_occupancy(posts, moves, *, stamp=None, starts=None, at=None):
    """Vacate all sources before filling destinations, including compacted routes."""
    for move in moves:
        if move['from']:
            posts[move['from']]['occ'] = None
    for move in moves:
        if move['to']:
            post = posts[move['to']]
            post['occ'] = move['pid']
            if stamp is not None:
                post['since'] = stamp
            if starts is not None and (not move['from'] or starts[move['pid']] == math.inf):
                starts[move['pid']] = at


def project_change(change, starts):
    line, moves = change.line, change.moves
    apply_occupancy({p['key']: p for p in line['posts']}, moves, starts=starts, at=change.at)
    settle_openings(line, moves)
    mode101.after_push(line, moves, change.participants, change.assignment['kind'])
    if change.advances_clock:
        set_sort_time(line, change.at)


def settle_openings(line, moves, source_key=None):
    """Clear filled additions, carrying any displaced gap along the same line."""
    arrivals = {move['to'] for move in moves}
    departures = {move['from'] for move in moves} | {source_key}
    filled_keys = arrivals - departures
    filled = [post for post in line['posts'] if post.get('openRequest') and post['key'] in filled_keys]
    if not filled:
        return []
    vacated = departures - arrivals
    for post in filled:
        post['openRequest'] = False
    gaps = [post for post in line['posts'] if post['key'] in vacated and not post.get('openRequest')]
    for post in gaps[:len(filled)]:
        post['openRequest'] = True
    return [post['key'] for post in filled]

def finish_continuous(p, now):
    start = p.get('continuousStart')
    if start is not None:
        p.update(lastContinuousMinutes=max(0, now - start), continuousStart=None)

def transfer_moves(eng, line, moves, now, stamp, *, task_at=None):
    task_at = now if task_at is None else task_at
    locations = {post['key']: (L, i, post) for L in eng.d['lines'] for i, post in enumerate(L['posts'])}
    for move in moves:
        q = eng.P[move['pid']]
        if q.get('batchResult'):
            q['batchResult']['superseded'] = True
        if move['from']:
            oldline, i, post = locations[move['from']]
            if move['to'] and q.get('continuousStart') is None:
                q['continuousStart'] = q.get('lineStart')
            eng._leave_line(q, oldline, i, stamp)
        if not move['to']:
            finish_continuous(q, stamp)
            outcome = exit_outcome(eng, q, move, task_at)
            requested_away = q.pop('requestedAway', None)
            away = (requested_away or {'reason': '出圈', 'until': None}) if outcome == 'away' else None
            if outcome == 'away' and q.get('requestedExit') != 'out':
                absence = eng.scheduled_exit(q, task_at)
                if absence:
                    away = fixed_away(absence)
            q.update(state='pending' if outcome == 'rest' else outcome, assign=None,
                     readyAt=None, breakStart=None, breakKind=None, arriveAnchor=None,
                     walkbackSince=now, away=away)
            if q.pop('weeklyExitRequested', False) and outcome == 'away':
                if q.get('weeklyMark') and q.get('initialPool')=='away':
                    q['away']['reason']=q['weeklyMark']
                elif q['start']>now:
                    q.update(state='notyet', away=None)
                elif q['end']<=now:
                    q.update(state='done', away=None)
            q.pop('requestedExit', None)
            q.pop('requestedSickId', None)
            q.pop('batchOnPost', None)
    apply_occupancy({key: value[2] for key, value in locations.items()}, moves, stamp=stamp)
    for move in moves:
        if move['to']:
            q = eng.P[move['pid']]
            _, _, post = locations[move['to']]
            eng._enter(q, line, stamp)
            q.pop('openingReliefTarget', None)
            q.pop('directShiftEntry', None)
            q['departedAt'] = stamp
