"""Compare batched reads with the original per-key readers in an isolated database."""
from contextlib import contextmanager

from sqlalchemy import event

from test_scoring_config import client, login, reset_policy
from app.database.connection import SessionLocal
from app.month_closure import month_close_work_queries
from app.services import scoring_policies as policies
from app.services.identity import recognition_score_for_role
from app.v2_models import (Attraction, DeductionFollowUp, DeductionLevel, DeductionType,
                           Employee, Role, ScoringPolicy)


@contextmanager
def queries(db):
    engine = db.get_bind()
    calls = []

    def capture(conn, cursor, sql, params, context, many):
        calls.append((sql, len(params)))

    event.listen(engine, "before_cursor_execute", capture)
    try:
        yield calls
    finally:
        event.remove(engine, "before_cursor_execute", capture)


def test_config_matches_point_reads_at_date_boundaries(client):
    login(client, "HR01")
    with SessionLocal() as db:
        level = db.query(DeductionLevel).filter_by(active=True).first()
        deduction = db.query(DeductionType).filter_by(active=True).first()
        for kind, scope, code in [
            ("recognition", "supervisor", "MSP"), ("role", "frontline", "GSM"),
            ("deduction", "all", deduction.code), ("level", "all", level.code),
        ]:
            for day, score in [("2025-12-31", 1), ("2026-01-01", 0), ("2026-03-01", 3)]:
                db.add(ScoringPolicy(kind=kind, scope=scope, code=code, effective_date=day,
                                     policy_json=policies.dump({"score": score})))
        db.commit()
        roles = {r.code: r.id for r in db.query(Role)}
        levels = {r.code: r for r in db.query(DeductionLevel)}
        for day in ("2001-01-01", "2025-12-31", "2026-01-01", "2026-02-28", "2026-03-01"):
            with queries(db) as calls:
                response = client.get("/api/hr/scoring-config", params={"on_date": day})
            assert response.status_code == 200
            assert 0 < len(calls) <= 35
            result = response.json()
            assert result["revision"] == policies.revision(db)
            assert result["date"] == day and result["can_edit"]
            for scope, recipient in [("frontline", "CM"), ("supervisor", "SUPERVISOR")]:
                for row in result["roles"][scope]:
                    original = recognition_score_for_role(db, roles[row["code"]], day, recipient)
                    assert row["score"] == float(original)
                for row in result["recognition"][scope]:
                    expected = policies.category(db, "recognition", scope, row["code"], day)
                    assert expected.items() <= row.items()
            for row in result["deduction"]:
                expected = policies.category(db, "deduction", "all", row["code"], day)
                assert all(row[key] == value for key, value in expected.items())
            for row in result["levels"]:
                assert row["score"] == float(policies.level_score(db, levels[row["code"]], day))


def test_follow_up_scope_uses_current_membership_without_id_list(client):
    with SessionLocal() as db:
        a, b, empty = [Attraction(name=f"隔离测试圈{i}") for i in range(3)]
        db.add_all([a, b, empty])
        db.flush()
        people = [Employee(name="测试", employee_no=f"scoped-{i}", is_active=False,
                           attraction_id=a.id) for i in range(250)]
        people[1].attraction_id = b.id
        people[2].attraction_id = None
        db.add_all(people)
        db.flush()
        kind = db.query(DeductionType).first()
        for i, person in enumerate(people[:5]):
            db.add(DeductionFollowUp(
                supervisor_id=people[-1].id, supervisor_name="主管", employee_id=person.id,
                employee_no=person.employee_no, employee_name=person.name,
                deduction_type_id=kind.id, deduction_type_name=kind.name, previous_record_ids="[]",
                occurred_on="2026-10-31" if i == 3 else "2026-11-01",
                status="issued" if i == 4 else "pending"))
        db.flush()

        def pending(circle):
            with queries(db) as calls:
                query = month_close_work_queries(db, "2026-11", circle)["deduction_follow_up"]
                assert not calls
                rows = query.all()
            assert len(calls) == 1 and calls[0][1] <= 3
            return {row.employee_no for row in rows}

        assert pending(None) == {"scoped-0", "scoped-1", "scoped-2"}
        assert pending(a.id) == {"scoped-0"}
        assert pending(b.id) == {"scoped-1"}
        assert pending(empty.id) == set()
        people[0].attraction_id = b.id
        db.flush()
        assert pending(a.id) == set()
        assert pending(b.id) == {"scoped-0", "scoped-1"}
