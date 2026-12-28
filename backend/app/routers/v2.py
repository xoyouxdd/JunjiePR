"""Aggregate router for the v2 API.

Endpoints live in per-domain modules; this module only mounts them under
/api so app.main and existing imports keep working unchanged.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends

from app.routers import (
    admin_accounts,
    archived_scores,
    activities,
    activity_points,
    attendance_medals,
    scoring_config,
    about_system,
    accounts,
    announcement_media,
    announcements,
    auth,
    deductions,
    declaration_statistics,
    employees,
    export_tasks,
    files,
    governance,
    hr_admin,
    hr_monthly_reports,
    organization,
    recognitions,
    quarterly_efficiency,
    rotation_board,
    rotation_screen,
    sick_leaves,
    sick_leave_import,
    statistics,
    video_learning,
    learning,
)

from app.file_types import is_previewable_image, preview_kind
from app.guest_letters.router import router as guest_letter_router
from app.guest_letters.access import router as guest_letter_access_router
from app.guest_letters.exports import router as guest_letter_export_router
from app.warehouse.assessment import router as warehouse_assessment_router
from app.warehouse.core import router as warehouse_router
from app.warehouse.scope import bind_warehouse
from app.warehouse.transfers import router as transfer_router


router = APIRouter(prefix="/api", tags=["v2"])

# Keep the high-frequency rotation prefixes ahead of the general API list.
# These routers still use the same dependency and admission chains.
for _module in (
    rotation_board,
    rotation_screen,
    admin_accounts,
    archived_scores,
    activities,
    activity_points,
    attendance_medals,
    scoring_config,
    about_system,
    accounts,
    announcement_media,
    announcements,
    auth,
    deductions,
    declaration_statistics,
    employees,
    export_tasks,
    files,
    governance,
    hr_admin,
    hr_monthly_reports,
    organization,
    recognitions,
    quarterly_efficiency,
    sick_leaves,
    sick_leave_import,
    statistics,
    video_learning,
    learning,
):
    router.include_router(_module.router)

for warehouse_api in (warehouse_router, warehouse_assessment_router, transfer_router):
    router.include_router(warehouse_api, dependencies=[Depends(bind_warehouse)])
router.include_router(guest_letter_router)
router.include_router(guest_letter_access_router)
router.include_router(guest_letter_export_router)
