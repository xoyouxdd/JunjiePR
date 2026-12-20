"""Serialized database startup: schema patches, per-start guarantees and score view."""
from __future__ import annotations

from threading import Lock

from app.database.accounts import (
    disable_test_accounts, ensure_circle_hr_accounts,
    ensure_highest_admin_account, seed_test_accounts,
)
from app.database.connection import Base, SessionLocal, engine, ensure_directories
from app.database.migrations import run_schema_migration_steps
from app.database.reference_data import seed_reference_data
from app.database.score_view import create_score_view
from app.services.management_scopes import ensure_gsm_management_scopes


_init_db_lock = Lock()


def init_db() -> None:
    # Multiple lifespan starts can overlap in one process (for example, two
    # concurrent TestClient instances). Schema and view setup must be serial.
    with _init_db_lock:
        _init_db_unlocked()


def _init_db_unlocked() -> None:
    ensure_directories()
    from app import v2_models  # noqa: F401
    from app import activity_points_models  # noqa: F401
    from app import quarterly_efficiency_models  # noqa: F401
    from app import activities_models  # noqa: F401
    from app import video_models  # noqa: F401
    from app import learning_models  # noqa: F401
    from app.guest_letters import models as guest_letter_models  # noqa: F401
    from app.rotation import models as rotation_models  # noqa: F401
    from app.rotation import namespace as rotation_namespace  # noqa: F401
    from app.rotation import temporary as rotation_temporary  # noqa: F401
    from app.rotation import participation as rotation_participation  # noqa: F401
    from app.warehouse import assessment as warehouse_assessment  # noqa: F401
    from app.warehouse.models import seed_positions

    from app.warehouse import transfers as warehouse_transfers  # noqa: F401
    from app.warehouse.scope import migrate_warehouses

    migrate_warehouses(engine)
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        run_schema_migration_steps(db)
        # Idempotent per-start guarantees below: reference seeds, account
        # safeguards and GSM scope sync must run on every boot, not once.
        seed_reference_data(db)
        seed_test_accounts(db)
        ensure_gsm_management_scopes(db)
        disable_test_accounts(db)
        ensure_highest_admin_account(db)
        ensure_circle_hr_accounts(db)
        from app.attendance_medals_models import backfill_account_identities
        backfill_account_identities(db)
        seed_positions(db)
        db.commit()
        from app.services.monthly_ranks import backfill_closed_rankings

        backfill_closed_rankings(db)
        create_score_view(db)
        from app.rotation.access import ensure_rotation_accounts

        ensure_rotation_accounts(db)
    finally:
        db.close()
