"""Application-level operations that compose rules and state changes.

101 rules never import the forecast orchestrator; commands coordinate both.
"""
from app.rotation import forecast as F, mode101
from app.rotation.engine import ActionError


def configure_mode101(eng, body, now, actor):
    line, index, post = F.locate_post(eng, body.get('post_key'))
    if not post or not post.get('mode101'):
        raise ActionError('此岗位当前不在 101 模式或待恢复状态')
    if body['action'] == 'mode101_target':
        if not post.get('occ'):
            raise ActionError('此岗位没有需要调整的人员')
        if mode101.leaving_shift(eng, post, eng.P[post['occ']], now):
            raise ActionError('准备下班，等待直接接替')
        key = body.get('target_post_key')
        options = {candidate['key']: candidate['name'] for candidate in mode101.target_options(line, index)}
        if key is not None and (not isinstance(key, str) or key not in options):
            raise ActionError('请选择本线路的开放岗位或待下线')
        post['mode101']['target'] = key
        eng.h.log('mode101_target', actor, post['occ'], line['id'], post['name'],
                  {'target': key, 'target_name': options.get(key) if key else None})
        return

    if not mode101.fixed(post) or post.get('hold'):
        raise ActionError('只能更换 101 模式中且未单独定岗的岗位人员')
    incoming = eng.person(body.get('pid'))
    if incoming['state'] not in {'onpost', 'ready', 'rest', 'pending'}:
        raise ActionError('此人当前不能接替 101 岗位')
    destination_line, destination_index, destination = line, index, post
    fixed_posts = [post]
    if 'destination_post_key' in body:
        if post.get('occ') != incoming['pid'] or incoming['state'] != 'onpost':
            raise ActionError('101 岗位人员已变化，请重新拖拽')
        destination_line, destination_index, destination = F.locate_post(eng, body['destination_post_key'])
        if (not destination or destination is post or not destination_line.get('active')
                or not destination.get('open') or destination.get('hold') or mode101.returning(destination)):
            raise ActionError('请选择已开放且可交换的岗位')
        if mode101.fixed(destination):
            fixed_posts.append(destination)
    elif incoming['state'] == 'onpost':
        # The desktop picker supplies the incoming worker, while dragging a
        # fixed worker supplies the source and destination keys explicitly.
        source_line, source_index = eng.find_post(incoming['pid'])
        if source_line is not None:
            source = source_line['posts'][source_index]
            if mode101.fixed(source) and source is not post:
                fixed_posts.append(source)
    previous = destination.get('occ')
    if incoming['state'] == 'onpost' and (incoming.get('requestedExit') or eng.P.get(previous, {}).get('requestedExit')):
        raise ActionError('请先取消等待接替，再交换在岗人员')
    F.manual_place(eng, incoming['pid'], destination_line['id'], destination_index, 'swap', now, actor,
                   allow_fixed=tuple(slot['key'] for slot in fixed_posts))
    for slot in fixed_posts:
        mode101.reset_fixed(slot)
    eng.h.log('mode101_swap', actor, incoming['pid'], destination_line['id'], destination['name'],
              {'previous': previous, 'fixedPost': post['key']})
