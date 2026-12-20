import os
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS repos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL UNIQUE,
    enabled INTEGER NOT NULL DEFAULT 1,
    pattern TEXT NOT NULL DEFAULT 'ipa,ios',
    last_ref TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    checked_at REAL NOT NULL DEFAULT 0,
    bundle_id TEXT NOT NULL DEFAULT '',
    app_name TEXT NOT NULL DEFAULT '',
    version TEXT NOT NULL DEFAULT '',
    build TEXT NOT NULL DEFAULT '',
    min_os TEXT NOT NULL DEFAULT '',
    icon_path TEXT NOT NULL DEFAULT '',
    ipa_path TEXT NOT NULL DEFAULT '',
    ipa_size INTEGER NOT NULL DEFAULT 0,
    ipa_date REAL NOT NULL DEFAULT 0,
    download_key TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL DEFAULT 0
);
"""


def db_path() -> str:
    return os.getenv("DB_PATH") or str(Path(__file__).resolve().parent / "data" / "ipastore.db")


def data_dir() -> Path:
    path = Path(os.getenv("DATA_DIR") or Path(db_path()).parent)
    path.mkdir(parents=True, exist_ok=True)
    return path


def get_conn() -> sqlite3.Connection:
    path = db_path()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=15)
    conn.row_factory = sqlite3.Row
    return conn


def init_db() -> None:
    conn = get_conn()
    try:
        conn.executescript(SCHEMA)
        conn.commit()
    finally:
        conn.close()


def get_setting(key: str, default: str = "") -> str:
    conn = get_conn()
    try:
        row = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default
    finally:
        conn.close()


def get_or_create_setting(key: str, initial: str) -> str:
    conn = get_conn()
    try:
        conn.execute("INSERT OR IGNORE INTO settings(key,value) VALUES (?,?)", (key, initial))
        value = conn.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()["value"]
        conn.commit()
        return value
    finally:
        conn.close()


def set_setting(key: str, value: str) -> None:
    conn = get_conn()
    try:
        conn.execute(
            "INSERT INTO settings(key,value) VALUES (?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )
        conn.commit()
    finally:
        conn.close()


def delete_setting(key: str) -> None:
    conn = get_conn()
    try:
        conn.execute("DELETE FROM settings WHERE key=?", (key,))
        conn.commit()
    finally:
        conn.close()
