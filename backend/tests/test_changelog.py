from __future__ import annotations

import os
import re
from pathlib import Path
import tempfile

from fastapi.testclient import TestClient


TEST_DATA_DIR = Path(tempfile.mkdtemp(prefix="recognition-changelog-"))
os.environ["RECOGNITION_V2_DATA_DIR"] = str(TEST_DATA_DIR)
os.environ["RECOGNITION_ENABLE_TEST_ACCOUNTS"] = "1"
os.environ["RECOGNITION_TEST_DEFAULT_PASSWORD"] = "1234"
os.environ["RECOGNITION_TEST_ADMIN_PASSWORD"] = "HR123"

from app.main import app  # noqa: E402
from app import changelog as changelog_source
from app.changelog import RELEASES, item_visible, visible_releases
from app.version import APP_VERSION, STATIC_CACHE_VERSION


ROTATION_RELEASE_NOTE = "轮岗待办与看板同步"
QUARTERLY_RELEASE_NOTE = "季度效率加分"
ARCHIVE_STATS_RELEASE_NOTE = "景点数据归档统计"
ANNOUNCEMENT_RELEASE_NOTE = "公告修订提示"
DECEMBER_FEATURE_VERSION = "2026.12.01.1"
DECEMBER_FEATURE_NOTES = [ROTATION_RELEASE_NOTE, QUARTERLY_RELEASE_NOTE, ANNOUNCEMENT_RELEASE_NOTE]
DEDUCTION_RATE_VERSION = "2026.12.03.1"
DEDUCTION_DATE_NOTE = "扣分生效日选择与更正"
RECOGNITION_RATE_NOTE = "月度认可率与 STA 统计"
GUEST_LETTER_OPEN_NOTE = "游客来信开信效果"
ROTATION_PRESTART_NOTE = "轮岗预排与开班前调整"
ROTATION_REVIEW_NOTE = "轮岗复盘与数据分析"
WAREHOUSE_QUERY_NOTE = "物资查询与返回操作"
PERSONAL_MONTH_NOTE = "个人中心月份与积分明细"
CLOCK_NOTE = "考勤声明归类与累计"
MORNING_NOTE = "早班接岗与餐休倒计时"
TRANSFER_NOTE = "调拨结算前核对单据"
WAREHOUSE_ACCESS_NOTE = "四仓负责人、入库权限与仓库资料"
MULTI_SITE_NOTE = "多仓库查询与调拨"
NAVIGATION_NOTE = "工作台返回与页面切换"
CLEARANCE_NOTE = "热力追踪大清仓竞拍"
CLEARANCE_MANAGER_NOTE = "大清仓活动管理"
SCORE_REVIEW_NOTE = "个人中心积分核对"
RANK_SEARCH_NOTE = "PR 排名检索与导出"
CLOSE_CHECK_NOTE = "月结核对提醒"
REPORT_COMPARE_NOTE = "HR 月报归档对比"
ADMIN_SCOPE_NOTE = "委派管理员权限核对"
MEMBER_NOTES = [NAVIGATION_NOTE, CLEARANCE_NOTE, SCORE_REVIEW_NOTE]
DELEGATED_ADMIN_NOTE = "额外管理员与权限委派"
MANUAL_POINTS_NOTE = "历史积点补录入口调整"
HR_REPORT_WORKBENCH_NOTE = "HR月报工作台升级"
HR_ACCOUNT_RELEASE_NOTE = "员工工号与账号变更核对"
WAREHOUSE_ADMIN_RELEASE_NOTE = "仓库负责人交接补照待办"
WITHDRAWAL_NOTE = "撤岗后确认到达再计时"
DAILY_PLAN_NOTE = "每日班表刷新与多人预排"


def use_release_history(monkeypatch, version):
    """Run an older announcement test with the history available at that release."""
    start = next(i for i, release in enumerate(RELEASES) if release["version"] == version)
    monkeypatch.setattr(changelog_source, "RELEASES", RELEASES[start:])
    monkeypatch.setattr(changelog_source, "APP_VERSION", version)


def login(client: TestClient, account: str, password: str = "1234") -> None:
    response = client.post("/api/login", json={"employee_no": account, "password": password})
    assert response.status_code == 200, response.text


def test_latest_changelog_version_matches_app_version() -> None:
    assert RELEASES[0]["version"] == APP_VERSION
    assert re.fullmatch(r"\d{4}\.\d{2}\.\d{2}\.\d+", APP_VERSION)
    assert STATIC_CACHE_VERSION == APP_VERSION
    assert RELEASES[0]["date"] == APP_VERSION.rsplit(".", 1)[0].replace(".", "-")


def test_rank_note_follows_default_available_and_explicit_disabled_feature(monkeypatch) -> None:
    item = next(item for release in RELEASES for item in release["items"] if item.get("feature") == "monthly_ranks")
    monkeypatch.delenv("RECOGNITION_ENABLE_MONTHLY_RANKS", raising=False)
    assert item_visible(item, "CM", set())
    monkeypatch.setenv("RECOGNITION_ENABLE_MONTHLY_RANKS", "0")
    assert not item_visible(item, "CM", set())
    monkeypatch.setenv("RECOGNITION_ENABLE_MONTHLY_RANKS", "1")
    assert item_visible(item, "CM", set())
    assert not item_visible(item, "GSM", {"DATA_VIEW"})


def test_material_download_note_requires_declaration_view_permission() -> None:
    release = next(release for release in RELEASES if release["version"] == "2026.09.27.1")
    item = next(item for item in release["items"] if "声明材料" in item["summary"])
    assert item_visible(item, "SUPERVISOR", {"DECLARATION_STATS_VIEW"})
    assert not item_visible(item, "SUPERVISOR", set())
    assert not item_visible(item, "CM", {"DECLARATION_STATS_VIEW"})


def test_hr_monthly_note_matches_explicit_report_roles() -> None:
    release = next(release for release in RELEASES if release["version"] == "2026.09.27.2")
    item = next(item for item in release["items"] if "HR月报" in item["summary"])
    for role in ("GSM", "AM", "OM", "SYSTEM_ADMIN"):
        assert item_visible(item, role, {"HR_MONTHLY_REPORT"})
        assert not item_visible(item, role, set())
    for role in ("CM", "TR", "SUPERVISOR", "TA_GSM", "HR_ADMIN", "HR_CIRCLE"):
        assert not item_visible(item, role, {"HR_MONTHLY_REPORT"})


def test_previous_release_items_match_role_permissions() -> None:
    items = next(release["items"] for release in RELEASES if release["version"] == "2026.09.25.1")
    summaries = {item["summary"]: item for item in items}
    declaration = summaries["声明登记统计支持跨景点圈查看与导出"]
    assert item_visible(declaration, "SUPERVISOR", {"DECLARATION_STATS_VIEW", "DECLARATION_STATS_EXPORT"})
    assert item_visible(declaration, "SUPERVISOR", {"DECLARATION_STATS_VIEW"}) is False
    assert item_visible(declaration, "CM", {"DECLARATION_STATS_VIEW", "DECLARATION_STATS_EXPORT"}) is False
    monthly = summaries["月度缺勤文件覆盖当月旧登记"]
    assert item_visible(monthly, "HR_CIRCLE", {"SICK_LEAVE_IMPORT"})
    assert item_visible(monthly, "SUPERVISOR", {"SICK_LEAVE_IMPORT"}) is False


def test_home_screen_fix_announcement_is_visible_to_every_role() -> None:
    previous = next(release for release in RELEASES if release["version"] == "2026.09.26.1")
    item = next(item for item in previous["items"] if "快捷方式" in item["summary"])
    assert "快捷方式" in item["summary"]
    assert item_visible(item, "CM", set())
    assert item_visible(item, "SYSTEM_ADMIN", set())


def test_current_covered_sick_history_note_is_visible_to_every_role() -> None:
    release = next(release for release in RELEASES if release["version"] == "2026.09.26.2")
    item = next(item for item in release["items"] if "已覆盖病假历史" in item["summary"])
    assert item_visible(item, "CM", set())
    assert item_visible(item, "SYSTEM_ADMIN", set())


def test_recap_announcement_requires_feature_and_role(monkeypatch):
    from app.routers import recap

    use_release_history(monkeypatch, "2026.12.25.2")
    monkeypatch.setenv("FZ_RECAP_ENABLED", "1")
    monkeypatch.setattr(recap, "environment_kind", lambda: "test")
    assert not visible_releases("GSM", set())[0]["current"]
    monkeypatch.setattr(recap, "environment_kind", lambda: "local")
    for role in ("TA_GSM", "GSM", "AM", "OM"):
        latest = visible_releases(role, set())[0]
        assert latest["current"]
        assert [item["summary"] for item in latest["items"]] == ["每日汇报正式开放"]
    for role in ("CM", "SUPERVISOR", "SYSTEM_ADMIN"):
        assert not visible_releases(role, set())[0]["current"]
    monkeypatch.delenv("FZ_RECAP_ENABLED")
    assert not visible_releases("GSM", set())[0]["current"]


def test_recap_production_entry_and_permissions(monkeypatch):
    from types import SimpleNamespace
    from app.routers import recap

    use_release_history(monkeypatch, "2026.12.25.2")
    monkeypatch.setattr(recap, "environment_kind", lambda: "production")
    monkeypatch.delenv("FZ_RECAP_ENABLED", raising=False)
    for role in ("TA_GSM", "GSM", "AM", "OM", "CM", "TR", "SUPERVISOR", "TA_SUPERVISOR", "ADMIN", "SYSTEM_ADMIN"):
        user = SimpleNamespace(role_codes={role}, rotation_temporary=False)
        expected = role in {"TA_GSM", "GSM", "AM", "OM"}
        assert recap.allowed(user) == expected
        notes = visible_releases(role, set())
        assert any(r["current"] for r in notes) == expected
        assert all(r["version"] != "2026.12.25.1" for r in notes)
        user.rotation_temporary = True
        assert not recap.allowed(user)
    monkeypatch.setenv("FZ_RECAP_ENABLED", "0")
    assert not recap.enabled()


def test_dec29_startup_and_rotation_notes(monkeypatch):
    use_release_history(monkeypatch, "2026.12.29.1")
    titles = ["工作台加载重试", "签到后的预计岗位", "101 模式接替与推七点安排"]
    for role, count in (("SYSTEM_ADMIN", 1), ("CM", 2), ("TR", 3), ("SUPERVISOR", 3), ("GSM", 3)):
        release = visible_releases(role, set())[0]
        assert release["current"]
        assert [item["summary"] for item in release["items"]] == titles[:count]


def test_rotation_template_note_by_role():
    release = next(row for row in RELEASES if row["version"] == "2026.12.28.3")
    item, = release["items"]
    assert item["summary"] == "热力追踪初始岗位与跨夜预排"
    for role in ("TA_SUPERVISOR", "SUPERVISOR", "TA_GSM", "GSM"):
        assert item_visible(item, role, set())
    for role in ("CM", "TR", "SYSTEM_ADMIN"):
        assert not item_visible(item, role, set())


def test_pinyin_search_note_by_role():
    release = next(row for row in RELEASES if row["version"] == "2026.12.28.2")
    item, = release["items"]
    assert item["summary"] == "员工拼音搜索"
    for role in ("TA_SUPERVISOR", "SUPERVISOR", "TA_GSM", "GSM", "HR_CIRCLE", "SYSTEM_ADMIN", "ADMIN"):
        assert item_visible(item, role, set())
    for role in ("CM", "TR"):
        assert not item_visible(item, role, set())


def test_dec28_changelog_by_role(monkeypatch):
    from app.routers import recap as recap_router
    monkeypatch.setattr(recap_router, "environment_kind", lambda: "local")
    use_release_history(monkeypatch, "2026.12.28.1")
    monkeypatch.setenv("FZ_RECAP_ENABLED", "1")
    common = "工作台语言与页面加载"
    rotation = "轮岗排班与大屏提示"
    recap = "每日汇报恢复"
    warehouse = "库存更正核对"
    for role, expected in {
        "CM": [common], "SYSTEM_ADMIN": [common],
        "SUPERVISOR": [common, rotation, warehouse],
        "GSM": [common, rotation, recap, warehouse],
        "OM": [common, recap, warehouse],
    }.items():
        release = visible_releases(role, set())[0]
        assert release["current"]
        assert [item["summary"] for item in release["items"]] == expected


def test_changelog_filters_by_role(monkeypatch) -> None:
    use_release_history(monkeypatch, "2026.12.26.1")
    monkeypatch.delenv("FZ_RECAP_ENABLED", raising=False)
    def dec17_summaries(releases):
        previous = next(release for release in releases if release["version"] == "2026.12.17.1")
        return [item["summary"] for item in previous["items"]]

    def dec16_summaries(releases):
        previous = next(release for release in releases if release["version"] == "2026.12.16.1")
        return [item["summary"] for item in previous["items"]]

    def december_feature_summaries(releases):
        feature_release = next(release for release in releases if release["version"] == DECEMBER_FEATURE_VERSION)
        return [item["summary"] for item in feature_release["items"]]

    cm = visible_releases("CM", {"SELF_RECOGNITION"})
    admin = visible_releases("SYSTEM_ADMIN", {"SYSTEM_ADMIN", "DECLARATION_STATS_VIEW", "HR_MONTHLY_REPORT", "HR_MANAGE"})
    gsm = visible_releases("GSM", {"POC_ISSUE", "DATA_EXPORT"})
    cm_text = " ".join(item["summary"] for release in cm for item in release["items"])
    admin_text = " ".join(item["summary"] for release in admin for item in release["items"])
    gsm_text = " ".join(item["summary"] for release in gsm for item in release["items"])
    assert "更新记录" in cm_text
    assert "版本号改成日期加当天第几版" in cm_text
    assert "修改密码放到导航栏" in cm_text
    assert "全局月结" not in cm_text
    assert "全局月结" in admin_text
    assert "POC" in gsm_text
    for releases in (cm, visible_releases("TR", set())):
        assert releases[0]["current"]
        assert [item["summary"] for item in releases[0]["items"]] == [WITHDRAWAL_NOTE]
        assert [item["summary"] for item in releases[1]["items"]] == [CLOCK_NOTE, MORNING_NOTE]
        assert dec17_summaries(releases) == MEMBER_NOTES
        assert dec16_summaries(releases) == [PERSONAL_MONTH_NOTE]
        prestart = next(release for release in releases if release["version"] == "2026.12.15.1")
        assert [item["summary"] for item in prestart["items"]] == [ROTATION_PRESTART_NOTE]
    assert "公告中心阅读与操作体验升级" in cm_text
    assert gsm[0]["current"]
    assert [item["summary"] for item in gsm[0]["items"]] == [WITHDRAWAL_NOTE, DAILY_PLAN_NOTE]
    assert [item["summary"] for item in gsm[1]["items"]] == [CLOCK_NOTE, MORNING_NOTE, TRANSFER_NOTE]
    assert dec17_summaries(gsm) == [NAVIGATION_NOTE, CLEARANCE_MANAGER_NOTE]
    assert dec16_summaries(gsm) == [ROTATION_REVIEW_NOTE, WAREHOUSE_QUERY_NOTE]
    for role in ("TA_SUPERVISOR", "SUPERVISOR", "TA_GSM"):
        releases = visible_releases(role, set())
        expected = [NAVIGATION_NOTE, CLEARANCE_NOTE, CLEARANCE_MANAGER_NOTE, SCORE_REVIEW_NOTE] if role == "TA_GSM" else MEMBER_NOTES
        assert releases[0]["current"]
        assert [item["summary"] for item in releases[0]["items"]] == [WITHDRAWAL_NOTE, DAILY_PLAN_NOTE]
        assert [item["summary"] for item in releases[1]["items"]] == [CLOCK_NOTE, MORNING_NOTE, TRANSFER_NOTE]
        assert dec17_summaries(releases) == expected
        assert dec16_summaries(releases) == [
            ROTATION_REVIEW_NOTE, WAREHOUSE_QUERY_NOTE, PERSONAL_MONTH_NOTE,
        ]
    for role in ("TALEAD", "LEAD", "AM", "OM"):
        releases = visible_releases(role, set())
        latest = releases[0]
        assert latest["current"] is False
        expected = [NAVIGATION_NOTE, CLEARANCE_MANAGER_NOTE] if role in {"AM", "OM"} else [NAVIGATION_NOTE]
        assert [item["summary"] for item in latest["items"]] == [CLOCK_NOTE, TRANSFER_NOTE]
        assert dec17_summaries(releases) == expected
        assert dec16_summaries(releases) == [WAREHOUSE_QUERY_NOTE]
    assert visible_releases("GSM", {"HR_MONTHLY_REPORT"})[0]["current"]
    assert december_feature_summaries(cm) == [ROTATION_RELEASE_NOTE, ANNOUNCEMENT_RELEASE_NOTE]
    assert [item["summary"] for release in cm if release["version"] == "2026.11.10.1" for item in release["items"]] == ["个人积点卡"]
    assert "我的信息新增个人月结游戏段位" not in gsm_text
    assert "我的信息新增个人月结游戏段位" not in admin_text
    assert [item["summary"] for release in gsm if release["version"] == "2026.11.10.1" for item in release["items"]] == ["个人积点卡", "积点榜"]
    assert "新增公告中心与版本查收" in cm_text
    assert "公告授权和管理员兜底交接" not in cm_text
    assert "本人认可支持一次登记多条" in cm_text
    assert "声明升级按考勤类别匹配并修正实际扣分" in cm_text
    assert "手机底部栏按角色放常用功能" in cm_text
    assert "新增HR月报制作与PPTX导出" not in cm_text
    assert "新增HR月报制作与PPTX导出" in admin_text
    assert admin[0]["current"] is False
    assert [item["summary"] for item in admin[0]["items"]] == [CLOCK_NOTE]
    assert [item["summary"] for item in admin[1]["items"]] == [
        NAVIGATION_NOTE, CLOSE_CHECK_NOTE, REPORT_COMPARE_NOTE, ADMIN_SCOPE_NOTE,
    ]
    assert not any(release["version"] == "2026.12.16.1" for release in admin)
    for role in ("SYSTEM_ADMIN", "HR_CIRCLE"):
        assert [item["summary"] for item in visible_releases(role, set())[0]["items"]] == [CLOCK_NOTE]
    assert [item["summary"] for item in visible_releases("SYSTEM_ADMIN", set())[1]["items"]] == [NAVIGATION_NOTE]
    assert [item["summary"] for item in visible_releases("HR_CIRCLE", {"DATA_VIEW", "HR_MANAGE"})[1]["items"]] == [
        NAVIGATION_NOTE, RANK_SEARCH_NOTE, CLOSE_CHECK_NOTE,
    ]
    assert [item["summary"] for release in admin if release["version"] == "2026.12.14.1" for item in release["items"]] == [DELEGATED_ADMIN_NOTE]
    assert [item["summary"] for release in admin if release["version"] == "2026.12.06.1" for item in release["items"]] == [MANUAL_POINTS_NOTE]
    assert december_feature_summaries(admin) == [HR_ACCOUNT_RELEASE_NOTE, ANNOUNCEMENT_RELEASE_NOTE]
    assert [item["summary"] for release in admin if release["version"] == "2026.11.24.2" for item in release["items"]] == [
        WAREHOUSE_ADMIN_RELEASE_NOTE,
    ]
    assert december_feature_summaries(visible_releases("SYSTEM_ADMIN", set())) == [ANNOUNCEMENT_RELEASE_NOTE]
    assert december_feature_summaries(visible_releases("HR_CIRCLE", {"SYSTEM_ADMIN"})) == [ANNOUNCEMENT_RELEASE_NOTE]
    assert december_feature_summaries(visible_releases("HR_CIRCLE", {"HR_MANAGE"})) == [HR_ACCOUNT_RELEASE_NOTE, ANNOUNCEMENT_RELEASE_NOTE]
    assert december_feature_summaries(visible_releases("SUPERVISOR", {"REVIEW_DIRECT"})) == DECEMBER_FEATURE_NOTES
    assert december_feature_summaries(gsm) == DECEMBER_FEATURE_NOTES
    assert december_feature_summaries(visible_releases("TR", set())) == [ROTATION_RELEASE_NOTE, ANNOUNCEMENT_RELEASE_NOTE]
    assert "POC 特别贡献支持批量发放" not in {
        item["summary"] for release in visible_releases("GSM", set()) for item in release["items"]
    }
    assert '员工导入占用工号支持预检后跳过' not in cm_text
    assert '员工导入占用工号支持预检后跳过' not in gsm_text


def test_archive_statistics_note_matches_statistics_menu_access() -> None:
    release = next(release for release in RELEASES if release["version"] == DECEMBER_FEATURE_VERSION)
    item = next(item for item in release["items"] if item["summary"] == ARCHIVE_STATS_RELEASE_NOTE)
    for role in ("TA_GSM", "GSM", "AM", "OM", "HR_CIRCLE", "SYSTEM_ADMIN"):
        assert item_visible(item, role, {"DATA_VIEW"})
        assert not item_visible(item, role, {"DATA_EXPORT"})
    assert not item_visible(item, "CM", {"DATA_VIEW"})


def test_changelog_requires_matching_role_and_all_extra_permissions() -> None:
    item = {"audiences": ["GSM"], "permissions": ["DATA_EXPORT", "DATA_VIEW"]}
    assert item_visible(item, "GSM", {"DATA_EXPORT", "DATA_VIEW"}) is True
    assert item_visible(item, "GSM", {"DATA_EXPORT"}) is False
    assert item_visible(item, "CM", {"DATA_EXPORT", "DATA_VIEW"}) is False


def test_changelog_api_is_scoped_to_the_logged_in_role() -> None:
    with TestClient(app) as client:
        login(client, "CMTEST01")
        data = client.get("/api/changelog")
        assert data.status_code == 200, data.text
        body = data.json()
        assert body["app_version"] == APP_VERSION
        assert body["version_count"] == len({release["version"] for release in RELEASES})
        assert body["role_code"] == "CM"
        assert body["releases"]
        summaries = [item["summary"] for release in body["releases"] for item in release["items"]]
        assert any("更新记录" in row for row in summaries)
        assert all("全局月结" not in row for row in summaries)


def test_changelog_count_is_shared_and_deduplicated(monkeypatch) -> None:
    admin_only = {
        "version": "2099.01.01.1", "items": [{"summary": "管理员测试记录", "audiences": ["SYSTEM_ADMIN"]}],
    }
    monkeypatch.setattr(changelog_source, "RELEASES", [*RELEASES, RELEASES[0], admin_only])
    expected = len({release["version"] for release in RELEASES}) + 1
    with TestClient(app) as client:
        login(client, "CMTEST01")
        cm = client.get("/api/changelog").json()
        client.post("/api/logout")
        login(client, "HR01", "HR123")
        admin = client.get("/api/changelog").json()

    assert cm["version_count"] == admin["version_count"] == expected
    assert admin_only["version"] not in {release["version"] for release in cm["releases"]}
    assert admin_only["version"] in {release["version"] for release in admin["releases"]}


def test_dec23_announcement_shows_current_items_and_is_read_once(monkeypatch) -> None:
    from app.routers import auth
    previous_version = "2026.12.23.1"
    monkeypatch.delenv("FZ_RECAP_ENABLED", raising=False)
    monkeypatch.setattr(auth, "APP_VERSION", previous_version)
    use_release_history(monkeypatch, previous_version)
    with TestClient(app) as client:
        login(client, "HR01", "HR123")
        admin = client.get("/api/changelog/announcement").json()
        assert admin["read"] is False and admin["release"]["version"] == previous_version
        assert [item["summary"] for item in admin["release"]["items"]] == [CLOCK_NOTE]
        history = client.get("/api/changelog").json()["releases"]
        assert [item["summary"] for item in history[1]["items"]] == [
            NAVIGATION_NOTE, CLOSE_CHECK_NOTE, REPORT_COMPARE_NOTE, ADMIN_SCOPE_NOTE,
        ]
        assert not any(release["version"] == "2026.12.16.1" for release in history)
        deduction_rate = next(release for release in history if release["version"] == DEDUCTION_RATE_VERSION)
        assert [item["summary"] for item in deduction_rate["items"]] == [RECOGNITION_RATE_NOTE]
        previous = next(release for release in history if release["version"] == DECEMBER_FEATURE_VERSION)
        assert [item["summary"] for item in previous["items"]] == [
            HR_ACCOUNT_RELEASE_NOTE, ARCHIVE_STATS_RELEASE_NOTE, ANNOUNCEMENT_RELEASE_NOTE,
        ]
        client.post("/api/logout")

        login(client, "GSMTEST01")
        first = client.get("/api/changelog/announcement").json()
        history = client.get("/api/changelog").json()["releases"]
        assert first["read"] is False
        assert first["release"]["version"] == previous_version
        assert "content_version" not in first["release"]
        assert first["release"]["items"] == history[0]["items"]
        assert [item["summary"] for item in first["release"]["items"]] == [CLOCK_NOTE, MORNING_NOTE, TRANSFER_NOTE]
        assert history[1]["version"] == "2026.12.21.1"
        assert [item["summary"] for item in history[1]["items"]] == [WAREHOUSE_ACCESS_NOTE]
        assert history[2]["version"] == "2026.12.17.2"
        assert [item["summary"] for item in history[2]["items"]] == [MULTI_SITE_NOTE]
        assert [item["summary"] for item in history[3]["items"]] == [
            NAVIGATION_NOTE, CLEARANCE_MANAGER_NOTE, RANK_SEARCH_NOTE, REPORT_COMPARE_NOTE,
        ]
        previous = next(release for release in history if release["version"] == "2026.12.16.1")
        assert [item["summary"] for item in previous["items"]] == [ROTATION_REVIEW_NOTE, WAREHOUSE_QUERY_NOTE]
        prestart = next(release for release in history if release["version"] == "2026.12.15.1")
        assert [item["summary"] for item in prestart["items"]] == [ROTATION_PRESTART_NOTE]
        deduction_rate = next(release for release in history if release["version"] == DEDUCTION_RATE_VERSION)
        assert [item["summary"] for item in deduction_rate["items"]] == [DEDUCTION_DATE_NOTE, RECOGNITION_RATE_NOTE]
        previous = next(release for release in history if release["version"] == DECEMBER_FEATURE_VERSION)
        assert [item["summary"] for item in previous["items"]] == [
            ROTATION_RELEASE_NOTE, QUARTERLY_RELEASE_NOTE, ARCHIVE_STATS_RELEASE_NOTE, ANNOUNCEMENT_RELEASE_NOTE,
        ]
        client.post("/api/logout")
        login(client, "SUPTEST01")
        supervisor = client.get("/api/changelog/announcement").json()
        assert supervisor["read"] is False
        assert [item["summary"] for item in supervisor["release"]["items"]] == [CLOCK_NOTE, MORNING_NOTE, TRANSFER_NOTE]
        history = client.get("/api/changelog").json()["releases"]
        previous = next(release for release in history if release["version"] == "2026.12.16.1")
        assert [item["summary"] for item in previous["items"]] == [
            ROTATION_REVIEW_NOTE, WAREHOUSE_QUERY_NOTE, PERSONAL_MONTH_NOTE,
        ]
        prestart = next(release for release in history if release["version"] == "2026.12.15.1")
        assert [item["summary"] for item in prestart["items"]] == [ROTATION_PRESTART_NOTE]
        deduction_rate = next(release for release in history if release["version"] == DEDUCTION_RATE_VERSION)
        assert [item["summary"] for item in deduction_rate["items"]] == [DEDUCTION_DATE_NOTE]
        assert client.post("/api/changelog/announcement/read", json={"version": previous_version}).status_code == 200
        assert client.get("/api/changelog/announcement").json()["read"] is True
        client.post("/api/logout")
        login(client, "SUPTEST01")
        assert client.get("/api/changelog/announcement").json()["read"] is True
        client.post("/api/logout")
        login(client, "GSMTEST01")
        assert client.get("/api/changelog/announcement").json()["read"] is False


def test_import_skip_note_requires_hr_role_and_manage_permission():
    item=next(r for r in RELEASES if r['version']=='2026.10.25.1')['items'][0]
    for role in ('HR_CIRCLE','HR_ADMIN','SYSTEM_ADMIN'):
        assert item_visible(item,role,{'HR_MANAGE'})
        assert not item_visible(item,role,{'SYSTEM_ADMIN'})
    for role in ('CM','TR','SUPERVISOR','GSM','OM'):
        assert not item_visible(item,role,{'HR_MANAGE'})


def test_recognition_timing_note_requires_system_admin_role_and_permission():
    item=next(i for r in RELEASES if r['version']=='2026.10.25.1' for i in r['items'] if i['summary']=='认可提交增加分段耗时诊断')
    assert item_visible(item,'SYSTEM_ADMIN',{'SYSTEM_ADMIN'})
    assert not item_visible(item,'SYSTEM_ADMIN',set())
    assert not item_visible(item,'HR_ADMIN',{'SYSTEM_ADMIN'})
    assert not item_visible(item,'CM',{'SYSTEM_ADMIN'})


def test_import_update_note_requires_hr_role_and_manage_permission():
    item=next(i for r in RELEASES if r['version']=='2026.10.26.2' for i in r['items'] if i['summary']=='员工导入覆盖选择简化')
    for role in ('HR_CIRCLE','HR_ADMIN','SYSTEM_ADMIN'):
        assert item_visible(item,role,{'HR_MANAGE'})
        assert not item_visible(item,role,set())
    for role in ('CM','TR','SUPERVISOR','GSM','OM'):
        assert not item_visible(item,role,{'HR_MANAGE'})


def test_compact_workspace_notes_follow_existing_role_and_data_permissions():
    current=next(r for r in RELEASES if r['version']=='2026.10.27.1')
    work,records,trend=current['items']
    for role in ('CM','TR','SUPERVISOR','GSM','HR_CIRCLE','SYSTEM_ADMIN'):
        assert item_visible(work,role,set())
        assert item_visible(trend,role,{'DATA_VIEW'})
        assert not item_visible(trend,role,set())
    assert item_visible(records,'GSM',set())
    assert not item_visible(records,'CM',set())


def test_current_release_items_match_roles_and_permissions() -> None:
    loa, upgrade, rotation_fix, navigation = next(r for r in RELEASES if r["version"] == "2026.10.09.3")["items"]
    assert item_visible(loa, "CM", set()) and item_visible(navigation, "HR_CIRCLE", set())
    assert item_visible(upgrade, "GSM", set()) and not item_visible(upgrade, "CM", set())
    assert item_visible(rotation_fix, "TR", set()) and not item_visible(rotation_fix, "CM", set())
    medal = next(r for r in RELEASES if r['version'] == '2026.10.17.3')['items'][0]
    assert item_visible(medal, "CM", set())
    current = next(item for item in next(release for release in RELEASES if release['version']=='2026.10.19.1')['items'] if item['summary']=='HR月报三套专业模板更新')
    for role in ('GSM', 'AM', 'OM', 'SYSTEM_ADMIN'):
        assert item_visible(current, role, {'HR_MONTHLY_REPORT'})
        assert not item_visible(current, role, set())
    for role in ('CM', 'TR', 'SUPERVISOR', 'TA_GSM', 'HR_ADMIN', 'HR_CIRCLE'):
        assert not item_visible(current, role, {'HR_MONTHLY_REPORT'})
    mobile_rotation, review_dates = next(r for r in RELEASES if r["version"] == "2026.10.11.2")["items"]
    for role in ('TR', 'GSM'):
        assert item_visible(mobile_rotation, role, set())
    for role in ('CM', 'SUPERVISOR', 'TA_GSM', 'AM', 'HR_CIRCLE', 'SYSTEM_ADMIN'):
        assert not item_visible(mobile_rotation, role, set())
    for role in ('SUPERVISOR', 'TA_SUPERVISOR', 'GSM', 'AM'):
        assert item_visible(review_dates, role, set())
    for role in ('CM', 'TR', 'HR_CIRCLE', 'SYSTEM_ADMIN'):
        assert not item_visible(review_dates, role, set())
    common, publish, lead, admin, artwork, rotation_status, deployment_fix = next(r for r in RELEASES if r['version']=='2026.10.10.7')['items']
    assert item_visible(deployment_fix, "SYSTEM_ADMIN", {"SYSTEM_ADMIN"})
    assert not item_visible(deployment_fix, "SYSTEM_ADMIN", set())
    assert not item_visible(deployment_fix, "GSM", {"SYSTEM_ADMIN"})
    assert item_visible(rotation_status, "GSM", set())
    assert item_visible(rotation_status, "TR", set())
    assert not item_visible(rotation_status, "CM", set())
    for role in ("CM", "TR", "SUPERVISOR", "TA_SUPERVISOR", "GSM", "TA_GSM", "AM", "OM", "HR_CIRCLE", "SYSTEM_ADMIN"):
        assert item_visible(common, role, set())
        assert item_visible(artwork, role, set())
    assert item_visible(publish, "TA_GSM", set()) and not item_visible(publish, "CM", set())
    assert item_visible(lead, "SUPERVISOR", set()) and not item_visible(lead, "GSM", set())
    assert item_visible(admin, "SYSTEM_ADMIN", {"SYSTEM_ADMIN"})
    assert not item_visible(admin, "SYSTEM_ADMIN", set())
    assert not item_visible(admin, "HR_ADMIN", {"SYSTEM_ADMIN"})
    (current_rotation,) = next(r for r in RELEASES if r["version"] == "2026.10.09.2")["items"]
    assert item_visible(current_rotation, "TR", set())
    assert item_visible(current_rotation, "GSM", set())
    assert not item_visible(current_rotation, "CM", set())
    batch, rotation, supervisor, hr = next(r for r in RELEASES if r["version"] == "2026.10.09.1")["items"]
    assert item_visible(batch, {"CM", "TA_SUPERVISOR"}, {"SELF_RECOGNITION"})
    assert not item_visible(batch, "SUPERVISOR", {"SELF_RECOGNITION"})
    assert not item_visible(batch, "CM", set())
    assert item_visible(rotation, "TR", set()) and not item_visible(rotation, "CM", set())
    assert item_visible(supervisor, "GSM", set()) and not item_visible(supervisor, "CM", set())
    assert item_visible(hr, "HR_CIRCLE", {"HR_MANAGE"})
    assert not item_visible(hr, "HR_CIRCLE", set())


def test_current_monthly_report_fix_requires_role_and_permission() -> None:
    item = next(release for release in RELEASES if release["version"] == "2026.09.29.1")["items"][0]
    for role in ("GSM", "AM", "OM", "SYSTEM_ADMIN"):
        assert item_visible(item, role, {"HR_MONTHLY_REPORT"})
        assert not item_visible(item, role, set())
    assert not item_visible(item, "CM", {"HR_MONTHLY_REPORT"})


def test_monthly_report_workbench_note_requires_matching_role_and_permission() -> None:
    release = next(release for release in RELEASES if release["version"] == "2026.12.04.1")
    item = next(item for item in release["items"] if item["summary"] == HR_REPORT_WORKBENCH_NOTE)
    for role in ("GSM", "AM", "OM", "SYSTEM_ADMIN"):
        assert item_visible(item, role, {"HR_MONTHLY_REPORT"})
        assert not item_visible(item, role, {"DATA_VIEW"})
    for role in ("CM", "TR", "SUPERVISOR", "TA_GSM", "HR_ADMIN", "HR_CIRCLE"):
        assert not item_visible(item, role, {"HR_MONTHLY_REPORT"})


def test_acting_duty_notes_follow_base_and_duty_roles() -> None:
    release = next(release for release in RELEASES if release["version"] == "2026.10.04.1")
    items = {item["summary"]: item for item in release["items"]}
    # A CM acting as TA主管 sees notes for either identity.
    assert item_visible(items["代理TA主管期间保留CM/TR身份"], {"CM", "TA_SUPERVISOR"}, set())
    assert item_visible(items["GSM、TA GSM可为主管加分扣分"], {"SUPERVISOR", "TA_GSM"}, set())
    assert not item_visible(items["线上申诉取消，改走线下渠道"], "GSM", set())


def test_current_sick_leave_notes_require_import_permission() -> None:
    sick_leave_release = next(release for release in RELEASES if release["version"] == "2026.10.02.1")
    for item in sick_leave_release["items"][:2]:
        for role in ("GSM", "HR_CIRCLE", "SYSTEM_ADMIN"):
            assert item_visible(item, role, {"SICK_LEAVE_IMPORT"})
            assert not item_visible(item, role, set())
        assert not item_visible(item, "CM", {"SICK_LEAVE_IMPORT"})


def test_release_announcement_is_role_filtered_and_read_once_per_account() -> None:
    # 复用旧公告（announcement_items_from）的行为：临时给当前版本加上复用设置来验证。
    # 借用历史条目验证不同角色看到的复用公告与当前版本阅读回执。
    current = RELEASES[0]
    assert "announcement_items_from" not in current
    own_items = current["items"]
    current["items"] = next(release["items"] for release in RELEASES if release["version"] == "2026.10.05.2")
    current["announcement_items_from"] = "2026.09.25.1"
    try:
        _check_reused_announcement()
    finally:
        current.pop("announcement_items_from", None)
        current["items"] = own_items


def _check_reused_announcement() -> None:
    with TestClient(app) as client:
        # 复用的旧版本对该角色没有可见条目时，不弹公告，也不能标记已读。
        RELEASES[0]["announcement_items_from"] = "2026.09.27.2"
        login(client, "CMTEST01")
        assert client.get("/api/changelog/announcement").json() == {"release": None, "read": True}
        assert client.post("/api/changelog/announcement/read", json={"version": APP_VERSION}).status_code == 404
        client.post("/api/logout")
        RELEASES[0]["announcement_items_from"] = "2026.09.25.1"
        login(client, "AMTEST01")
        first = client.get("/api/changelog/announcement")
        assert first.status_code == 200, first.text
        release = first.json()["release"]
        assert release["version"] == APP_VERSION
        assert release["content_version"] == "2026.09.25.1"
        assert first.json()["read"] is False
        history = client.get("/api/changelog").json()["releases"]
        assert release["items"] == next(row["items"] for row in history if row["version"] == release["content_version"])
        assert release["items"] != history[0]["items"]
        assert client.post("/api/changelog/announcement/read", json={"version": "wrong"}).status_code == 409
        assert client.get("/api/changelog/announcement").json()["read"] is False
        assert client.post("/api/changelog/announcement/read", json={"version": APP_VERSION}).status_code == 200
        assert client.post("/api/changelog/announcement/read", json={"version": APP_VERSION}).status_code == 200
        assert client.get("/api/changelog/announcement").json()["read"] is True
        client.post("/api/logout")
        login(client, "AMTEST01")
        assert client.get("/api/changelog/announcement").json()["read"] is True
        client.post("/api/logout")
        login(client, "GSMTEST01")
        gsm = client.get("/api/changelog/announcement").json()
        assert gsm["read"] is False
        assert gsm["release"]["version"] == APP_VERSION
        assert gsm["release"]["items"] == next(row["items"] for row in client.get("/api/changelog").json()["releases"] if row["version"] == "2026.09.25.1")


def test_docs_indexes_list_every_docs_file() -> None:
    repo = Path(__file__).resolve().parents[2]
    docs_dir = repo / "docs"
    files = {path.name for path in docs_dir.glob("*.md") if path.name != "README.md"}
    docs_index = (docs_dir / "README.md").read_text(encoding="utf-8")
    root_index = (repo / "README.md").read_text(encoding="utf-8")
    assert [name for name in sorted(files) if name not in docs_index] == []
    assert [name for name in sorted(files) if f"docs/{name}" not in root_index] == []


def test_resource_contract_release_note_requires_admin_role_and_permission() -> None:
    item = next(r for r in RELEASES if r["version"] == "2026.10.20.2")["items"][-1]
    assert item_visible(item, "SYSTEM_ADMIN", {"SYSTEM_ADMIN"})
    assert not item_visible(item, "SYSTEM_ADMIN", set())
    assert not item_visible(item, "GSM", {"SYSTEM_ADMIN"})


def test_video_runtime_release_note_requires_admin_role_and_permission() -> None:
    item = next(r for r in RELEASES if r["version"] == "2026.10.21.2")["items"][-1]
    assert item_visible(item, "SYSTEM_ADMIN", {"SYSTEM_ADMIN"})
    assert not item_visible(item, "SYSTEM_ADMIN", set())
    assert not item_visible(item, "GSM", {"SYSTEM_ADMIN"})
