"""Per-account grants. An endpoint must opt in even if it shares a legacy permission."""
import json

from fastapi import HTTPException

from app.v2_models import AdminGrant, Attraction

CATALOG = []
ROUTES = {}
MENUS = {}
PERMISSIONS = {}
# Short names in the catalog each identify one concrete router module.
SPECIAL_MODULES = {"core": "app.warehouse.core", "assessment": "app.warehouse.assessment",
                   "router": "app.guest_letters.router", "exports": "app.guest_letters.exports"}


def feature(group, code, title, menu, endpoints, permissions="", scope="circle"):
    CATALOG.append(dict(group=group, code=code, title=title, scope=scope))
    MENUS[code] = [item.split(":") for item in menu.split()]
    PERMISSIONS[code] = permissions.split()
    for module, names in endpoints.items():
        for name in names.split():
            ROUTES.setdefault((module, name), set()).add(code)


HR = "员工与组织"
EMP = "hrEmployees:员工管理"
for code, title, names, accounts in (
    ("staff", "查看员工及账号状态", "hr_employees", "hr_account_status"),
    ("create", "新建员工", "create_employee review_employee_account_change", ""),
    ("edit", "编辑员工资料和本职", "update_employee", "account_name_targets update_account_name"),
    ("status", "账号启停及人员状态", "update_employee", ""),
    ("delete", "删除登录账号", "", "archive_employee_login_account"),
    ("import", "Excel 导入", "employee_import_template import_employees", ""),
    ("number", "员工号变更", "employee_number_targets change_employee_number", ""),
    ("conversion", "实习转正与开户撤销", "review_employee_account_change convert_intern list_employee_account_changes undo_employee_account_change", ""),
    ("temporary", "临时登记资格", "temporary_recognizers save_temporary_recognizer", ""),
):
    feature(HR, code, title, EMP, {"employees": names, "accounts": accounts, "organization": "hr_organization" if code in {"staff","edit","status","delete"} else ""}, "HR_MANAGE")
feature(HR, "password", "重置普通员工密码", "", {"accounts": "reset_employee_password reset_password_targets"}, "PASSWORD_RESET")
feature(HR, "groups", "小组管理", "hrGroups:小组管理", {"hr_admin":"hr_alerts", "organization": "hr_groups group_options create_group set_group_leaders rename_group close_empty_group hr_organization", "employees": "update_employee"}, "HR_MANAGE")
feature(HR, "transfer", "跨圈调动", "circleTransfers:跨圈调动", {"organization": "group_options circle_transfers create_circle_transfer review_circle_transfer cancel_circle_transfer", "employees": "employee_targets"}, "HR_MANAGE")
PERF = "绩效与考勤"
REGISTER = "register:绩效登记"
ENTRIES = "entries:我的登记记录"
feature(PERF, "plus", "加分登记", REGISTER, {"employees": "employee_targets frontline_employees", "recognitions": "get_recognizers create_recognition recognition_reissue_draft", "scoring_config": "recognition_options"}, "HR_PERFORMANCE_REGISTER")
feature(PERF, "minus", "扣分登记", REGISTER, {"employees": "employee_targets frontline_employees", "deductions": "check_deduction_event deduction_targets check_attendance_repeat preview_deduction_entry_date create_deduction", "scoring_config": "deduction_options"}, "HR_PERFORMANCE_REGISTER DEDUCTION_ALL DECLARATION_STATS_VIEW")
feature(PERF, "poc", "POC 特别贡献", REGISTER, {"employees": "employee_targets", "recognitions": "create_poc_recognition download_poc_batch_template preview_poc_batch send_poc_batch get_recognizers"}, "POC_ISSUE", "global")
feature(PERF, "entries", "查看本人登记", ENTRIES, {"recognitions": "my_entries entered_recognitions", "deductions": "list_deductions", "files": "download_file"}, "HR_PERFORMANCE_REGISTER")
feature(PERF, "void", "撤销本人登记", ENTRIES, {"recognitions": "my_entries entered_recognitions withdraw_recognition", "deductions": "list_deductions void_deduction"}, "HR_PERFORMANCE_REGISTER")
feature(PERF, "review", "员工复核", "review:复核", {"recognitions": "reviews review_recognition", "files": "download_file"}, "REVIEW_DIRECT")
feature(PERF, "members", "组员记录", "members:组员记录", {"statistics": "member_records member_score_summary", "files": "download_file"}, "MEMBER_RECORDS")
feature(PERF, "supervisor", "主管复核", "supervisorReview:主管复核", {"recognitions": "supervisor_reviews review_supervisor_recognition", "files": "download_file"}, "REVIEW_SUPERVISOR", "global")
for kind in ("loa", "sta"):
    feature(PERF, kind, kind.upper()+" 登记", "loa:LOA与STA登记", {"employees": f"employee_targets list_{kind}_periods create_{kind}_period end_{kind}_period cancel_{kind}_period"}, "LOA_REGISTER")
feature(PERF, "absence", "缺勤登记与导入", "sickLeaveImport:缺勤登记", {"sick_leave_import": "preview_sick_leave_import single_sick_leave_targets create_single_sick_leave list_sick_leave_import_records commit_sick_leave_import download_unmatched_sick_leave_file"}, "SICK_LEAVE_IMPORT")
feature(PERF, "medals", "全勤勋章管理", "sickLeaveImport:缺勤登记", {"attendance_medals": "manage classify_code import_file preview_import confirm_data publish people history repair_identity repair_scope"}, "SICK_LEAVE_IMPORT", "global")
SCORE = "计分管理"
feature(SCORE, "score_view", "查看分值", "hrScores:分值设置", {"scoring_config":"read_config", "hr_admin":"hr_score_rules"}, "HR_MANAGE")
feature(SCORE, "score_edit", "修改分值", "hrScores:分值设置", {"scoring_config":"read_config save_config save_batch", "hr_admin":"hr_score_rules update_score_rule"}, "HR_MANAGE", "global")
feature(SCORE, "close", "月结", "monthClose:月结", {"governance":"month_close_status month_close_blockers close_month"}, "HR_MANAGE")
feature(SCORE, "reopen", "重新开放月结", "monthClose:月结", {"governance":"month_close_status month_close_blockers reopen_month"}, "HR_MANAGE")
feature(SCORE, "correct", "入档绩效更正", "statistics:景点数据", {"archived_scores":"preview_upgrade_month correct_upgrade_month preview_award correct_award", "statistics":"statistics statistics_details statistics_trend", "deductions":"correct_deduction_level preview_deduction_correction preview_effective_date_correction correct_effective_date preview_original_upgrade commit_original_upgrade correct_deduction_type restore_deduction"}, "ARCHIVED_SCORE_CORRECT DATA_VIEW", "global")
feature(SCORE, "quarter", "季度效率加分", "quarterlyEfficiency:季度效率加分", {"quarterly_efficiency":"status set_month history download_template check_file review_file preview commit"}, "", "global")
DATA = "数据与报表"
for code, title, menu, module, names, permissions in (
    ("data", "景点数据查看", "statistics:景点数据", "statistics", "statistics statistics_trend statistics_details", "DATA_VIEW"),
    ("export", "景点数据导出", "statistics:景点数据", "statistics", "statistics statistics_trend statistics_details my_statistics_exports statistics_export_preview export_statistics_route", "DATA_VIEW DATA_EXPORT"),
    ("ranking", "PR排名查看", "prRankings:PR排名数据", "statistics", "pr_rankings", "DATA_VIEW"),
    ("rank_export", "PR排名导出", "prRankings:PR排名数据", "statistics", "pr_rankings export_pr_rankings_route", "DATA_VIEW"),
    ("declaration", "声明登记统计", "declarationStatistics:声明登记统计", "declaration_statistics", "get_declaration_statistics", "DECLARATION_STATS_VIEW"),
    ("declare_export", "声明登记导出", "declarationStatistics:声明登记统计", "declaration_statistics", "get_declaration_statistics export_declaration_statistics_route", "DECLARATION_STATS_VIEW DECLARATION_STATS_EXPORT"),
    ("report", "HR月报制作及导出", "hrMonthlyReport:HR月报制作", "hr_monthly_reports", "options preview plan compare_archive create_archive export_route", "HR_MONTHLY_REPORT"),
):
    routes = {module:names}
    if code in {"export","rank_export","declare_export","report"}:
        routes["export_tasks"] = "create_task retry_task list_tasks download_task"
    if code in {"data","export","declaration","declare_export"}:
        routes["files"] = "download_file"
    feature(DATA, code, title, menu, routes, permissions, "global" if module != "statistics" else "circle")
for code, title, names in (
    ("weekly", "周班表与排班", "weeks read_week week_status edit_week month roster roster_uploads upload people_search"),
    ("forecast", "预排与每日计划", "month daily daily_edit draft roster people_preview people_search"),
    ("live", "现场轮岗与人员调整", "confirmation act post_transfer_preview people_preview people_search board_notes delete_board_note update_rotation_contacts"),
    ("settings", "轮岗设置", "config save_config"),
    ("history", "历史记录与统计", "log post_records record_events record_actors record_exceptions person record_people person_insights review rotation_analytics"),
    ("screen", "大屏账号管理", "config"),
):
    feature("轮岗管理", code, title, "rotationTest:轮岗看板", {"rotation_board":"whoami board stream rotation_contacts "+names, "rotation_screen":"accounts reset_screen_password" if code == "screen" else ""}, "", "rotation")
for code, title, names in (
    ("inventory","库存查看",""),
    ("stock_export","库存导出","export_inventory"),
    ("dispatch","出库与交易记录","upload_photo save_transaction transactions transaction_by_client transaction_info report_issue issues report_position_photo"),
    ("stock","入库、物资配置与盘点","save_transaction transaction_by_client download_inbound_template preview_inbound_import preview_single_inbound create_item edit_item archive_item restore_local restore_global upload_photo replace_location_photo list_photo_tasks complete_photo_task move_inventory transactions transaction_info correct_order adjust_stock save_calibration issues claim_issue transfer_issue resolve_report"),
):
    feature("物资管理", code, title, "warehouse:物资管理", {"core":"bootstrap read_photo "+names,"assessment":"get_assessment update_assessment get_alerts update_alert" if code=="stock" else ""}, "", "global")
feature("游客来信","letters","查看来信","guestLetters:游客来信",{"router":"public_letters letter_detail mark_read like save"}, "", "global")
feature("游客来信","publish","来信登记与管理","guestLetterManage:游客来信管理",{"router":"public_letters letter_detail candidates preview publish manager_letters stock ledger", "exports":"export_ledger"}, "", "global")
feature("游客来信","reward","奖励库存与发放","guestLetterManage:游客来信管理",{"router":"manager_letters stock replenish release verify issue cancel ledger letter_detail", "exports":"export_ledger export_receipt"}, "", "global")
for code, title, names in (
    ("events","活动查看",""),
    ("event_manage","活动发布与管理","upload_photo create edit_draft publish cancel_event auction_default complete"),
    ("redeem","兑换与签收管理","read_pending_redemptions export_receipts fulfill signing_context receipt_archive receipt_signature"),
):
    feature("活动与积点",code,title,"activities:活动中心",{"activities":"read_photo listing read_auction_live read_activity activity_records "+names}, "", "global")
feature("活动与积点","points","积点补录","activityPointsGrant:积点补录",{"activity_points":"manual_targets manual_grant preview apply"}, "", "global")
feature("系统与内容","logs","审计日志","logs:审计日志",{"hr_admin":"admin_logs"}, "HR_MANAGE")
feature("系统与内容","operations","系统运营与提醒","operations:系统运营",{"hr_admin":"operations_health hr_alerts"}, "HR_MANAGE ADMIN_OPERATIONS", "global")
feature("系统与内容","news","公告中心","announcements:公告中心",{"announcements":"options summary listing notifications read_notification detail favorite receipt"}, "", "global")
feature("系统与内容","videos","视频学习","videoLearning:视频学习",{"video_learning":"options listing detail set_engagement cover_file consent prepare playback_status leave_playback authorize stream cache_worker progress"}, "", "global")
feature("系统与内容","knowledge","岗位知识库","learningShares:岗位知识库",{"learning":"options listing detail attachment reaction apply submit_feedback"}, "", "global")


def validate(db, payload):
    if not isinstance(payload, dict):
        raise HTTPException(400, "请配置 ADMIN 管理范围及功能")
    features = payload.get("features")
    circles = payload.get("circles", [])
    if not isinstance(features, list) or any(not isinstance(f, str) or f not in MENUS for f in features):
        raise HTTPException(400, "无效的 ADMIN 权限")
    if circles is not None:
        if not isinstance(circles, list) or not circles or any(type(i) is not int for i in circles):
            raise HTTPException(400, "请至少选择一个景点圈")
        circles = sorted(set(circles))
        rows = db.query(Attraction).filter(Attraction.id.in_(circles), Attraction.active.is_(True), Attraction.employee_circle.is_(True)).all()
        if len(rows) != len(circles):
            raise HTTPException(400, "包含不可用的景点圈")
        for item in CATALOG:
            if item["code"] in features and (item["scope"] == "global" or
                    item["scope"] == "rotation" and not any(r.name == "热力追踪" for r in rows)):
                raise HTTPException(400, item["title"]+" 超出所选景点圈范围")
    return dict(features=sorted(set(features)), circles=circles)


def load_grant(db, user):
    row = db.get(AdminGrant, user.id)
    if not row:
        raise HTTPException(403, "ADMIN 尚未配置权限")
    user.admin_revision = row.revision
    user.admin_features = set(json.loads(row.features)).intersection(MENUS)
    ids = json.loads(row.circles)
    user.admin_circles = None if ids is None else {i for i, in db.query(Attraction.id).filter(
        Attraction.id.in_(ids), Attraction.active.is_(True), Attraction.employee_circle.is_(True))}
    if user.admin_circles == set():
        raise HTTPException(403, "授权景点圈已停用")
    user.permissions = {p for code in user.admin_features for p in PERMISSIONS[code]}
    return user


def session_fields(user):
    if user.base_role.code == "SYSTEM_ADMIN" and "SYSTEM_ADMIN" in user.permissions:
        return {"admin_catalog": CATALOG}
    if user.base_role.code != "ADMIN":
        return {}
    menu = {}
    for code, items in MENUS.items():
        if code in user.admin_features:
            menu.update(items)
    return dict(admin_features=sorted(user.admin_features), admin_revision=user.admin_revision,
                admin_circles=None if user.admin_circles is None else sorted(user.admin_circles),
                admin_menu=list(menu.items()))


def authorize(request, user):
    if user.base_role.code != "ADMIN":
        return user
    endpoint = request.scope.get("endpoint")
    qualified = getattr(endpoint, "__module__", "")
    module = qualified.rsplit(".", 1)[-1]
    if qualified != SPECIAL_MODULES.get(module, "app.routers." + module):
        raise HTTPException(403, "未开放此入口")
    name = getattr(endpoint, "__name__", "")
    if module == "auth" and name in {"me","logout","change_password","changelog","changelog_announcement","mark_changelog_announcement_read","record_screenshot_event"}:
        return user
    if (module, name) in {("files","options"), ("about_system","read_credits")}:
        return user
    if user.admin_features.isdisjoint(ROUTES.get((module, name), ())):
        raise HTTPException(403, "未开通此功能")
    return user
