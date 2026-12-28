"""Ordered one-shot patches, committed and recorded under their original stable keys."""
from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import text
from sqlalchemy.orm import Session
from app.database.migrations.rotation import (
    ensure_heat_pursuit_post_template_1126,
    ensure_rotation_operator_time_indexes,
    ensure_rotation_five_posts,
    ensure_rotation_roster_name_remarks,
    ensure_rotation_six_posts,
    ensure_rotation_standby_e_line,
)
from app.database.migrations.upgrade_repair import ensure_rejected_upgrade_claim_release, release_reclassified_upgrade_claims

from app.database.migrations.schema import (
    ensure_activity_auction_rules,
    ensure_activity_template_key,
    ensure_deduction_incident_date,
    ensure_deduction_employee_type_snapshot,
    ensure_scoring_policy_snapshots,
    remove_redundant_delivery_indexes,
    ensure_score_exclusion_period_type,
    separate_sta_periods,
    ensure_about_system_credit_columns,
    ensure_month_rank_comment_column,
    ensure_learning_categories,
    ensure_month_rank_rule_columns,
    ensure_recognition_shared_evidence,
    ensure_void_audit_columns,
    ensure_credential_columns,
    ensure_account_status_password_timestamp,
    ensure_submission_payload_digest,
    ensure_login_account_archive_columns,
    ensure_employee_employment_history,
    ensure_recognition_same_day_duplicate_columns,
    ensure_deduction_statement_upgrade_columns,
    ensure_recognition_credit_cap_and_poc_columns,
    ensure_employee_number_history,
    ensure_deduction_photo_pdf_materials,
    ensure_material_job_claim_generation,
    ensure_collaborative_material_columns,
    ensure_attraction_dimensions,
    ensure_performance_indexes,
    ensure_second_audit_query_indexes,
    ensure_governance_case_indexes,
    backfill_audit_scope_and_remove_appeals,
)

from app.database.migrations.sick_leave import (
    ensure_sick_leave_import_columns,
    ensure_sick_leave_record_indexes,
)

from app.database.migrations.organization import (
    ensure_acting_duty_columns_and_migrate,
    ensure_archive_statistics_close_policy,
    ensure_group_leader_types,
    ensure_group_codes,
    resequence_all_group_codes,
)

# Execution uses explicit callables; legacy key/name metadata remains public.
from app.database.migrations.schema import ensure_employee_type_columns

MIGRATION_RUNNERS: tuple[tuple[str, Callable[[Session], None]], ...] = (
    ('2026-08-void-audit-columns', ensure_void_audit_columns),
    ('2026-08-credential-columns', ensure_credential_columns),
    ('2026-08-attraction-dimensions', ensure_attraction_dimensions),
    ('2026-08-performance-indexes', ensure_performance_indexes),
    ('2026-08-governance-case-indexes', ensure_governance_case_indexes),
    ('2026-08-recognition-same-day-duplicate', ensure_recognition_same_day_duplicate_columns),
    ('2026-08-deduction-statement-upgrade', ensure_deduction_statement_upgrade_columns),
    ('2026-09-recognition-credit-cap-and-poc', ensure_recognition_credit_cap_and_poc_columns),
    ('2026-08-employee-number-history', ensure_employee_number_history),
    ('2026-09-deduction-photo-pdf-materials', ensure_deduction_photo_pdf_materials),
    ('2026-09-collaborative-materials-and-violation-absence', ensure_collaborative_material_columns),
    ('2026-09-account-status-password-timestamp', ensure_account_status_password_timestamp),
    ('2026-09-login-account-archive', ensure_login_account_archive_columns),
    ('2026-09-submission-payload-digest', ensure_submission_payload_digest),
    ('2026-09-second-audit-query-indexes', ensure_second_audit_query_indexes),
    ('2026-09-material-job-claim-generation', ensure_material_job_claim_generation),
    ('2026-09-sick-leave-import', ensure_sick_leave_import_columns),
    ('2026-10-acting-duties', ensure_acting_duty_columns_and_migrate),
    ('2026-10-recognition-shared-evidence', ensure_recognition_shared_evidence),
    ('2026-10-audit-scope-and-appeal-removal', backfill_audit_scope_and_remove_appeals),
    ('2026-10-group-leader-types', ensure_group_leader_types),
    ('2026-10-group-codes', ensure_group_codes),
    ('2026-10-group-codes-resequence', resequence_all_group_codes),
    ('2026-10-month-rank-comments', ensure_month_rank_comment_column),
    ('2026-10-month-rank-rule-version', ensure_month_rank_rule_columns),
    ('2026-09-sick-leave-index-repair', ensure_sick_leave_record_indexes),
    ('2026-10-employee-employment-history', ensure_employee_employment_history),
    ('2026-10-employee-type-internship', ensure_employee_type_columns),
    ('2026-10-learning-library-categories', ensure_learning_categories),
    ('2026-11-about-system-credit-columns', ensure_about_system_credit_columns),
    ('2026-11-rotation-five-posts', ensure_rotation_five_posts),
    ('2026-11-scoring-policy-snapshots', ensure_scoring_policy_snapshots),
    ('2026-11-rotation-six-posts', ensure_rotation_six_posts),
    ('2026-11-rejected-upgrade-claim-release', ensure_rejected_upgrade_claim_release),
    ('2026-11-deduction-incident-date', ensure_deduction_incident_date),
    ('2026-11-deduction-employee-type-snapshot', ensure_deduction_employee_type_snapshot),
    ('2026-11-rotation-roster-name-remarks', ensure_rotation_roster_name_remarks),
    ('2026-11-rotation-standby-e-line', ensure_rotation_standby_e_line),
    ('2026-11-rotation-heat-pursuit-post-template-1126', ensure_heat_pursuit_post_template_1126),
    ('2026-11-activity-template-key', ensure_activity_template_key),
    ('2026-11-activity-auction-rules', ensure_activity_auction_rules),
    ('2026-12-archive-statistics-close-policy', ensure_archive_statistics_close_policy),
    ('2026-12-rotation-operator-time-indexes', ensure_rotation_operator_time_indexes),
    ('2026-12-score-exclusion-period-type', ensure_score_exclusion_period_type),
    ('2026-12-separate-sta-periods', separate_sta_periods),
    ('2026-12-reclassified-upgrade-claim-release', release_reclassified_upgrade_claims),
    ('2026-12-announcement-delivery-indexes', remove_redundant_delivery_indexes),
)
SCHEMA_MIGRATION_STEPS = [(key, runner.__name__) for key, runner in MIGRATION_RUNNERS]


def run_schema_migration_steps(db) -> None:
    db.execute(
        text(
            "CREATE TABLE IF NOT EXISTS schema_migration_steps ("
            "step VARCHAR(100) PRIMARY KEY, "
            "applied_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP)"
        )
    )
    db.commit()
    applied = {row[0] for row in db.execute(text("SELECT step FROM schema_migration_steps"))}
    for step_name, runner in MIGRATION_RUNNERS:
        if step_name in applied:
            continue
        runner(db)
        db.execute(text("INSERT INTO schema_migration_steps (step) VALUES (:step)"), {"step": step_name})
        db.commit()
