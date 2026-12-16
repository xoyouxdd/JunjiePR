"""Clearance-specific policy. All writes use the activity router's serialized transaction."""
import json
from types import SimpleNamespace

from sqlalchemy import func, or_
from sqlalchemy.orm import defer

from app.activities_models import (Activity, ActivityAward, ActivityBid, ActivityClearance,
                                   ActivityLot, ActivityPrize, ActivityPrizePhoto)
from app.employee_numbers import employee_number
from app.services import activities as act
from app.services import activity_receipts as receipts
from app.services.employee_types import is_due
from app.services.identity import roles_at
from app.v2_models import Attraction, Employee, UserAccount

ZONES = ('大件区', '中件区', '小件区', '清仓区')
CIRCLE = '热力追踪'
BIDDERS = {'CM', 'TR', 'TA_SUPERVISOR', 'SUPERVISOR', 'TA_GSM'}


def in_circle(user):
    circle = user.employee.attraction
    return bool(act.eligible(user) and user.role.code in BIDDERS and circle and circle.name == CIRCLE
                and circle.active and circle.employee_circle and user.employee.is_active and user.account.enabled
                and not is_due(user.employee.employee_type, user.employee.internship_ends_on))


def scope(event, user):
    return in_circle(user) and user.employee.attraction_id in json.loads(event.circles_json)


def require_owner(db, event_id, user, states=('draft', 'published')):
    event = db.get(Activity, event_id)
    if not event or event.template_key != 'clearance' or user.id != event.owner_id:
        act.fail('仅本场清仓活动发起人可操作', 403)
    if event.state not in states:
        act.fail('当前活动状态不允许此操作')
    return event


def account_rows(db):
    return db.query(Employee).join(UserAccount, UserAccount.employee_id == Employee.id).filter(
        Employee.is_active.is_(True), UserAccount.enabled.is_(True), Employee.account_deleted_at.is_(None))


def helper_info(e):
    return {'name': e.name, 'employee_no': e.employee_no, 'id': e.id}


def search_helpers(db, user, keyword):
    if not act.creator(user):
        act.fail('仅活动发起身份可查找协办人', 403)
    keyword = keyword.strip()
    if not keyword:
        return []
    rows = account_rows(db).filter(Employee.id != user.id, or_(
        Employee.employee_no == employee_number(keyword), Employee.name.contains(keyword, autoescape=True)
    )).order_by(Employee.id).limit(15)
    return [helper_info(e) for e in rows if not is_due(e.employee_type, e.internship_ends_on)]


def helper_ids(db, owner, numbers):
    keys = {employee_number(n) for n in numbers}
    employees = account_rows(db).filter(Employee.employee_no.in_(keys)).all() if keys else []
    if len(employees) != len(keys) or any(is_due(e.employee_type, e.internship_ends_on) for e in employees):
        act.fail('协办人工号不存在或账号不可用', 422)
    if any(e.id == owner.id for e in employees):
        act.fail('发起人无需重复添加为协办人', 422)
    return sorted(e.id for e in employees)


def change_helpers(db, user, event_id, payload):
    event = require_owner(db, event_id, user, ('published',))
    config = db.get(ActivityClearance, event.id)
    if payload.version != config.version:
        act.fail('协办名单已变化，请刷新后重试')
    new = helper_ids(db, user, payload.helper_employee_nos)
    old = set(json.loads(event.helpers_json))
    added = set(new) - old
    if added:
        leading = db.query(ActivityLot.id).filter(ActivityLot.activity_id == event.id,
            ActivityLot.highest_employee_id.in_(added), ActivityLot.state == 'open').first()
        unfinished = db.query(ActivityAward.id).join(ActivityLot).filter(ActivityLot.activity_id == event.id,
            ActivityAward.employee_id.in_(added), ActivityAward.state.notin_(['signed', 'refunded'])).first()
        if leading or unfinished:
            act.fail('新增协办人仍有领先拍品、未签收或异常记录，请处理完毕再添加')
    event.helpers_json = json.dumps(new)
    config.former_helpers_json = json.dumps(sorted((set(json.loads(config.former_helpers_json)) | old) - set(new)))
    config.version += 1
    act.audit(db, user, event, '清仓活动调整协办人', {'before': sorted(old), 'after': new})
    return {'id': event.id, 'version': config.version}


def capture_opening(db, event):
    if event.template_key != 'clearance' or event.state != 'published' or event.starts_at > act.now():
        return
    config = db.get(ActivityClearance, event.id)
    if config.captured_at:
        return
    excluded = {event.owner_id, *json.loads(event.helpers_json), *json.loads(config.former_helpers_json)}
    employees = account_rows(db).filter(Employee.attraction_id.in_(json.loads(event.circles_json))).all()
    ids = [e.id for e in employees if e.id not in excluded and not is_due(e.employee_type, e.internship_ends_on)]
    roles = roles_at(db, ids)
    ids = [i for i in ids if roles.get(i) and roles[i].code in BIDDERS]
    config.opening_points = sum(max(0, n) for n in act.available_points_for_employees(db, ids).values())
    config.opening_count = len(ids)
    config.captured_at = act.now()


def draft(db, user, payload, event_id=None):
    if not act.creator(user):
        act.fail('仅活动发起身份可以创建或编辑清仓活动', 403)
    circle = db.query(Attraction).filter_by(name=CIRCLE, active=True, employee_circle=True).first()
    if not circle:
        act.fail('热力追踪景点圈未启用', 422)
    ends = payload.deadlines
    times = [payload.starts_at, *ends, payload.claim_until]
    if any(a >= b for a, b in zip(times, times[1:])) or payload.ends_at != ends[-1]:
        act.fail('请依次设置开拍、大件、中件、小件、清仓及领取截止时间', 422)
    if sum(item.quantity for item in payload.groups) > 300:
        act.fail('每场最多 300 件拍品', 422)
    if len({''.join(g.name.split()).casefold() for g in payload.groups}) != len(payload.groups):
        act.fail('同款请合并填写数量，不可重复上架', 422)
    helpers = helper_ids(db, user, payload.helper_employee_nos)
    if event_id is None:
        event = Activity(owner_id=user.id, kind='auction', template_key='clearance', state='draft')
    else:
        event = require_owner(db, event_id, user, ('draft',))
        contents = act.activity_contents(db, event)
        act.require_current_draft(db, event, contents, payload.revision)
        lots, prizes = contents
        # Drafts have never accepted bids. Keep only photos already bound to this draft
        # and still requested by this owner. Binding checks below prevent sharing across events.
        ids = [p.id for group in prizes.values() for p in group]
        keep = {g.photo_id for g in payload.groups if g.photo_id}
        photos = db.query(ActivityPrizePhoto).options(defer(ActivityPrizePhoto.jpeg))
        for photo in photos.filter(ActivityPrizePhoto.prize_id.in_(ids)):
            if photo.id in keep:
                photo.prize_id = None
            else:
                db.delete(photo)
        db.flush()
        for group in prizes.values():
            for p in group:
                db.delete(p)
        db.flush()
        for lot in lots:
            db.delete(lot)
        db.flush()
    event.title, event.description = payload.title, payload.description
    event.circles_json, event.helpers_json = json.dumps([circle.id]), json.dumps(helpers)
    event.starts_at, event.ends_at = payload.starts_at, ends[-1]
    event.location, event.claim_until = payload.location, payload.claim_until
    db.add(event)
    db.flush()
    config = db.get(ActivityClearance, event.id) if event_id else ActivityClearance(activity_id=event.id)
    config.deadlines_json = json.dumps([t.isoformat() for t in ends])
    db.add(config)
    items = []
    for group_no, group in enumerate(payload.groups, 1):
        for number in range(1, group.quantity+1):
            rules = {'group': group_no, 'number': number, 'zone': group.zone, 'photo_id': group.photo_id,
                     'starts_at': event.starts_at.isoformat(), 'name': group.name}
            label = f'{ZONES[group.zone]} · {group.name} · {number:02d}号'
            lot = ActivityLot(activity_id=event.id, name=label, price=group.price, step=1, per_person=1,
                ends_at=ends[group.zone], extend_seconds=60, auction_rules_json=json.dumps(rules, ensure_ascii=False))
            db.add(lot)
            items.append((lot, group, number))
    # Allocate all lot IDs together, retaining the original order and photo
    # ownership checks in the same transaction.
    db.flush()
    for lot, group, number in items:
        act.add_prize(db, user, lot, SimpleNamespace(name=group.name, description=group.description,
            quantity=1, photo_id=group.photo_id if number == 1 else None))
    act.audit(db, user, event, '编辑清仓草稿' if event_id else '创建清仓草稿', {'title': event.title})
    return {'id': event.id, 'state': event.state}


def validate_bid(db, event, lot, user, accepted):
    config = db.get(ActivityClearance, event.id)
    if not scope(event, user) or user.id in json.loads(config.former_helpers_json):
        act.fail('不在本场参拍范围或曾担任协办人', 403)
    capture_opening(db, event)
    rules = json.loads(lot.auction_rules_json)
    other = db.query(ActivityLot.id).filter(ActivityLot.activity_id == event.id,
        ActivityLot.id != lot.id, ActivityLot.state.in_(['open', 'settled']),
        ActivityLot.highest_employee_id == user.id,
        func.json_extract(ActivityLot.auction_rules_json, '$.group') == rules['group']).first()
    if other:
        act.fail('每款限得一件，已有领先或成交的同款拍品')
    first = not db.query(ActivityBid.id).join(ActivityLot).filter(
        ActivityLot.activity_id == event.id, ActivityBid.employee_id == user.id).first()
    if first and accepted is not True:
        act.fail('请先同意本场竞拍及领取规则', 422)
    return first


def relist(db, user, event_id, payload):
    event = require_owner(db, event_id, user, ('published',))
    if not act.now() < payload.ends_at < event.claim_until:
        act.fail('重拍截止应晚于当前时间且早于领取截止', 422)
    lots = db.query(ActivityLot).filter_by(activity_id=event_id, state='unsold').order_by(ActivityLot.id).all()
    if [lot.id for lot in lots] != sorted(payload.lot_ids):
        act.fail('流拍清单已变化，请刷新后核对')
    for lot in lots:
        lot.price, lot.ends_at, lot.state = 1, payload.ends_at, 'open'
        rules = json.loads(lot.auction_rules_json)
        rules['relisted'] = True
        rules['relist_end'] = payload.ends_at.isoformat()
        lot.auction_rules_json = json.dumps(rules, ensure_ascii=False)
    event.ends_at = max(event.ends_at, payload.ends_at)
    act.audit(db, user, event, '清仓流拍重拍', {'lots': payload.lot_ids, 'ends_at': payload.ends_at.isoformat()})
    return {'count': len(lots)}


def grouped_awards(db, event_id, ids):
    if len(ids) != len(set(ids)):
        act.fail('同一凭证不能重复提交', 422)
    rows = db.query(ActivityAward).join(ActivityLot).filter(ActivityLot.activity_id == event_id,
        ActivityAward.id.in_(ids)).order_by(ActivityAward.id).all()
    if len(rows) != len(ids) or len({a.employee_id for a in rows}) != 1:
        act.fail('仅可一次办理同场同一员工的凭证', 422)
    return rows


def issue_many(db, user, event_id, payload):
    event = act.event_for(db, event_id, user)
    if event.template_key != 'clearance' or not act.manages(event, user):
        act.fail('无本场发放权限', 403)
    rows = grouped_awards(db, event_id, payload.award_ids)
    if rows[0].employee_id != payload.employee_id:
        act.fail('领取人与凭证不匹配')
    for award in rows:
        act.fulfill(db, award, event, user, 'issue', '核对实物后发放，等待本人签收')
    return {'count': len(rows)}


def sign_many(db, user, event_id, payload):
    event = db.get(Activity, event_id)
    if not event or event.template_key != 'clearance':
        act.fail('清仓活动不存在', 404)
    ids = [item.award_id for item in payload.items]
    rows = grouped_awards(db, event_id, ids)
    if rows[0].employee_id != user.id:
        act.fail('仅可本人签收', 403)
    for item in payload.items:
        receipts.sign(db, item.award_id, user, SimpleNamespace(revision=item.revision,
            snapshot_hash=item.snapshot_hash, accepted=payload.accepted, signature=payload.signature))
    act.audit(db, user, event, '清仓同批本人签收', {'award_ids': ids})
    return {'count': len(ids)}


def fill_detail(db, user, event, result, lots, prizes_by_lot):
    manager = result['manager']
    config = db.get(ActivityClearance, event.id)
    in_scope = scope(event, user)
    eligible = in_scope and user.id not in json.loads(config.former_helpers_json) and not manager
    result['in_scope'] = eligible
    result['deadlines'] = json.loads(config.deadlines_json)
    if result['owner']:
        result['helper_version'] = config.version
        result['helpers'] = [helper_info(e) for e in db.query(Employee).filter(
            Employee.id.in_(result['helper_ids'])).order_by(Employee.id)]
    # A person's bids on a single piece can only increase. Never expose rival identities.
    mine = dict(db.query(ActivityBid.lot_id, func.max(ActivityBid.amount)).join(ActivityLot).filter(
        ActivityLot.activity_id == event.id, ActivityBid.employee_id == user.id).group_by(ActivityBid.lot_id).all())
    result['terms_accepted'] = bool(mine)
    query = db.query(ActivityAward).join(ActivityLot).filter(ActivityLot.activity_id == event.id)
    if not manager:
        query = query.filter(ActivityAward.employee_id == user.id)
    awards = {a.lot_id: a for a in query}
    evidence = receipts.award_evidence(db, [a.id for a in awards.values()])
    names = {}
    if manager:
        names = {e.id: helper_info(e) for e in db.query(Employee).filter(
            Employee.id.in_({a.employee_id for a in awards.values()}))}
    now = act.now()
    if manager:
        counts = {}
        for a in awards.values():
            counts[a.state] = counts.get(a.state, 0) + 1
        charged = sum(a.cost for a in awards.values())
        refunded = sum(a.cost for a in awards.values() if a.state == 'refunded')
        result['summary'] = dict(records=len(awards), net_used=charged-refunded, refunded=refunded,
            opening_points=config.opening_points, opening_count=config.opening_count,
            captured_at=config.captured_at, participants=participant_count(db, event.id),
            frozen=sum(l.highest_price for l in lots if l.state == 'open'), counts=counts)
    for lot in lots:
        if not manager and not in_scope and lot.id not in mine and lot.id not in awards:
            continue
        rules = json.loads(lot.auction_rules_json)
        prize = prizes_by_lot[lot.id][0]
        url = '/api/activities/photos/'+rules['photo_id'] if rules['photo_id'] else None
        a = awards.get(lot.id)
        award = {'id': a.id, 'lot_id': lot.id, 'cost': a.cost, 'state': a.state, 'prize': lot.name,
                 'reason': a.reason, 'overdue': a.state == 'ready' and now > event.claim_until,
                 **evidence.get(a.id, {})} if a else None
        if a and manager:
            award.update(employee_id=a.employee_id, employee_name=names[a.employee_id]['name'],
                         employee_no=names[a.employee_id]['employee_no'], own=a.employee_id == user.id)
        result['lots'].append(dict(id=lot.id, name=lot.name, price=lot.price, step=1, state=lot.state,
            ends_at=lot.ends_at.isoformat(), highest_price=lot.highest_price, leading=lot.highest_employee_id == user.id,
            auction_rules=rules, in_scope=eligible, has_bid=lot.id in mine, my_bid=mine.get(lot.id, 0),
            awards=[award] if a else [],
            prizes=[dict(name=prize.name, description=prize.description, photo_url=url, quantity=1)]))
    return result


def participant_count(db, event_id):
    return db.query(func.count(func.distinct(ActivityBid.employee_id))).join(
        ActivityLot, ActivityLot.id == ActivityBid.lot_id).filter(ActivityLot.activity_id == event_id).scalar()
