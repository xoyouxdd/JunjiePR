"""Compute moves against explicit real or projected positions without swapping engine state."""
from app.rotation import mode101
from app.rotation.engine import ActionError
from app.rotation.policies import dedicated_relief, handoff_indexes, indexes, occupant, tower_relief_kind


def seven_exit_outcome(eng, person, at):
    absence = eng.next_absence(person, at)
    return 'away' if absence and absence['start'] <= at else 'rest'


def tower_exit_outcome(eng, post, person, at, kind):
    """One destination for the actual handoff and the supervisor's confirmation."""
    if person.get('requestedExit') == 'sick':
        return 'sick'
    if mode101.leaving_shift(eng, post, person, at):
        return 'done'
    if mode101.requested_out(post, person):
        return 'away'
    if kind == 'push7':
        return seven_exit_outcome(eng, person, at)
    if kind == 'mode101_exit' and (person.get('requestedExit') == 'out' or eng.scheduled_exit(person, at)):
        return 'away'
    return 'rest'


def route(eng, assignment, at, entry=None, *, through_opening=None, line=None, batch_reliefs=None):
    line = eng.line(assignment['line']) if line is None else line
    kind = assignment['kind']
    target = assignment.get('target')
    ix = indexes(line, at, relief_people=eng.P if kind in ('out', 'push7') and target else None,
                 exclude_keys=batch_reliefs)
    if entry is None:
        ix = handoff_indexes(eng, line, ix, at, target, batch=batch_reliefs is not None)
    post = next((line['posts'][i] for i in ix if line['posts'][i].get('occ') == target
                 and line['posts'][i].get('mode101')), None) if target else None
    if post is not None or kind == 'mode101_exit':
        if post is None or tower_relief_kind(eng, post, eng.P.get(target), at) != kind:
            raise ActionError('101 待下线人员已变化，请重新查看安排')
        outcome = tower_exit_outcome(eng, post, eng.P[target], at, kind)
        return [{'pid': assignment['owner'], 'from': None, 'to': post['key']},
                {'pid': target, 'from': post['key'], 'to': None, 'outcome': outcome}]
    if target or through_opening is not None:
        ix = [i for i in ix if not mode101.returning(line['posts'][i])]
    if entry is not None:
        ix = [i for i in ix if i >= entry and not line['posts'][i].get('closeAfterRelief')]
    if through_opening is not None:
        ix = [i for i in ix if i == through_opening
              or i < through_opening and occupant(eng, line['posts'][i], at)]
    if not ix:
        raise ActionError('目标线路没有参与轮岗的开放岗位')
    if target:
        stop = next((i for i in ix if line['posts'][i].get('occ') == target), None)
        if stop is None:
            raise ActionError('接替目标已变化，请重新查看预排')
        if kind == 'push7':
            key = line['posts'][stop]['key']
            return [{'pid': assignment['owner'], 'from': None, 'to': key},
                    {'pid': target, 'from': key, 'to': None, 'outcome': seven_exit_outcome(eng, eng.P[target], at)}]
        ix = [i for i in ix if i <= stop]
        # A high-priority relief must remove its actual target, even when the
        # prefix contains a vacancy. Compact the prefix; never report a relief
        # as completed merely because an earlier empty slot was filled.
        retained = [(occupant(eng, line['posts'][i], at), line['posts'][i]['key']) for i in ix]
        retained = [(pid, key) for pid, key in retained if pid and pid != target]
        moves = [{'pid': assignment['owner'], 'from': None, 'to': line['posts'][ix[0]]['key']}]
        for (pid, source), destination in zip(retained, ix[1:]):
            key = line['posts'][destination]['key']
            if source != key:
                moves.append({'pid': pid, 'from': source, 'to': key})
        moves.append({'pid': target, 'from': line['posts'][stop]['key'], 'to': None,
                      'outcome': {'off': 'done', 'out': 'away', 'sick': 'sick'}.get(kind, 'rest')})
        return moves
    moves = []
    carry = assignment['owner']
    source = None
    skip_through = -1
    for i in ix:
        if i <= skip_through:
            continue
        post = line['posts'][i]
        # A manual push starting elsewhere must not consume a dedicated handoff.
        if (entry is not None and i != entry and post.get('mode101')
                and dedicated_relief(eng, post, eng.P.get(post.get('occ')), at)):
            continue
        moves.append({'pid': carry, 'from': source, 'to': post['key']})
        carry, source = occupant(eng, post, at), post['key']
        if not carry:
            break
        if mode101.returning(post):
            skip_through = mode101.target_index(line, i)
    if carry:
        outcome = {'off': 'done', 'out': 'away', 'sick': 'sick'}.get(kind, 'rest')
        moves.append({'pid': carry, 'from': source, 'to': None, 'outcome': outcome})
    return moves
