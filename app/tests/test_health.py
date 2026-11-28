from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app


def test_health_ok(tmp_path):
    s = Settings.from_env()
    s.db_path = tmp_path / "test.db"
    s.static_dir = tmp_path / "static"
    app = create_app(s)
    class Bridge:
        async def health(self):
            return {"ok": True}
    app.state.bridge = Bridge()
    with TestClient(app) as c:
        r = c.get("/api/health")
    assert r.status_code == 200
    assert r.json() == {"status": "ok", "db": "ok", "bridge": "ok"}


def test_schema_tables(tmp_path):
    from app.db import connect_db, init_db

    conn = connect_db(tmp_path / "test.db")
    init_db(conn)
    names = {r[0] for r in conn.execute("select name from sqlite_master where type='table'")}
    assert {"submissions", "chat_sessions", "chat_messages", "rate_events"} <= names
    cols = {r[1] for r in conn.execute("pragma table_info(chat_messages)")}
    assert "status" in cols
    cols = {r[1] for r in conn.execute("pragma table_info(chat_sessions)")}
    assert "input_chars" in cols