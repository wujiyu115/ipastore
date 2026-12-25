import os
import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS telegram_jobs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id INTEGER NOT NULL,
    update_id INTEGER NOT NULL,
    chat_id INTEGER NOT NULL,
    user_id INTEGER NOT NULL,
    origin TEXT NOT NULL,
    file_id TEXT NOT NULL,
    unique_id TEXT NOT NULL,
    filename TEXT NOT NULL,
    size INTEGER NOT NULL,
    state TEXT NOT NULL DEFAULT 'queued',
    detail TEXT NOT NULL DEFAULT '',
    base_key TEXT NOT NULL DEFAULT '',
    digest TEXT NOT NULL DEFAULT '',
    updated_at INTEGER NOT NULL DEFAULT (strftime('%s','now')),
    UNIQUE(bot_id, update_id)
);
CREATE INDEX IF NOT EXISTS telegram_files ON telegram_jobs(bot_id, unique_id);
CREATE TABLE IF NOT EXISTS repos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL UNIQUE,
    is_local INTEGER NOT NULL DEFAULT 0,
    use_proxy INTEGER NOT NULL DEFAULT 0,
    enabled INTEGER NOT NULL DEFAULT 1,
    pattern TEXT NOT NULL DEFAULT 'ipa,ios',
    last_ref TEXT NOT NULL DEFAULT '',
    last_error TEXT NOT NULL DEFAULT '',
    checked_at REAL NOT NULL DEFAULT 0,
    event_at REAL NOT NULL DEFAULT 0,
    event_pending INTEGER NOT NULL DEFAULT 0,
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
CREATE TABLE IF NOT EXISTS versions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    repo TEXT NOT NULL,
    ref TEXT NOT NULL,
    download_key TEXT NOT NULL UNIQUE,
    app_name TEXT NOT NULL DEFAULT '',
    bundle_id TEXT NOT NULL DEFAULT '',
    version TEXT NOT NULL DEFAULT '',
    build TEXT NOT NULL DEFAULT '',
    min_os TEXT NOT NULL DEFAULT '',
    ipa_path TEXT NOT NULL DEFAULT '',
    icon_path TEXT NOT NULL DEFAULT '',
    ipa_size INTEGER NOT NULL DEFAULT 0,
    ipa_date REAL NOT NULL DEFAULT 0,
    artifact_time TEXT NOT NULL DEFAULT '',
    revision TEXT NOT NULL DEFAULT '',
    UNIQUE(repo, ref)
);
"""


def db_path() -> str:
    return os.getenv("DB_PATH") or str(Path(__file__).resolve().parent / "data" / "ipastore.db")


def data_dir() -> Path:
    path = Path(os.getenv("DATA_DIR") or Path(db_path()).parent)
    path.mkdir(parents=True, exist_ok=True)
    return path


def file_path(rel: str) -> Path:
    """Resolve a DB-stored file path (relative to DATA_DIR) to an absolute path."""
    p = Path(rel)
    return p if p.is_absolute() else data_dir() / p


def rel_path(p: str | None) -> str:
    """Normalize a stored path to be relative to DATA_DIR (legacy rows held absolute paths)."""
    if not p:
        return ""
    for prefix in ("ipas/", "icons/"):
        idx = p.replace("\\", "/").find("/" + prefix)
        if idx >= 0:
            return p.replace("\\", "/")[idx + 1:]
        if p.startswith(prefix):
            return p
    return p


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
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(repos)")}
        for column in ("is_local", "use_proxy", "event_pending"):
            if column not in columns:
                conn.execute(f"ALTER TABLE repos ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
        if "event_at" not in columns:
            conn.execute("ALTER TABLE repos ADD COLUMN event_at REAL NOT NULL DEFAULT 0")
        columns = {r["name"] for r in conn.execute("PRAGMA table_info(versions)")}
        for column in ("artifact_time", "revision"):
            if column not in columns:
                conn.execute(f"ALTER TABLE versions ADD COLUMN {column} TEXT NOT NULL DEFAULT ''")
        # 兼容旧库：绝对路径改成相对 DATA_DIR，并把最新版本补进 versions 表
        for r in conn.execute("SELECT * FROM repos").fetchall():
            ipa, icon = rel_path(r["ipa_path"]), rel_path(r["icon_path"])
            if ipa != r["ipa_path"] or icon != r["icon_path"]:
                conn.execute("UPDATE repos SET ipa_path=?, icon_path=? WHERE id=?", (ipa, icon, r["id"]))
            if r["last_ref"] and r["download_key"]:
                conn.execute(
                    "INSERT OR IGNORE INTO versions(repo, ref, download_key, app_name, bundle_id, version, build, "
                    "min_os, ipa_path, icon_path, ipa_size, ipa_date) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    (r["repo"], r["last_ref"], r["download_key"], r["app_name"], r["bundle_id"], r["version"],
                     r["build"], r["min_os"], ipa, icon, r["ipa_size"], r["ipa_date"]),
                )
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


def set_proxy_url(url: str) -> None:
    conn = get_conn()
    try:
        # Only the first setup opts existing GitHub repos in. Preserve overrides on later edits.
        if not conn.execute("UPDATE settings SET value=? WHERE key='proxy_url'", (url,)).rowcount and url:
            conn.execute("INSERT INTO settings(key,value) VALUES ('proxy_url',?)", (url,))
            conn.execute("UPDATE repos SET use_proxy=1 WHERE is_local=0")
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


def keep_versions() -> int:
    try:
        n = int(float(get_setting("keep_versions", "3") or 3))
    except ValueError:
        n = 3
    return max(1, min(n, 50))
