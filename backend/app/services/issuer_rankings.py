"""Signer-only recognition rankings shared by the two issuing boards."""
from itertools import groupby
import json
from math import ceil

from fastapi import HTTPException
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.database.reference_data import EMPLOYEE_CIRCLES, LEGACY_CIRCLE_BY_VENUE
from app.recognition_policy import effective_recognition_credit, SPECIAL_RECOGNITION_TYPES
from app.employee_numbers import employee_number
from app.role_constants import FRONTLINE_CODES, GSM_CODES, LEADER_CODES
from app.services.identity import base_roles_at, roles_at, TEMPORARY_RECOGNIZER_LABEL
from app.v2_models import Attraction, Employee, RecognitionRecord, RecognitionType, Role
from app.quarterly_efficiency_models import EFFICIENCY_SOURCE


def ranked_page(rows, keyword, page, page_size):
    """Search an already authorized and ranked population without renumbering it."""
    if page_size is None:
        return {"rows": rows}
    value = employee_number(keyword).lower()
    matched = [r for r in rows if value in r["employee_name"].lower()
               or value in r["employee_no"].lower()] if value else rows
    offset = (page - 1) * page_size
    return {"rank_total": len(rows), "total": len(matched), "page": page, "page_size": page_size,
            "pages": max(1, ceil(len(matched) / page_size)), "rows": matched[offset:offset + page_size]}


def _signed_cards(db, query):
    """Resolve legacy identities per event day, without retaining the entire range."""
    legacy_fixed_ids = {r.id for r in db.query(RecognitionType.id).filter(
        RecognitionType.code.in_(SPECIAL_RECOGNITION_TYPES))}
    known_targets = FRONTLINE_CODES | {"SUPERVISOR"}
    ordered = query.order_by(RecognitionRecord.recognition_date, RecognitionRecord.id).yield_per(512)
    for day, rows in groupby(ordered, key=lambda row: row.recognition_date):
        cards = []
        missing_signers, missing_targets = set(), set()
        for row in rows:
            # Frozen policy distinguishes role-based awards from fixed MSP/letters.
            policy = json.loads(row.scoring_policy_json) if row.scoring_policy_json else {}
            if policy.get("mode") == "fixed" or (
                    row.recognition_type_id in legacy_fixed_ids and policy.get("mode") != "role"):
                continue
            cards.append(row)
            if row.recognizer_role_code_snapshot is None:
                missing_signers.add(row.recognizer_employee_id)
            if row.employee_role_code_snapshot not in known_targets:
                missing_targets.add(row.employee_id)
        signers = roles_at(db, missing_signers, day) if missing_signers else {}
        targets = base_roles_at(db, missing_targets, day) if missing_targets else {}
        for row in cards:
            signer = signers.get(row.recognizer_employee_id)
            code = row.recognizer_role_code_snapshot or (signer.code if signer else None)
            target_code = row.employee_role_code_snapshot
            if target_code not in known_targets:
                target = targets.get(row.employee_id)
                target_code = target.code if target else None
            yield row, code, target_code


def issuer_ranking_payload(db: Session, user, start_value: str, end_value: str,
                           category: str, subtype_id: int | None, keyword: str,
                           page: int, page_size: int, attraction: Attraction | None,
                           population: str, *, supervisor_details_for: int | None = None) -> dict:
    subtype = db.get(RecognitionType, subtype_id) if subtype_id else None
    if subtype_id and (not subtype or not subtype.active):
        raise HTTPException(400, "请选择有效认可类型")
    codes = GSM_CODES | {"AM", "OM"} if category == "gsm_leader" else LEADER_CODES
    scoped_hr = user.role.code in {"HR_CIRCLE","ADMIN"}
    query = (db.query(RecognitionRecord)
             .join(Employee, Employee.id == RecognitionRecord.recognizer_employee_id)
             .join(RecognitionType, RecognitionType.id == RecognitionRecord.recognition_type_id)
             .filter(RecognitionRecord.status == "confirmed", RecognitionRecord.source != EFFICIENCY_SOURCE,
                     RecognitionRecord.recognition_date >= start_value,
                     RecognitionRecord.recognition_date <= end_value,
                     RecognitionRecord.recognizer_employee_id != RecognitionRecord.employee_id,
                     RecognitionRecord.recognizer_role_snapshot.notin_(
                         [TEMPORARY_RECOGNIZER_LABEL, "系统固定分值"]),
                     or_(RecognitionRecord.recognizer_role_code_snapshot.in_(codes),
                         RecognitionRecord.recognizer_role_code_snapshot.is_(None))))
    if attraction:
        # HR must never see records for recipients outside its authorized circle.
        query = query.filter(RecognitionRecord.home_attraction_id == attraction.id if scoped_hr else or_(
            Employee.attraction_id == attraction.id,
            and_(Employee.attraction_id.is_(None), RecognitionRecord.home_attraction_id == attraction.id),
        ))
    if subtype:
        query = query.filter(RecognitionRecord.recognition_type_id == subtype.id)
    if supervisor_details_for is not None:
        query = query.filter(RecognitionRecord.recognizer_employee_id == supervisor_details_for)
    value = employee_number(keyword).lower() if supervisor_details_for is not None else ""
    columns = [
        RecognitionRecord.id, Employee.name.label("signer_name"), Employee.employee_no.label("signer_no"),
        Employee.attraction_id.label("signer_circle"),
        RecognitionRecord.employee_id, RecognitionRecord.employee_role_code_snapshot,
        RecognitionRecord.recognizer_employee_id, RecognitionRecord.recognizer_role_code_snapshot,
        RecognitionRecord.recognition_date, RecognitionRecord.occurred_attraction_id,
        RecognitionRecord.recognition_type_id,
        RecognitionRecord.fraction, RecognitionRecord.credited_fraction,
        RecognitionRecord.scoring_policy_json,
    ]
    if supervisor_details_for is not None:
        columns.extend((RecognitionRecord.employee_name, RecognitionRecord.employee_no,
                        RecognitionRecord.content, RecognitionRecord.poc_reason))
    allowed = FRONTLINE_CODES | {"SUPERVISOR"} if population == "all" else (
        {"SUPERVISOR"} if population == "supervisor" else FRONTLINE_CODES)
    role_names = {r.code: r.name for r in db.query(Role).filter(Role.code.in_(codes)).all()}
    attractions = {a.id: a for a in db.query(Attraction).all()}
    circle_by_name = {a.name: a for a in attractions.values() if a.employee_circle}
    venue_columns = [{"key": str(circle_by_name[name].id), "name": name}
                     for name in EMPLOYEE_CIRCLES if name in circle_by_name]
    valid_keys = {c["key"] for c in venue_columns}
    aggregates = {}
    supervisor_records = []

    def empty(employee_id, employee_no, name, code):
        return {"employee_id": employee_id, "employee_no": employee_no,
                "employee_name": name, "role_name": role_names.get(code, code),
                "group_label": "", "count": 0, "supervisor_count": 0, "score": 0, "recent_date": "",
                "venue_counts": {c["key"]: 0 for c in venue_columns}}

    # Keep the existing supervisor roster, including those with no issued cards.
    if category == "leader":
        roster = db.query(Employee).filter(Employee.is_active.is_(True),
                                         Employee.attraction_id.in_([a.id for a in circle_by_name.values()]))
        if attraction:
            roster = roster.filter(Employee.attraction_id == attraction.id)
        people = roster.all()
        end_roles = roles_at(db, [p.id for p in people], end_value)
        for person in people:
            role = end_roles.get(person.id)
            if role and role.code in codes:
                aggregates[person.id] = empty(person.id, person.employee_no, person.name, role.code)

    for row, code, target_code in _signed_cards(db, query.with_entities(*columns)):
        if code not in codes or target_code not in allowed:
            continue
        if attraction and not scoped_hr and row.signer_circle is None and code not in {"AM", "OM"}:
            continue
        if value and value not in row.signer_name.lower() and value not in row.signer_no.lower():
            continue
        credit = effective_recognition_credit(row)
        if supervisor_details_for is not None:
            if target_code == "SUPERVISOR":
                supervisor_records.append({"id": row.id, "employee_name": row.employee_name,
                    "employee_no": row.employee_no, "date": row.recognition_date,
                    "content": row.poc_reason or row.content, "score": float(credit)})
            continue
        eid = row.recognizer_employee_id
        if eid not in aggregates:
            aggregates[eid] = empty(eid, row.signer_no, row.signer_name, code)
        item = aggregates[eid]
        item["count"] += 1
        item["supervisor_count"] += target_code == "SUPERVISOR"
        item["score"] += credit
        item["recent_date"] = row.recognition_date
        item["role_name"] = role_names.get(code, code)
        venue = attractions.get(row.occurred_attraction_id)
        circle = circle_by_name.get(LEGACY_CIRCLE_BY_VENUE.get(venue.name, venue.name)) if venue else None
        key = str(circle.id) if circle and str(circle.id) in valid_keys else "other"
        item["venue_counts"][key] = item["venue_counts"].get(key, 0) + 1
    if supervisor_details_for is not None:
        return {"records": list(reversed(supervisor_records))}
    if any("other" in r["venue_counts"] for r in aggregates.values()):
        venue_columns.append({"key": "other", "name": "其他/未注明"})
    rows = list(aggregates.values())
    for row in rows:
        row["score"] = round(float(row["score"]), 2)
        for column in venue_columns:
            row["venue_counts"].setdefault(column["key"], 0)
    rows.sort(key=lambda r: (-r["count"], -r["score"], r["employee_no"]))
    for rank, row in enumerate(rows, 1):
        row["rank"] = rank
    return {"category": category, "population": population,
            "population_name": {"all": "全部人群", "supervisor": "LEAD", "frontline": "CM/TR"}[population],
            "circle_scope": "recipient" if scoped_hr else "issuer",
            "venue_columns": venue_columns, "subtype_id": subtype_id,
            "subtype_name": subtype.name if subtype else "全部加分类别", "sort_by": "count",
            "start_date": start_value, "end_date": end_value,
            "attraction_id": attraction.id if attraction else None,
            "attraction_name": attraction.name if attraction else "全部景点圈",
            **ranked_page(rows, keyword, page, page_size)}
