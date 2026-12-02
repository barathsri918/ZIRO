"""Database connection and schema initialization (SQLite WAL + Postgres portable)."""

import sqlite3
from pathlib import Path
from typing import Any

SCHEMA_STATEMENTS = [
    """
    CREATE TABLE IF NOT EXISTS patient_contacts (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        patient_name TEXT,
        phone_e164 TEXT NOT NULL,
        preferred_language TEXT NOT NULL DEFAULT 'English',
        preferred_channel TEXT NOT NULL DEFAULT 'WhatsApp',
        consent_given INTEGER NOT NULL DEFAULT 0,
        consent_timestamp TEXT,
        consent_text_version TEXT,
        opted_out_at TEXT,
        deleted_at TEXT
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS appointments (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        patient_contact_id INTEGER NOT NULL,
        appointment_date TEXT NOT NULL,
        department TEXT,
        created_at TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'active'
            CHECK (status IN ('active', 'cancelled', 'completed')),
        FOREIGN KEY (patient_contact_id) REFERENCES patient_contacts(id) ON DELETE CASCADE
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS notification_logs (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        appointment_id INTEGER NOT NULL,
        channel TEXT NOT NULL CHECK (channel IN ('WhatsApp', 'SMS')),
        offset_label TEXT NOT NULL CHECK (offset_label IN ('T-2d', 'T-1d', 'T-0')),
        scheduled_time TEXT NOT NULL,
        sent_time TEXT,
        provider TEXT,
        provider_message_id TEXT,
        delivery_status TEXT NOT NULL DEFAULT 'pending'
            CHECK (delivery_status IN (
                'pending', 'sending', 'sent', 'delivered', 'read',
                'undelivered', 'failed', 'cancelled', 'skipped'
            )),
        attempt_count INTEGER NOT NULL DEFAULT 0,
        last_error TEXT,
        created_at TEXT NOT NULL,
        FOREIGN KEY (appointment_id) REFERENCES appointments(id) ON DELETE CASCADE,
        UNIQUE (appointment_id, channel, offset_label)
    )
    """,
]


def _sqlite_path_from_url(database_url: str) -> str:
    if database_url.startswith("sqlite:///"):
        return database_url[len("sqlite:///") :]
    if database_url.startswith("sqlite://"):
        return database_url[len("sqlite://") :]
    return database_url


def is_postgres_url(database_url: str) -> bool:
    return database_url.startswith("postgresql://") or database_url.startswith("postgres://")


def get_connection(database_url: str) -> Any:
    """Open a DB connection with SQLite WAL + foreign keys (or Postgres via psycopg)."""
    if is_postgres_url(database_url):
        try:
            import psycopg  # type: ignore[import-not-found]

            return psycopg.connect(database_url)
        except ImportError as exc:
            raise RuntimeError(
                "Postgres DATABASE_URL configured, but psycopg is not installed."
            ) from exc

    db_path = _sqlite_path_from_url(database_url)
    if db_path != ":memory:":
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(db_path, timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    return conn


def init_db(database_url: str) -> None:
    """Create tables and constraints if they do not exist."""
    conn = get_connection(database_url)
    try:
        if is_postgres_url(database_url):
            with conn.cursor() as cur:
                for stmt in SCHEMA_STATEMENTS:
                    pg_stmt = stmt.replace(
                        "INTEGER PRIMARY KEY AUTOINCREMENT", "SERIAL PRIMARY KEY"
                    )
                    cur.execute(pg_stmt)
            conn.commit()
        else:
            for stmt in SCHEMA_STATEMENTS:
                conn.execute(stmt)
    finally:
        conn.close()
