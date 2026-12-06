"""On-demand account activity and workday records for the formal rotation board."""
import json

from sqlalchemy import and_, case, func, literal, or_, select, union_all
from sqlalchemy.orm import aliased

from app.employee_numbers import employee_number
from app.rotation import service as S
from app.rotation.models import RotationAccount
from app.rotation.namespace import FORMAL_OPERATION_ARCHIVE, tables_for
from app.rotation.temporary import TemporaryMember
from app.v2_models import Employee


def _query(db, aid, day, *, include_archive=False, with_run=False):
    event = tables_for(db).RotationEvent
    archived_run = literal(False)
    if include_archive and db.info.get('rotation_formal'):
        sources = (event.__table__, FORMAL_OPERATION_ARCHIVE)
        operations = union_all(*(select(source, literal(source is FORMAL_OPERATION_ARCHIVE).label('archived_run')).where(
            source.c.attraction_id == aid, *([source.c.work_date == day] if day else []), source.c.actor_type != 'system',
            source.c.event_type != 'workflow_checkpoint') for source in sources)).subquery()
        archived_run = operations.c.archived_run
        event = aliased(event, operations, adapt_on_names=True)
    # Employee and screen account primary keys belong to separate namespaces.
    # Only a personal action from an old temporary session identifies its own operator by subject.
    old_personal = and_(event.actor_type == 'temporary', event.actor_id.is_(None),
                        event.event_type.in_(('depart', 'arrive', 'batch_check_in', 'exception_report')))
    account = func.coalesce(
        func.json_extract(event.detail_json, '$.rotation_actor_no'), Employee.employee_no,
        RotationAccount.login_account, case((old_personal, event.employee_no)),
    ).label('account')
    query = (db.query(event, account)
             .outerjoin(Employee, and_(event.actor_type == 'employee', Employee.id == event.actor_id))
             .outerjoin(RotationAccount, and_(event.actor_type.in_(('screen', 'supervisor', 'manager')),
                                              RotationAccount.id == event.actor_id))
             .filter(event.attraction_id == aid, event.event_type != 'workflow_checkpoint'))
    if day:
        query = query.filter(event.work_date == day)
    return event, account, query.add_columns(archived_run) if with_run else query


def _actor_key(kind, actor_id, account):
    if kind == 'system':
        return None
    if actor_id is not None:
        return f'{kind}:id:{actor_id}'
    return f'{kind}:no:{account}' if account else None


def _fallback_names(db, aid, day, numbers):
    if not numbers:
        return {}
    entry = tables_for(db).RotationRosterEntry
    upload = S.display_roster_upload(db, aid, day)
    names = {}
    if upload:
        names.update(db.query(entry.employee_no, entry.name).filter(
            entry.upload_id == upload.id, entry.work_date == day, entry.employee_no.in_(numbers)).all())
    missing = numbers - names.keys()
    if missing and db.info.get('rotation_formal'):
        names.update(db.query(TemporaryMember.employee_no, TemporaryMember.name)
                     .filter(TemporaryMember.attraction_id == aid, TemporaryMember.employee_no.in_(missing)).all())
    return names


def event_page(db, aid, day, scope, actor_key, employee_no, before_id, limit):
    event, number, query = _query(db, aid, day, include_archive=scope == 'account', with_run=True)
    if scope == 'account' or actor_key:
        query = query.filter(event.actor_type != 'system')
    if actor_key:
        parts = actor_key.split(':', 2)
        if len(parts) != 3 or not parts[2] or parts[1] not in ('id', 'no'):
            raise S.ActionError('操作账号无效')
        kind, field, value = parts
        query = query.filter(event.actor_type == kind)
        if field == 'id':
            if not value.isascii() or not value.isdecimal() or len(value) > 18:
                raise S.ActionError('操作账号无效')
            query = query.filter(event.actor_id == int(value))
        else:
            query = query.filter(event.actor_id.is_(None), number == value)
    if employee_no:
        involved = func.json_each(event.detail_json, '$.involved_people').table_valued('value')
        also_involved = select(1).select_from(involved).where(involved.c.value == employee_no).exists()
        query = query.filter(or_(event.employee_no == employee_no, also_involved))
    if scope == 'account':
        if before_id is not None:
            stamp = query.with_entities(event.created_at).filter(event.id == before_id).scalar()
            if stamp is None:
                raise S.ActionError('操作记录已变化，请刷新后重新查询')
            query = query.filter(or_(event.created_at < stamp, and_(event.created_at == stamp, event.id < before_id)))
        query = query.order_by(event.created_at.desc())
    elif before_id is not None:
        query = query.filter(event.id < before_id)
    rows = query.order_by(event.id.desc()).limit(limit + 1).all()
    page = [(row, account, archived, json.loads(row.detail_json or '{}')) for row, account, archived in rows[:limit]]
    missing = {}
    for row, _, _, detail in page:
        if row.employee_no and not detail.get('rotation_identity', {}).get('name'):
            missing.setdefault(row.work_date, set()).add(row.employee_no)
    names = {workday: _fallback_names(db, aid, workday, numbers) for workday, numbers in missing.items()}
    return {
        'items': [{**S.event_record(row, detail, names.get(row.work_date, {})), 'actor_no': account,
                   'work_date': row.work_date, 'recorded_at': row.created_at.isoformat(),
                   'archived_run': archived, 'actor_key': _actor_key(row.actor_type, row.actor_id, account)}
                  for row, account, archived, detail in page],
        'next_before_id': page[-1][0].id if len(rows) > limit else None,
    }


def actors(db, aid, day, q):
    event, account, query = _query(db, aid, day, include_archive=True)
    matches = query.with_entities(func.max(event.id)).filter(
        event.actor_type != 'system', or_(event.actor_id.is_not(None), account.is_not(None)))
    if q:
        matches = matches.filter(or_(event.actor_name.contains(q, autoescape=True),
                                     account.contains(q, autoescape=True), account == employee_number(q)))
    # Employees keep their ID across number/name changes. Sessions without a durable employee ID use the recorded login.
    matches = matches.group_by(event.actor_type, event.actor_id, case((event.actor_id.is_(None), account))).correlate(None)
    rows = (query.with_entities(event.actor_type, event.actor_id, account, event.actor_name)
            .filter(event.id.in_(matches)).order_by(case((account == q, 0), else_=1), event.id.desc()).limit(12).all())
    return [{'key': _actor_key(kind, actor_id, no), 'kind': kind, 'account': no, 'name': name}
            for kind, actor_id, no, name in rows]


def _incident(pid, at, kind):
    return {'employee_no': pid, 'name': None, 'at': at, 'type': kind, 'description': None,
            'line': None, 'post': None, 'allowed_at': None, 'deadline_at': None, 'reason': None,
            'reported_at': None, 'reported_by': None, 'resolved_at': None, 'status': 'unknown',
            'handler': None, 'handler_no': None, 'resolution': None}


def _apply_report(incident, report):
    for key, source in [('name', 'name'), ('line', 'line'), ('status', 'status'), ('reason', 'reason'),
                        ('reported_at', 'reportedAt'), ('resolved_at', 'resolvedAt')]:
        if report.get(source) is not None:
            incident[key] = report[source]


def exception_page(db, aid, day, employee_no, status, offset, limit, group_people=False):
    day_table = tables_for(db).RotationDay
    raw = (db.query(func.json_extract(day_table.state_json, '$.exceptionReports'))
           .filter_by(attraction_id=aid, work_date=day).scalar())
    incidents = {}
    for report in json.loads(raw or '[]'):
        pid, at = report.get('pid'), report.get('at')
        if not pid or at is None or employee_no and pid != employee_no:
            continue
        item = _incident(pid, at, 'forecast_timeout')
        _apply_report(item, report)
        incidents['forecast_timeout', pid, at] = item

    event, number, query = _query(db, aid, day)
    # Ignore ordinary pool moves and handovers. Only evidence linked to a particular timeout can close it.
    query = query.filter(or_(
        event.event_type.in_(('forecast_timeout', 'exception_report', 'task_timeout', 'timeout_case_open',
                              'timeout_case_resolved')),
        and_(event.event_type.in_(('pool_move', 'request_sick')),
             func.json_extract(event.detail_json, '$.endedException.at').is_not(None)),
        and_(event.event_type.in_(('manual_forecast_complete', 'depart')),
             func.json_extract(event.detail_json, '$.timeout.at').is_not(None)),
    ))
    if employee_no:
        query = query.filter(or_(event.employee_no == employee_no, event.event_type == 'timeout_case_resolved'))
    legacy_cases = {}
    for record, account in query.order_by(event.id):
        kind, pid = record.event_type, record.employee_no
        detail = json.loads(record.detail_json or '{}')
        case_id = detail.get('case')
        if kind == 'timeout_case_resolved':
            for item in legacy_cases.get(case_id, {}).values():
                item.update(status='manager_resolved', resolved_at=record.minute, handler=record.actor_name,
                            handler_no=account, resolution='个案核实完成')
            continue
        if not pid:
            continue
        if kind in ('task_timeout', 'timeout_case_open'):
            # A case may expand several times. Only its explicitly named root is a timeout worker.
            key = (kind, pid, case_id if case_id else record.id)
            if key not in incidents:
                item = _incident(pid, record.minute, kind)
                item.update(line=record.line, post=record.post, status='pending' if case_id else 'unknown',
                            description='关联任务等待核实' if case_id else '任务超过确认时限')
                incidents[key] = item
                if case_id:
                    legacy_cases.setdefault(case_id, {})[pid] = item
            continue
        evidence = detail.get('endedException') or detail.get('timeout') or detail
        at = evidence.get('at', record.minute if kind == 'forecast_timeout' else None)
        if at is None:
            continue
        key = ('forecast_timeout', pid, at)
        if key not in incidents:
            incidents[key] = _incident(pid, at, 'forecast_timeout')
        item = incidents[key]
        name = detail.get('rotation_identity', {}).get('name')
        if name and not item['name']:
            item['name'] = name
        if kind == 'forecast_timeout':
            assignment = evidence.get('assignment') or {}
            item.update(line=record.line or item['line'], post=record.post or assignment.get('entryPost'),
                        description=assignment.get('why') or '未按时确认上岗',
                        allowed_at=evidence.get('allowedAt'), deadline_at=evidence.get('deadlineAt'))
        elif kind == 'exception_report':
            # A later manual resolution in the retained day must survive an earlier reason submission.
            if item['resolved_at'] is None:
                _apply_report(item, detail)
            item.update(reason=detail.get('reason'), reported_at=detail.get('reportedAt', record.minute),
                        reported_by=record.actor_name)
            if detail.get('status') == 'self_resolved':
                item.update(status='self_resolved', resolved_at=detail.get('resolvedAt', record.minute),
                            handler=record.actor_name, handler_no=account, resolution='本人提交原因并恢复')
        elif item['status'] != 'self_resolved':
            destination = {'pending':'待确定休息', 'rest':'休息区', 'away':'圈外', 'meal':'餐休区',
                           'other':'其他人员'}.get(detail.get('pool'), detail.get('pool'))
            resolution = ('移至' + destination if destination else
                          '安排病假' if kind == 'request_sick' else '安排上岗')
            item.update(status='manager_resolved', resolved_at=record.minute, handler=record.actor_name,
                        handler_no=account, resolution=resolution)

    rows = sorted((item for item in incidents.values() if not status or item['status'] == status),
                  key=lambda item: (item['at'], item['employee_no']), reverse=True)
    page = rows if group_people else rows[offset:offset + limit]
    names = _fallback_names(db, aid, day, {i['employee_no'] for i in page if not i['name']})
    for item in page:
        item['name'] = item['name'] or names.get(item['employee_no']) or item['employee_no']
    if group_people:
        groups = {}
        for item in rows:
            person = groups.setdefault(item['employee_no'], {'employee_no': item['employee_no'], 'name': item['name'], 'incidents': []})
            person['incidents'].append(item)
        people = list(groups.values())
        return {'items': people[offset:offset + limit], 'total': len(rows), 'people_count': len(people),
                'choices': [{'pid': p['employee_no'], 'name': p['name']} for p in people],
                'next_offset': offset + limit if offset + limit < len(people) else None}
    return {'items': page, 'total': len(rows), 'people_count': len({r['employee_no'] for r in rows}),
            'next_offset': offset + limit if offset + limit < len(rows) else None}
