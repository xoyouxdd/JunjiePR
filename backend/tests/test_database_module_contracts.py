"""Database module boundaries and startup behavior, without using a deployed DB."""
from __future__ import annotations

import ast
import importlib
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import shutil
import subprocess
import sys
from threading import Event, Lock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session

from app.database import bootstrap
from app.database.connection import Base
from app.database.migrations import registry


BACKEND = Path(__file__).resolve().parents[1]
APP = BACKEND / "app"
# Existing SQLite databases record these keys, and older upgrades run them in
# order. Keep this historical baseline fixed as new migrations are registered.
HISTORICAL_STEP_KEYS = """
2026-08-void-audit-columns
2026-08-credential-columns
2026-08-attraction-dimensions
2026-08-performance-indexes
2026-08-governance-case-indexes
2026-08-recognition-same-day-duplicate
2026-08-deduction-statement-upgrade
2026-09-recognition-credit-cap-and-poc
2026-08-employee-number-history
2026-09-deduction-photo-pdf-materials
2026-09-collaborative-materials-and-violation-absence
2026-09-account-status-password-timestamp
2026-09-login-account-archive
2026-09-submission-payload-digest
2026-09-second-audit-query-indexes
2026-09-material-job-claim-generation
2026-09-sick-leave-import
2026-10-acting-duties
2026-10-recognition-shared-evidence
2026-10-audit-scope-and-appeal-removal
2026-10-group-leader-types
2026-10-group-codes
2026-10-group-codes-resequence
2026-10-month-rank-comments
2026-10-month-rank-rule-version
2026-09-sick-leave-index-repair
2026-10-employee-employment-history
2026-10-employee-type-internship
2026-10-learning-library-categories
2026-11-about-system-credit-columns
2026-11-rotation-five-posts
2026-11-scoring-policy-snapshots
2026-11-rotation-six-posts
2026-11-rejected-upgrade-claim-release
""".split()


def test_employment_history_migration_preserves_legacy_rows_and_is_idempotent():
    from app.database.migrations.schema import ensure_employee_employment_history
    engine = create_engine('sqlite://')
    with Session(engine) as db:
        db.execute(text('CREATE TABLE employees (id INTEGER PRIMARY KEY, name TEXT)'))
        db.execute(text("INSERT INTO employees (id, name) VALUES (1, 'legacy')"))
        db.commit()
        ensure_employee_employment_history(db)
        ensure_employee_employment_history(db)
        assert db.execute(text('SELECT name, employment_history FROM employees')).one() == ('legacy', '[]')
    engine.dispose()


@pytest.fixture
def isolated_dir():
    # Windows restricted runners cannot reopen pytest's owner-only temp ACLs.
    # Use a regular UUID directory under this project's test output instead.
    base = (BACKEND.parent / "output/refactor-validation/phase3/database-storage").resolve()
    directory = base / uuid4().hex
    directory.mkdir(parents=True)
    try:
        yield directory
    finally:
        assert base.is_relative_to(BACKEND.parent.resolve())
        assert directory.resolve().parent == base
        shutil.rmtree(directory)


def isolated_python(tmp_path: Path, code: str, **settings: str) -> None:
    env = os.environ.copy()
    for key in (
        "RECOGNITION_ENABLE_TEST_ACCOUNTS", "RECOGNITION_TEST_DEFAULT_PASSWORD",
        "RECOGNITION_TEST_ADMIN_PASSWORD", "RECOGNITION_BOOTSTRAP_ADMIN_PASSWORD",
    ):
        env.pop(key, None)
    env["RECOGNITION_V2_DATA_DIR"] = str(tmp_path / "isolated-data")
    env.update(settings)
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=BACKEND, env=env,
        capture_output=True, text=True, timeout=45,
    )
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("first_module", ["app.v2_models", "app.rotation.models", "app.database.bootstrap"])
def test_fresh_imports_share_base_and_never_create_data_dirs(isolated_dir: Path, first_module: str) -> None:
    isolated_python(isolated_dir, f"""
import importlib
from pathlib import Path
importlib.import_module({first_module!r})
from app import v2_models
from app.rotation import models
from app.database import connection
assert connection.BASE_DIR == Path.cwd()
assert v2_models.Base is models.Base is connection.Base
assert not connection.DATA_DIR.exists()
assert not connection.DB_PATH.exists()
""")


def test_models_and_live_scope_service_do_not_depend_on_database_facade() -> None:
    for relative in ("v2_models.py", "rotation/models.py", "services/management_scopes.py"):
        tree = ast.parse((APP / relative).read_text(encoding="utf-8"))
        imports = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)}
        assert "app.v2_database" not in imports
        if "models.py" in relative:
            assert "app.database.connection" in imports
        else:
            assert "app.services.identity" in imports
            assert "app.v2_services" not in imports
    imports = ast.parse((APP / "database/connection.py").read_text(encoding="utf-8"))
    assert all(
        not (node.module or "").startswith("app.") or node.module == "app.runtime_environment"
        for node in ast.walk(imports) if isinstance(node, ast.ImportFrom)
    )
    # The shared path leaf must remain stdlib-only, not a route/service/ORM backdoor.
    leaf = ast.parse((APP / "runtime_environment.py").read_text(encoding="utf-8"))
    import sys
    dependencies = {node.module.split('.')[0] for node in ast.walk(leaf)
                    if isinstance(node, ast.ImportFrom) and node.module}
    dependencies.update(alias.name.split('.')[0] for node in ast.walk(leaf)
                        if isinstance(node, ast.Import) for alias in node.names)
    assert dependencies <= sys.stdlib_module_names


def test_code_imports_owning_modules_not_removed_facades() -> None:
    removed = {"app.v2_database", "app.v2_services", "app.routers._shared"}
    root = BACKEND.parent
    source_dirs = (APP, BACKEND / "tests", BACKEND / "scripts", root / "scripts", root / "local_tools")
    for source_dir in source_dirs:
        for path in source_dir.rglob("*.py"):
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
            imports = {node.module for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
            imports.update(alias.name for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names)
            assert not imports & removed, path
    for relative in ("v2_database.py", "v2_services.py", "routers/_shared.py"):
        assert not (APP / relative).exists()


def test_delivery_index_cleanup_is_transactional_and_only_matches_the_original_schema():
    from app.database.migrations.schema import remove_redundant_delivery_indexes

    engine = create_engine("sqlite://")
    with Session(engine) as db:
        def names():
            return {row[1] for row in db.execute(text("pragma main.index_list('announcement_deliveries')"))}

        db.execute(text("CREATE TABLE announcement_deliveries (version_id INTEGER, employee_id INTEGER, status TEXT)"))
        db.execute(text("INSERT INTO announcement_deliveries VALUES (1,2,'pending')"))
        for col in ("version_id", "status", "employee_id"):
            db.execute(text(f"CREATE INDEX ix_announcement_deliveries_{col} ON announcement_deliveries ({col})"))
        db.execute(text("CREATE INDEX custom_status ON announcement_deliveries(status)"))
        db.commit()
        original = names()
        remove_redundant_delivery_indexes(db)
        assert names() == original  # No unique coverage yet.
        db.execute(text("CREATE UNIQUE INDEX recipients ON announcement_deliveries(version_id,employee_id)"))
        db.commit()
        remove_redundant_delivery_indexes(db)
        expected = {"recipients", "custom_status", "ix_announcement_deliveries_employee_id"}
        assert names() == expected
        db.rollback()  # An interruption before recording the migration must undo both drops.
        assert names() == original | {"recipients"}
        db.execute(text("DROP INDEX ix_announcement_deliveries_status"))
        db.execute(text("CREATE INDEX ix_announcement_deliveries_status ON announcement_deliveries(status DESC)"))
        db.commit()
        for _ in range(2):
            remove_redundant_delivery_indexes(db)
            db.commit()
            assert names() == expected | {"ix_announcement_deliveries_status"}
            assert db.execute(text("SELECT * FROM announcement_deliveries")).all() == [(1, 2, "pending")]
    engine.dispose()


def test_stable_migration_keys_order_and_explicit_callables() -> None:
    runners = registry.MIGRATION_RUNNERS
    keys = [key for key, _ in runners]
    historical = set(HISTORICAL_STEP_KEYS)
    assert len(set(keys)) == len(keys)
    assert [key for key in keys if key in historical] == HISTORICAL_STEP_KEYS
    assert all(callable(runner) for _, runner in runners)
    assert list(registry.SCHEMA_MIGRATION_STEPS) == [(key, runner.__name__) for key, runner in runners]


def test_migrations_commit_each_completed_step_and_skip_applied_steps(monkeypatch) -> None:
    calls = []
    commits = []
    local_engine = create_engine("sqlite://")
    try:
        with Session(local_engine) as db:
            event.listen(db, "after_commit", lambda session: commits.append(True))

            def first(session):
                calls.append("first")
                session.execute(text("CREATE TABLE migrated (value INTEGER)"))

            def second(session):
                calls.append("second")
                session.execute(text("INSERT INTO migrated VALUES (42)"))

            monkeypatch.setattr(registry, "MIGRATION_RUNNERS", (("first", first), ("second", second)))
            registry.run_schema_migration_steps(db)
            assert len(commits) == 3  # registry creation and each successful step
            registry.run_schema_migration_steps(db)
            assert len(commits) == 4
            assert calls == ["first", "second"]
            assert db.execute(text("SELECT value FROM migrated")).scalars().all() == [42]
            assert db.execute(text("SELECT step FROM schema_migration_steps ORDER BY rowid")).scalars().all() == ["first", "second"]
    finally:
        local_engine.dispose()


def test_failed_migration_remains_unrecorded_and_completed_step_is_preserved(monkeypatch) -> None:
    local_engine = create_engine("sqlite://")
    try:
        with Session(local_engine) as db:
            def first(session):
                session.execute(text("CREATE TABLE migrated (value INTEGER)"))

            def failed(session):
                session.execute(text("INSERT INTO migrated VALUES (1)"))
                raise RuntimeError("isolated migration failure")

            monkeypatch.setattr(registry, "MIGRATION_RUNNERS", (("first", first), ("failed", failed)))
            with pytest.raises(RuntimeError, match="isolated migration failure"):
                registry.run_schema_migration_steps(db)
            db.rollback()
            assert db.execute(text("SELECT step FROM schema_migration_steps")).scalars().all() == ["first"]
            assert db.execute(text("SELECT value FROM migrated")).scalars().all() == []
    finally:
        local_engine.dispose()


def mock_bootstrap(monkeypatch):
    calls = []
    # The real warehouse migration runs before create_all. Keep its connection
    # independent of runtime files when directory creation is mocked below.
    monkeypatch.setattr(bootstrap, "engine", create_engine("sqlite://"))

    class FakeSession:
        def commit(self):
            calls.append("commit")

        def close(self):
            calls.append("close")

    def record(name):
        def call(*args, **kwargs):
            calls.append(name)
        return call

    monkeypatch.setattr(bootstrap, "ensure_directories", record("directories"))
    monkeypatch.setattr(Base.metadata, "create_all", record("create_all"))
    monkeypatch.setattr(bootstrap, "SessionLocal", FakeSession)
    monthly_ranks = importlib.import_module("app.services.monthly_ranks")
    monkeypatch.setattr(monthly_ranks, "backfill_closed_rankings", record("backfill_closed_rankings"))
    medals = importlib.import_module("app.attendance_medals_models")
    monkeypatch.setattr(medals, "backfill_account_identities", record("backfill_account_identities"))
    warehouse = importlib.import_module("app.warehouse.models")
    monkeypatch.setattr(warehouse, "seed_positions", record("seed_positions"))
    for name in (
        "run_schema_migration_steps", "seed_reference_data", "seed_test_accounts",
        "ensure_gsm_management_scopes", "disable_test_accounts", "ensure_highest_admin_account",
        "ensure_circle_hr_accounts", "create_score_view",
    ):
        monkeypatch.setattr(bootstrap, name, record(name))
    rotation_access = importlib.import_module("app.rotation.access")
    monkeypatch.setattr(rotation_access, "ensure_rotation_accounts", record("ensure_rotation_accounts"))
    return calls


def test_each_start_reapplies_guarantees_in_original_order_and_closes_session(monkeypatch) -> None:
    calls = mock_bootstrap(monkeypatch)
    expected = [
        "directories", "create_all", "run_schema_migration_steps", "seed_reference_data",
        "seed_test_accounts", "ensure_gsm_management_scopes", "disable_test_accounts",
        "ensure_highest_admin_account", "ensure_circle_hr_accounts", "backfill_account_identities",
        "seed_positions", "commit", "backfill_closed_rankings", "create_score_view",
        "ensure_rotation_accounts", "close",
    ]
    bootstrap.init_db()
    bootstrap.init_db()
    assert calls == expected * 2


def test_startup_failure_closes_session_and_releases_the_init_lock(monkeypatch) -> None:
    calls = mock_bootstrap(monkeypatch)

    def fail(session):
        raise RuntimeError("isolated startup failure")

    monkeypatch.setattr(bootstrap, "run_schema_migration_steps", fail)
    with pytest.raises(RuntimeError, match="isolated startup failure"):
        bootstrap.init_db()
    assert calls == ["directories", "create_all", "close"]
    monkeypatch.setattr(bootstrap, "run_schema_migration_steps", lambda db: None)
    bootstrap.init_db()
    assert calls[-1] == "close"


def test_startup_lock_serializes_overlapping_calls(monkeypatch) -> None:
    first_entered, second_entered, release_first = Event(), Event(), Event()
    sequence_lock = Lock()
    calls = []

    def unlocked():
        with sequence_lock:
            number = len(calls)
            calls.append(number)
        if number == 0:
            first_entered.set()
            assert release_first.wait(3)
        else:
            second_entered.set()

    monkeypatch.setattr(bootstrap, "_init_db_unlocked", unlocked)
    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(bootstrap.init_db)
        assert first_entered.wait(3)
        second = workers.submit(bootstrap.init_db)
        try:
            assert not second_entered.wait(0.1)
        finally:
            release_first.set()
        first.result(timeout=3)
        second.result(timeout=3)
    assert second_entered.is_set()
    assert calls == [0, 1]


def test_isolated_bootstrap_is_idempotent_preserves_passwords_and_never_runs_cleanup(isolated_dir: Path) -> None:
    isolated_python(isolated_dir, """
from decimal import Decimal
from sqlalchemy import text
from app.database.bootstrap import init_db
from app.database.connection import SessionLocal
from app.database.migrations import SCHEMA_MIGRATION_STEPS
from app.v2_models import (
    DeductionType, Employee, Permission, RecognitionScoreRule, Role, RolePermission, UserAccount,
)
from app.database.reference_data import ROLE_PERMISSION_CODES
init_db()
with SessionLocal() as db:
    assert db.query(Employee).filter(Employee.employee_no.like('%TEST%')).count() == 0
    snapshots = {row.login_account: row.password_hash for row in db.query(UserAccount)}
    assert snapshots.keys() == {'HR01', 'HR-HEAT', 'HR-DWARF', 'HR-BEAR'}
    assert all(not row.enabled for row in db.query(UserAccount).filter(UserAccount.login_account != 'HR01'))
    rule = db.query(RecognitionScoreRule).first()
    rule_id = rule.id
    rule.score = Decimal('8.00')
    db.add(DeductionType(code='ATTENDANCE', name='legacy', active=False))
    db.commit()
init_db()
with SessionLocal() as db:
    assert {row.login_account: row.password_hash for row in db.query(UserAccount)} == snapshots
    assert db.get(RecognitionScoreRule, rule_id).score == Decimal('8.00')
    assert db.query(DeductionType).filter(DeductionType.code == 'ATTENDANCE').count() == 1
    assert db.execute(text('SELECT count(*) FROM schema_migration_steps')).scalar_one() == len(SCHEMA_MIGRATION_STEPS)
    assert db.execute(text("SELECT count(*) FROM sqlite_master WHERE type='view' AND name='v_employee_month_scores'")).scalar_one() == 1
    for code, desired in ROLE_PERMISSION_CODES.items():
        actual = {value for (value,) in db.query(Permission.code).join(RolePermission).join(Role).filter(Role.code == code)}
        assert actual == set(desired)
""", RECOGNITION_BOOTSTRAP_ADMIN_PASSWORD="isolated-database-contract")
