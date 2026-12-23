import asyncio
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

from db import data_dir, file_path, get_conn, get_setting, keep_versions
from github import GitHub, GitHubRateLimit, fetch_ipa, newest_candidate
from ipa import IpaError, parse_ipa

DEFAULT_PATTERN = "ipa,ios"
# 轮询线程和手动刷新可能同时触发，串行化避免写同一个临时目录/覆盖文件
_LOCK = threading.Lock()


def slug(repo: str) -> str:
    return repo.replace("/", "__")


def _update(repo: str, candidate=None, **fields) -> None:
    cols = ", ".join(f"{k}=?" for k in fields)
    conn = get_conn()
    try:
        conn.execute(f"UPDATE repos SET {cols} WHERE repo=?", (*fields.values(), repo))
        if candidate:
            conn.execute(
                "UPDATE versions SET artifact_time=?, revision=? WHERE repo=? AND ref=? AND artifact_time=''",
                (candidate["time"], candidate["revision"], repo, candidate["ref"]),
            )
        conn.commit()
    finally:
        conn.close()


def prune_versions(conn, repo: str, keep: int) -> list[Path]:
    """Remove old rows and return files to delete after the transaction commits."""
    expired = []
    rows = conn.execute(
        "SELECT id, ipa_path, icon_path FROM versions WHERE repo=? ORDER BY id DESC LIMIT -1 OFFSET ?",
        (repo, keep),
    ).fetchall()
    for r in rows:
        for field in ("ipa_path", "icon_path"):
            if r[field]:
                expired.append(file_path(r[field]))
        conn.execute("DELETE FROM versions WHERE id=?", (r["id"],))
    return expired


def sync_repo(row, gh=None) -> None:
    with _LOCK:
        # A manual refresh may have stored this artifact while the poll was queued.
        conn = get_conn()
        try:
            current = conn.execute("SELECT * FROM repos WHERE id=? AND is_local=0", (row["id"],)).fetchone()
        finally:
            conn.close()
        if current:
            _sync_repo(current, gh)


def _sync_repo(row, gh=None) -> None:
    """Check one repo for a newer .ipa; store it as a new version and prune old ones."""
    repo = row["repo"]
    pattern = row["pattern"] or DEFAULT_PATTERN
    own = gh is None
    if own:
        gh = GitHub(get_setting("github_token"))
    work = data_dir() / "tmp" / slug(repo)
    try:
        cand = newest_candidate(gh, repo, pattern, row["last_ref"])
        if not cand:
            _update(repo, last_error="没有可用的 .ipa 产物（构建未成功或 artifact 已过期），检查 pattern", checked_at=time.time())
            return
        if cand["ref"] == row["last_ref"] and row["ipa_path"] and file_path(row["ipa_path"]).exists():
            _update(repo, candidate=cand, last_error="", checked_at=time.time())
            return
        shutil.rmtree(work, ignore_errors=True)
        ipa_file = fetch_ipa(gh, cand, work, pattern)
        store_ipa(ipa_file, cand, repo)
    except GitHubRateLimit:
        raise  # Leave checked_at unchanged so this repo is retried after the cooldown.
    except Exception as e:  # noqa: BLE001 - any failure is surfaced in the admin UI
        _update(repo, last_error=str(e)[:300], checked_at=time.time())
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if own:
            gh.close()


def store_ipa(ipa_file: Path, cand: dict, repo: str | None = None) -> dict:
    meta = parse_ipa(ipa_file)
    local = repo is None
    if local:
        bundle = meta["bundle_id"]
        if not isinstance(bundle, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,254}", bundle):
            raise IpaError("IPA 缺少有效的 Bundle ID")
        repo = f"local:{bundle.lower()}"
    key = secrets.token_hex(16)
    ipa_rel = f"ipas/{slug(repo)}/{key}.ipa"
    icon_rel = f"icons/{key}.png" if meta.get("icon") else ""
    size = ipa_file.stat().st_size
    keep = keep_versions()
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if local:
            if conn.execute("SELECT 1 FROM repos WHERE is_local=0 AND bundle_id=? COLLATE NOCASE", (bundle,)).fetchone():
                raise IpaError("该 Bundle ID 已由 GitHub 仓库管理")
            conn.execute("INSERT OR IGNORE INTO repos(repo, is_local, pattern) VALUES (?,1,'')", (repo,))
            if conn.execute("SELECT 1 FROM versions WHERE repo=? AND ref=?", (repo, cand["ref"])).fetchone():
                raise IpaError("已上传过相同的 IPA 文件")
        now = time.time()
        updated = conn.execute(
            "UPDATE repos SET last_ref=?, last_error='', checked_at=?, bundle_id=?, app_name=?, version=?, "
            "build=?, min_os=?, icon_path=?, ipa_path=?, ipa_size=?, ipa_date=?, download_key=?, updated_at=? "
            "WHERE repo=?",
            (cand["ref"], now, meta["bundle_id"], meta["name"], meta["version"], meta["build"], meta["min_os"],
             icon_rel, ipa_rel, size, now, key, now, repo),
        )
        if not updated.rowcount:
            raise IpaError("项目已删除")
        conn.execute(
            "INSERT OR REPLACE INTO versions(repo, ref, download_key, app_name, bundle_id, version, build, "
            "min_os, ipa_path, icon_path, ipa_size, ipa_date, artifact_time, revision) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (repo, cand["ref"], key, meta["name"], meta["bundle_id"], meta["version"], meta["build"],
             meta["min_os"], ipa_rel, icon_rel, size, now, cand.get("time", ""), cand.get("revision", "")),
        )
        expired = prune_versions(conn, repo, keep)
        file_path(ipa_rel).parent.mkdir(parents=True, exist_ok=True)
        ipa_file.replace(file_path(ipa_rel))
        if icon_rel:
            file_path(icon_rel).parent.mkdir(parents=True, exist_ok=True)
            file_path(icon_rel).write_bytes(meta["icon"])
        row = conn.execute("SELECT * FROM repos WHERE repo=?", (repo,)).fetchone()
        conn.commit()
    except Exception:
        file_path(ipa_rel).unlink(missing_ok=True)
        if icon_rel:
            file_path(icon_rel).unlink(missing_ok=True)
        raise
    finally:
        conn.close()
    for path in expired:
        path.unlink(missing_ok=True)
    return dict(row)


def sync_all() -> None:
    conn = get_conn()
    try:
        rows = conn.execute("SELECT id FROM repos WHERE enabled=1 AND is_local=0 ORDER BY id").fetchall()
    finally:
        conn.close()
    if not rows:
        return
    gh = GitHub(get_setting("github_token"))
    try:
        for row in rows:
            sync_repo(row, gh)
    finally:
        gh.close()


def poll_one() -> float:
    """Sync the least recently checked repo and return the delay until the next slot."""
    conn = get_conn()
    try:
        row = conn.execute(
            "SELECT *, COUNT(*) OVER () AS enabled_count FROM repos WHERE enabled=1 AND is_local=0 "
            "ORDER BY checked_at, id LIMIT 1"
        ).fetchone()
    finally:
        conn.close()
    if not row:
        return 60
    try:
        minutes = float(get_setting("poll_minutes", "30") or 30)
    except ValueError:
        minutes = 30
    interval = max(60.0, minutes * 60) / row["enabled_count"]
    start = time.monotonic()
    sync_repo(row)
    return max(1.0, interval - (time.monotonic() - start))


async def watch_loop() -> None:
    while True:
        try:
            delay = await asyncio.to_thread(poll_one)
        except GitHubRateLimit as e:
            delay = e.seconds
        except Exception:  # noqa: BLE001 - keep the loop alive
            delay = 60
        await asyncio.sleep(delay)
