"""SQLite persistence layer: schema, connections and time helpers."""

import os
import sqlite3
from contextlib import contextmanager
from functools import lru_cache
from datetime import datetime, timezone
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    email TEXT NOT NULL UNIQUE,
    full_name TEXT NOT NULL DEFAULT '',
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'user' CHECK (role IN ('user', 'admin')),
    is_verified INTEGER NOT NULL DEFAULT 0,
    is_active INTEGER NOT NULL DEFAULT 1,
    token_version INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    verified_at TEXT
);

CREATE TABLE IF NOT EXISTS verification_codes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    code_hash TEXT NOT NULL,
    purpose TEXT NOT NULL DEFAULT 'verify_email',
    expires_at TEXT NOT NULL,
    used_at TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_codes_user ON verification_codes(user_id, purpose);

CREATE TABLE IF NOT EXISTS refresh_tokens (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    token_hash TEXT NOT NULL UNIQUE,
    family_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    revoked_at TEXT,
    replaced_by_id INTEGER REFERENCES refresh_tokens(id)
);
CREATE INDEX IF NOT EXISTS idx_refresh_family ON refresh_tokens(family_id);
CREATE INDEX IF NOT EXISTS idx_refresh_user ON refresh_tokens(user_id);

CREATE TABLE IF NOT EXISTS revoked_tokens (
    jti TEXT PRIMARY KEY,
    expires_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS estimates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
    timestamp TEXT NOT NULL,
    city TEXT,
    district TEXT NOT NULL DEFAULT '',
    surface REAL,
    bedrooms INTEGER,
    bathrooms INTEGER,
    age TEXT NOT NULL DEFAULT '',
    estimate REAL,
    range_low REAL,
    range_high REAL,
    model_version TEXT,
    warnings TEXT NOT NULL DEFAULT '[]'
);
CREATE INDEX IF NOT EXISTS idx_estimates_user ON estimates(user_id, timestamp DESC);

CREATE TABLE IF NOT EXISTS audit_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp TEXT NOT NULL,
    actor_user_id INTEGER,
    actor_email TEXT,
    action TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'success',
    entity_type TEXT,
    entity_id TEXT,
    ip_address TEXT,
    user_agent TEXT,
    metadata TEXT NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS idx_audit_timestamp ON audit_logs(timestamp DESC);
CREATE INDEX IF NOT EXISTS idx_audit_actor ON audit_logs(actor_user_id);
CREATE INDEX IF NOT EXISTS idx_audit_action ON audit_logs(action);
"""


def utc_now():
    """Return the current UTC timestamp as an ISO-8601 string with Z suffix."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def parse_utc(value):
    """Parse timestamps stored by utc_now or SQLite CURRENT_TIMESTAMP."""
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    text = str(value).strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    parsed = datetime.fromisoformat(text)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def db_path():
    return Path(os.getenv("APP_DB", "runtime/app.db"))


class PostgresSession:
    def __init__(self, connection):
        self.connection = connection

    def execute(self, sql, parameters=()):
        return self.connection.execute(sql.replace("?", "%s"), parameters)


def connect():
    path = db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=10.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 10000")
    return connection


@lru_cache(maxsize=1)
def pg_pool(url):
    from psycopg.rows import dict_row
    from psycopg_pool import ConnectionPool

    return ConnectionPool(url, min_size=2, max_size=12, timeout=5,
                          kwargs={"row_factory": dict_row}, open=True)


@contextmanager
def database():
    if url := os.getenv("DATABASE_URL"):
        with pg_pool(url).connection() as connection:
            yield PostgresSession(connection)
        return
    connection = connect()
    try:
        yield connection
        connection.commit()
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _ensure_columns(connection, table, columns):
    existing = {row["name"] for row in connection.execute(f"PRAGMA table_info({table})")}
    for name, definition in columns.items():
        if name not in existing:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def init_db():
    """Create tables/indexes if missing and migrate the legacy estimates table."""
    if os.getenv("DATABASE_URL"):
        with database() as connection:
            connection.execute("SELECT id FROM users LIMIT 0")
        return
    with database() as connection:
        connection.execute("PRAGMA journal_mode = WAL")
        if connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='estimates'").fetchone():
            _ensure_columns(connection, "estimates", {"user_id": "INTEGER REFERENCES users(id) ON DELETE SET NULL"})
        connection.executescript(SCHEMA)
        # Legacy SQLite databases created by the first version of the project.
        _ensure_columns(connection, "estimates", {
            "user_id": "INTEGER REFERENCES users(id) ON DELETE SET NULL",
            "district": "TEXT NOT NULL DEFAULT ''",
            "bedrooms": "INTEGER",
            "bathrooms": "INTEGER",
            "age": "TEXT NOT NULL DEFAULT ''",
            "range_low": "REAL",
            "range_high": "REAL",
            "warnings": "TEXT NOT NULL DEFAULT '[]'",
        })
