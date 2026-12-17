"""One-time CLI script to migrate local SQLite (jobpilot.db) data to Neon PostgreSQL."""

import argparse
import os
import sqlite3
import sys
from pathlib import Path
from typing import List, Tuple

import psycopg

# Allow running from repo root or backend/
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db.factory import normalize_postgres_url  # noqa: E402
from app.db.postgres_store import PostgresStore  # noqa: E402

TABLES_CONFIG: List[Tuple[str, str]] = [
    ("job_opportunities", "job_id"),
    ("hr_contacts", "id"),
    ("email_approvals", "job_id"),
    ("application_tracking", "job_id"),
    ("automation_logs", "execution_id"),
    ("candidate_profile", "id"),
    ("company_watchlist", "ats_type, board_slug"),
    ("api_usage_log", "id"),
]

SERIAL_TABLES = [
    "hr_contacts",
    "application_tracking",
    "company_watchlist",
    "api_usage_log",
]


def migrate(sqlite_path: str, postgres_url: str) -> None:
    src_file = Path(sqlite_path)
    if not src_file.exists():
        raise FileNotFoundError(f"SQLite file not found: {src_file}")

    pg_url = normalize_postgres_url(postgres_url)
    # Initialize schema on Postgres first
    pg_store = PostgresStore(pg_url)
    pg_store.close()

    sq_conn = sqlite3.connect(str(src_file))
    sq_conn.row_factory = sqlite3.Row

    with psycopg.connect(pg_url) as pg_conn:
        with pg_conn.cursor() as pg_cur:
            for table, conflict_cols in TABLES_CONFIG:
                sq_rows = sq_conn.execute(f"SELECT * FROM {table}").fetchall()
                if not sq_rows:
                    print(f"[{table}] 0 rows in SQLite (skipped)")
                    continue

                cols = list(sq_rows[0].keys())
                placeholders = ", ".join(["%s"] * len(cols))
                col_list = ", ".join(cols)
                sql = (
                    f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) "
                    f"ON CONFLICT ({conflict_cols}) DO NOTHING"
                )
                inserted = 0
                for row in sq_rows:
                    pg_cur.execute(sql, tuple(row[c] for c in cols))
                    inserted += pg_cur.rowcount
                print(f"[{table}] {len(sq_rows)} source rows -> {inserted} inserted")

            for seq_table in SERIAL_TABLES:
                pg_cur.execute(
                    f"SELECT setval(pg_get_serial_sequence('{seq_table}', 'id'), "
                    f"COALESCE((SELECT MAX(id) FROM {seq_table}), 1), true)"
                )
        pg_conn.commit()
    sq_conn.close()
    print("Migration complete!")


def main() -> None:
    parser = argparse.ArgumentParser(description="Migrate SQLite jobpilot.db to Neon PostgreSQL.")
    parser.add_argument("--sqlite-path", default="jobpilot.db", help="Path to local SQLite DB")
    parser.add_argument("--postgres-url", default=os.environ.get("DATABASE_URL", ""), help="Target PostgreSQL URL")
    args = parser.parse_args()
    if not args.postgres_url:
        raise SystemExit("ERROR: Provide --postgres-url or set DATABASE_URL.")
    migrate(args.sqlite_path, args.postgres_url)


if __name__ == "__main__":
    main()
