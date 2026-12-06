"""Compute moves against explicit real or projected positions without swapping engine state."""
from app.rotation import mode101
from app.rotation.engine import ActionError
from app.rotation.policies import handoff_indexes, indexes, occupant


def seven_exit_outcome(eng, person, at):
    absence = eng.next_absence(person, at)
    return 'away' if absence and absence['start'] <= at else 'rest'


def route(eng, assignment, at, entry=None, *, through_opening=None, line=None):
    line = eng.line(assignment['line']) if line is None else line
    ix = indexes(line, at)
    kind = assignment['kind']
    target = assignment.get('target')
    if entry is None:
        ix = handoff_indexes(eng, line, ix, at, target)
    waiting_post = next((line['posts'][i] for i in ix if line['posts'][i].get('occ') == target
                         and mode101.waiting_exit(line['posts'][i])), None) if target else None
    if kind == 'mode101_exit' or kind == 'push7' and waiting_post is not None:
        post = waiting_post
        if post is None:
            raise ActionError('101 待下线人员已变化，请重新查看安排')
        person = eng.P[target]
        outcome = (seven_exit_outcome(eng, person, at) if kind == 'push7'
                   else {'sick': 'sick', 'out': 'away'}.get(person.get('requestedExit'), 'rest'))
        absence = eng.next_absence(person, at)
        if (kind != 'push7' and outcome == 'rest' and absence
                and absence['start'] - eng.S['offLead'] <= at < absence['end']):
            outcome = 'away'
        return [{'pid': assignment['owner'], 'from': None, 'to': post['key']},
                {'pid': target, 'from': post['key'], 'to': None, 'outcome': outcome}]
    if target or through_opening is not None:
        ix = [i for i in ix if not mode101.returning(line['posts'][i])]
    if entry is not None:
        ix = [i for i in ix if i >= entry]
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
