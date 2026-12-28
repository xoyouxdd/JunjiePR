"""Bounded, permission-scoped activity reads; mutations stay in activities.py."""
import json
from sqlalchemy import select, or_, and_, case, func
from app.activities_models import Activity, ActivityLot, ActivityAward, ActivityBid, ActivityPrize
from app.v2_models import Employee
from app.services import activities as service


def membership(column, value, path=None):
    elements = (func.json_each(column, path) if path else func.json_each(column)).table_valued('value')
    return select(1).select_from(elements).where(elements.c.value == value).exists()


def managed(user):
    return or_(Activity.owner_id == user.id, membership(Activity.helpers_json, user.id))


def participated(user):
    awards = select(1).select_from(ActivityAward).join(ActivityLot).where(
        ActivityLot.activity_id == Activity.id, ActivityAward.employee_id == user.id).exists()
    bids = select(1).select_from(ActivityBid).join(ActivityLot).where(
        ActivityLot.activity_id == Activity.id, ActivityBid.employee_id == user.id).exists()
    return or_(awards, bids)


def auction_scope(user):
    circle_id, title = service.auction_identity(user)
    if not title:
        return False
    rules = ActivityLot.auction_rules_json
    query = select(1).select_from(ActivityLot).where(ActivityLot.activity_id == Activity.id,
        membership(rules, title, '$.titles'))
    if title != 'LEAD':
        query = query.where(or_(func.json_array_length(rules, '$.circle_ids') == 0,
                                membership(rules, circle_id, '$.circle_ids')))
    return query.exists()


def scoped(db, user, *, template_history=True):
    from app.services.activity_clearance import in_circle
    legacy_scope = or_(Activity.template_key.is_(None), Activity.template_key.notin_(['auction', 'clearance']))
    public = and_(Activity.state != 'draft', or_(Activity.circles_json == '[]',
        membership(Activity.circles_json, user.employee.attraction_id)),
        or_(legacy_scope, and_(Activity.template_key == 'auction', auction_scope(user)),
            and_(Activity.template_key == 'clearance', in_circle(user)))) if service.eligible(user) else False
    history = participated(user) if template_history else and_(legacy_scope, participated(user))
    return db.query(Activity).filter(or_(managed(user), history, public))


def read_event(db, event_id, user, *, template_history=True):
    event = scoped(db, user, template_history=template_history).filter(Activity.id == event_id).first()
    if not event:
        service.fail('活动不存在或不在参与范围内', 404)
    return event


def auction_live(db, user, event_ids, *, history=False):
    snapshot = {'balance': service.balances(db, user.id), 'server_time': service.now().isoformat(), 'events': []}
    if not event_ids:
        return snapshot

    events = {event.id: event for event in scoped(db, user, template_history=history).filter(
        Activity.id.in_(event_ids), Activity.template_key.in_(['auction', 'clearance']), Activity.state != 'draft')}
    if not events:
        return snapshot

    states = {event_id: {'id': event_id, 'state': event.state, 'lots': []} for event_id, event in events.items()}
    own_bid = select(func.max(ActivityBid.amount)).where(ActivityBid.lot_id == ActivityLot.id,
        ActivityBid.employee_id == user.id).scalar_subquery()
    from app.services.activity_clearance import scope, participant_count
    clearance_scope = {e.id: scope(e, user) for e in events.values() if e.template_key == 'clearance'}
    for event_id in clearance_scope:
        if service.manages(events[event_id], user):
            states[event_id]['participants'] = participant_count(db, event_id)
    for lot, my_bid in db.query(ActivityLot, own_bid).filter(ActivityLot.activity_id.in_(list(events))).order_by(ActivityLot.id):
        has_bid = my_bid is not None
        event = events[lot.activity_id]
        if event.template_key == 'clearance':
            in_scope = clearance_scope[event.id]
        else:
            in_scope = service.can_bid_lot(user, json.loads(lot.auction_rules_json or 'null'))
        if not in_scope and not service.manages(events[lot.activity_id], user):
            if not history or not (has_bid or (event.template_key == 'auction' and service.has_lot_history(db, lot.id, user.id))):
                continue
        states[lot.activity_id]['lots'].append({'id': lot.id, 'state': lot.state, 'highest_price': lot.highest_price,
            'leading': lot.highest_employee_id == user.id, 'ends_at': lot.ends_at.isoformat(),
            'in_scope': in_scope, 'has_bid': has_bid, 'price': lot.price,
            **({'my_bid': my_bid or 0} if event.template_key == 'clearance' else {})})
    snapshot['events'] = list(states.values())
    return snapshot


def pending_awards(db, employee_id):
    return db.query(ActivityAward).join(ActivityLot).join(Activity).filter(
        ActivityAward.employee_id == employee_id,
        ActivityAward.cost > 0,
        ActivityAward.state.in_(("pending", "ready", "issued", "disputed")),
    )


def pending_redemption(db, employee_id):
    count, cost, title, state, event_id = pending_awards(db, employee_id).with_entities(
        func.count(ActivityAward.id), func.sum(ActivityAward.cost),
        func.max(Activity.title), func.max(ActivityAward.state), func.max(Activity.id),
    ).one()
    if not count:
        return None
    return {
        "count": count,
        "cost": cost,
        "title": title if count == 1 else None,
        "state": state if count == 1 else None,
        "event_id": event_id if count == 1 else None,
    }


def pending_redemptions(db, employee_id, page, page_size):
    query = pending_awards(db, employee_id)
    total = query.count()
    priority = case((ActivityAward.state.in_(("ready", "issued")), 0), else_=1)
    rows = query.with_entities(
        ActivityAward.id, Activity.id, Activity.title, ActivityAward.cost, ActivityAward.state,
    ).order_by(priority, ActivityAward.id.desc()).offset((page - 1) * page_size).limit(page_size)
    return {
        "page": page, "page_size": page_size, "total": total,
        "items": [{"id": award_id, "event_id": event_id, "title": title, "cost": cost, "state": state}
                  for award_id, event_id, title, cost, state in rows],
    }


def listing(db, user, page, page_size, view, event_id=None):
    query = scoped(db, user, template_history=view in {'mine', 'sign'} or event_id is not None)
    if event_id is not None:
        query = query.filter(Activity.id == event_id)
    if view == 'manage':
        query = query.filter(managed(user))
    elif view == 'mine':
        query = query.filter(participated(user))
    elif view == 'sign':
        query = query.filter(select(1).select_from(ActivityAward).join(ActivityLot).where(
            ActivityLot.activity_id == Activity.id, ActivityAward.employee_id == user.id,
            ActivityAward.state.in_(['issued', 'disputed'])).exists())
    # scoped() selects one row per activity (filters use EXISTS). The route
    # pins a read snapshot before calling us, including for an empty page.
    total = query.with_entities(func.count(Activity.id)).scalar()
    offset = (page - 1) * page_size
    items = (query.order_by(Activity.id.desc()).offset(offset).limit(page_size).all()
             if offset < total else [])
    # All owner/helper rows are explicitly included by scoped(), even drafts.
    # A filtered page, an individual event or a personal tab cannot establish
    # the global management flag. Keep its independent scope check there.
    if event_id is None and (view == 'manage' or (view == 'all' and not total)):
        can_manage = bool(total)
    else:
        can_manage = db.query(scoped(db, user).filter(managed(user)).exists()).scalar()
    return {'can_create': service.creator(user), 'can_manage': can_manage,
        'eligible': service.eligible(user), 'balance': service.balances(db, user.id),
        'pending_signatures': db.query(ActivityAward).filter(ActivityAward.employee_id == user.id,
            ActivityAward.state.in_(['issued','disputed'])).count(),
        'page': page, 'page_size': page_size, 'total': total,
        'items': [{'id': e.id, 'title': e.title, 'kind': e.kind, 'state': e.state,
                   'template_key': e.template_key, 'ends_at': e.ends_at.isoformat(),
                   'circle_ids': json.loads(e.circles_json)} for e in items]}


def records(db, event, user, page, page_size, status, keyword):
    manager = service.manages(event, user)
    query = db.query(ActivityAward, Employee, ActivityPrize.name).join(ActivityLot,
        ActivityAward.lot_id == ActivityLot.id).join(Employee, Employee.id == ActivityAward.employee_id).outerjoin(
        ActivityPrize, ActivityPrize.id == ActivityAward.prize_id).filter(ActivityLot.activity_id == event.id)
    if not manager:
        query = query.filter(ActivityAward.employee_id == user.id)
    # Counts describe the same search scope, before the selected state is applied.
    if keyword:
        term = keyword.strip().lstrip('#')
        # User input can be longer than SQLite's signed 64-bit primary key.
        number = int(term) if term.isascii() and term.isdigit() else None
        conditions = [ActivityAward.id == number] if number is not None and 0 < number <= 9223372036854775807 else []
        if manager:
            conditions += [Employee.name.contains(keyword, autoescape=True), Employee.employee_no.contains(keyword, autoescape=True)]
        query = query.filter(or_(*conditions) if conditions else False)
    counts = dict(query.with_entities(ActivityAward.state, func.count(ActivityAward.id)).group_by(ActivityAward.state).all())
    if status != 'all':
        query = query.filter(ActivityAward.state == status)
    total = query.count()
    items = query.order_by(ActivityAward.id).offset((page-1)*page_size).limit(page_size).all()
    from app.services.activity_receipts import award_evidence
    evidence = award_evidence(db, [a.id for a, _, _ in items])
    return {'page': page, 'page_size': page_size, 'total': total, 'counts': counts,
        'items': [{'id': a.id, 'lot_id': a.lot_id, 'cost': a.cost, 'state': a.state,
                   'prize': name, 'reason': a.reason, 'overdue': a.state == 'ready' and service.now() > event.claim_until,
                   **service.default_amounts(a),
                   **evidence.get(a.id, {}),
                   **({'employee_name': employee.name, 'employee_no': employee.employee_no} if manager else {})}
                  for a, employee, name in items]}
