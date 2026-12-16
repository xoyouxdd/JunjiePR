"""All activity mutations run under SQLite BEGIN IMMEDIATE in the caller.

Shanghai wall-clock times are stored explicitly, independent of the host timezone.
Settlement is atomic and restartable; awarded prizes are never re-drawn.
"""
from datetime import datetime, timedelta, timezone
import json
import secrets

from fastapi import HTTPException
from sqlalchemy import case, func
from app.activities_models import Activity, ActivityLot, ActivityPrize, ActivityAward, ActivityBid, ActivityPrizePhoto
from app.activity_points_models import ActivityPointsEntry
from app.quarterly_efficiency_models import EFFICIENCY_SOURCE
from app.services.activity_points import LEVELS, digest
from app.v2_models import AuditLog, Employee, Attraction
from app.employee_numbers import employee_number


EARNED_POINT_KINDS = ("recognition", "legacy_import", EFFICIENCY_SOURCE)


def now():
    return datetime.now(timezone(timedelta(hours=8))).replace(tzinfo=None)


def fail(message, code=409):
    raise HTTPException(code, message)


def eligible(user):
    return user.base_role.code == 'ADMIN' or user.base_role.code in LEVELS and not user.role.code.startswith('HR')


def creator(user):
    return user.base_role.code == 'ADMIN' and user.delegated('event_manage','redeem') or eligible(user) and user.has_role('GSM', 'TA_GSM', 'AM', 'OM')


def auction_identity(user):
    if not eligible(user):
        return None, None
    role = user.role.code
    if role in {'SUPERVISOR', 'TA_GSM', 'GSM', 'AM', 'OM'}:
        return None, 'LEAD'
    circle = user.employee.attraction
    if not circle or not circle.active or not circle.employee_circle:
        return None, None
    title = {'CM': 'CM', 'TR': 'TR', 'TA_SUPERVISOR': 'TR'}.get(role)
    if role in {'CM', 'TR'} and (user.employee.employee_type or '').strip().upper() == 'INTERN':
        title = 'INTERN'
    return circle.id, title


def can_bid_lot(user, rules):
    if not rules:
        return False
    circle_id, title = auction_identity(user)
    return title in rules['titles'] and (title == 'LEAD' or not rules['circle_ids'] or circle_id in rules['circle_ids'])


def has_lot_history(db, lot_id, employee_id):
    return any(db.query(model.id).filter_by(lot_id=lot_id, employee_id=employee_id).first()
               for model in (ActivityBid, ActivityAward))


def manages(event, user):
    return event.owner_id == user.id or user.id in json.loads(event.helpers_json)


def visible(event, user):
    if event.template_key == 'clearance':
        from app.services.activity_clearance import scope
        return manages(event, user) or (event.state != 'draft' and scope(event, user))
    return manages(event, user) or (eligible(user) and event.state != 'draft' and
        (not json.loads(event.circles_json) or user.employee.attraction_id in json.loads(event.circles_json)))


def balances(db, employee_id):
    # One SQL statement gives the ledger and holds the same SQLite snapshot.
    # Two separate reads could straddle settlement and overstate spendable points.
    holds = db.query(func.coalesce(func.sum(ActivityLot.highest_price), 0)).filter(
        ActivityLot.highest_employee_id == employee_id, ActivityLot.state == 'open').scalar_subquery()
    balance, earned, frozen = db.query(
        func.coalesce(func.sum(ActivityPointsEntry.delta), 0),
        func.coalesce(func.sum(case((ActivityPointsEntry.kind.in_(EARNED_POINT_KINDS), ActivityPointsEntry.delta), else_=0)), 0),
        holds,
    ).filter(ActivityPointsEntry.employee_id == employee_id).one()
    return {'balance': int(balance), 'earned': int(earned), 'frozen': int(frozen), 'available': int(balance - frozen)}


def available_points_for_employees(db, employee_ids):
    if not employee_ids:
        return {}
    ledger = db.query(ActivityPointsEntry.employee_id.label("employee_id"), func.sum(ActivityPointsEntry.delta).label("total")).filter(
        ActivityPointsEntry.employee_id.in_(employee_ids)).group_by(ActivityPointsEntry.employee_id).subquery()
    holds = db.query(ActivityLot.highest_employee_id.label("employee_id"), func.sum(ActivityLot.highest_price).label("total")).filter(
        ActivityLot.highest_employee_id.in_(employee_ids), ActivityLot.state == "open").group_by(ActivityLot.highest_employee_id).subquery()
    rows = db.query(Employee.id, func.coalesce(ledger.c.total, 0) - func.coalesce(holds.c.total, 0)).outerjoin(
        ledger, ledger.c.employee_id == Employee.id).outerjoin(holds, holds.c.employee_id == Employee.id).filter(Employee.id.in_(employee_ids))
    return dict(rows.all())


def audit(db, user, event, action, detail):
    db.add(AuditLog(operator_id=user.id if user else None, operator_name=user.name if user else '活动自动结算',
        action=action, entity_type='activity', entity_id=event.id,
        after_json=json.dumps(detail, ensure_ascii=False), created_at=now()))


def movement(db, award, event, delta, kind, *, label=None):
    db.add(ActivityPointsEntry(employee_id=award.employee_id, recognition_id=None, revision=1,
        delta=delta, kind=kind, origin='activity', business_date=now().date().isoformat(),
        detail_json=json.dumps({'category': event.title, 'signer_name': label or ('活动退款' if delta > 0 else '活动消费'),
            'activity_id': event.id, 'lot_id': award.lot_id, 'award_id': award.id,
            'reason': award.reason}, ensure_ascii=False)))


def event_for(db, event_id, user):
    event = db.get(Activity, event_id)
    if not event or not visible(event, user):
        fail('活动不存在或不在参与范围内', 404)
    return event


def lot_for(db, lot_id, user):
    lot = db.get(ActivityLot, lot_id)
    if not lot:
        fail('奖池或拍品不存在', 404)
    event = event_for(db, lot.activity_id, user)
    if event.template_key == 'auction' and not manages(event, user):
        if not can_bid_lot(user, json.loads(lot.auction_rules_json or 'null')):
            fail('拍品不存在或不在参与范围内', 404)
    return lot, event


def participate(event, lot, user, *, starts_at=None):
    if not eligible(user) or manages(event, user):
        fail('管理人员不能参与本人管理的活动，HR身份不参与积点消费', 403)
    if event.state != 'published' or lot.state != 'open' or not (starts_at or event.starts_at) <= now() < lot.ends_at:
        fail('活动尚未开放或已经结束')


def validate_circles(db, circle_ids):
    ids = sorted(set(circle_ids))
    if ids and db.query(Attraction).filter(Attraction.id.in_(ids), Attraction.active.is_(True),
                                          Attraction.employee_circle.is_(True)).count() != len(ids):
        fail('参与圈别不存在或已停用', 422)
    return ids


def validate_activity_schedule(db, payload, kind, template_key):
    if not payload.starts_at < payload.ends_at < payload.claim_until:
        fail('开始、截止、领取截止时间必须依次递增', 422)
    if template_key == 'ichiban' and (
        kind != 'draw' or len(payload.lots) != 1 or payload.lots[0].per_person != 1
    ):
        fail('一番赏须为单奖池必得抽奖，每人限参与一次', 422)
    if template_key == 'auction' and kind != 'auction':
        fail('拍卖模板必须使用积点竞拍', 422)
    for spec in payload.lots:
        rules = spec.auction_rules
        if (template_key == 'auction') != (rules is not None):
            fail('请为每件模板拍品填写开拍时间及参与范围', 422)
        starts_at = rules.starts_at if rules else payload.starts_at
        if not payload.starts_at <= starts_at < (spec.ends_at or payload.ends_at) <= payload.ends_at:
            fail('奖池或拍品截止时间必须在活动开放时间内', 422)
        if kind == 'auction' and (len(spec.prizes) != 1 or spec.prizes[0].quantity != 1):
            fail('每个竞拍单元必须对应一件奖品', 422)
        if rules and any(title != 'LEAD' for title in rules.titles):
            validate_circles(db, rules.circle_ids)


def auction_rules_json(spec):
    rules = spec.auction_rules
    if rules is None:
        return None
    circles = sorted(set(rules.circle_ids)) if any(title != 'LEAD' for title in rules.titles) else []
    return json.dumps({'starts_at': rules.starts_at.isoformat(), 'circle_ids': circles,
                       'titles': sorted(set(rules.titles))})


def add_prize(db, user, lot, spec):
    row = ActivityPrize(lot_id=lot.id, name=spec.name, description=spec.description, quantity=spec.quantity)
    db.add(row)
    if spec.photo_id:
        photo = db.get(ActivityPrizePhoto, spec.photo_id)
        if not photo or photo.uploaded_by != user.id or photo.prize_id is not None:
            fail('奖品照片不存在、已被使用或不属于本人，请重新选择照片', 422)
        db.flush()
        photo.prize_id = row.id
        # Persist the binding before another prize can try to use the same upload.
        db.flush()


def add_lot(db, user, event, spec):
    lot = ActivityLot(activity_id=event.id, name=spec.name, price=spec.price, per_person=spec.per_person,
        step=spec.step, extend_seconds=spec.extend_seconds, ends_at=spec.ends_at or event.ends_at,
        auction_rules_json=auction_rules_json(spec))
    db.add(lot)
    db.flush()
    for prize in spec.prizes:
        add_prize(db, user, lot, prize)


def create(db, user, payload):
    if not creator(user):
        fail('仅GSM级别及以上业务身份可创建活动', 403)
    validate_activity_schedule(db, payload, payload.kind, payload.template_key)
    circle_ids = validate_circles(db, payload.circle_ids)
    if payload.template_key == 'auction' and circle_ids:
        fail('拍卖模板的景点圈请在各拍品内配置', 422)
    helpers = set(payload.helper_ids)
    for employee_no in payload.helper_employee_nos:
        employee = db.query(Employee).filter_by(employee_no=employee_number(employee_no), is_active=True).first()
        if not employee:
            fail(f'协助人员工号不存在或已停用：{employee_no}', 422)
        helpers.add(employee.id)
    helpers = sorted(helpers - {user.id})
    if helpers and db.query(Employee).filter(Employee.id.in_(helpers), Employee.is_active.is_(True)).count() != len(helpers):
        fail('协助人员不存在或已停用', 422)
    event = Activity(owner_id=user.id, title=payload.title.strip(), description=payload.description,
        kind=payload.kind, template_key=payload.template_key, circles_json=json.dumps(circle_ids), helpers_json=json.dumps(helpers),
        starts_at=payload.starts_at, ends_at=payload.ends_at, claim_until=payload.claim_until,
        location=payload.location.strip())
    db.add(event)
    db.flush()
    for spec in payload.lots:
        add_lot(db, user, event, spec)
    audit(db, user, event, '创建积点活动', {'title': event.title})
    return {'id': event.id}


def activity_contents(db, event):
    lots = db.query(ActivityLot).filter_by(activity_id=event.id).order_by(ActivityLot.id).all()
    prizes_by_lot = {lot.id: [] for lot in lots}
    if lots:
        prizes = db.query(ActivityPrize).filter(ActivityPrize.lot_id.in_(prizes_by_lot)).order_by(ActivityPrize.id)
        for prize in prizes:
            prizes_by_lot[prize.lot_id].append(prize)
    return lots, prizes_by_lot


def draft_revision(db, event, lots, prizes_by_lot):
    # Include persisted values and row IDs so a stale form cannot save or publish a changed draft.
    extra = []
    if event.template_key == 'clearance':
        # Even an empty zone has an editable deadline independent of its lots.
        from app.activities_models import ActivityClearance
        extra.append(db.get(ActivityClearance, event.id).deadlines_json)
    return digest([event.id, event.title, event.description, event.kind, event.template_key,
        event.starts_at, event.ends_at, event.claim_until, event.location, event.circles_json, event.helpers_json,
        *extra,
        [[lot.id, lot.name, lot.price, lot.per_person, lot.step, lot.extend_seconds, lot.ends_at, lot.state,
          [[prize.id, prize.name, prize.quantity, prize.description] for prize in prizes_by_lot[lot.id]],
          *([lot.auction_rules_json] if lot.auction_rules_json else [])]
         for lot in lots]])


def require_current_draft(db, event, contents, revision):
    if revision != draft_revision(db, event, *contents):
        fail('草稿已在其他页面更新，请刷新后再操作')


def delete_draft_prizes(db, prizes):
    if prizes:
        db.query(ActivityPrizePhoto).filter(ActivityPrizePhoto.prize_id.in_([p.id for p in prizes])).delete(synchronize_session=False)
        for prize in prizes:
            db.delete(prize)


def edit_draft_prizes(db, user, lot, prizes, specs, *, allow_add_remove):
    retained = [item.id for item in specs if item.id is not None]
    retained_ids = set(retained)
    if len(retained_ids) != len(retained) or not retained_ids.issubset(prizes):
        fail('奖品与草稿奖池不一致，请刷新后再编辑', 422)
    if not allow_add_remove and (len(retained) != len(specs) or retained_ids != prizes.keys()):
        fail('奖品与草稿奖池不一致，请刷新后再编辑', 422)

    for item in specs:
        if item.id is None:
            add_prize(db, user, lot, item)
        else:
            if item.photo_id:
                fail('只有新加的奖品可以在此上传照片', 422)
            prize = prizes[item.id]
            prize.name, prize.description, prize.quantity = item.name, item.description, item.quantity

    delete_draft_prizes(db, [prizes[prize_id] for prize_id in prizes.keys() - retained_ids])


def edit_draft(db, event, user, payload):
    if event.template_key == 'clearance':
        fail('请使用清仓活动编辑入口', 422)
    if event.owner_id != user.id or not creator(user):
        fail('仅活动发起人可编辑草稿', 403)
    if event.state != 'draft':
        fail('只有未发布的草稿可以编辑')
    lots, prizes_by_lot = activity_contents(db, event)
    require_current_draft(db, event, (lots, prizes_by_lot), payload.revision)
    validate_activity_schedule(db, payload, event.kind, event.template_key)

    lots_by_id = {lot.id: lot for lot in lots}
    retained = [spec.id for spec in payload.lots if spec.id is not None]
    retained_ids = set(retained)
    if len(retained_ids) != len(retained) or not retained_ids.issubset(lots_by_id):
        fail('奖池或拍品与草稿不一致，请刷新后再编辑', 422)
    if event.template_key != 'auction' and (len(retained) != len(payload.lots) or retained_ids != lots_by_id.keys()):
        fail('奖池或拍品与草稿不一致，请刷新后再编辑', 422)
    event.title = payload.title
    event.description = payload.description
    event.location = payload.location
    event.starts_at, event.ends_at, event.claim_until = payload.starts_at, payload.ends_at, payload.claim_until
    for spec in payload.lots:
        if spec.id is None:
            if any(prize.id is not None for prize in spec.prizes):
                fail('新增拍品不能引用其他拍品奖品', 422)
            add_lot(db, user, event, spec)
            continue
        lot = lots_by_id[spec.id]
        prizes = {prize.id: prize for prize in prizes_by_lot[lot.id]}
        lot.name, lot.price, lot.per_person = spec.name, spec.price, spec.per_person
        lot.step, lot.extend_seconds, lot.ends_at = spec.step, spec.extend_seconds, spec.ends_at or event.ends_at
        lot.auction_rules_json = auction_rules_json(spec)
        edit_draft_prizes(db, user, lot, prizes, spec.prizes, allow_add_remove=event.template_key == 'ichiban')
    for removed_id in lots_by_id.keys() - retained_ids:
        delete_draft_prizes(db, prizes_by_lot[removed_id])
        db.flush()
        db.delete(lots_by_id[removed_id])
    audit(db, user, event, '编辑积点活动草稿', {'title': event.title})
    return {'id': event.id, 'state': event.state}


def publish(db, event, user, *, revision=None):
    if event.owner_id != user.id or not creator(user):
        fail('仅发起GSM可发布活动', 403)
    if event.state != 'draft' or event.ends_at <= now():
        fail('活动已发布或截止时间已过')
    if event.template_key == 'clearance':
        contents = activity_contents(db, event)
        require_current_draft(db, event, contents, revision)
        if any(l.state != 'open' or l.ends_at <= now() for l in contents[0]):
            fail('请重新核对草稿的分区截止时间和库存')
    elif revision is not None:
        require_current_draft(db, event, activity_contents(db, event), revision)
    event.state = 'published'
    if event.template_key == 'clearance':
        from app.services.activity_clearance import capture_opening
        capture_opening(db, event)
    audit(db, user, event, '发布积点活动', {})
    return {'id': event.id, 'state': event.state}


def join(db, lot, event, user, count):
    participate(event, lot, user)
    if event.kind != 'draw':
        fail('该活动需要竞价')
    purchased = db.query(ActivityAward).filter_by(lot_id=lot.id).count()
    personal = db.query(ActivityAward).filter_by(lot_id=lot.id, employee_id=user.id).count()
    capacity = int(db.query(func.sum(ActivityPrize.quantity)).filter_by(lot_id=lot.id).scalar() or 0)
    if personal + count > lot.per_person:
        fail('已超过个人参与次数限制')
    if purchased + count > capacity:
        fail('奖品剩余份数不足')
    if balances(db, user.id)['available'] < count * lot.price:
        fail('可用积点不足')
    ids = []
    for _ in range(count):
        award = ActivityAward(lot_id=lot.id, employee_id=user.id, cost=lot.price)
        db.add(award)
        db.flush()
        movement(db, award, event, -lot.price, 'activity_spend')
        ids.append(award.id)
    audit(db, user, event, '参与必得抽奖', {'lot_id': lot.id, 'numbers': ids, 'cost': count * lot.price})
    return {'numbers': ids, 'cost': count * lot.price}


def bid(db, lot, event, user, amount, *, accepted_default_terms=None, expected_price=None):
    first_bid = False
    starts_at = None
    if event.template_key == 'auction':
        rules = json.loads(lot.auction_rules_json or 'null')
        if not manages(event, user) and not can_bid_lot(user, rules):
            fail('拍品不存在或不在参与范围内', 404)
        if rules:
            starts_at = datetime.fromisoformat(rules['starts_at'])
        first_bid = not db.query(ActivityBid.id).filter_by(lot_id=lot.id, employee_id=user.id).first()
    participate(event, lot, user, starts_at=starts_at)
    if event.template_key == 'clearance':
        from app.services.activity_clearance import validate_bid
        first_bid = validate_bid(db, event, lot, user, accepted_default_terms)
    if event.kind != 'auction':
        fail('该奖池不接受竞价')
    if first_bid and accepted_default_terms is not True:
        fail('首次出价前请确认成交违约规则', 422)
    minimum = lot.highest_price + lot.step if lot.highest_employee_id else lot.price
    if event.template_key == 'clearance' and expected_price is not None and expected_price != lot.highest_price:
        fail({'code': 'price_changed', 'message': f'最新最低出价为{minimum}积点，请重新确认',
              'highest_price': lot.highest_price, 'leading': lot.highest_employee_id == user.id,
              'ends_at': lot.ends_at.isoformat(), 'balance': balances(db, user.id)})
    if amount < minimum:
        fail(f'最低有效出价为{minimum}积点')
    own_hold = lot.highest_price if lot.highest_employee_id == user.id else 0
    funds = balances(db, user.id)
    if funds['available'] < 0 or funds['available'] + own_hold < amount:
        fail('可用积点不足')
    lot.highest_employee_id, lot.highest_price = user.id, amount
    if lot.extend_seconds and (lot.ends_at - now()).total_seconds() <= lot.extend_seconds:
        lot.ends_at = now() + timedelta(seconds=lot.extend_seconds)
        # Preserve a practical pickup window even after repeated extensions.
        if event.template_key != 'clearance' or lot.ends_at >= event.claim_until:
            event.claim_until = max(event.claim_until, lot.ends_at + timedelta(days=1))
    db.add(ActivityBid(lot_id=lot.id, employee_id=user.id, amount=amount))
    audit(db, user, event, '积点竞价', {'lot_id': lot.id, 'amount': amount, 'ends_at': lot.ends_at.isoformat(),
        **({'accepted_default_rate_percent': 100 if event.template_key == 'clearance' else 25} if first_bid else {})})
    result = {'amount': amount, 'ends_at': lot.ends_at.isoformat()}
    if event.template_key == 'clearance':
        delta = amount - own_hold
        result['balance'] = {**funds, 'available': funds['available'] - delta, 'frozen': funds['frozen'] + delta}
    return result


def settle_lot(db, lot, event):
    if lot.state != 'open' or event.state != 'published' or lot.ends_at > now():
        return
    prizes = db.query(ActivityPrize).filter_by(lot_id=lot.id).order_by(ActivityPrize.id).all()
    if event.kind == 'draw':
        awards = db.query(ActivityAward).filter_by(lot_id=lot.id, state='pending').order_by(ActivityAward.id).all()
        stock = [p.id for p in prizes for _ in range(p.quantity)]
        if len(stock) < len(awards):
            raise RuntimeError(f'奖池{lot.id}库存约束异常，停止结算')
        secrets.SystemRandom().shuffle(stock)
        for award, prize_id in zip(awards, stock):
            award.prize_id, award.state = prize_id, 'ready'
        lot.state = 'settled'
    elif lot.highest_employee_id:
        award = ActivityAward(lot_id=lot.id, employee_id=lot.highest_employee_id, cost=lot.highest_price,
                              prize_id=prizes[0].id, state='ready')
        db.add(award)
        db.flush()
        movement(db, award, event, -award.cost, 'activity_spend')
        lot.state = 'settled'
    else:
        lot.state = 'unsold'
    audit(db, None, event, '活动自动开奖或成交', {'lot_id': lot.id, 'state': lot.state})
    db.flush()


def cancel_lot(db, lot, event, user, reason):
    if event.owner_id != user.id:
        fail('仅发起GSM可取消奖池或拍品', 403)
    if lot.state != 'open':
        fail('已经开奖或成交，请对无法发放的奖品逐笔退款')
    if event.state == 'published' and lot.ends_at <= now():
        fail('奖池或拍品已截止，不能取消；请等待开奖或成交后逐笔处理')
    for award in db.query(ActivityAward).filter_by(lot_id=lot.id, state='pending').all():
        award.state, award.reason = 'refunded', reason
        movement(db, award, event, award.cost, 'activity_refund')
    lot.state = 'cancelled'
    audit(db, user, event, '取消奖池或拍品', {'lot_id': lot.id, 'reason': reason})


def default_penalty(amount):
    return (amount + 2) // 4


def default_amounts(award):
    if award.state != 'defaulted':
        return {}
    penalty = default_penalty(award.cost)
    return {'penalty': penalty, 'refund': award.cost - penalty}


def settle_auction_default(db, award, event, user, reason):
    if event.template_key != 'auction' or award.state != 'ready':
        fail('仅拍卖模板中待领取的成交记录可办理违约')
    penalty = default_penalty(award.cost)
    refund = award.cost - penalty
    award.state, award.reason = 'defaulted', reason
    movement(db, award, event, refund, 'activity_refund', label='竞拍违约退回差额')
    audit(db, user, event, '积点拍卖违约', {'award_id': award.id, 'employee_id': award.employee_id,
        'cost': award.cost, 'penalty': penalty, 'refund': refund, 'reason': reason})
    return {'id': award.id, 'state': award.state, 'penalty': penalty, 'refund': refund}


def fulfill(db, award, event, user, action, reason, verified_return=False):
    if not manages(event, user):
        fail('没有发奖权限', 403)
    if event.template_key == 'clearance':
        if user.id == award.employee_id:
            fail('不可处理本人的兑奖记录', 403)
        if action not in {'issue', 'claim'} and event.owner_id != user.id:
            fail('仅发起人可以处理异常、退款和逾期', 403)
        if action in {'issue', 'claim'} and now() > event.claim_until:
            fail('已超过领取截止时间，不可发放')
    from app.services import activity_receipts as receipts
    if action in {'issue', 'claim'}:
        # Older clients cannot bypass employee signature by posting the old claim action.
        return receipts.issue(db, award, event, user, reason)
    if action in {'recall', 'request_sign', 'return_refund'}:
        return receipts.resolve(db, award, event, user, action, reason, verified_return)
    if action == 'refund' and user.id != event.owner_id:
        fail('仅发起GSM可办理退款', 403)
    if action == 'correct':
        if user.id != event.owner_id:
            fail('仅发起GSM可纠正误核销或误关闭', 403)
        if award.state not in {'claimed', 'expired'}:
            fail('仅已领取或逾期关闭记录可纠正')
        previous = award.state
        award.state, award.reason = 'ready', reason
        if event.state == 'completed':
            event.state = 'published'
        audit(db, user, event, '纠正活动核销状态', {'award_id': award.id, 'before': previous, 'reason': reason})
        return {'id': award.id, 'state': award.state}
    if award.state != 'ready':
        fail('仅待领取奖品可核销或退款；已处理记录不能重复操作')
    if action == 'refund':
        award.state, award.reason = 'refunded', reason
        movement(db, award, event, award.cost, 'activity_refund')
    elif action == 'expire':
        if now() <= event.claim_until:
            fail('尚未超过领取截止时间')
        if event.template_key == 'auction':
            return settle_auction_default(db, award, event, user, reason)
        award.state, award.reason = 'expired', reason
    audit(db, user, event, {'refund': '活动缺货退款', 'expire': '活动逾期关闭'}[action],
          {'award_id': award.id, 'employee_id': award.employee_id, 'cost': award.cost, 'reason': reason})
    return {'id': award.id, 'state': award.state}


def detail(db, event, user, *, include_awards=True, template_history=False):
    manager = manages(event, user)
    lots, prizes_by_lot = activity_contents(db, event)
    editable = event.state == 'draft' and event.owner_id == user.id and creator(user)
    result = {'id': event.id, 'title': event.title, 'description': event.description, 'kind': event.kind, 'template_key': event.template_key,
        'state': event.state, 'starts_at': event.starts_at.isoformat(), 'ends_at': event.ends_at.isoformat(),
        'claim_until': event.claim_until.isoformat(), 'location': event.location,
        'circle_ids': json.loads(event.circles_json), 'helper_ids': json.loads(event.helpers_json) if manager else [],
        'manager': manager, 'owner': event.owner_id == user.id, 'server_time': now().isoformat(),
        'in_scope': not json.loads(event.circles_json) or user.employee.attraction_id in json.loads(event.circles_json), 'lots': []}
    if editable:
        result['draft_revision'] = draft_revision(db, event, lots, prizes_by_lot)
    if event.template_key == 'clearance':
        from app.services.activity_clearance import fill_detail
        return fill_detail(db, user, event, result, lots, prizes_by_lot)
    for lot in lots:
        rules = json.loads(lot.auction_rules_json or 'null')
        bid_scope = can_bid_lot(user, rules) if event.template_key == 'auction' else result['in_scope']
        if event.template_key == 'auction' and not manager and not bid_scope:
            if not template_history or not has_lot_history(db, lot.id, user.id):
                continue
        prizes = prizes_by_lot[lot.id]
        photos = {pid: f'/api/activities/photos/{photo_id}' for pid, photo_id in db.query(
            ActivityPrizePhoto.prize_id, ActivityPrizePhoto.id).join(ActivityPrize,
            ActivityPrizePhoto.prize_id == ActivityPrize.id).filter(ActivityPrize.lot_id == lot.id)}
        awards_query = db.query(ActivityAward).filter_by(lot_id=lot.id)
        awards = (awards_query.all() if manager else awards_query.filter_by(employee_id=user.id).all()) if include_awards else []
        names = {p.id: p.name for p in prizes}
        from app.services.activity_receipts import award_evidence
        evidence = award_evidence(db, [a.id for a in awards])
        bids = db.query(ActivityBid).filter(ActivityBid.lot_id == lot.id,
            True if manager else ActivityBid.employee_id == user.id).order_by(ActivityBid.id.desc()).limit(100).all()
        result['lots'].append({'id': lot.id, 'name': lot.name, 'price': lot.price, 'step': lot.step,
            'per_person': lot.per_person, 'extend_seconds': lot.extend_seconds, 'state': lot.state,
            'ends_at': lot.ends_at.isoformat(), 'highest_price': lot.highest_price,
            'leading': lot.highest_employee_id == user.id,
            **({'auction_rules': rules, 'in_scope': bid_scope, 'has_bid': bool(bids)} if rules else {}),
            'remaining': sum(p.quantity for p in prizes) - awards_query.count() if event.kind == 'draw' else None,
            'my_count': awards_query.filter_by(employee_id=user.id).count(),
            'prizes': [{'name': p.name, 'description': p.description, 'quantity': p.quantity,
                        'photo_url': photos.get(p.id), **({'id': p.id} if editable else {})} for p in prizes],
            'awards': [{'id': a.id, 'cost': a.cost, 'state': a.state, 'prize': names.get(a.prize_id),
                'reason': a.reason, 'photo_url': photos.get(a.prize_id), 'overdue': a.state == 'ready' and now() > event.claim_until,
                **default_amounts(a),
                **evidence.get(a.id, {}),
                **({'employee_name': db.get(Employee, a.employee_id).name,
                    'employee_no': db.get(Employee, a.employee_id).employee_no} if manager else {})} for a in awards],
            'bids': [{'amount': b.amount, 'at': b.created_at.isoformat(), 'mine': b.employee_id == user.id,
                **({'employee_name': db.get(Employee, b.employee_id).name} if manager else {})}
                for b in bids]})
    if manager:
        totals = db.query(ActivityAward.state, func.count(ActivityAward.id), func.sum(ActivityAward.cost),
            func.sum((ActivityAward.cost + 2) // 4)).join(
            ActivityLot, ActivityAward.lot_id == ActivityLot.id).filter(ActivityLot.activity_id == event.id).group_by(ActivityAward.state).all()
        counts = {state: count for state, count, cost, penalty in totals}
        charged = sum(cost for state, count, cost, penalty in totals)
        refunded = sum(cost - (penalty if state == 'defaulted' else 0)
                       for state, count, cost, penalty in totals if state in {'refunded', 'defaulted'})
        result['summary'] = {'records': sum(counts.values()), 'charged': charged, 'refunded': refunded,
            'net_used': charged - refunded, 'ready': counts.get('ready', 0),
            'claimed': counts.get('signed', 0), 'legacy_claimed': counts.get('claimed', 0),
            'issued': counts.get('issued', 0), 'disputed': counts.get('disputed', 0),
            'frozen': sum(lot.highest_price for lot in lots if lot.state == 'open')}
    return result
