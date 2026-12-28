"""Score-rule workbench; HR stays read-only, SYSTEM_ADMIN keeps the original edit boundary."""
from datetime import date
import json
from uuid import uuid4
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session
from app.database.connection import read_transaction
from app.services.concurrent_reads import grouped_read
from app.services.background_admission import read_policy_snapshot
from app.services.score_config_transactions import begin_edit, commit_edit
from app.v2_auth import V2User, require_permissions, current_user
from app.database.connection import get_db
from app.deduction_policy import RETIRED_CLOCK_CODES
from app.v2_models import ScoringPolicy, RecognitionType, DeductionType, DeductionLevel, Role, RecognitionScoreRule
from app.services import scoring_policies as P
from app.services.identity import recognition_rule_score
from app.date_utils import parse_iso_date
from app.http_utils import client_ip
from app.services.audit import write_audit

router = APIRouter()


def policy_date(value, label):
    parsed=parse_iso_date(value,label)
    if parsed.isoformat()!=value:
        raise HTTPException(422, '日期格式必须为YYYY-MM-DD')
    return parsed


@router.get('/scoring/deduction-options')
def deduction_options(on_date: str = '', db: Session = Depends(get_db), user=Depends(current_user)):
    from app.deduction_policy import direct_only_deduction_user, DIRECT_HIDDEN_DEDUCTION_CODES, DEDUCTION_TYPE_ORDER
    day = on_date or date.today().isoformat()
    policy_date(day,'事件日期')
    direct=direct_only_deduction_user(user)
    rows=[]
    for item in db.query(DeductionType).filter_by(active=True).order_by(DeductionType.id):
        policy=P.category(db,'deduction','all',item.code,day)
        if not policy['active'] or not policy['direct' if direct else 'manager'] or direct and (item.code in DIRECT_HIDDEN_DEDUCTION_CODES or policy['mode']=='fixed'):
            continue
        rows.append(dict(id=item.id,code=item.code,name=policy.get('name',item.name),repeat_check=policy['repeat']=='upgrade',fixed_points=policy['score'] if policy['mode']=='fixed' else None))
    order={code:index for index,code in enumerate(DEDUCTION_TYPE_ORDER)}
    rows.sort(key=lambda row:(order.get(row['code'],len(order)),row['id']))
    return {'types':rows,'levels':[dict(id=l.id,code=l.code,name=l.name,points=float(P.level_score(db,l,day))) for l in db.query(DeductionLevel).filter_by(active=True).order_by(DeductionLevel.points)]}


@router.get('/scoring/recognition-options')
def recognition_options(scope: str = 'frontline', on_date: str = '', db: Session = Depends(get_db), user=Depends(current_user)):
    if scope not in ('frontline','supervisor'):
        raise HTTPException(422, '计分人群无效')
    day = on_date or date.today().isoformat()
    policy_date(day, '认可日期')
    return P.recognition_types(db, scope, day)


@router.get('/hr/scoring-config')
async def read_config(request: Request, on_date: str = '', db: Session = Depends(get_db), user=Depends(require_permissions('HR_MANAGE'))):
    day = on_date or date.today().isoformat()
    policy_date(day, '生效日期')
    can_edit = user.role.code == 'SYSTEM_ADMIN' or user.delegated('score_edit')
    snapshot = await read_policy_snapshot(request, db, day, _load_config)
    return {**snapshot, 'can_edit': can_edit, 'editor_protocol': 1}


def _load_config(engine, day):
    def load():
        with Session(bind=engine, autoflush=False) as db, read_transaction(db):
            return _config_snapshot(db, day)

    # The global policy is identical across HR viewers. Permission is per request.
    return grouped_read((engine, 'scoring-config', day), load)


def _check_editor(request, changes):
    # A cached workbench could submit the previous date's values after a
    # failed date switch. Native API clients retain their revision contract.
    marker = request.headers.get('x-score-editor')
    if marker is None and request.headers.get('sec-fetch-site') != 'same-origin':
        return
    if any(marker != '1/' + item.effective_date for item in changes):
        raise HTTPException(409, '分值设置页面版本或生效日期不匹配，请刷新工作台后重新核对')


def _config_snapshot(db, day):
    result = {'revision': P.revision(db), 'date': day, 'recognition': {}, 'roles': {}, 'deduction': [], 'levels': []}
    lookup = P.effective_lookup(db, day)
    categories = db.query(RecognitionType).filter_by(active=True).order_by(RecognitionType.id).all()
    codes = {
        'frontline': ('TA_SUPERVISOR', 'SUPERVISOR', 'TA_GSM', 'GSM', 'AM', 'OM'),
        'supervisor': ('TA_GSM', 'GSM', 'AM', 'OM'),
    }
    roles = {r.code: r for r in db.query(Role).filter(Role.code.in_(codes['frontline']))}
    # Match recognition_score_for_role: latest active as of day, otherwise earliest active.
    defaults = {}
    for rule in db.query(RecognitionScoreRule).filter(
            RecognitionScoreRule.active.is_(True),
            RecognitionScoreRule.role_id.in_([r.id for r in roles.values()])
    ).order_by(RecognitionScoreRule.effective_date, RecognitionScoreRule.id):
        if rule.role_id not in defaults or rule.effective_date <= day:
            defaults[rule.role_id] = rule

    for scope, role_codes in codes.items():
        result['recognition'][scope] = []
        for t in categories:
            policy = P.category(db, 'recognition', scope, t.code, day, lookup=lookup)
            result['recognition'][scope].append(dict(
                code=t.code, **{**policy, 'name': policy.get('name', t.name)}, dedicated=t.code == 'POC'))
        recipient = 'SUPERVISOR' if scope == 'supervisor' else 'CM'
        result['roles'][scope] = []
        for code in role_codes:
            role = roles[code]
            score = P.role_score(db, code, day, recipient, lookup=lookup)
            if score is None:
                score = recognition_rule_score(defaults.get(role.id), code, recipient)
            result['roles'][scope].append(dict(code=code, name=role.name, score=float(score)))

    for t in db.query(DeductionType).filter_by(active=True).order_by(DeductionType.id):
        policy = P.category(db, 'deduction', 'all', t.code, day, lookup=lookup)
        if t.code not in RETIRED_CLOCK_CODES:
            result['deduction'].append(dict(code=t.code, **{**policy, 'name': policy.get('name', t.name)}))
    result['levels'] = [
        dict(code=t.code, name=t.name, score=float(P.level_score(db, t, day, lookup=lookup)))
        for t in db.query(DeductionLevel).filter_by(active=True).order_by(DeductionLevel.points)
    ]
    return result


class Change(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: str
    kind: str
    scope: str
    code: str = ''
    effective_date: str
    policy: dict


@router.post('/hr/scoring-config')
def save_config(body: Change, request: Request, db: Session = Depends(get_db), user: V2User = Depends(require_permissions('HR_MANAGE'))):
    if user.role.code != 'SYSTEM_ADMIN' and not user.delegated('score_edit'):
        raise HTTPException(403, '全局计分规则仅最高管理员可调整')
    policy_date(body.effective_date,'生效日期')
    if body.kind not in ('recognition','deduction','role','level'):
        raise HTTPException(422,'规则类型无效')
    _check_editor(request, [body])
    user = begin_edit(db, request, body.revision)
    code = write_change(body, request, db, user)
    return {'ok':True,'code':code,'revision':commit_edit(db)}


def write_change(body, request, db, user):
    code = body.code or 'CUSTOM_'+uuid4().hex[:20]
    if body.kind == "deduction" and code in RETIRED_CLOCK_CODES:
        raise HTTPException(400, "该考勤类别已合并，不能重新启用")
    policy = dict(body.policy)
    if body.kind == 'deduction' and not body.code:
        policy['group'] = [code]
    value=P.validate(db,body.kind,body.scope,code,policy)
    if body.kind in ('recognition','deduction'):
        model=RecognitionType if body.kind=='recognition' else DeductionType
        row=db.query(model).filter_by(code=code).first()
        if body.code and not row:
            raise HTTPException(404,'类别不存在')
        if db.query(model).filter(model.name==value['name'],model.code!=code).first():
            raise HTTPException(409,'类别名称已存在')
        for other in db.query(model).filter(model.code!=code):
            effective=P.category(db,body.kind,body.scope,other.code,body.effective_date)
            if effective.get('name',other.name)==value['name']:
                raise HTTPException(409,'类别名称已存在')
        if not row:
            db.add(model(code=code,name=value['name'],active=True))
    row=db.query(ScoringPolicy).filter_by(kind=body.kind,scope=body.scope,code=code,effective_date=body.effective_date).first()
    before=json.loads(row.policy_json) if row else None
    if row:
        row.policy_json=P.dump(value);row.version+=1
    else:
        db.add(ScoringPolicy(kind=body.kind,scope=body.scope,code=code,effective_date=body.effective_date,policy_json=P.dump(value)))
    write_audit(db,user.employee,'修改计分规则','scoring_policy',code,before=before,
                after=dict(kind=body.kind,scope=body.scope,effective_date=body.effective_date,policy=value),ip_address=client_ip(request))
    return code


class BatchChange(BaseModel):
    model_config = ConfigDict(extra='forbid')
    revision: str
    changes: list[Change]


@router.post('/hr/scoring-config/batch')
def save_batch(body: BatchChange, request: Request, db: Session = Depends(get_db), user=Depends(require_permissions('HR_MANAGE'))):
    if user.role.code != 'SYSTEM_ADMIN' and not user.delegated('score_edit'):
        raise HTTPException(403, '全局计分规则仅最高管理员可调整')
    if not 1 <= len(body.changes) <= 6 or any(item.kind not in ('role','level') for item in body.changes):
        raise HTTPException(422, '仅允许批量保存角色或等级分值')
    keys = [(item.kind,item.scope,item.code,item.effective_date) for item in body.changes]
    if len(set(keys)) != len(keys):
        raise HTTPException(422, '不能重复提交同一规则')
    for item in body.changes:
        policy_date(item.effective_date,'生效日期')
    if any(item.revision != body.revision for item in body.changes):
        raise HTTPException(409, '计分规则版本不一致，请刷新后重新核对')
    _check_editor(request, body.changes)
    user = begin_edit(db, request, body.revision)
    codes = [write_change(item,request,db,user) for item in body.changes]
    return {'ok':True,'codes':codes,'revision':commit_edit(db)}
