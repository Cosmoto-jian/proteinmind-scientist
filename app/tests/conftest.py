import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db import connect_db, init_db
from app.main import create_app


@pytest.fixture
def settings(tmp_path):
    s = Settings.from_env()
    s.chat_auth_mode = "legacy"
    s.db_path = tmp_path / "test.db"
    s.static_dir = tmp_path / "static"
    s.allowed_origins = ("https://proteinmind.cn", "https://www.proteinmind.cn")
    s.access_code_salt = "00" * 16
    s.access_code_hash = "0" * 64
    s.admin_token = "test-admin"
    s.bridge_url = "http://bridge"
    s.bridge_token = "test-bridge"
    s.ip_hash_salt = "test-ip-salt"
    return s


@pytest.fixture
def app(settings):
    return create_app(settings)


@pytest.fixture
def client(app):
    with TestClient(app) as c:
        yield c


@pytest.fixture
def db(settings):
    conn = connect_db(settings.db_path)
    init_db(conn)
    yield conn
    conn.close()
