"""Disposable English UI fixture. Uses only locally generated employee records."""
from datetime import date, datetime, timedelta
import json
import os
from pathlib import Path
import sys
import tempfile
import threading

import uvicorn


def run():
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    with tempfile.TemporaryDirectory(prefix="fz-language-", ignore_cleanup_errors=True) as data:
        os.environ.update(
            RECOGNITION_ENVIRONMENT="local",
            RECOGNITION_V2_DATA_DIR=data,
            RECOGNITION_BACKUP_HEALTH_STATUS_FILE="",
            RECOGNITION_ENABLE_TEST_ACCOUNTS="1",
            RECOGNITION_TEST_DEFAULT_PASSWORD="language-fixture",
            RECOGNITION_TEST_ADMIN_PASSWORD="language-fixture",
            FZ_RECAP_ENABLED="1",
        )
        from app.main import app
        from app import admin_policy
        from app.database.connection import SessionLocal, engine
        from app.database.reference_data import ROLE_DEFINITIONS
        from app.rotation.temporary import TemporaryMember
        from app.rotation.access import RotationAccount
        from app.v2_crypto import hash_password
        from app.v2_models import (
            AdminGrant, Attraction, Employee, EmployeeRoleAssignment,
            RecognitionRecord, RecognitionType, Role, UserAccount,
        )

        def seed_language_cases():
            today = date.today().isoformat()
            with SessionLocal() as db:
                circle = db.query(Attraction).filter_by(name="热力追踪").one()
                password = hash_password("language-fixture")
                for index, role in enumerate(["HR_CIRCLE", "HR_ADMIN", "ADMIN"]):
                    no = str(9974100 + index)
                    person = Employee(employee_no=no, name="合成" + role, is_active=True,
                                      attraction_id=circle.id, hired_on=today)
                    db.add(person)
                    db.flush()
                    db.add(EmployeeRoleAssignment(employee_id=person.id, starts_on=today,
                                                  role_id=db.query(Role.id).filter_by(code=role).scalar()))
                    db.add(UserAccount(employee_id=person.id, login_account=no, password_hash=password,
                                       enabled=True, must_change_password=False, credential_initialized=True))
                    if role == "ADMIN":
                        db.add(AdminGrant(employee_id=person.id, circles="null",
                                          features=json.dumps(list(admin_policy.MENUS))))
                db.add(TemporaryMember(employee_no="9974103", name="临时测试员", attraction_id=circle.id,
                                       password_hash=password, valid_until=datetime.now()+timedelta(days=1)))
                screen = db.query(RotationAccount).filter_by(kind="screen").first()
                if screen:
                    screen.login_account = "9974104"
                    screen.password_hash = password
                category = db.query(RecognitionType).first()
                sender = db.query(Employee).filter_by(employee_no="GSMTEST01").one()
                for employee_no, reviewer in [("CMTEST01", "TATEST01"), ("CMTEST02", "SUPTEST01")]:
                    person = db.query(Employee).filter_by(employee_no=employee_no).one()
                    owner = db.query(Employee).filter_by(employee_no=reviewer).one()
                    for status, body in [("pending", "保存"), ("confirmed", "提交"), ("rejected", "取消")]:
                        db.add(RecognitionRecord(
                            employee_id=person.id, employee_no=employee_no, employee_name=person.name,
                            employee_role_snapshot="CM", employee_role_code_snapshot="CM",
                            home_attraction_id=circle.id, home_attraction_name=circle.name,
                            occurred_attraction_id=circle.id, recognition_date=today, recognition_month=today[:7],
                            recognition_type_id=category.id, recognition_type_name=category.name,
                            content=body, recognizer_employee_id=sender.id, recognizer_name=sender.name,
                            recognizer_role_snapshot="GSM", recognizer_role_code_snapshot="GSM",
                            operator_employee_id=person.id, operator_name=person.name, operator_role_snapshot="CM",
                            source="self", fraction=1, credited_fraction=int(status=="confirmed"), status=status,
                            assigned_reviewer_id=owner.id, review_note="搜索" if status=="rejected" else None,
                            reviewed_at=datetime.now() if status!="pending" else None,
                        ))
                db.commit()
                from app.rotation import service
                db.info["rotation_formal"] = True
                service.save_roster(
                    db, circle.id, {"people": {"9974103": {"name": "临时测试员"}},
                                    "days": {today: {"9974103": "00:00-23:59"}}, "hours": {}},
                    scope="day", file_name="language-test.xlsx", uploader_id=None, uploader_name="合成测试",
                )
            print("ROLES " + json.dumps([row[0] for row in ROLE_DEFINITIONS]), flush=True)

        app.router.on_startup.append(seed_language_cases)
        # A disconnected rotation display may leave a streaming request open.
        server = uvicorn.Server(uvicorn.Config(
            app, host="127.0.0.1", port=0, log_level="warning", timeout_graceful_shutdown=5,
        ))
        sock = server.config.bind_socket()
        print("PORT", sock.getsockname()[1], flush=True)

        def stop():
            sys.stdin.readline()
            server.should_exit = True
        threading.Thread(target=stop, daemon=True).start()
        try:
            server.run(sockets=[sock])
        finally:
            engine.dispose()


if __name__ == "__main__":
    run()
