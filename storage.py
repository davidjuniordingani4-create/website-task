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


def connect():
    folder = Path(os.environ.get("DATA_DIR", ROOT / "data"))
    folder.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(folder / "folio.sqlite3", timeout=20)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


def initialize():
    with closing(connect()) as db, db:
        db.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY, email TEXT UNIQUE, password TEXT, role TEXT);
        CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, user INTEGER REFERENCES users, expires INTEGER);
        CREATE TABLE IF NOT EXISTS docs(id TEXT PRIMARY KEY, owner INTEGER REFERENCES users, filename TEXT,
          digest TEXT UNIQUE, source BLOB, kind TEXT, vendor TEXT, date TEXT, number TEXT, amount INTEGER,
          vat INTEGER, flags TEXT, status TEXT DEFAULT 'Draft', stage INTEGER DEFAULT 0, round INTEGER DEFAULT 0,
          revision INTEGER DEFAULT 0, reason TEXT DEFAULT '', created TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, doc TEXT REFERENCES docs, round INTEGER,
          stage INTEGER, actor INTEGER REFERENCES users, action TEXT, comment TEXT, time TEXT DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS usage(id INTEGER PRIMARY KEY, op TEXT, doc TEXT, purpose TEXT, attempt INTEGER,
          requested TEXT, actual TEXT, input INTEGER, output INTEGER, success INTEGER, detail TEXT, raw TEXT,
          time TEXT DEFAULT CURRENT_TIMESTAMP);
        """)
        db.execute("BEGIN IMMEDIATE")
        if not db.execute("SELECT 1 FROM users").fetchone():
            directory = Path(os.environ.get("HANDOFF_DIR", ROOT / "private"))
            directory.mkdir(parents=True, exist_ok=True)
            lines = []
            for role in ROLES:
                email = role.lower() + "@folio.test"
                password = secrets.token_urlsafe(18)
                db.execute(
                    "INSERT INTO users(email,password,role) VALUES(?,?,?)",
                    (email, generate_password_hash(password), role),
                )
                lines.append(f"{role}  {email}  {password}")
            (directory / "test-logins.txt").write_text(
                "\n".join(lines), encoding="utf-8"
            )
