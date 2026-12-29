"""Track where a 101 worker would be in the sequence without moving them."""
from app.rotation.engine import ActionError


TOWER_NAMES = {'塔台', '塔协', '塔台协助'}


def fixed(post):
    return post.get('mode101', {}).get('phase') == 'fixed'


def returning(post):
    return post.get('mode101', {}).get('phase') == 'return'


def waiting_exit(post):
    return returning(post) and post['mode101'].get('target') is None


def requested_out(post, person):
    """A manual relief request belongs to the occupant, never to the next worker."""
    return bool(post.get('mode101') and person and person['state'] == 'onpost'
                and person.get('requestedExit') == 'out' and not person.get('weeklyExitRequested')
                and (person.get('requestedAway') or {}).get('manual'))


def leaving_shift(eng, post, person, at):
    return (waiting_exit(post) and person and person.get('requestedExit') != 'sick'
            and eng.preparing_shift_end(person, at))


def reset_fixed(post):
    post['mode101'] = {'target': post['key'], 'phase': 'fixed'}


def exits_waiting_worker(line, moves, kind=None):
    outgoing = {(move['from'], move['pid']): move.get('outcome') for move in moves if move['to'] is None}
    return any(post.get('mode101') and (post['key'], post.get('occ')) in outgoing
               and (waiting_exit(post) or kind in ('push7', 'sick') or outgoing[post['key'], post.get('occ')] == 'away')
               for post in line['posts'])


def position(line, key):
    return next((i for i, post in enumerate(line['posts']) if post['key'] == key), None)


def target_index(line, index):
    marker = line['posts'][index]['mode101']
    if marker['target'] is None:
        return len(line['posts'])
    target = position(line, marker['target'])
    return max(index, target if target is not None else index)


def target_options(line, index):
    return [post for i, post in enumerate(line['posts'])
            if i == index or i > index and post.get('open') and not post.get('hold') and not post.get('mode101')]


def toggle(eng, on, now, actor):
    if on == bool(eng.d.get('mode101Active')):
        return
    if on and eng.d.get('closed'):
        raise ActionError('轮岗已关闭，不能开启 101 模式')
    posts = [post for line in eng.d['lines'] for post in line['posts']
             if post.get('mode101') or post['name'].replace(' ', '') in TOWER_NAMES]
    if on and not posts:
        raise ActionError('当前班表没有塔台或塔台协助岗位')
    for post in posts:
        if on:
            post.setdefault('mode101', {'target': post['key']})['phase'] = 'fixed'
        elif post.get('mode101'):
            if post.get('occ'):
                post['mode101']['phase'] = 'return'
                if eng.preparing_shift_end(eng.P[post['occ']], now):
                    # 103: wait on the real seat for relief, never resume the virtual route.
                    post['mode101']['target'] = None
            else:
                post.pop('mode101')
    eng.d['mode101Active'] = on
    eng.h.log('mode101_start' if on else 'mode101_end', actor, None, None, None,
              {'posts': [post['key'] for post in posts]})


def returned_index(line, moves):
    return next(iter(returned_indexes(line, moves)), None)


def returned_indexes(line, moves):
    sources = {move['from'] for move in moves}
    return [i for i, post in enumerate(line['posts']) if returning(post) and post['key'] in sources]


def clear_returned(line, moves):
    for index in returned_indexes(line, moves):
        line['posts'][index].pop('mode101')


def after_push(line, moves, indexes, kind):
    """Apply cursor changes to the real route or a forecast copy."""
    if kind in ('out', 'push7') and moves:
        for post in line['posts']:
            if fixed(post) and post['key'] == moves[0]['to']:
                reset_fixed(post)
                return
    clear_returned(line, moves)
    if kind == 'push7' or not indexes or not moves or moves[0]['to'] != line['posts'][indexes[0]]['key']:
        return
    reached = {move['to'] for move in moves}
    farthest = max((i for i in indexes if line['posts'][i]['key'] in reached), default=-1)
    for index, post in enumerate(line['posts']):
        if not fixed(post) or not post.get('occ'):
            continue
        cursor = target_index(line, index)
        if cursor <= farthest:
            next_index = next((i for i in indexes if i > cursor), None)
            post['mode101']['target'] = line['posts'][next_index]['key'] if next_index is not None else None
