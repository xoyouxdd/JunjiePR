"""Lookup data for an authorized, already paginated announcement list."""
from collections import defaultdict
from functools import cached_property

from app import announcement_responsibilities as responsibilities
from app import announcements as domain
from app.services.organization import direct_member_ids
from app.v2_models import (
    Announcement, AnnouncementDelivery, AnnouncementFavorite, AnnouncementProject,
    AnnouncementResponsibility, AnnouncementTrainer, AnnouncementTrainingConfig,
    AnnouncementTrainingReceipt, AnnouncementVersion, Employee, StoredFile,
)


class AnnouncementPage:
    """Never shared across requests, users, transactions or pages."""

    def __init__(self, db, user, pairs):
        self.db, self.user = db, user
        ids = [a.id for a, _ in pairs]
        versions = [v.id for _, v in pairs]
        self.versions = versions
        self.circles = domain.live_circles(db)
        self.receipts = {d.version_id: d for d in db.query(AnnouncementDelivery).filter(
            AnnouncementDelivery.version_id.in_(versions), AnnouncementDelivery.employee_id == user.id)}
        self.favorites = {r.announcement_id for r in db.query(AnnouncementFavorite.announcement_id).filter(
            AnnouncementFavorite.employee_id == user.id, AnnouncementFavorite.announcement_id.in_(ids))}
        self.configs = {r.version_id: r for r in db.query(AnnouncementTrainingConfig).filter(
            AnnouncementTrainingConfig.version_id.in_(versions))}
        self.trainers = defaultdict(list)
        self.eligible_trainers = {}
        if self.configs:
            for t in db.query(AnnouncementTrainer).filter(
                    AnnouncementTrainer.active.is_(True), AnnouncementTrainer.version_id.in_(self.configs.keys())
            ).order_by(AnnouncementTrainer.id):
                self.trainers[t.version_id].append(t.employee_id)
        self.evidence = {r.delivery_id: r for r in db.query(AnnouncementTrainingReceipt).filter(
            AnnouncementTrainingReceipt.delivery_id.in_([d.id for d in self.receipts.values()]))} if self.receipts else {}
        projects = {v.project_id for _, v in pairs if v.project_id}
        self.projects = {r.id: r for r in db.query(AnnouncementProject).filter(
            AnnouncementProject.id.in_(projects))} if projects else {}
        files = {item['file_id'] for _, v in pairs for item in domain.unpack(v.attachments_json)}
        self.files = {r.id: r for r in db.query(StoredFile).filter(StoredFile.id.in_(files))} if files else {}

        # A historical receipt uses the responsibility of the *current* version.
        current = {a.id: v for a, v in pairs if a.current_version == v.number}
        self.scheduled = {}
        for v, number in db.query(AnnouncementVersion, Announcement.current_version).join(
            Announcement, Announcement.id == AnnouncementVersion.announcement_id
        ).filter(Announcement.id.in_(ids), (
            (AnnouncementVersion.number == Announcement.current_version) |
            (AnnouncementVersion.number == Announcement.current_version + 1))):
            if v.number == number:
                current[v.announcement_id] = v
            else:
                self.scheduled[v.announcement_id] = v
        keys = {key: responsibilities.scope_key(value) for key, value in current.items()}
        groups = {r.scope_key: r for r in db.query(AnnouncementResponsibility).filter(
            AnnouncementResponsibility.scope_key.in_(set(keys.values())))}
        self.groups = {key: groups.get(keys[key]) for key in ids}
        self.members = {a.id: responsibilities.members_for(a, self.groups[a.id]) for a, _ in pairs}
        employees = {a.publisher_id for a, _ in pairs}
        employees.update(key for members in self.members.values() for key in members)
        self.employees = {r.id: r for r in db.query(Employee).filter(Employee.id.in_(employees))}

    @cached_property
    def grant(self):
        return domain.grant_config(self.db, self.user.id)

    @cached_property
    def reports(self):
        return direct_member_ids(self.db, self.user.id, include_overseen=True)

    @cached_property
    def recipients(self):
        result = defaultdict(list)
        for r in self.db.query(AnnouncementDelivery.version_id, AnnouncementDelivery.employee_id,
                               AnnouncementDelivery.attraction_id).filter(
                AnnouncementDelivery.version_id.in_(self.versions)):
            result[r.version_id].append(r)
        return result
