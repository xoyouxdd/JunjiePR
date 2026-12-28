"""Single-process writer priority. Test only transient in-memory rows."""
import pytest
from sqlalchemy import Column, Integer, create_engine
from sqlalchemy.orm import Session, declarative_base

from app.activity_priority import clock_write_pending, rotation_action_pending
from app.rotation import service
from app.services.background_admission import _lane


Base = declarative_base()


class Tick(Base):
    __tablename__ = "clock_changes"
    id = Column(Integer, primary_key=True)
    minute = Column(Integer)


def test_only_closing_requests_share_serial_admission():
    path = "/api/month-closes/2026-11"
    assert _lane(path + "/close", "POST") == "close"
    assert _lane(path + "/reopen", "POST") == _lane(path, "GET") == "ordinary"
    assert _lane("/api/rotation-board/me/act", "POST") is None


@pytest.mark.parametrize("rollback", [False, True])
def test_tick_escalates_only_while_writing_and_releases_on_error(rollback):
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Tick(id=1, minute=419))
        db.commit()
        db.info[service._TRANSACTION_KEY] = {"changed": False}
        with service._prioritize_tick_writes(db):
            row = db.get(Tick, 1)
            db.flush()
            assert not clock_write_pending() and not rotation_action_pending()
        try:
            with service._prioritize_tick_writes(db):
                row.minute = 420
                db.flush()
                assert clock_write_pending() and not rotation_action_pending()
                db.add(Tick(id=2, minute=420))
                db.flush()
                assert rotation_action_pending()
                if rollback:
                    db.rollback()
                    raise InterruptedError
                db.commit()
        except InterruptedError:
            assert rollback
        assert not clock_write_pending() and not rotation_action_pending()
        assert db.get(Tick, 1).minute == (419 if rollback else 420)
        assert db.query(Tick).count() == (1 if rollback else 2)
        db.get(Tick, 1).minute = 421
        db.flush()
        assert not clock_write_pending() and not rotation_action_pending()
    engine.dispose()
