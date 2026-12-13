"""Bounded history worker. The caller runs in the existing single history lane."""
from collections import OrderedDict
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

_cache = OrderedDict()
MAX_SECONDS = 25


async def disconnected(request):
    from anyio import move_on_after
    # A zero-time poll can expire inside Starlette's nested HTTP middleware
    # before the ASGI disconnect reaches the history endpoint.
    with move_on_after(0.01):
        while True:
            if (await request.receive())['type'] == 'http.disconnect':
                return True
    return False


def scan(request, payload):
    from anyio import from_thread
    from fastapi import HTTPException

    if from_thread.run(disconnected, request):
        raise HTTPException(499, '已取消交接查询')
    flags = getattr(subprocess, 'BELOW_NORMAL_PRIORITY_CLASS', 0) | getattr(subprocess, 'CREATE_NO_WINDOW', 0)
    deadline = time.monotonic() + MAX_SECONDS
    with tempfile.TemporaryFile() as output:
        with subprocess.Popen([sys.executable, '-m', 'app.rotation.post_reader'],
                              cwd=Path(__file__).resolve().parents[2], stdin=subprocess.PIPE,
                              stdout=output, creationflags=flags) as process:
            try:
                process.stdin.write(json.dumps(payload).encode() + b'\n')
                process.stdin.flush()
                while process.poll() is None:
                    if from_thread.run(disconnected, request):
                        raise HTTPException(499, '已取消交接查询')
                    if time.monotonic() >= deadline:
                        raise HTTPException(504, '交接查询超时，请稍后重试')
                    try:
                        process.wait(timeout=0.15)
                    except subprocess.TimeoutExpired:
                        continue
                if process.returncode:
                    raise HTTPException(503, '交接记录暂不可用')
                output.seek(0)
                return output.read()
            finally:
                process.stdin.close()
                if process.poll() is None:
                    try:
                        process.wait(timeout=0.5)
                    except subprocess.TimeoutExpired:
                        process.kill()


def read_posts(db, aid, day, request):
    from fastapi import Response
    from app.rotation import service as S
    from app.rotation.namespace import tables_for
    from app.rotation.post_history import post_history

    tables = tables_for(db)
    bind = db.get_bind()
    database = bind.url.database
    cfg = db.query(tables.RotationConfig).filter_by(attraction_id=aid).first()
    clock = S.clock_now(cfg) if cfg else ('', 0)
    if bind.dialect.name != 'sqlite' or not database or database == ':memory:' or bind.url.query.get('uri'):
        return post_history(db, aid, day, clock)

    saved = db.query(tables.RotationDay.id, tables.RotationDay.version, tables.RotationDay.status,
                     tables.RotationDay.updated_at).filter_by(attraction_id=aid, work_date=day).first()
    formal = bool(db.info.get('rotation_formal'))
    path = str(Path(database).resolve())
    key = None
    if saved and saved.status == 'ended':
        latest = []
        for model in (tables.RotationSnapshot, tables.RotationEvent):
            latest.append(db.query(model.id).filter_by(attraction_id=aid, work_date=day)
                          .order_by(model.id.desc()).limit(1).scalar())
        key = (path, formal, aid, day, tuple(saved), *latest)
    db.rollback()
    if key is not None and key in _cache:
        _cache.move_to_end(key)
        content = _cache[key]
    else:
        content = scan(request, [path, formal, aid, day, clock])
        if key is not None and len(content) <= 2_000_000:
            _cache[key] = content
            if len(_cache) > 8:
                _cache.popitem(last=False)
    return Response(content, media_type='application/json', headers={'Cache-Control': 'no-store'})


def serve():
    import threading
    database, formal, aid, day, clock = json.loads(sys.stdin.buffer.readline())

    def stop_on_disconnect():
        # The Windows venv launcher can outlive a disconnected HTTP client.
        # EOF reaches the actual worker even when the launcher is a separate PID.
        os.read(sys.stdin.fileno(), 1)
        os._exit(1)

    threading.Thread(target=stop_on_disconnect, daemon=True).start()
    import sqlite3
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.rotation.post_history import post_history

    uri = Path(database).as_uri() + '?mode=ro'
    engine = create_engine('sqlite://', creator=lambda: sqlite3.connect(uri, uri=True))
    with Session(engine, info={'rotation_formal': formal}) as db:
        db.connection().exec_driver_sql('BEGIN')
        result = post_history(db, aid, day, clock)
    engine.dispose()
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode())
    sys.stdout.buffer.flush()


if __name__ == '__main__':
    serve()
