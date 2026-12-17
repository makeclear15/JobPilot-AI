"""Database store factory: SQLite for local dev/tests, PostgreSQL for production."""

from typing import Union

from app.db.postgres_store import PostgresStore
from app.db.sqlite_store import SQLiteStore

StoreType = Union[SQLiteStore, PostgresStore]


def normalize_postgres_url(database_url: str) -> str:
    """Normalize postgresql+psycopg:// or postgres:// URLs for psycopg.connect()."""
    url = database_url.strip()
    if url.startswith("postgresql+psycopg://"):
        return "postgresql://" + url[len("postgresql+psycopg://"):]
    if url.startswith("postgres://"):
        return "postgresql://" + url[len("postgres://"):]
    return url


def is_postgres_url(database_url: str) -> bool:
    url = (database_url or "").strip().lower()
    return url.startswith("postgresql://") or url.startswith("postgresql+psycopg://") or url.startswith("postgres://")


def create_store(database_url: str) -> StoreType:
    """Instantiate PostgresStore for PostgreSQL URLs or SQLiteStore otherwise."""
    if is_postgres_url(database_url):
        return PostgresStore(normalize_postgres_url(database_url))
    db_path = (
        database_url.replace("sqlite:///", "")
        if database_url.startswith("sqlite:///")
        else "jobpilot.db"
    )
    return SQLiteStore(db_path=db_path)
