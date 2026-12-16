"""Authenticated activity API; serialization and idempotency cover every mutation."""
from datetime import datetime, timedelta, timezone
from typing import Literal
from io import BytesIO
import json
import uuid
from anyio import CapacityLimiter
from anyio.lowlevel import RunVar
from fastapi import APIRouter, Depends, Response, Request, UploadFile, File, Query
from starlette.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator, ConfigDict
from sqlalchemy import text
from app.v2_auth import current_user, load_user_identity
from app.database.connection import get_db
from app.activities_models import Activity, ActivityLot, ActivityAward, ActivityOperation, ActivityPrizePhoto, ActivityPrize, ActivityBid
from app.services import activities as service
from app.services import activity_clearance as clearance
from app.services.activity_points import digest
from app.activity_priority import activity_write, yield_to_rotation

router = APIRouter(prefix='/activities')

# One short auction query or bid at a time, before authentication checks out
# a connection. Keep the DB transaction for integrity across server processes.
_auction_slots = RunVar[CapacityLimiter]('activity_auction_slots')


async def auction_slot():
    limiter = _auction_slots.get(None)
    if limiter is None:
        limiter = CapacityLimiter(1)
        _auction_slots.set(limiter)
    async with limiter:
        await yield_to_rotation()
        yield


class StrictModel(BaseModel):
    model_config = ConfigDict(extra='forbid', str_strip_whitespace=True)


class RequestKey(StrictModel):
    request_key: str = Field(min_length=8, max_length=80)


class PrizeFields(StrictModel):
    name: str = Field(min_length=1, max_length=120)
    description: str = Field(default='', max_length=2000)
    quantity: int = Field(ge=1, le=1000, strict=True)


class PrizeSpec(PrizeFields):
    photo_id: str | None = Field(default=None, pattern=r'^[0-9a-f]{32}$')


class DraftPrizeSpec(PrizeSpec):
    id: int | None = Field(default=None, ge=1, strict=True)


class AuctionRules(StrictModel):
    starts_at: datetime
    circle_ids: list[int] = Field(default_factory=list, max_length=100)
    titles: list[Literal['INTERN', 'CM', 'TR', 'LEAD']] = Field(min_length=1, max_length=4)

    @field_validator('starts_at')
    @classmethod
    def shanghai(cls, value):
        return local_time(value)


class LotFields(StrictModel):
    name: str = Field(min_length=1, max_length=120)
    price: int = Field(ge=1, le=1000000, strict=True)
    per_person: int = Field(default=1, ge=1, le=100, strict=True)
    step: int = Field(default=1, ge=1, le=1000000, strict=True)
    extend_seconds: Literal[0, 60] = 60
    ends_at: datetime | None = None
    auction_rules: AuctionRules | None = None

    @field_validator('ends_at')
    @classmethod
    def shanghai(cls, value):
        return local_time(value) if value else None


class LotSpec(LotFields):
    prizes: list[PrizeSpec] = Field(min_length=1, max_length=30)


class DraftLotSpec(LotFields):
    id: int | None = Field(default=None, ge=1, strict=True)
    prizes: list[DraftPrizeSpec] = Field(min_length=1, max_length=30)


def local_time(value):
    return value.astimezone(timezone(timedelta(hours=8))).replace(tzinfo=None) if value.tzinfo else value


class ActivityFields(RequestKey):
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default='', max_length=5000)
    starts_at: datetime
    ends_at: datetime
    claim_until: datetime
    location: str = Field(min_length=1, max_length=300)

    @field_validator('starts_at', 'ends_at', 'claim_until')
    @classmethod
    def shanghai(cls, value):
        return local_time(value)


class ClearanceGroup(StrictModel):
    name: str = Field(min_length=1, max_length=90)
    zone: int = Field(ge=0, le=3, strict=True)
    price: int = Field(ge=1, le=1000000, strict=True)
    quantity: int = Field(ge=1, le=300, strict=True)
    photo_id: str | None = Field(default=None, pattern=r'^[0-9a-f]{32}$')
    description: str = Field(default='', max_length=1000)


class ClearanceDraft(ActivityFields):
    deadlines: list[datetime] = Field(min_length=4, max_length=4)
    groups: list[ClearanceGroup] = Field(min_length=1, max_length=300)
    helper_employee_nos: list[str] = Field(default_factory=list, max_length=30)
    revision: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')

    @field_validator('deadlines')
    @classmethod
    def shanghai_deadlines(cls, values):
        return [local_time(v) for v in values]


class ClearanceHelpers(RequestKey):
    version: int = Field(ge=1, strict=True)
    helper_employee_nos: list[str] = Field(max_length=30)


class Relist(RequestKey):
    ends_at: datetime
    lot_ids: list[int] = Field(min_length=1, max_length=300)

    @field_validator('ends_at')
    @classmethod
    def shanghai(cls, value):
        return local_time(value)


class SigningSelection(StrictModel):
    award_ids: list[int] = Field(min_length=1, max_length=300)


class BatchIssue(RequestKey, SigningSelection):
    employee_id: int = Field(ge=1, strict=True)


class SigningItem(StrictModel):
    award_id: int = Field(ge=1, strict=True)
    revision: int = Field(ge=1, strict=True)
    snapshot_hash: str = Field(pattern=r'^[0-9a-f]{64}$')


class BatchSign(RequestKey):
    items: list[SigningItem] = Field(min_length=1, max_length=300)
    accepted: bool = Field(strict=True)
    signature: str = Field(min_length=30, max_length=280000)


class CreateActivity(ActivityFields):
    kind: Literal['draw', 'auction']
    template_key: Literal['ichiban', 'auction'] | None = None
    circle_ids: list[int] = Field(default_factory=list, max_length=100)
    helper_ids: list[int] = Field(default_factory=list, max_length=30)
    helper_employee_nos: list[str] = Field(default_factory=list, max_length=30)
    lots: list[LotSpec] = Field(min_length=1, max_length=20)


class EditDraft(ActivityFields):
    revision: str = Field(pattern=r'^[0-9a-f]{64}$')
    lots: list[DraftLotSpec] = Field(min_length=1, max_length=20)


class PublishActivity(RequestKey):
    revision: str | None = Field(default=None, pattern=r'^[0-9a-f]{64}$')


class Join(RequestKey):
    count: int = Field(ge=1, le=100, strict=True)


class Bid(RequestKey):
    amount: int = Field(ge=1, le=1000000000, strict=True)
    expected_price: int | None = Field(default=None, ge=0, le=1000000000, strict=True)
    accepted_default_terms: bool | None = Field(default=None, strict=True)


class Reason(RequestKey):
    reason: str = Field(min_length=1, max_length=1000)


class DefaultAuction(Reason):
    accepted: bool = Field(strict=True)


class Fulfill(Reason):
    action: Literal['issue', 'claim', 'refund', 'expire', 'correct', 'recall', 'request_sign', 'return_refund']
    verified_return: bool = Field(default=False, strict=True)


class SignatureRequest(RequestKey):
    revision: int = Field(ge=1, strict=True)
    snapshot_hash: str = Field(pattern=r'^[0-9a-f]{64}$')
    accepted: bool = Field(strict=True)
    signature: str = Field(min_length=30, max_length=280000)


@router.post('/photos')
async def upload_photo(file: UploadFile = File(...), db=Depends(get_db), user=Depends(current_user)):
    if not service.creator(user):
        service.fail('仅活动发起业务身份可上传奖品照片', 403)
    from app.services.activity_photos import MAX_UPLOAD
    uploader = user.id
    await run_in_threadpool(db.rollback)
    try:
        data = await file.read(MAX_UPLOAD+1)
    finally:
        await file.close()
    return await run_in_threadpool(_save_photo, db, uploader, data)


def _save_photo(db, uploader, data):
    from app.services.activity_photos import normalize_photo
    jpeg, width, height = normalize_photo(data)
    photo = ActivityPrizePhoto(id=uuid.uuid4().hex, uploaded_by=uploader, jpeg=jpeg, width=width, height=height)
    result = {'id': photo.id, 'url': f'/api/activities/photos/{photo.id}', 'width': width, 'height': height, 'bytes': len(jpeg)}
    with activity_write(db):
        # Only abandoned uploads are removed. Bound prize photos remain historical evidence.
        db.query(ActivityPrizePhoto).filter(ActivityPrizePhoto.prize_id.is_(None),
            ActivityPrizePhoto.created_at < datetime.now()-timedelta(days=7)).delete(synchronize_session=False)
        db.add(photo)
        db.commit()
    return result


@router.get('/photos/{photo_id}')
def read_photo(photo_id: str, request: Request, db=Depends(get_db), user=Depends(current_user)):
    photo = db.get(ActivityPrizePhoto, photo_id)
    if not photo:
        service.fail('照片不存在', 404)
    allowed = photo.uploaded_by == user.id if photo.prize_id is None else False
    if photo.prize_id is not None:
        prize = db.get(ActivityPrize, photo.prize_id)
        lot = db.get(ActivityLot, prize.lot_id)
        event = db.get(Activity, lot.activity_id)
        if event.template_key == 'clearance':
            allowed = service.visible(event, user)
            if not allowed and event.state != 'draft':
                # A transferred participant keeps only the photos of styles they actually bid on.
                from sqlalchemy import func
                allowed = db.query(ActivityBid.id).join(ActivityLot).filter(
                    ActivityLot.activity_id == event.id, ActivityBid.employee_id == user.id,
                    func.json_extract(ActivityLot.auction_rules_json, '$.photo_id') == photo.id).first() is not None
        elif event.template_key == 'auction':
            rules = json.loads(lot.auction_rules_json or 'null')
            allowed = service.manages(event, user) or (event.state != 'draft' and (
                service.can_bid_lot(user, rules) or service.has_lot_history(db, lot.id, user.id)))
        else:
            allowed = service.visible(event, user) or bool(db.query(ActivityAward.id).join(ActivityLot,
                ActivityAward.lot_id == ActivityLot.id).filter(ActivityLot.activity_id == event.id,
                ActivityAward.employee_id == user.id).first()) or bool(db.query(ActivityBid.id).join(ActivityLot,
                ActivityBid.lot_id == ActivityLot.id).filter(ActivityLot.activity_id == event.id,
                ActivityBid.employee_id == user.id).first())
    if not allowed:
        service.fail('照片不存在或无权查看', 404)
    # Revalidation avoids retransferring immutable photos on each activity refresh.
    # Authorization must precede 304, including after logout and circle transfers.
    etag = f'"{photo.id}"'
    headers = {'Cache-Control': 'private, no-cache', 'Vary': 'Cookie', 'ETag': etag,
        'Content-Disposition': 'inline; filename="prize.jpg"', 'X-Content-Type-Options': 'nosniff'}
    validators = [value.strip() for value in request.headers.get('if-none-match', '').split(',')]
    if etag in validators or '*' in validators:
        return Response(status_code=304, headers=headers)
    return Response(photo.jpeg, media_type='image/jpeg', headers=headers)


def atomic(db, user, payload, action, operation):
    employee_id = user.id
    fields = payload.model_dump(mode='json', exclude={'request_key'})
    if isinstance(payload, CreateActivity) and payload.template_key is None:
        # Preserve the fingerprint used by create requests saved before templates.
        fields.pop('template_key')
    if isinstance(payload, PublishActivity) and payload.revision is None:
        fields.pop('revision')
    if isinstance(payload, Bid) and payload.accepted_default_terms is None:
        fields.pop('accepted_default_terms')
    if isinstance(payload, Bid) and payload.expected_price is None:
        fields.pop('expected_price')
    for lot in fields.get('lots', []):
        if lot['auction_rules'] is None:
            lot.pop('auction_rules')
    if isinstance(payload, EditDraft):
        # Older draft edits omitted photo_id, including in their request fingerprint.
        for lot in fields['lots']:
            for prize in lot['prizes']:
                if prize['photo_id'] is None:
                    prize.pop('photo_id')
    fingerprint = digest([action, fields])
    with activity_write(db):
        prior = db.query(ActivityOperation).filter_by(employee_id=employee_id, request_key=payload.request_key).first()
        if prior:
            if prior.fingerprint != fingerprint:
                service.fail('同一请求编号不能用于不同操作')
            result = json.loads(prior.result_json)
        else:
            result = operation()
            db.add(ActivityOperation(employee_id=employee_id, request_key=payload.request_key,
                                    fingerprint=fingerprint, result_json=json.dumps(result, ensure_ascii=False)))
        db.commit()
        return result


def refresh_due(db):
    # Read paths also recover settlement immediately if a worker was interrupted.
    db.rollback()
    from app.activity_worker import process_due
    process_due()


@router.get('')
def listing(response: Response, page: int = Query(1, ge=1), page_size: int = Query(10, ge=1, le=50),
            view: Literal['all', 'mine', 'manage', 'sign'] = 'all', event_id: int | None = Query(None, ge=1),
            db=Depends(get_db), user=Depends(current_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    response.headers['Vary'] = 'Cookie'
    refresh_due(db)
    from app.services.activity_queries import listing as read_listing
    db.execute(text('BEGIN'))
    return read_listing(db, user, page, page_size, view, event_id)


@router.get('/pending-redemptions')
def read_pending_redemptions(response: Response, page: int = Query(1, ge=1),
                             page_size: int = Query(10, ge=1, le=50), db=Depends(get_db),
                             user=Depends(current_user)):
    from app.services.activity_queries import pending_redemptions
    response.headers.update({'Cache-Control': 'private, no-store', 'Vary': 'Cookie'})
    refresh_due(db)
    db.execute(text('BEGIN'))
    return pending_redemptions(db, user.id, page, page_size)


@router.get('/auction-live', dependencies=[Depends(auction_slot)])
def read_auction_live(event_id: list[int] = Query(default=[], max_length=10), history: bool = False,
                      db=Depends(get_db), user=Depends(current_user)):
    from app.services.activity_queries import auction_live
    db.rollback()
    db.execute(text('BEGIN'))
    try:
        snapshot = auction_live(db, user, event_id, history=history)
    finally:
        db.rollback()
    return JSONResponse(snapshot, headers={'Cache-Control': 'private, no-store', 'Vary': 'Cookie'})


@router.get('/clearance/helpers')
def find_clearance_helpers(response: Response, keyword: str = Query(min_length=1, max_length=80),
                           db=Depends(get_db), user=Depends(current_user)):
    response.headers['Cache-Control'] = 'private, no-store'
    return clearance.search_helpers(db, user, keyword)


@router.post('/clearance')
def create_clearance(payload: ClearanceDraft, db=Depends(get_db), user=Depends(current_user)):
    return atomic(db, user, payload, 'clearance-create', lambda: clearance.draft(db, user, payload))


@router.put('/{event_id}/clearance')
def edit_clearance(event_id: int, payload: ClearanceDraft, db=Depends(get_db), user=Depends(current_user)):
    return atomic(db, user, payload, ['clearance-edit', event_id], lambda: clearance.draft(db, user, payload, event_id))


@router.post('/{event_id}/clearance/helpers')
def adjust_clearance_helpers(event_id: int, payload: ClearanceHelpers, db=Depends(get_db), user=Depends(current_user)):
    refresh_due(db)
    return atomic(db, user, payload, ['clearance-helpers', event_id],
                  lambda: clearance.change_helpers(db, user, event_id, payload))


@router.post('/{event_id}/clearance/relist')
def relist_clearance(event_id: int, payload: Relist, db=Depends(get_db), user=Depends(current_user)):
    refresh_due(db)
    return atomic(db, user, payload, ['clearance-relist', event_id],
                  lambda: clearance.relist(db, user, event_id, payload))


@router.post('/{event_id}/clearance/issue')
def issue_clearance(event_id: int, payload: BatchIssue, db=Depends(get_db), user=Depends(current_user)):
    return atomic(db, user, payload, ['clearance-issue', event_id],
                  lambda: clearance.issue_many(db, user, event_id, payload))


@router.post('/{event_id}/clearance/signing')
def clearance_signing(event_id: int, payload: SigningSelection, response: Response,
                      db=Depends(get_db), user=Depends(current_user)):
    from app.services.activity_receipts import signing_context
    response.headers['Cache-Control'] = 'private, no-store'
    event = db.get(Activity, event_id)
    if not event or event.template_key != 'clearance':
        service.fail('清仓活动不存在', 404)
    rows = clearance.grouped_awards(db, event_id, payload.award_ids)
    return [signing_context(db, row.id, user) for row in rows]


@router.post('/{event_id}/clearance/sign')
def sign_clearance(event_id: int, payload: BatchSign, db=Depends(get_db), user=Depends(current_user)):
    return atomic(db, user, payload, ['clearance-sign', event_id],
                  lambda: clearance.sign_many(db, user, event_id, payload))


@router.get('/{event_id}')
def read_activity(event_id: int, response: Response, history: bool = False, db=Depends(get_db), user=Depends(current_user)):
    from app.services.activity_queries import read_event
    response.headers.update({'Cache-Control': 'private, no-store', 'Vary': 'Cookie'})
    refresh_due(db)
    db.execute(text('BEGIN'))
    event = read_event(db, event_id, user, template_history=history)
    return service.detail(db, event, user, include_awards=not service.manages(event, user), template_history=history)


@router.get('/{event_id}/records')
def activity_records(event_id: int, response: Response, page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=50),
                     status: Literal['all','pending','ready','issued','disputed','signed','claimed','refunded','expired','defaulted'] = 'ready',
                     keyword: str = Query('', max_length=80), db=Depends(get_db), user=Depends(current_user)):
    from app.services.activity_queries import read_event, records
    response.headers.update({'Cache-Control': 'private, no-store', 'Vary': 'Cookie'})
    refresh_due(db)
    db.execute(text('BEGIN'))
    return records(db, read_event(db, event_id, user), user, page, page_size, status, keyword.strip())


@router.get('/{event_id}/export')
def export_receipts(event_id: int, db=Depends(get_db), user=Depends(current_user)):
    from app.services.activity_export import export_snapshot, build_workbook
    from app.excel_export_utils import content_disposition
    from app.excel_presentation import save_export_workbook
    from app.v2_watermark import watermark_workbook
    from app.v2_models import AuditLog
    refresh_due(db)
    try:
        db.execute(text('BEGIN'))
        event = service.event_for(db, event_id, user)
        if event.owner_id != user.id:
            service.fail('仅活动发起人可导出领取核销数据', 403)
        data = export_snapshot(db, event)
        operator_id, operator_name, operator_no = user.id, user.name, user.employee.employee_no
    finally:
        db.rollback()
    workbook = build_workbook(data)
    watermark_workbook(workbook, operator_no)
    output = BytesIO()
    save_export_workbook(workbook, output)
    output.seek(0)
    with activity_write(db):
        db.add(AuditLog(operator_id=operator_id, operator_name=operator_name, action='导出活动领取核销',
            entity_type='activity', entity_id=str(event_id), created_at=service.now(),
            after_json=json.dumps({'rows': len(data['rows']), 'spent': data['spent'], 'refund': data['refund']}, ensure_ascii=False)))
        db.commit()
    return StreamingResponse(output, media_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', headers={
        'Content-Disposition': content_disposition(f'activity_{event_id}_receipts.xlsx', f'活动领取核销_{event_id}.xlsx'),
        'Cache-Control': 'private, no-store', 'Vary': 'Cookie'})


@router.post('')
def create(payload: CreateActivity, db=Depends(get_db), user=Depends(current_user)):
    return atomic(db, user, payload, 'create', lambda: service.create(db, user, payload))


@router.put('/{event_id}/draft')
def edit_draft(event_id: int, payload: EditDraft, db=Depends(get_db), user=Depends(current_user)):
    return atomic(db, user, payload, ['edit-draft', event_id],
        lambda: service.edit_draft(db, service.event_for(db, event_id, user), user, payload))


@router.post('/{event_id}/publish')
def publish(event_id: int, payload: PublishActivity, db=Depends(get_db), user=Depends(current_user)):
    return atomic(db, user, payload, ['publish', event_id],
        lambda: service.publish(db, service.event_for(db, event_id, user), user, revision=payload.revision))


@router.post('/lots/{lot_id}/join')
def join(lot_id: int, payload: Join, db=Depends(get_db), user=Depends(current_user)):
    refresh_due(db)
    def run():
        lot, event = service.lot_for(db, lot_id, user)
        return service.join(db, lot, event, user, payload.count)
    return atomic(db, user, payload, ['join', lot_id], run)


@router.post('/lots/{lot_id}/bid', dependencies=[Depends(auction_slot)])
def bid(lot_id: int, payload: Bid, db=Depends(get_db), user=Depends(current_user)):
    refresh_due(db)
    def run():
        lot, event = service.lot_for(db, lot_id, user)
        if event.template_key in ('auction', 'clearance') and (not user.employee.is_active or not user.account.enabled):
            service.fail('当前账号不能参与竞拍', 403)
        bidder = load_user_identity(db, user.employee, user.account) if event.template_key in ('auction', 'clearance') else user
        return service.bid(db, lot, event, bidder, payload.amount, accepted_default_terms=payload.accepted_default_terms,
                           expected_price=payload.expected_price)
    return atomic(db, user, payload, ['bid', lot_id], run)


@router.post('/lots/{lot_id}/cancel')
def cancel(lot_id: int, payload: Reason, db=Depends(get_db), user=Depends(current_user)):
    refresh_due(db)
    def run():
        lot, event = service.lot_for(db, lot_id, user)
        service.cancel_lot(db, lot, event, user, payload.reason)
        return {'id': lot.id, 'state': lot.state}
    return atomic(db, user, payload, ['cancel', lot_id], run)


@router.post('/{event_id}/cancel')
def cancel_event(event_id: int, payload: Reason, db=Depends(get_db), user=Depends(current_user)):
    refresh_due(db)
    def run():
        event = service.event_for(db, event_id, user)
        if event.owner_id != user.id:
            service.fail('仅发起GSM可取消活动', 403)
        lots = db.query(ActivityLot).filter_by(activity_id=event.id).all()
        if event.state in {'cancelled', 'completed'} or any(lot.state not in {'open', 'cancelled'} for lot in lots):
            service.fail('已有开奖或成交结果，请逐笔处理，不能整场取消')
        for lot in lots:
            if lot.state == 'open':
                service.cancel_lot(db, lot, event, user, payload.reason)
        event.state = 'cancelled'
        return {'id': event.id, 'state': event.state}
    return atomic(db, user, payload, ['cancel-event', event_id], run)


@router.post('/awards/{award_id}/fulfill')
def fulfill(award_id: int, payload: Fulfill, db=Depends(get_db), user=Depends(current_user)):
    refresh_due(db)
    def run():
        award = db.get(ActivityAward, award_id)
        if not award:
            service.fail('奖品记录不存在', 404)
        lot, event = service.lot_for(db, award.lot_id, user)
        return service.fulfill(db, award, event, user, payload.action, payload.reason, payload.verified_return)
    return atomic(db, user, payload, ['fulfill', award_id], run)


@router.post('/awards/{award_id}/auction-default')
def auction_default(award_id: int, payload: DefaultAuction, db=Depends(get_db), user=Depends(current_user)):
    def run():
        award = db.get(ActivityAward, award_id)
        if not award or award.employee_id != user.id:
            service.fail('成交记录不存在或不属于本人', 404)
        if not payload.accepted:
            service.fail('请确认违约积点后再提交', 422)
        lot = db.get(ActivityLot, award.lot_id)
        event = db.get(Activity, lot.activity_id)
        return service.settle_auction_default(db, award, event, user, payload.reason)
    return atomic(db, user, payload, ['auction-default', award_id], run)


@router.get('/awards/{award_id}/signing')
def signing_context(award_id: int, response: Response, db=Depends(get_db), user=Depends(current_user)):
    from app.services.activity_receipts import signing_context as context
    response.headers.update({'Cache-Control': 'private, no-store', 'Vary': 'Cookie'})
    return context(db, award_id, user)


@router.post('/awards/{award_id}/sign')
def sign_receipt(award_id: int, payload: SignatureRequest, db=Depends(get_db), user=Depends(current_user)):
    from app.services.activity_receipts import sign
    return atomic(db, user, payload, ['sign', award_id], lambda: sign(db, award_id, user, payload))


@router.post('/awards/{award_id}/dispute')
def dispute_receipt(award_id: int, payload: Reason, db=Depends(get_db), user=Depends(current_user)):
    from app.services.activity_receipts import dispute
    return atomic(db, user, payload, ['dispute', award_id], lambda: dispute(db, award_id, user, payload.reason))


@router.get('/receipts/{receipt_id}')
def receipt_archive(receipt_id: str, response: Response, db=Depends(get_db), user=Depends(current_user)):
    from app.services.activity_receipts import receipt_for, receipt_data
    response.headers.update({'Cache-Control': 'private, no-store', 'Vary': 'Cookie'})
    receipt, award = receipt_for(db, receipt_id, user)
    return receipt_data(receipt, award)


@router.get('/receipts/{receipt_id}/signature')
def receipt_signature(receipt_id: str, db=Depends(get_db), user=Depends(current_user)):
    from app.services.activity_receipts import receipt_for
    receipt, award = receipt_for(db, receipt_id, user)
    return Response(receipt.signature_png, media_type='image/png', headers={
        'Cache-Control': 'private, no-store', 'Vary': 'Cookie', 'X-Content-Type-Options': 'nosniff'})


@router.post('/{event_id}/complete')
def complete(event_id: int, payload: RequestKey, db=Depends(get_db), user=Depends(current_user)):
    refresh_due(db)
    def run():
        event = service.event_for(db, event_id, user)
        if event.owner_id != user.id:
            service.fail('仅发起GSM可结案', 403)
        if event.state != 'published' or db.query(ActivityLot).filter_by(activity_id=event.id, state='open').count():
            service.fail('仍有未结束的奖池或拍品')
        if db.query(ActivityAward).join(ActivityLot, ActivityAward.lot_id == ActivityLot.id).filter(
            ActivityLot.activity_id == event.id, ActivityAward.state.in_(['pending', 'ready', 'issued', 'disputed'])).count():
            service.fail('仍有待开奖、待领取、待本人签收或签收异常记录')
        from app.services.activity_receipts import ensure_archives_complete
        ensure_archives_complete(db, event.id)
        event.state = 'completed'
        service.audit(db, user, event, '活动结案', {})
        return {'id': event.id, 'state': event.state}
    return atomic(db, user, payload, ['complete', event_id], run)
