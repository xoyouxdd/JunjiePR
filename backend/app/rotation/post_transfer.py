"""Move a physical post between lines and update its actual or planned occupant."""
from app.rotation.engine import ActionError, _m, post_plan_by_key, remap_post_plan, reserved_post_pid


def transferable_post(post):
    return not any(post.get(key) for key in ('hold', 'draftHold', 'plannedHold', 'hold101', 'mode101', 'closeAfterRelief'))


def transfer_post_status(line, post, now):
    from app.rotation.forecast import post_closure_due, scheduled_opening

    if post.get('openExpired'):
        return 'expired'
    if scheduled_opening(post):
        return 'scheduled'
    if line.get('active') and post.get('open'):
        if post_closure_due(post, now) or post.get('closeAfterRelief'):
            return 'closing'
        return 'opening' if post.get('openRequest') and not post.get('occ') else 'open'
    if not line.get('active') and (post.get('resumeOpen') or not post.get('draftClosed') and not post.get('openAt')):
        return 'wait_line'
    return 'closed'


def transfer_options(eng, now):
    return {post['key']: {'status': transfer_post_status(line, post, now), 'allowed': transferable_post(post)}
            for line in eng.d['lines'] for post in line['posts'] if post.get('key')}


def release_reservation(state, assignments, post_key):
    from app.rotation import daily

    released = {plan.pop(post_key, None) for plan in assignments.values()} - {None}
    plan = state['plan']
    if not released or not plan.get('push7'):
        return
    if 'push7Targets' not in plan:
        targets = daily.push7_target_slots(state)
        plan['push7Targets'] = {relief: targets[key] for key, relief in daily.seven_relief_slots(state).items()
                                if key in targets}
    dropped = {relief for relief, target in plan['push7Targets'].items() if target in released}
    for relief in dropped:
        plan['push7Targets'].pop(relief)
    plan['push7'] = [relief for relief in plan['push7'] if relief not in dropped]


def supersede_affected_handoffs(eng, line_id, post):
    for person in eng.P.values():
        result = person.get('batchResult')
        if not result or result.get('line') != line_id or result.get('superseded'):
            continue
        chain = result.get('handoffChain')
        if chain is None:
            # Legacy receipts only include their immediate handoff by name.
            handoff = result.get('handoff') or {}
            affected = post['name'] in (handoff.get('post'), handoff.get('destination'))
        else:
            affected = any(post['key'] in (step.get('postKey'), step.get('destinationKey')) for step in chain)
        if affected:
            result['superseded'] = True


def transfer_destination(eng, body):
    source = eng.line(body.get('line'))
    target = eng.line(body.get('target_line'))
    if source is target:
        raise ActionError('请选择另一条目标线路')
    post = next((p for p in source['posts'] if p['key'] == body.get('post_key')), None)
    if post is None:
        raise ActionError('原岗位已变化，请重新选择')
    index = body.get('target_i')
    if type(index) is not int or not 0 <= index <= len(target['posts']):
        raise ActionError('目标岗位位置不正确')
    if len(source['posts']) <= 1:
        raise ActionError('原线路至少须保留一个岗位')
    if any(p.get('mode101') for line in (source, target) for p in line['posts']):
        raise ActionError('涉及 101 或待恢复线路，请完成恢复后再跨线移岗')
    if not transferable_post(post):
        raise ActionError('请先解除定岗或完成等待接替的撤岗')
    if any(p['name'] == post['name'] for p in target['posts']):
        raise ActionError('目标线路已有同名岗位，请先调整名称')
    return source, target, post, index


def move_planned_post(state, source, original, target, index, assignments):
    target['posts'].insert(index, source['posts'].pop(original))
    remap_post_plan(state, assignments)


def transfer(eng, body, now, actor):
    from app.rotation import forecast as F

    source, target, post, index = transfer_destination(eng, body)
    person = eng.P.get(post.get('occ'))
    if post.get('occ') and (not person or person['state'] not in {'onpost', 'notyet'}):
        raise ActionError('岗位人员状态已变化，请刷新后重试')
    original = source['posts'].index(post)
    assignments = post_plan_by_key(eng.d)
    worker = person or eng.P.get(reserved_post_pid(eng.d, source['id'], original))
    target_active = bool(target.get('active'))
    outcome = None
    F.expire_closed_line_opening(source, post, now)
    if not target_active:
        release_reservation(eng.d, assignments, post['key'])
        if person and person['state'] == 'onpost':
            F.release_closed_post_worker(eng, post, now)
            outcome = person['state']
        elif worker:
            outcome = 'unassigned'
            worker['line'] = None
        if worker:
            worker['confirmationSequence'] = worker.get('confirmationSequence', 0) + 1
        if post.get('open') and post.get('openAt') and now < _m(post['openAt']):
            # Batch placement can materialize an addition before its effective time.
            post.update(opened=False, openRequest=True, manual=False)
            post.pop('resumeOpen', None)
        elif post.get('open'):
            post['resumeOpen'] = True
        elif source.get('active') and not F.scheduled_opening(post):
            post['draftClosed'] = True
        post.update(open=False, occ=None, since=None)
        F.expire_closed_line_opening(target, post, now)
    elif not source.get('active'):
        F.resume_line_post(post, now)
        if not person:
            post['since'] = None
    move_planned_post(eng.d, source, original, target, index, assignments)
    if target_active and person and person['state'] == 'onpost':
        # Accounting segments follow line membership, while displayed/continuous clocks stay intact.
        start = person.get('lineSegmentStart', person.get('lineStart'))
        if start is not None:
            boundary = max(now, start)
            if boundary > start:
                eng.h.segment(person['pid'], source['id'], start, boundary)
            person['lineSegmentStart'] = boundary
        person['line'] = target['id']
        person['lastLine'] = target['id']
        if target['id'] not in person.setdefault('visited', []):
            person['visited'].append(target['id'])
        person['confirmationSequence'] = person.get('confirmationSequence', 0) + 1
        if person.get('batchResult'):
            person['batchResult']['superseded'] = True
        outcome = 'carried'
    elif target_active and worker:
        outcome = 'reserved'
    supersede_affected_handoffs(eng, source['id'], post)
    eng.d['postTransferRevision'] = eng.d.get('postTransferRevision', 0) + 1
    effect = {'postStatus': transfer_post_status(target, post, now), 'openAt': post.get('openAt'),
              'targetActive': target_active, 'workerOutcome': outcome,
              'workerName': worker['name'] if worker else None}
    eng.h.log('post_transfer', actor, worker['pid'] if worker else None, target['id'], post['name'],
              {'postKey': post['key'], 'fromLine': source['id'], 'fromPosition': original + 1,
               'toLine': target['id'], 'toPosition': index + 1, 'preservedClocks': outcome == 'carried', **effect})
    return effect
