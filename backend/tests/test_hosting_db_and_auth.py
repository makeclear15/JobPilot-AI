"""Tests for DB store factory and ADMIN_PASSWORD auth middleware."""

from fastapi.testclient import TestClient

from app.db.factory import is_postgres_url, normalize_postgres_url, create_store
from app.db.sqlite_store import SQLiteStore
from app import main as app_main


def test_store_factory_url_detection():
    assert is_postgres_url("postgresql://user:pass@host/db?sslmode=require")
    assert is_postgres_url("postgresql+psycopg://user:pass@host/db")
    assert is_postgres_url("postgres://user:pass@host/db")
    assert not is_postgres_url("sqlite:///./jobpilot.db")

    assert normalize_postgres_url("postgresql+psycopg://u:p@h/db") == "postgresql://u:p@h/db"
    assert normalize_postgres_url("postgres://u:p@h/db") == "postgresql://u:p@h/db"

    store = create_store("sqlite:///:memory:")
    assert isinstance(store, SQLiteStore)
    store.close()


def test_admin_auth_middleware(monkeypatch):
    client = TestClient(app_main.app)

    # Open when admin_password is empty
    monkeypatch.setattr(app_main.settings, "admin_password", "")
    assert client.get("/health").status_code == 200
    assert client.get("/api/jobs").status_code == 200

    # Protected when admin_password is set
    monkeypatch.setattr(app_main.settings, "admin_password", "super-secret")
    assert client.get("/health").status_code == 200
    assert client.get("/api/jobs").status_code == 401
    assert client.get("/api/jobs", headers={"Authorization": "Bearer wrong"}).status_code == 401
    assert client.get("/api/jobs", headers={"Authorization": "Bearer super-secret"}).status_code == 200
