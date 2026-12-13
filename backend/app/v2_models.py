from __future__ import annotations

from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, UniqueConstraint, func, text
from sqlalchemy.ext.hybrid import hybrid_property
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.connection import Base
from app.attendance_medals_models import (AttendanceMedal, MedalAccountIdentity, MedalCircleRun,
    MedalLeaveBatch, MedalLeaveMonth, MedalNotice, install_account_identity_events)


class AboutSystemSettings(Base):
    __tablename__ = "about_system_settings"
    __table_args__ = (CheckConstraint("id = 1", name="about_system_singleton"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Retained as an archive of the earlier local-only credits; no longer exposed.
    contributors: Mapped[str] = mapped_column(Text, default="")
    maintainers: Mapped[str] = mapped_column(Text, default="赵君杰、张森", server_default="赵君杰、张森")
    feedback: Mapped[str] = mapped_column(Text, default="", server_default="")
    revision: Mapped[int] = mapped_column(Integer, default=1)


class AdminGrant(Base):
    __tablename__ = "admin_grants"

    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), primary_key=True)
    features: Mapped[str] = mapped_column(Text)
    circles: Mapped[str] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(Integer, default=1)


class Role(Base):
    __tablename__ = "roles"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(30), unique=True)
    rank: Mapped[int] = mapped_column(Integer, index=True)
    can_lead_group: Mapped[bool] = mapped_column(Boolean, default=False)
    attendance_eligible: Mapped[bool] = mapped_column(Boolean, default=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)


class Permission(Base):
    __tablename__ = "permissions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(100))


class RolePermission(Base):
    __tablename__ = "role_permissions"
    __table_args__ = (UniqueConstraint("role_id", "permission_id", name="uq_role_permission"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id", ondelete="CASCADE"), index=True)
    permission_id: Mapped[int] = mapped_column(ForeignKey("permissions.id", ondelete="CASCADE"), index=True)


class Attraction(Base):
    __tablename__ = "attractions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    employee_circle: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    recognition_venue: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class Employee(Base):
    __tablename__ = "employees"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_no: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(100), index=True)
    attraction_id: Mapped[int | None] = mapped_column(ForeignKey("attractions.id"), nullable=True, index=True)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    hired_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    terminated_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    # A removed login never removes the employee's performance, attachment or
    # audit archive.  These fields distinguish that retained archive from an
    # employee who has simply never been provisioned with an account.
    account_deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    account_deleted_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    employment_history: Mapped[str] = mapped_column(Text, default="[]", server_default="[]")
    employee_type: Mapped[str | None] = mapped_column(String(80), nullable=True)
    internship_ends_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    attraction = relationship("Attraction")


class EmployeeAvatarPreference(Base):
    """Cosmetic identity only; never participates in scoring."""
    __tablename__ = "employee_avatar_preferences"
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), primary_key=True)
    avatar_key: Mapped[str] = mapped_column(String(80), default="")
    frame: Mapped[str] = mapped_column(String(40), default="plain")


class EmployeeAvatarWardrobe(Base):
    """Private favorites, recent choices and outfit presets."""
    __tablename__ = "employee_avatar_wardrobes"
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), primary_key=True)
    data: Mapped[str] = mapped_column(Text, default="{}", server_default="{}")


class EmployeeHonorStyle(Base):
    """Self-only presentation preference; never participates in scoring."""

    __tablename__ = "employee_honor_styles"
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), primary_key=True)
    skin: Mapped[str] = mapped_column(String(20), default="sea")


class EmployeeHonorMemory(Base):
    __tablename__ = "employee_honor_memories"
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), primary_key=True)
    score_month: Mapped[str] = mapped_column(String(7), primary_key=True)
    selected_record_id: Mapped[int | None] = mapped_column(ForeignKey("recognition_records.id"), nullable=True)
    favorite: Mapped[bool] = mapped_column(Boolean, default=False)


class EmployeeNumberHistory(Base):
    """Immutable employee-number change trail; all business rows keep employee_id."""

    __tablename__ = "employee_number_history"
    __table_args__ = (
        Index("ix_employee_number_history_employee_date", "employee_id", "effective_on", "id"),
        Index("ix_employee_number_history_old_number", "old_employee_no"),
        Index("ix_employee_number_history_new_number", "new_employee_no"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    old_employee_no: Mapped[str] = mapped_column(String(50))
    new_employee_no: Mapped[str] = mapped_column(String(50))
    effective_on: Mapped[str] = mapped_column(String(10), index=True)
    reason: Mapped[str] = mapped_column(Text)
    changed_by: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    changed_by_name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)


class EmployeeAccountChange(Base):
    """Reversible HR openings and internship conversions without storing credentials."""

    __tablename__ = "hr_employee_account_changes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    duplicate_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"))
    kind: Mapped[str] = mapped_column(String(20))
    name: Mapped[str] = mapped_column(String(100))
    old_no: Mapped[str | None] = mapped_column(String(50))
    new_no: Mapped[str] = mapped_column(String(50))
    attraction_id: Mapped[int | None] = mapped_column(ForeignKey("attractions.id"), index=True)
    snapshot_json: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    undone_at: Mapped[datetime | None] = mapped_column(DateTime)


class EmployeeScoreExclusionPeriod:
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    starts_on: Mapped[str] = mapped_column(String(10), index=True)
    ends_on: Mapped[str | None] = mapped_column(String(10), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    created_by_name: Mapped[str] = mapped_column(String(100))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    ended_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    ended_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class EmployeeLOAPeriod(EmployeeScoreExclusionPeriod, Base):
    __tablename__ = "employee_loa_periods"
    __table_args__ = (Index("ix_employee_loa_lookup", "employee_id", "starts_on", "ends_on", "status"),)
    period_type: Mapped[str] = mapped_column(String(3), default="LOA", server_default="LOA")


class EmployeeSTAPeriod(EmployeeScoreExclusionPeriod, Base):
    __tablename__ = "employee_sta_periods"
    __table_args__ = (Index("ix_employee_sta_lookup", "employee_id", "starts_on", "ends_on", "status"),)
    period_type = "STA"


class EmployeeRoleAssignment(Base):
    __tablename__ = "employee_role_assignments"
    __table_args__ = (
        CheckConstraint("ends_on IS NULL OR ends_on >= starts_on", name="ck_role_assignment_dates"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"), index=True)
    starts_on: Mapped[str] = mapped_column(String(10), index=True)
    ends_on: Mapped[str | None] = mapped_column(String(10), nullable=True, index=True)
    assignment_type: Mapped[str] = mapped_column(String(20), default="permanent")
    return_role_id: Mapped[int | None] = mapped_column(ForeignKey("roles.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    employee = relationship("Employee", foreign_keys=[employee_id])
    role = relationship("Role", foreign_keys=[role_id])
    return_role = relationship("Role", foreign_keys=[return_role_id])


class EmployeeActingDuty(Base):
    """An acting duty (TA主管/TA GSM) layered on top of the base identity.

    The base identity in employee_role_assignments keeps deciding the scoring
    category and group membership; a duty only adds the acting role's
    permissions for its date window.
    """

    __tablename__ = "employee_acting_duties"
    __table_args__ = (
        CheckConstraint("ends_on IS NULL OR ends_on >= starts_on", name="ck_acting_duty_dates"),
        Index("ix_acting_duty_lookup", "employee_id", "status", "starts_on", "ends_on"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"), index=True)
    starts_on: Mapped[str] = mapped_column(String(10), index=True)
    ends_on: Mapped[str | None] = mapped_column(String(10), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    employee = relationship("Employee", foreign_keys=[employee_id])
    role = relationship("Role", foreign_keys=[role_id])


class TemporaryRecognitionQualification(Base):
    """Date-specific eligibility for recognition and weekly roster maintenance, independent of roles."""

    __tablename__ = "temporary_recognition_qualifications"
    __table_args__ = (UniqueConstraint("employee_id", "qualified_on", name="uq_temporary_recognizer_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    qualified_on: Mapped[str] = mapped_column(String(10), index=True)
    status: Mapped[str] = mapped_column(String(20), default="active")
    reason: Mapped[str] = mapped_column(Text)
    updated_by: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class UserAccount(Base):
    __tablename__ = "user_accounts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), unique=True, index=True)
    login_account: Mapped[str] = mapped_column(String(50), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, index=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    credential_initialized: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    failed_attempts: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Never store a readable password.  This timestamp is only used for the
    # HR/admin account-status view to distinguish an initial/reset password
    # from one the account holder has subsequently changed.
    password_changed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Set whenever HR disables an account.  It provides a verifiable seven-day
    # waiting period before the credential can be removed while the employee
    # archive stays intact.
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    employee = relationship("Employee")


install_account_identity_events(UserAccount)


class AnnouncementProject(Base):
    __tablename__ = "announcement_projects"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class AnnouncementProjectMember(Base):
    __tablename__ = "announcement_project_members"
    __table_args__ = (UniqueConstraint("project_id", "employee_id", name="uq_announcement_project_member"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    project_id: Mapped[int] = mapped_column(ForeignKey("announcement_projects.id"), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class AnnouncementGrant(Base):
    __tablename__ = "announcement_grants"
    __table_args__ = (UniqueConstraint("employee_id", "scope_kind", "project_id", name="uq_announcement_grant"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    scope_kind: Mapped[str] = mapped_column(String(20), default="circle")
    # Zero is the circle grant sentinel, avoiding SQLite NULL-unique ambiguity.
    project_id: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    attraction_ids_json: Mapped[str] = mapped_column(Text, default="[]")
    tiers_json: Mapped[str] = mapped_column(Text, default="[]")
    categories_json: Mapped[str] = mapped_column(Text, default="[]")
    starts_on: Mapped[str] = mapped_column(String(10))
    ends_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    changed_by: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    changed_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    reason: Mapped[str] = mapped_column(Text)


class Announcement(Base):
    __tablename__ = "announcements"
    __table_args__ = (UniqueConstraint("publisher_id", "request_key", name="uq_announcement_submission"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    publisher_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    current_version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(20), default="published", index=True)
    request_key: Mapped[str] = mapped_column(String(96))
    payload_digest: Mapped[str] = mapped_column(String(64))
    published_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    withdrawn_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class AnnouncementVersion(Base):
    __tablename__ = "announcement_versions"
    __table_args__ = (UniqueConstraint("announcement_id", "number", name="uq_announcement_version"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    announcement_id: Mapped[int] = mapped_column(ForeignKey("announcements.id"), index=True)
    number: Mapped[int] = mapped_column(Integer)
    title: Mapped[str] = mapped_column(String(120))
    summary: Mapped[str] = mapped_column(String(500), default="")
    body: Mapped[str] = mapped_column(Text)
    category: Mapped[str] = mapped_column(String(30))
    scope_kind: Mapped[str] = mapped_column(String(20))
    project_id: Mapped[int | None] = mapped_column(ForeignKey("announcement_projects.id"), nullable=True)
    attraction_ids_json: Mapped[str] = mapped_column(Text)
    tiers_json: Mapped[str] = mapped_column(Text)
    confirmation_level: Mapped[int] = mapped_column(Integer)
    effective_on: Mapped[str] = mapped_column(String(10), index=True)
    expires_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    due_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    attachments_json: Mapped[str] = mapped_column(Text, default="[]")
    change_summary: Mapped[str] = mapped_column(Text, default="")
    request_key: Mapped[str] = mapped_column(String(96))
    payload_digest: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class AnnouncementDelivery(Base):
    __tablename__ = "announcement_deliveries"
    __table_args__ = (UniqueConstraint("version_id", "employee_id", name="uq_announcement_delivery"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("announcement_versions.id"), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    employee_no: Mapped[str] = mapped_column(String(50))
    employee_name: Mapped[str] = mapped_column(String(100))
    attraction_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    role_label: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    reason: Mapped[str] = mapped_column(String(100), default="首次接收")
    due_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    delivered_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    seen_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    signature_file_id: Mapped[int | None] = mapped_column(ForeignKey("stored_files.id"), nullable=True)
    signing_statement: Mapped[str | None] = mapped_column(Text, nullable=True)


class AnnouncementTrainingConfig(Base):
    __tablename__ = "announcement_training_configs"
    version_id: Mapped[int] = mapped_column(ForeignKey("announcement_versions.id"), primary_key=True)
    trainer_scope: Mapped[str] = mapped_column(String(10))
    circle_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class AnnouncementTrainer(Base):
    __tablename__ = "announcement_trainers"
    __table_args__ = (UniqueConstraint("version_id", "employee_id", name="uq_announcement_trainer"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("announcement_versions.id"), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class AnnouncementTrainingCode(Base):
    __tablename__ = "announcement_training_codes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("announcement_versions.id"), index=True)
    trainer_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    code_hash: Mapped[str] = mapped_column(String(64), index=True)
    request_key: Mapped[str] = mapped_column(String(96), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AnnouncementTrainingReceipt(Base):
    __tablename__ = "announcement_training_receipts"
    delivery_id: Mapped[int] = mapped_column(ForeignKey("announcement_deliveries.id"), primary_key=True)
    code_id: Mapped[int] = mapped_column(ForeignKey("announcement_training_codes.id"))
    trainer_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    trainer_name: Mapped[str] = mapped_column(String(100))
    trainer_no: Mapped[str] = mapped_column(String(50))
    verified_at: Mapped[datetime] = mapped_column(DateTime)


class AnnouncementTrainingAttempt(Base):
    __tablename__ = "announcement_training_attempts"
    __table_args__ = (UniqueConstraint("version_id", "employee_id", name="uq_announcement_training_attempt"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("announcement_versions.id"), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    failures: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AnnouncementNotification(Base):
    __tablename__ = "announcement_notifications"
    __table_args__ = (UniqueConstraint("employee_id", "event_key", name="uq_announcement_notification"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    announcement_id: Mapped[int] = mapped_column(ForeignKey("announcements.id"), index=True)
    event_key: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(30))
    message: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AnnouncementFavorite(Base):
    __tablename__ = "announcement_favorites"
    __table_args__ = (UniqueConstraint("announcement_id", "employee_id", name="uq_announcement_favorite"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    announcement_id: Mapped[int] = mapped_column(ForeignKey("announcements.id"), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)


class AnnouncementAsset(Base):
    __tablename__ = "announcement_assets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("stored_files.id"), unique=True)
    kind: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class AnnouncementResponsibility(Base):
    __tablename__ = "announcement_responsibilities"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scope_key: Mapped[str] = mapped_column(Text, unique=True)
    member_ids_json: Mapped[str] = mapped_column(Text)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    changed_by: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    changed_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    reason: Mapped[str] = mapped_column(Text)


class AnnouncementResponsibilityHandover(Base):
    __tablename__ = "announcement_responsibility_handovers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    responsibility_id: Mapped[int] = mapped_column(ForeignKey("announcement_responsibilities.id"), index=True)
    expected_revision: Mapped[int] = mapped_column(Integer)
    from_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    to_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    snapshot_json: Mapped[str] = mapped_column(Text)
    handover_ids_json: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    requested_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AnnouncementHandover(Base):
    __tablename__ = "announcement_handovers"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    announcement_id: Mapped[int] = mapped_column(ForeignKey("announcements.id"), index=True)
    from_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    to_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    requested_by: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    reason: Mapped[str] = mapped_column(Text)
    requested_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ReleaseAnnouncementRead(Base):
    __tablename__ = "release_announcement_reads"
    __table_args__ = (UniqueConstraint("account_id", "version", "role_code", name="uq_release_announcement_read"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("user_accounts.id", ondelete="CASCADE"), index=True)
    version: Mapped[str] = mapped_column(String(32))
    role_code: Mapped[str] = mapped_column(String(30))
    read_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class UserSession(Base):
    __tablename__ = "user_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(ForeignKey("user_accounts.id", ondelete="CASCADE"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class SubmissionRequest(Base):
    __tablename__ = "submission_requests"
    __table_args__ = (
        UniqueConstraint("actor_id", "operation", "request_key", name="uq_submission_request"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    operation: Mapped[str] = mapped_column(String(30), index=True)
    request_key: Mapped[str] = mapped_column(String(100))
    entity_id: Mapped[int] = mapped_column(Integer, index=True)
    payload_digest: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)


class ManagementScope(Base):
    __tablename__ = "management_scopes"
    __table_args__ = (UniqueConstraint("employee_id", "attraction_id", "starts_on", name="uq_management_scope"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    attraction_id: Mapped[int] = mapped_column(ForeignKey("attractions.id", ondelete="CASCADE"), index=True)
    starts_on: Mapped[str] = mapped_column(String(10), index=True)
    ends_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class WorkGroup(Base):
    __tablename__ = "work_groups"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Fixed name "<circle><code>组" (e.g. 热力追踪A组); a leader change never
    # renames it.  The code letter is unique within the circle and is not
    # reused after the group closes.
    name: Mapped[str] = mapped_column(String(100), index=True)
    code: Mapped[str | None] = mapped_column(String(8), nullable=True, index=True)
    attraction_id: Mapped[int] = mapped_column(ForeignKey("attractions.id"), index=True)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    attraction = relationship("Attraction")


class GroupLeaderAssignment(Base):
    __tablename__ = "group_leader_assignments"
    __table_args__ = (CheckConstraint("ends_on IS NULL OR ends_on >= starts_on", name="ck_group_leader_dates"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("work_groups.id", ondelete="CASCADE"), index=True)
    leader_employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    starts_on: Mapped[str] = mapped_column(String(10), index=True)
    ends_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    # A group has at most one active `formal` leader (主管, a base 主管) and
    # one active `acting` leader (代理主管, an acting TA主管 or formal GSM).  The acting
    # leader runs the group and reviews members; the formal leader views.
    # A person is the formal leader of at most one group and the acting
    # leader of at most one group.
    leader_type: Mapped[str] = mapped_column(String(20), default="formal", server_default="formal", index=True)
    transfer_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    group = relationship("WorkGroup")
    leader = relationship("Employee")


class GroupMembership(Base):
    __tablename__ = "group_memberships"
    __table_args__ = (CheckConstraint("ends_on IS NULL OR ends_on >= starts_on", name="ck_group_membership_dates"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("work_groups.id", ondelete="CASCADE"), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    starts_on: Mapped[str] = mapped_column(String(10), index=True)
    ends_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    group = relationship("WorkGroup")
    employee = relationship("Employee")


class GroupTransfer(Base):
    __tablename__ = "group_transfers"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("work_groups.id"), index=True)
    old_leader_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    new_leader_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    attraction_id: Mapped[int] = mapped_column(ForeignKey("attractions.id"))
    effective_date: Mapped[str] = mapped_column(String(10), index=True)
    member_count: Mapped[int] = mapped_column(Integer, default=0)
    pending_review_count: Mapped[int] = mapped_column(Integer, default=0)
    reason: Mapped[str] = mapped_column(Text)
    operator_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class GroupTransferMember(Base):
    __tablename__ = "group_transfer_members"
    __table_args__ = (UniqueConstraint("transfer_id", "employee_id", name="uq_transfer_member"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    transfer_id: Mapped[int] = mapped_column(ForeignKey("group_transfers.id", ondelete="CASCADE"), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    employee_no: Mapped[str] = mapped_column(String(50))
    employee_name: Mapped[str] = mapped_column(String(100))


class CircleTransferRequest(Base):
    __tablename__ = "circle_transfer_requests"
    __table_args__ = (Index("ix_circle_transfer_status_scope", "status", "source_attraction_id", "target_attraction_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    employee_no: Mapped[str] = mapped_column(String(50), index=True)
    employee_name: Mapped[str] = mapped_column(String(100), index=True)
    source_attraction_id: Mapped[int] = mapped_column(ForeignKey("attractions.id"), index=True)
    source_attraction_name: Mapped[str] = mapped_column(String(100))
    target_attraction_id: Mapped[int] = mapped_column(ForeignKey("attractions.id"), index=True)
    target_attraction_name: Mapped[str] = mapped_column(String(100))
    source_group_id: Mapped[int | None] = mapped_column(ForeignKey("work_groups.id"), nullable=True)
    source_leader_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    target_group_id: Mapped[int | None] = mapped_column(ForeignKey("work_groups.id"), nullable=True)
    target_leader_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    requested_by: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    requested_by_name: Mapped[str] = mapped_column(String(100))
    requested_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    reviewed_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    migrated_record_counts_json: Mapped[str | None] = mapped_column(Text, nullable=True)


class ScoringPolicy(Base):
    __tablename__ = "scoring_policies"
    __table_args__ = (UniqueConstraint("kind", "scope", "code", "effective_date", name="uq_scoring_policy_version"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    kind: Mapped[str] = mapped_column(String(20), index=True)
    scope: Mapped[str] = mapped_column(String(20))
    code: Mapped[str] = mapped_column(String(40))
    effective_date: Mapped[str] = mapped_column(String(10), index=True)
    policy_json: Mapped[str] = mapped_column(Text)
    version: Mapped[int] = mapped_column(Integer, default=1)


class RecognitionType(Base):
    __tablename__ = "recognition_types"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(30), unique=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class RecognitionScoreRule(Base):
    __tablename__ = "recognition_score_rules"
    __table_args__ = (UniqueConstraint("role_id", "effective_date", name="uq_recognition_score_rule"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    role_id: Mapped[int] = mapped_column(ForeignKey("roles.id"), index=True)
    score: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    effective_date: Mapped[str] = mapped_column(String(10), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class RecognitionRecord(Base):
    __tablename__ = "recognition_records"
    __table_args__ = (
        # Used when a confirmation must atomically calculate the remaining
        # per-employee/month/type recognition allowance.
        Index(
            "ix_recognition_monthly_cap_lookup",
            "employee_id",
            "recognition_month",
            "recognition_type_id",
            "status",
            "reviewed_at",
            "id",
        ),
        Index("ix_recognition_month_close_scope", "home_attraction_id", "recognition_month", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    employee_no: Mapped[str] = mapped_column(String(50), index=True)
    employee_name: Mapped[str] = mapped_column(String(100), index=True)
    employee_role_snapshot: Mapped[str] = mapped_column(String(30))
    employee_role_code_snapshot: Mapped[str | None] = mapped_column(String(30), nullable=True)
    home_attraction_id: Mapped[int | None] = mapped_column(ForeignKey("attractions.id"), nullable=True, index=True)
    home_attraction_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    occurred_attraction_id: Mapped[int] = mapped_column(ForeignKey("attractions.id"), index=True)
    recognition_date: Mapped[str] = mapped_column(String(10), index=True)
    recognition_month: Mapped[str] = mapped_column(String(7), index=True)
    recognition_type_id: Mapped[int] = mapped_column(ForeignKey("recognition_types.id"), index=True)
    recognition_type_name: Mapped[str] = mapped_column(String(30))
    content: Mapped[str] = mapped_column(String(20))
    recognizer_employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    recognizer_name: Mapped[str] = mapped_column(String(100))
    recognizer_role_snapshot: Mapped[str] = mapped_column(String(30))
    recognizer_role_code_snapshot: Mapped[str | None] = mapped_column(String(30), nullable=True)
    operator_employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    operator_name: Mapped[str] = mapped_column(String(100))
    operator_role_snapshot: Mapped[str | None] = mapped_column(String(30), nullable=True)
    operator_role_code_snapshot: Mapped[str | None] = mapped_column(String(30), nullable=True)
    # *_role_code_snapshot keeps the role actually used (a duty when acting);
    # these keep the base identity and the target's duty on recognition_date.
    operator_base_role_code_snapshot: Mapped[str | None] = mapped_column(String(30), nullable=True)
    recognizer_base_role_code_snapshot: Mapped[str | None] = mapped_column(String(30), nullable=True)
    employee_acting_duty_code: Mapped[str | None] = mapped_column(String(30), nullable=True, index=True)
    source: Mapped[str] = mapped_column(String(20), index=True)
    # fraction is the original score frozen at registration.  credited_fraction
    # is the score actually included in monthly performance after any cap.
    fraction: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    scoring_policy_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    credited_fraction: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"))
    monthly_cap_rule_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    monthly_cap_status: Mapped[str] = mapped_column(String(30), default="not_applicable", index=True)
    monthly_cap_limit: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    monthly_cap_confirmed_before: Mapped[Decimal | None] = mapped_column(Numeric(10, 2), nullable=True)
    monthly_cap_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    monthly_cap_evaluated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # POC is an independent special-contribution recognition.  It keeps a
    # separate period and explanation instead of overloading the 20-char
    # ordinary-recognition content field.
    poc_period_type: Mapped[str | None] = mapped_column(String(20), nullable=True)
    poc_period_key: Mapped[str | None] = mapped_column(String(20), nullable=True)
    poc_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    same_day_duplicate_group: Mapped[str | None] = mapped_column(String(160), nullable=True, index=True)
    same_day_duplicate_sequence: Mapped[int | None] = mapped_column(Integer, nullable=True)
    assigned_reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True, index=True)
    reviewed_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    reviewed_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    review_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    voided_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    voided_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    voided_by_role_code: Mapped[str | None] = mapped_column(String(30), nullable=True)
    voided_by_role_name: Mapped[str | None] = mapped_column(String(30), nullable=True)
    void_permission_scope_snapshot: Mapped[str | None] = mapped_column(String(255), nullable=True)
    voided_from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    void_reason: Mapped[str | None] = mapped_column(Text, nullable=True)

    employee = relationship("Employee", foreign_keys=[employee_id])
    attachments = relationship("RecognitionAttachment", cascade="all, delete-orphan", passive_deletes=True)


class RecognitionInboxItem(Base):
    __tablename__ = "recognition_inbox_items"

    recognition_id: Mapped[int] = mapped_column(
        ForeignKey("recognition_records.id", ondelete="CASCADE"), primary_key=True
    )
    read_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class RecognitionReissue(Base):
    __tablename__ = "recognition_reissues"

    original_id: Mapped[int] = mapped_column(
        ForeignKey("recognition_records.id", ondelete="CASCADE"), primary_key=True
    )
    replacement_id: Mapped[int] = mapped_column(
        ForeignKey("recognition_records.id", ondelete="CASCADE"), unique=True
    )


class RecognitionAttachment(Base):
    __tablename__ = "recognition_attachments"
    __table_args__ = (
        UniqueConstraint("recognition_id", "attachment_type", name="uq_recognition_attachment_type"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recognition_id: Mapped[int] = mapped_column(ForeignKey("recognition_records.id", ondelete="CASCADE"), index=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("stored_files.id"), index=True)
    attachment_type: Mapped[str] = mapped_column(String(30), default="evidence")
    sort_order: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)

    file = relationship("StoredFile")


class RecognitionMonthlyQuota(Base):
    __tablename__ = "recognition_monthly_quotas"
    __table_args__ = (
        UniqueConstraint("employee_id", "quota_code", "quota_month", name="uq_recognition_monthly_quota"),
        UniqueConstraint("recognition_id", name="uq_recognition_monthly_quota_record"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    quota_code: Mapped[str] = mapped_column(String(30), index=True)
    quota_month: Mapped[str] = mapped_column(String(7), index=True)
    recognition_id: Mapped[int] = mapped_column(ForeignKey("recognition_records.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class RecognitionReview(Base):
    __tablename__ = "recognition_reviews"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    recognition_id: Mapped[int] = mapped_column(ForeignKey("recognition_records.id", ondelete="CASCADE"), index=True)
    action: Mapped[str] = mapped_column(String(20))
    before_status: Mapped[str] = mapped_column(String(20))
    after_status: Mapped[str] = mapped_column(String(20))
    reviewer_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    reviewer_name: Mapped[str] = mapped_column(String(100))
    reviewer_role_code: Mapped[str | None] = mapped_column(String(30), nullable=True)
    reviewer_base_role_code: Mapped[str | None] = mapped_column(String(30), nullable=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class StoredFile(Base):
    __tablename__ = "stored_files"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    storage_key: Mapped[str] = mapped_column(String(255), unique=True)
    original_filename: Mapped[str] = mapped_column(String(255))
    extension: Mapped[str] = mapped_column(String(20))
    mime_type: Mapped[str | None] = mapped_column(String(100), nullable=True)
    file_size: Mapped[int] = mapped_column(Integer)
    sha256: Mapped[str] = mapped_column(String(64), index=True)
    uploaded_by: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    status: Mapped[str] = mapped_column(String(20), default="active")
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class AnnouncementMedia(Base):
    """Private, unpublished artwork prepared for the future announcement module."""

    __tablename__ = "announcement_media"
    __table_args__ = (UniqueConstraint("owner_id", "request_key", name="uq_announcement_media_request"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    owner_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    file_id: Mapped[int] = mapped_column(ForeignKey("stored_files.id"), unique=True)
    title: Mapped[str] = mapped_column(String(120))
    alt_text: Mapped[str] = mapped_column(String(500), default="")
    source: Mapped[str] = mapped_column(String(30))
    request_key: Mapped[str] = mapped_column(String(96))
    payload_digest: Mapped[str] = mapped_column(String(64))
    width: Mapped[int] = mapped_column(Integer)
    height: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)


class AttendanceRule(Base):
    __tablename__ = "attendance_rules"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    base_score: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("10.00"))
    perfect_bonus: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("2.00"))
    sick_day_deduction: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.45"))
    zero_threshold: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.10"))
    effective_date: Mapped[str] = mapped_column(String(10), index=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class MonthClosure(Base):
    """Current close state for a score month and optional employee circle.

    The audit log retains every close/reopen transition; this table is the
    fast authoritative gate used by all write endpoints.
    """

    __tablename__ = "month_closures"
    __table_args__ = (
        UniqueConstraint("closure_month", "attraction_id", name="uq_month_closure_scope"),
        Index(
            "uq_month_closure_global",
            "closure_month",
            unique=True,
            sqlite_where=text("attraction_id IS NULL"),
        ),
        Index("ix_month_closure_lookup", "closure_month", "attraction_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    closure_month: Mapped[str] = mapped_column(String(7), index=True)
    attraction_id: Mapped[int | None] = mapped_column(ForeignKey("attractions.id"), nullable=True, index=True)
    status: Mapped[str] = mapped_column(String(20), default="open", index=True)
    closed_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    closed_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    close_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    uses_archive_statistics: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    reopened_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    reopened_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    reopened_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    reopen_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, onupdate=datetime.now)

    attraction = relationship("Attraction")


class GovernanceCase(Base):
    """Month-close correction record written when a closed month is reopened.

    Online appeals were retired (an offline channel handles them) and their
    rows removed; the table keeps the reopen ledger for the database record.
    """

    __tablename__ = "governance_cases"
    __table_args__ = (
        Index("ix_governance_case_status_scope", "case_type", "status", "attraction_id", "submitted_at"),
        Index("ix_governance_case_subject", "record_type", "record_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    case_type: Mapped[str] = mapped_column(String(30), index=True)
    record_type: Mapped[str | None] = mapped_column(String(30), nullable=True, index=True)
    record_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    attraction_id: Mapped[int | None] = mapped_column(ForeignKey("attractions.id"), nullable=True, index=True)
    score_month: Mapped[str | None] = mapped_column(String(7), nullable=True, index=True)
    subject_employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True, index=True)
    submitted_by: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    submitted_by_name: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="open", index=True)
    decision: Mapped[str | None] = mapped_column(String(30), nullable=True)
    resolution: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    resolved_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    due_at: Mapped[datetime] = mapped_column(DateTime, index=True)

    attraction = relationship("Attraction")


class HRMonthlyReportArchive(Base):
    """Immutable data revision for a calendar month and one report scope."""

    __tablename__ = "hr_monthly_report_archives"
    __table_args__ = (UniqueConstraint("month", "scope_key", "version", name="uq_hr_monthly_report_revision"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    month: Mapped[str] = mapped_column(String(7))
    scope_key: Mapped[str] = mapped_column(String(20))
    version: Mapped[int] = mapped_column(Integer)
    payload: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(String(120), default="")
    archived_by: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    archived_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class EmployeeMonthOrganizationSnapshot(Base):
    """The first approved close locks the organization context for that month."""

    __tablename__ = "employee_month_organization_snapshots"
    __table_args__ = (
        UniqueConstraint("employee_id", "score_month", name="uq_employee_month_organization_snapshot"),
        Index("ix_employee_month_organization_scope", "score_month", "attraction_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    score_month: Mapped[str] = mapped_column(String(7), index=True)
    attraction_id: Mapped[int | None] = mapped_column(ForeignKey("attractions.id"), nullable=True, index=True)
    attraction_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("work_groups.id"), nullable=True)
    group_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    leader_employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    leader_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    base_role_code: Mapped[str | None] = mapped_column(String(30), nullable=True)
    scoring_category: Mapped[str | None] = mapped_column(String(20), nullable=True)
    acting_duty_code: Mapped[str | None] = mapped_column(String(30), nullable=True)
    acting_days: Mapped[int | None] = mapped_column(Integer, nullable=True)
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class MonthRankGeneration(Base):
    """One sealed ranking generation per close scope; replaced on reclose."""

    __tablename__ = "month_rank_generations"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    closure_id: Mapped[int] = mapped_column(ForeignKey("month_closures.id"), unique=True)
    closed_at: Mapped[datetime] = mapped_column(DateTime)
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class EmployeeMonthRankSnapshot(Base):
    """Private score and comparison inputs; the dashboard exposes only a band."""

    __tablename__ = "employee_month_rank_snapshots"
    __table_args__ = (
        UniqueConstraint("generation_id", "employee_id", name="uq_month_rank_employee"),
        Index("ix_month_rank_self", "employee_id", "score_month"),
    )
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    generation_id: Mapped[int] = mapped_column(ForeignKey("month_rank_generations.id"), index=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id", ondelete="CASCADE"), index=True)
    score_month: Mapped[str] = mapped_column(String(7))
    attraction_id: Mapped[int] = mapped_column(ForeignKey("attractions.id"))
    attraction_name: Mapped[str] = mapped_column(String(100))
    base_role_code: Mapped[str] = mapped_column(String(30))
    population: Mapped[str] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20))
    tier: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cohort_size: Mapped[int] = mapped_column(Integer, default=0)
    lower_count: Mapped[int] = mapped_column(Integer, default=0)
    equal_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    rule_version: Mapped[str] = mapped_column(String(40), default="strict-lower-v1", server_default="strict-lower-v1")
    recognition_score: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    attendance_score: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    deduction_score: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    total_score: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    category_scores_json: Mapped[str] = mapped_column(Text, default="{}")
    comment_text: Mapped[str] = mapped_column(Text, default="", server_default="")
    comparison_scope_json: Mapped[str] = mapped_column(Text, default="", server_default="")


class SickLeaveRecord(Base):
    __tablename__ = "sick_leave_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    employee_no_snapshot: Mapped[str | None] = mapped_column(String(50), nullable=True, index=True)
    employee_name_snapshot: Mapped[str | None] = mapped_column(String(100), nullable=True, index=True)
    employee_role_snapshot: Mapped[str | None] = mapped_column(String(30), nullable=True)
    attraction_id_snapshot: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    attendance_month: Mapped[str] = mapped_column(String(7), index=True)
    leave_start_date: Mapped[str] = mapped_column(String(10))
    leave_end_date: Mapped[str] = mapped_column(String(10))
    leave_days: Mapped[Decimal] = mapped_column(Numeric(6, 1))
    charged_days: Mapped[Decimal] = mapped_column(Numeric(6, 1))
    proof_file_id: Mapped[int | None] = mapped_column(ForeignKey("stored_files.id"), nullable=True)
    leave_type: Mapped[str] = mapped_column(String(30), default="病假", index=True)
    import_source: Mapped[str] = mapped_column(String(30), default="manual", index=True)
    is_violation: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    violation_deduction_id: Mapped[int | None] = mapped_column(ForeignKey("deduction_records.id"), nullable=True, unique=True, index=True)
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    submitted_by: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    submitted_by_name: Mapped[str] = mapped_column(String(100))
    submitted_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    voided_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    voided_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    voided_by_role_code: Mapped[str | None] = mapped_column(String(30), nullable=True)
    voided_by_role_name: Mapped[str | None] = mapped_column(String(30), nullable=True)
    void_permission_scope_snapshot: Mapped[str | None] = mapped_column(String(255), nullable=True)
    voided_from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    void_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class AttendanceMonthlyScore(Base):
    __tablename__ = "attendance_monthly_scores"
    __table_args__ = (UniqueConstraint("employee_id", "attendance_month", name="uq_attendance_employee_month"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    attendance_month: Mapped[str] = mapped_column(String(7), index=True)
    month_end_role_id: Mapped[int | None] = mapped_column(ForeignKey("roles.id"), nullable=True)
    eligible: Mapped[bool] = mapped_column(Boolean, default=False)
    actual_sick_days: Mapped[Decimal] = mapped_column(Numeric(8, 1), default=Decimal("0.0"))
    charged_sick_days: Mapped[Decimal] = mapped_column(Numeric(8, 1), default=Decimal("0.0"))
    base_score: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"))
    perfect_bonus: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"))
    sick_deduction: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"))
    final_score: Mapped[Decimal] = mapped_column(Numeric(10, 2), default=Decimal("0.00"))
    rule_id: Mapped[int | None] = mapped_column(ForeignKey("attendance_rules.id"), nullable=True)
    calculation_version: Mapped[int] = mapped_column(Integer, default=1)
    calculated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class DeductionType(Base):
    __tablename__ = "deduction_types"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(30), unique=True)
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class DeductionLevel(Base):
    __tablename__ = "deduction_levels"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(30), unique=True)
    name: Mapped[str] = mapped_column(String(30), unique=True)
    points: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    active: Mapped[bool] = mapped_column(Boolean, default=True)


class DeductionRecord(Base):
    __tablename__ = "deduction_records"
    __table_args__ = (
        Index("ix_deduction_repeat_lookup", "employee_id", "deduction_type_id", "status", "occurred_on"),
        Index("ix_deduction_month_close_scope", "attraction_id_snapshot", "deduction_month", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    employee_no: Mapped[str] = mapped_column(String(50), index=True)
    employee_name: Mapped[str] = mapped_column(String(100), index=True)
    employee_role_snapshot: Mapped[str] = mapped_column(String(30))
    employee_type_snapshot: Mapped[str | None] = mapped_column(String(80), nullable=True)
    employee_group_id_snapshot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    attraction_id_snapshot: Mapped[int | None] = mapped_column(Integer, nullable=True)
    deduction_type_id: Mapped[int] = mapped_column(ForeignKey("deduction_types.id"))
    deduction_type_name: Mapped[str] = mapped_column(String(30))
    deduction_level_id: Mapped[int] = mapped_column(ForeignKey("deduction_levels.id"))
    deduction_level_name: Mapped[str] = mapped_column(String(30))
    points: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    scoring_policy_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    occurred_on: Mapped[str] = mapped_column(String(10), index=True)
    # occurred_on is the scoring date. Legacy records without a separate
    # incident date used the same date for the event and scoring.
    incident_on: Mapped[str | None] = mapped_column(String(10), nullable=True)
    deduction_month: Mapped[str] = mapped_column(String(7), index=True)
    description: Mapped[str] = mapped_column(Text)
    document_file_id: Mapped[int] = mapped_column(ForeignKey("stored_files.id"))
    submitter_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    submitter_name: Mapped[str] = mapped_column(String(100))
    submitter_role_snapshot: Mapped[str] = mapped_column(String(30))
    submitter_role_code_snapshot: Mapped[str | None] = mapped_column(String(30), nullable=True)
    submitter_base_role_code_snapshot: Mapped[str | None] = mapped_column(String(30), nullable=True)
    employee_acting_duty_code: Mapped[str | None] = mapped_column(String(30), nullable=True)
    permission_scope_snapshot: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20), default="active", index=True)
    # A photo submission is persisted immediately, but only becomes active
    # after its official PDF material is generated by the durable worker.
    material_status: Mapped[str] = mapped_column(String(30), default="ready", index=True)
    material_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    material_source_type: Mapped[str] = mapped_column(String(20), default="pdf")
    material_job_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    material_uploaded_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    material_uploaded_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    material_uploaded_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    material_revision: Mapped[int] = mapped_column(Integer, default=1)
    legacy_upgrade_excluded: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    legacy_upgrade_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    voided_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    voided_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    voided_by_role_code: Mapped[str | None] = mapped_column(String(30), nullable=True)
    voided_by_role_name: Mapped[str | None] = mapped_column(String(30), nullable=True)
    void_permission_scope_snapshot: Mapped[str | None] = mapped_column(String(255), nullable=True)
    voided_from_status: Mapped[str | None] = mapped_column(String(20), nullable=True)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    void_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    upgrade_request_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    upgrade_role: Mapped[str | None] = mapped_column(String(30), nullable=True, index=True)
    upgrade_state: Mapped[str | None] = mapped_column(String(30), nullable=True, index=True)

    @hybrid_property
    def incident_date(self) -> str:
        return self.incident_on or self.occurred_on

    @incident_date.inplace.expression
    @classmethod
    def _incident_date_expression(cls):
        return func.coalesce(cls.incident_on, cls.occurred_on)


class DeductionOriginalUpgrade(Base):
    """One decision against the original deduction ID, with a before/after snapshot."""

    __tablename__ = "deduction_original_upgrades"

    record_id: Mapped[int] = mapped_column(ForeignKey("deduction_records.id", ondelete="CASCADE"), primary_key=True)
    original_month: Mapped[str] = mapped_column(String(7), index=True)
    original_level_id: Mapped[int] = mapped_column(ForeignKey("deduction_levels.id"))
    original_level_name: Mapped[str] = mapped_column(String(30))
    original_points: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    result_level_name: Mapped[str] = mapped_column(String(30))
    result_points: Mapped[Decimal] = mapped_column(Numeric(10, 2))
    decided_by: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    decided_by_name: Mapped[str] = mapped_column(String(100))
    decided_at: Mapped[datetime] = mapped_column(DateTime)
    mod_name: Mapped[str] = mapped_column(String(100))
    mod_confirmed_on: Mapped[str] = mapped_column(String(10))
    reason: Mapped[str] = mapped_column(Text)


class DeductionMaterialJob(Base):
    """Durable image-to-PDF conversion job for a deduction record.

    Source images are private temporary files.  The public deduction document
    remains one generated PDF, so existing review, preview and export paths do
    not expose raw mobile photos.
    """

    __tablename__ = "deduction_material_jobs"
    __table_args__ = (
        Index("ix_deduction_material_job_status_created", "status", "created_at"),
        Index("ix_deduction_material_job_deduction", "deduction_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    deduction_id: Mapped[int] = mapped_column(ForeignKey("deduction_records.id", ondelete="CASCADE"), index=True)
    output_file_id: Mapped[int] = mapped_column(ForeignKey("stored_files.id"), index=True)
    source_file_ids_json: Mapped[str] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(String(30), default="deduction")
    reviewer_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    first_deduction_id: Mapped[int | None] = mapped_column(ForeignKey("deduction_records.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(30), default="queued", index=True)
    error_code: Mapped[str | None] = mapped_column(String(50), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    claim_generation: Mapped[int] = mapped_column(Integer, default=0)
    claim_token: Mapped[str | None] = mapped_column(String(64), nullable=True)
    source_cleanup_status: Mapped[str] = mapped_column(String(20), default="idle")
    source_cleanup_attempts: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class DeductionUpgradeRequest(Base):
    __tablename__ = "deduction_upgrade_requests"
    __table_args__ = (
        Index("ix_deduction_upgrade_assignee_status", "reviewer_id", "status", "created_at"),
        Index("uq_deduction_upgrade_occupied_first", "first_deduction_id", unique=True,
              sqlite_where=text("status NOT IN ('rejected', 'reclassified')")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    deduction_type_id: Mapped[int] = mapped_column(ForeignKey("deduction_types.id"), index=True)
    first_deduction_id: Mapped[int] = mapped_column(ForeignKey("deduction_records.id"), index=True)
    second_deduction_id: Mapped[int] = mapped_column(ForeignKey("deduction_records.id"), unique=True, index=True)
    reviewer_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    reviewer_name: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(30), default="pending", index=True)
    result_level_id: Mapped[int | None] = mapped_column(ForeignKey("deduction_levels.id"), nullable=True)
    result_deduction_id: Mapped[int | None] = mapped_column(ForeignKey("deduction_records.id"), nullable=True, unique=True)
    handling_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    issued_confirmed: Mapped[bool] = mapped_column(Boolean, default=False)
    submitted_by: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    submitted_by_name: Mapped[str] = mapped_column(String(100))
    resolved_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    resolved_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)


class DeductionWarningEscalation(Base):
    """Confirmation that an approved warning was escalated using a prior warning."""

    __tablename__ = "deduction_warning_escalations"

    work_id: Mapped[int] = mapped_column(ForeignKey("deduction_upgrade_requests.id"), primary_key=True)
    prior_record_id: Mapped[int] = mapped_column(ForeignKey("deduction_records.id"), unique=True)
    operator_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    operator_name: Mapped[str] = mapped_column(String(100))
    confirmed_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    reason: Mapped[str] = mapped_column(Text)


class DeductionWarningWithdrawal(Base):
    __tablename__ = "deduction_warning_withdrawals"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    work_id: Mapped[int] = mapped_column(ForeignKey("deduction_upgrade_requests.id"), index=True)
    prior_record_id: Mapped[int] = mapped_column(ForeignKey("deduction_records.id"), index=True)
    escalation_reason: Mapped[str] = mapped_column(Text)
    operator_id: Mapped[int] = mapped_column(ForeignKey("employees.id"))
    operator_name: Mapped[str] = mapped_column(String(100))
    withdrawn_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    reason: Mapped[str] = mapped_column(Text)


class DeductionUpgradeNoticeDismissal(Base):
    __tablename__ = "deduction_upgrade_notice_dismissals"

    request_id: Mapped[int] = mapped_column(ForeignKey("deduction_upgrade_requests.id", ondelete="CASCADE"), primary_key=True)
    dismissed_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class DeductionUpgradeTransfer(Base):
    __tablename__ = "deduction_upgrade_transfers"
    __table_args__ = (Index("ix_deduction_upgrade_transfer_request", "request_id", "created_at"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    request_id: Mapped[int] = mapped_column(ForeignKey("deduction_upgrade_requests.id", ondelete="CASCADE"), index=True)
    from_reviewer_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    from_reviewer_name: Mapped[str] = mapped_column(String(100))
    to_reviewer_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    to_reviewer_name: Mapped[str] = mapped_column(String(100))
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)


class DeductionFollowUp(Base):
    __tablename__ = "deduction_follow_ups"
    __table_args__ = (
        UniqueConstraint(
            "supervisor_id",
            "employee_id",
            "deduction_type_id",
            "occurred_on",
            name="uq_deduction_follow_up_event",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    supervisor_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    supervisor_name: Mapped[str] = mapped_column(String(100))
    employee_id: Mapped[int] = mapped_column(ForeignKey("employees.id"), index=True)
    employee_no: Mapped[str] = mapped_column(String(50), index=True)
    employee_name: Mapped[str] = mapped_column(String(100), index=True)
    deduction_type_id: Mapped[int] = mapped_column(ForeignKey("deduction_types.id"), index=True)
    deduction_type_name: Mapped[str] = mapped_column(String(30))
    occurred_on: Mapped[str] = mapped_column(String(10), index=True)
    previous_record_ids: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending", index=True)
    issued_deduction_id: Mapped[int | None] = mapped_column(ForeignKey("deduction_records.id"), nullable=True)
    issued_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    issued_by_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    issued_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)


class AuditLog(Base):
    __tablename__ = "audit_logs"
    __table_args__ = (
        Index("ix_audit_operator_action_recent", "operator_id", "action", text("created_at DESC"), text("id DESC")),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    operator_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    operator_name: Mapped[str | None] = mapped_column(String(100), nullable=True)
    action: Mapped[str] = mapped_column(String(100), index=True)
    entity_type: Mapped[str] = mapped_column(String(50), index=True)
    entity_id: Mapped[str | None] = mapped_column(String(50), nullable=True)
    before_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    after_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    ip_address: Mapped[str | None] = mapped_column(String(100), nullable=True)
    # Employee circle the audited object belongs to; NULL means global-only.
    attraction_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now, index=True)


class SystemAlert(Base):
    __tablename__ = "system_alerts"
    __table_args__ = (UniqueConstraint("alert_type", "dedupe_key", name="uq_system_alert"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    alert_type: Mapped[str] = mapped_column(String(50), index=True)
    dedupe_key: Mapped[str] = mapped_column(String(100))
    employee_id: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    group_id: Mapped[int | None] = mapped_column(ForeignKey("work_groups.id"), nullable=True)
    due_date: Mapped[str | None] = mapped_column(String(10), nullable=True)
    message: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="open", index=True)
    handled_by: Mapped[int | None] = mapped_column(ForeignKey("employees.id"), nullable=True)
    handled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)


class SystemJobRun(Base):
    __tablename__ = "system_job_runs"
    __table_args__ = (UniqueConstraint("job_type", "idempotency_key", name="uq_system_job_run"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    job_type: Mapped[str] = mapped_column(String(50), index=True)
    business_date: Mapped[str] = mapped_column(String(10))
    idempotency_key: Mapped[str] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20))
    result: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.now)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
