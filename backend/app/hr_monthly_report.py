"""Read-only HR reporting. Scoring stays owned by statistics_payload."""
from collections import Counter, defaultdict
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import or_

from app.month_closure import month_closure_scope
from app.services.declaration_statistics import checked_month, declaration_payload
from app.services.hr_report_insights import attendance_rows, declaration_backlog, engagement_rows, personnel_rows, report_window
from app.services.identity import base_roles_at
from app.services.monthly_statistics import statistics_payload
from app.services.statistics_trends import trend_month_keys
from app.v2_models import (
    Attraction, DeductionRecord, Employee, EmployeeMonthOrganizationSnapshot,
    GroupMembership, RecognitionRecord, Role, WorkGroup,
)

REPORT_ROLES = frozenset({"GSM", "AM", "OM", "SYSTEM_ADMIN"})
TEMPLATES = {"forest": "管理纪要", "minimal": "数据简报", "warm": "团队月刊"}
TEMPLATE_DESCRIPTIONS = {"forest": "正式管理汇报，重点摘要与完整表格便于核对。", "minimal": "数据分析汇报，图表比较突出，长名称自动使用明细版式。", "warm": "团队月度展示，刊物式文字与照片编排，保留完整数据。"}
SECTIONS = {
    "overview": "月度概览", "personnel": "人员结构与变动", "attendance": "考勤与免计分",
    "deductions": "处分状态与分类", "recognitions": "加分分类", "issuers": "认可发放",
    "recognition_stats": "认可统计及趋势", "engagement": "培训与宾客反馈", "groups": "小组分排名",
    "excellent": "优秀员工", "rankings": "PR排名", "notes": "工作与规则说明",
    "photos": "团队活动", "birthdays": "生日祝福", "closing": "结束页",
}
RANK_FIELDS = ("rank", "employee_id", "employee_no", "employee_name", "attraction_id", "attraction_name", "category",
               "recognition_score", "deduction_score", "attendance_score", "total_score")
SCORE_FIELDS = ("recognition_score", "attendance_score", "deduction_score", "total_score")


def report_difference(archived, live):
    """Compare the same month's main indicators, including changes that net to zero."""
    def metrics(data):
        values = dict(data["summary"])
        for section, keys in (("attendance", ("eligible", "perfect", "absence")),
                              ("backlog", ("materials_new", "materials_carried", "reviews_new", "reviews_carried")),
                              ("engagement", ("assigned_tasks", "done_tasks", "guest_letters"))):
            if section in data:
                for key in keys:
                    values[key] = sum(row.get(key) or 0 for row in data[section])
        return values

    def people(data):
        return {row["employee_id"]: tuple(row.get(key) for key in ("attraction_id", "category", *SCORE_FIELDS))
                for group in data["rankings"] for row in group["rows"]}

    labels = {
        "employee_count": "计分人数", "recognition_count": "确认认可次数", "scoring_recognition_count": "纳入认可次数",
        "recognized_people": "获认可人数", "deduction_count": "有效处分次数",
        "recognition_score": "实际加分", "deduction_score": "实际扣分", "attendance_score": "全勤分",
        "total_score": "综合分", "eligible": "可评全勤人数", "perfect": "全勤人数", "absence": "缺勤人数",
        "materials_new": "本月待补材料", "materials_carried": "前期待补材料",
        "reviews_new": "本月待审核处分", "reviews_carried": "前期待审核处分",
        "assigned_tasks": "培训任务", "done_tasks": "已完成培训", "guest_letters": "宾客来信",
    }
    old, new = metrics(archived), metrics(live)
    changes = [{"label": label, "before": old[k], "after": new[k]} for k, label in labels.items()
               if k in old and k in new and old[k] != new[k]]
    before, after = people(archived), people(live)
    return {"changes": changes, "added": len(after.keys() - before.keys()),
            "removed": len(before.keys() - after.keys()),
            "changed": sum(before[eid] != after[eid] for eid in before.keys() & after.keys()),
            "scoring_closed": live["scoring_closed"], "archive_version": archived["archive_version"]}


def require_report(user):
    if user.role.code == "ADMIN" and user.delegated("report"):
        return
    if user.role.code not in REPORT_ROLES or "HR_MONTHLY_REPORT" not in user.permissions:
        raise HTTPException(403, "无HR月报制作权限")
    return user


def report_status(data):
    if data.get("archive_version"):
        return f'已归档 v{data["archive_version"]}'
    if data.get("scoring_closed"):
        return "草稿 · 计分已月结，月报待归档"
    if any(row["closed"] for row in data["circles"]):
        return "草稿 · 部分景点圈未月结"
    return "草稿 · 统计期进行中" if not data.get("period_elapsed", True) else "草稿 · 待月结"


def report_scores(db, month, attraction_id, circle_ids, *, through=None):
    result = [statistics_payload(db, month, attraction_id, None, title, user=None, include_scores=True,
                                 include_hierarchy=False, score_through=through)
              for title in (None, "SUPERVISOR")]
    scores = {r["employee_id"]: dict(r) for item in result for r in item["scores"] if r["attraction_id"] in circle_ids}
    excluded = {r["employee_id"]: r for item in result for r in item["loa_rows"] if r["attraction_id"] in circle_ids}
    return list(scores.values()), excluded, [r for item in result for r in item["loa_periods"]]


def recognition_metrics(records, score_circles, *, strict_circle=False):
    matched = [r for r in records if r.employee_id in score_circles and (
        not strict_circle or score_circles[r.employee_id] == r.home_attraction_id)]
    recipients, population = len({r.employee_id for r in matched}), len(score_circles)
    coverage = round(100 * recipients / population, 2) if population else None
    return {"employee_count": population, "recognition_count": len(records), "scoring_recognition_count": len(matched),
            "recognized_people": recipients, "recognition_coverage": coverage, "recognition_rate": coverage,
            "recognitions_per_employee": round(len(matched) / population, 2) if population else None,
            "recognitions_outside_population": len(records) - len(matched)}


def report_groups(db, end, names, scores, snapshots):
    memberships = {r.employee_id: r.group_id for r in db.query(GroupMembership).filter(
        GroupMembership.starts_on <= end, or_(GroupMembership.ends_on.is_(None), GroupMembership.ends_on >= end),
        GroupMembership.status == "active").order_by(GroupMembership.starts_on, GroupMembership.id)}
    groups = {r.id: r for r in db.query(WorkGroup)}
    grouped = defaultdict(list)
    for r in scores:
        if r["category"] not in {"CM", "TR"}:
            continue
        snap = snapshots.get(r["employee_id"])
        gid = snap.group_id if snap else memberships.get(r["employee_id"])
        if gid:
            grouped[(r["attraction_id"], gid)].append(r)
    rows = []
    for (cid, gid), members in grouped.items():
        snap = next((snapshots[r["employee_id"]] for r in members if r["employee_id"] in snapshots), None)
        group = groups.get(gid)
        total = round(sum(r["total_score"] for r in members), 2)
        rows.append({"group_id": gid, "name": (snap.group_name if snap else None) or (group.name if group else "未命名小组"),
                     "attraction_name": names[cid], "employee_count": len(members), "total_score": total,
                     "average": round(total / len(members), 2)})
    return sorted(rows, key=lambda r: (-r["average"], r["group_id"]))


def report_data(db, month, attraction_id=None, *, with_trend=True, trend_months=6, insights=True, details=True,
                attendance_change=True):
    checked_month(month)
    if not "0001-01" <= month <= "9998-12" or ((with_trend or insights) and month < "0002-01"):
        raise HTTPException(400, "请选择可比较期初与历史趋势的月份")
    window = report_window(month)
    names = {a.id: a.name for a in db.query(Attraction).filter(Attraction.employee_circle.is_(True)).order_by(Attraction.id)}
    if attraction_id is not None and attraction_id not in names:
        raise HTTPException(400, "请选择有效景点圈")
    scoped = names if attraction_id is None else {attraction_id: names[attraction_id]}
    end = window.cutoff.isoformat()
    scores, excluded, periods = report_scores(db, month, attraction_id, scoped, through=None if window.elapsed else end)
    recs = db.query(RecognitionRecord).filter(RecognitionRecord.recognition_month == month,
        RecognitionRecord.home_attraction_id.in_(scoped), RecognitionRecord.status == "confirmed",
        RecognitionRecord.recognition_date <= window.cutoff.isoformat()).all()
    declarations = declaration_payload(db, month, attraction_id, None, None, "", "")
    deduction_rows = [r for r in declarations["records"] if r["attraction_id"] in scoped
                      and (r["incident_on"] or r["occurred_on"]) <= window.cutoff.isoformat()]
    deductions = [r for r in deduction_rows if r["raw_status"] == "active"]
    groups_by_level = defaultdict(Counter)
    for r in deduction_rows:
        groups_by_level[r["attraction_id"]][(r["level_name"] or "未标明", r["business_status"])] += 1
    score_circles = {r["employee_id"]: r["attraction_id"] for r in scores}
    populations, recognition_by_circle = defaultdict(dict), defaultdict(list)
    for eid, cid in score_circles.items():
        populations[cid][eid] = cid
    for row in recs:
        recognition_by_circle[row.home_attraction_id].append(row)
    sealed = Counter(r["attraction_id"] for r in scores if r["organization_basis"] == "month_close_snapshot")
    exclusions = defaultdict(lambda: defaultdict(set))
    for period in periods:
        if row := excluded.get(period["employee_id"]):
            exclusions[row["attraction_id"]][period["period_type"]].add(row["employee_id"])
    circle_rows = []
    for cid, name in scoped.items():
        metrics = recognition_metrics(recognition_by_circle[cid], populations[cid], strict_circle=True)
        loa, sta = exclusions[cid]["LOA"], exclusions[cid]["STA"]
        circle_rows.append({"id": cid, "name": name, **metrics, "snapshot_count": sealed[cid],
                            "current_count": metrics["employee_count"] - sealed[cid], "loa": len(loa), "sta": len(sta),
                            "excluded": len(loa | sta), "deduction_count": sum(n for (_, status), n in groups_by_level[cid].items() if status == "已生效"),
                            "closed": bool(month_closure_scope(db, month, cid))})
    summary = {**recognition_metrics(recs, score_circles, strict_circle=attraction_id is not None), "deduction_count": len(deductions)}
    summary.update({field: round(sum(r[field] for r in scores), 2) for field in SCORE_FIELDS})
    data = {"month": month, "attraction_id": attraction_id, "scope_name": names.get(attraction_id, "全部景点圈"),
            "generated_at": datetime.now().isoformat(timespec="seconds"), "draft": True,
            "data_cutoff": window.cutoff.isoformat(), "period_elapsed": window.elapsed,
            "scoring_closed": bool(circle_rows and all(r["closed"] for r in circle_rows)), "archive_version": None,
            "organization_basis": "计分归属优先使用当月组织快照，缺快照时使用当前归属。",
            "summary": summary, "circles": circle_rows, "loa_count": sum(r["loa"] for r in circle_rows),
            "sta_count": sum(r["sta"] for r in circle_rows), "excluded_count": len(excluded),
            "deduction_statuses": dict(Counter(r["business_status"] for r in deduction_rows)),
            "warnings": ["获认可覆盖率＝获认可计分人数÷计分人数。人均认可＝纳入指标的次数÷计分人数。",
                         "全部景点圈在报告范围内去重。分圈指标采用同圈计分人员及认可记录。",
                         "加减分类按业务记录次数统计，实际计分单列。"]}
    if not window.elapsed:
        data["warnings"].append("统计期进行中。PR综合分暂不计入月末出勤分。")
    if details:
        roles = base_roles_at(db, list(score_circles), end)
        snapshots = {r.employee_id: r for r in db.query(EmployeeMonthOrganizationSnapshot).filter_by(score_month=month)}
        for r in scores:
            role = roles.get(r["employee_id"])
            snapshot = snapshots.get(r["employee_id"])
            r["category"] = (snapshot.base_role_code if snapshot else None) or (role.code if role else "OTHER")
        data.update(report_details(db, end, scoped, scores, snapshots, recs, deductions, groups_by_level))
    if insights:
        data["personnel"] = personnel_rows(db, month, scoped, window)
        data["engagement"] = engagement_rows(db, month, scoped, window)
        data["backlog"] = declaration_backlog(db, scoped, window)
        data["attendance"] = attendance_rows(db, month, scoped, scores, excluded, window)
        for row, circle in zip(data["attendance"], circle_rows):
            row.update({key: circle[key] for key in ("loa", "sta", "excluded")})
    if insights and attendance_change:
        prior_month = trend_month_keys(month, 2)[0]
        prior_scores, prior_excluded, _ = report_scores(db, prior_month, attraction_id, scoped)
        prior_score_circles = {r["attraction_id"] for r in prior_scores} | {r["attraction_id"] for r in prior_excluded.values()}
        prior = {r["id"]: r for r in attendance_rows(db, prior_month, scoped, prior_scores, prior_excluded)}
        for row in data["attendance"]:
            previous = prior[row["id"]]
            row["absence_change"] = row["absence"] - previous["absence"] if previous["absence"] or row["id"] in prior_score_circles else None
            row["perfect_change"] = row["perfect"] - previous["perfect"] if window.elapsed and previous["eligible"] else None
    data["trend"] = []
    if with_trend:
        fields = ("employee_count", "recognized_people", "recognition_coverage", "recognition_count", "deduction_count")
        for key in trend_month_keys(month, trend_months):
            prior = data if key == month else report_data(db, key, attraction_id, with_trend=False, insights=False, details=False)
            data["trend"].append({"month": key, "rate": prior["summary"]["recognition_coverage"], "draft": not prior["scoring_closed"],
                                  **{field: prior["summary"][field] for field in fields},
                                  "circles": [{"id": row["id"], "name": row["name"], "draft": not row["closed"],
                                               **{field: row[field] for field in fields}} for row in prior["circles"]]})
    return data


def report_details(db, end, names, scores, snapshots, recs, deductions, groups_by_level):
    ids = {r["id"] for r in deductions}
    deduction_objects = db.query(DeductionRecord).filter(DeductionRecord.id.in_(ids)).all() if ids else []
    role_names = {r.name: r.code for r in db.query(Role)}

    def classification(records, kind):
        counts = Counter()
        for r in records:
            circle = r.home_attraction_id if kind == "recognition" else r.attraction_id_snapshot
            category = str(r.employee_role_code_snapshot or r.employee_role_snapshot) if kind == "recognition" else str(r.employee_role_snapshot)
            category = role_names.get(category, category)
            category = category if category in {"CM", "TR"} else "LEAD/其他"
            type_name = (r.recognition_type_name if kind == "recognition" else r.deduction_type_name) or "未标明"
            counts[(circle, category, type_name)] += 1
        return [{"attraction_name": names[c], "category": role, "type": kind, "count": n}
                for (c, role, kind), n in sorted(counts.items())]

    issuers = Counter(r.recognizer_employee_id for r in recs)
    signer_names = dict(db.query(Employee.id, Employee.name).filter(Employee.id.in_(issuers)).all()) if issuers else {}
    for r in sorted(recs, key=lambda r: (r.recognition_date, r.id), reverse=True):
        signer_names.setdefault(r.recognizer_employee_id, r.recognizer_name)
    rankings, candidates = [], []
    for cid, name in names.items():
        for category, role_codes in (("CM", {"CM"}), ("TR", {"TR"}), ("LEAD", {"SUPERVISOR", "TA_SUPERVISOR"})):
            rows = [r for r in scores if r["attraction_id"] == cid and r["category"] in role_codes]
            rows.sort(key=lambda r: (-r["total_score"], r["employee_no"]))
            ranked = [{**{field: r[field] for field in RANK_FIELDS if field != "rank"}, "category": category, "rank": index}
                      for index, r in enumerate(rows, 1)]
            rankings.append({"attraction_id": cid, "attraction_name": name, "category": category, "rows": ranked})
            if ranked:
                cutoff = ranked[min(2, len(ranked) - 1)]["total_score"]
                candidates.extend({**r, "recommendation": "月度PR排名候选"} for r in ranked if r["total_score"] >= cutoff)
    return {"recognitions": classification(recs, "recognition"), "deductions": classification(deduction_objects, "deduction"),
            "deduction_breakdown": [{"circle": names[cid], "level": level, "status": status, "count": count}
                                    for cid, counts in sorted(groups_by_level.items()) for (level, status), count in sorted(counts.items())],
            "issuers": [{"employee_id": eid, "name": signer_names[eid], "count": count}
                        for eid, count in sorted(issuers.items(), key=lambda item: (-item[1], item[0]))],
            "groups": report_groups(db, end, names, scores, snapshots), "rankings": rankings, "candidates": candidates}
