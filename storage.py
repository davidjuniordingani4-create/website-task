import os
from contextlib import closing
import secrets
import sqlite3
from pathlib import Path

from dotenv import load_dotenv
from werkzeug.security import generate_password_hash

ROOT = Path(__file__).resolve().parent
load_dotenv(ROOT / ".env")
ROLES = ("Admin", "Reviewer", "Manager", "Finance", "Viewer")


class Postgres:
    """Keep transaction boundaries identical to the local SQLite workflow."""
    def __init__(self, url):
        import psycopg
        from psycopg.rows import dict_row

        self.connection = psycopg.connect(
            url, autocommit=True, row_factory=dict_row, connect_timeout=10
        )

    def execute(self, sql, params=()):
        # Application queries use SQLite's positional parameter syntax.
        return self.connection.execute(sql.replace("?", "%s"), params)

    def __enter__(self):
        self.transaction = self.connection.transaction()
        self.transaction.__enter__()
        return self

    def __exit__(self, *exc):
        return self.transaction.__exit__(*exc)

    def close(self):
        self.connection.close()


def lock_writes(db):
    if isinstance(db, Postgres):
        # Serialize duplicate checks and approval revisions across workers.
        db.execute("SELECT pg_advisory_xact_lock(451801)")
    else:
        db.execute("BEGIN IMMEDIATE")


def connect():
    url = os.getenv("DATABASE_URL")
    if url:
        return Postgres(url)
    if os.getenv("RENDER"):
        raise RuntimeError("Set DATABASE_URL before starting Folio on Render.")
    folder = Path(os.environ.get("DATA_DIR", ROOT / "data"))
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "folio.sqlite3", timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def initialize():
    with closing(connect()) as db, db:
        postgres = isinstance(db, Postgres)
        primary = "SERIAL" if postgres else "INTEGER"
        binary = "BYTEA" if postgres else "BLOB"
        timestamp = "(CURRENT_TIMESTAMP AT TIME ZONE 'UTC')::text" if postgres else "CURRENT_TIMESTAMP"
        schema = f"""
        CREATE TABLE IF NOT EXISTS insight_cache(
          digest TEXT PRIMARY KEY, owner TEXT NOT NULL, created BIGINT NOT NULL, body TEXT);
        CREATE TABLE IF NOT EXISTS failures(email TEXT, time BIGINT);
        CREATE TABLE IF NOT EXISTS users(id {primary} PRIMARY KEY, email TEXT UNIQUE, password TEXT, role TEXT);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, "user" INTEGER REFERENCES users, expires BIGINT);
        CREATE TABLE IF NOT EXISTS docs(id TEXT PRIMARY KEY, owner INTEGER REFERENCES users, filename TEXT,
          digest TEXT UNIQUE, source {binary}, kind TEXT, vendor TEXT, date TEXT, number TEXT, amount BIGINT,
          vat BIGINT, flags TEXT, status TEXT DEFAULT 'Draft', stage INTEGER DEFAULT 0, round INTEGER DEFAULT 0,
          revision INTEGER DEFAULT 0, reason TEXT DEFAULT '', created TEXT DEFAULT {timestamp});
        CREATE TABLE IF NOT EXISTS events(id {primary} PRIMARY KEY, doc TEXT REFERENCES docs, round INTEGER,
          stage INTEGER, actor INTEGER REFERENCES users, action TEXT, comment TEXT, time TEXT DEFAULT {timestamp});
        CREATE TABLE IF NOT EXISTS usage(id {primary} PRIMARY KEY, op TEXT, doc TEXT, purpose TEXT, attempt INTEGER,
          requested TEXT, actual TEXT, input INTEGER, output INTEGER, success BOOLEAN, detail TEXT, raw TEXT,
          time TEXT DEFAULT {timestamp});
        """
        if postgres:
            lock_writes(db)
            for statement in schema.split(";"):
                if statement.strip():
                    db.execute(statement)
        else:
            db.executescript("PRAGMA journal_mode=WAL;" + schema)
            lock_writes(db)
        if not db.execute("SELECT 1 FROM users").fetchone():
            lines = []
            for role in ROLES:
                email = role.lower() + "@folio.test"
                password = os.environ[f"{role.upper()}_PASSWORD"] if postgres else secrets.token_urlsafe(18)
                if len(password) < 12:
                    raise ValueError(f"Use at least 12 characters for {role}'s password")
                db.execute(
                    "INSERT INTO users(email,password,role) VALUES(?,?,?)",
                    (email, generate_password_hash(password), role),
                )
                lines.append(f"{role}  {email}  {password}")
            if postgres:
                return
            directory = Path(os.environ.get("HANDOFF_DIR", ROOT / "private"))
            directory.mkdir(parents=True, exist_ok=True)
            (directory / "test-logins.txt").write_text(
                "\n".join(lines), encoding="utf-8"
            )
