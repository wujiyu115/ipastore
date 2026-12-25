import asyncio
import re
import secrets
import shutil
import threading
import time
from pathlib import Path

import httpx

import github_events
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


def sync_repo(row, gh=None, *, clients=None, event=False) -> None:
    with _LOCK:
        # A manual refresh may have stored this artifact while the poll was queued.
        conn = get_conn()
        try:
            current = conn.execute("SELECT * FROM repos WHERE id=? AND is_local=0", (row["id"],)).fetchone()
        finally:
            conn.close()
        if not current or (event and not current["enabled"]):
            return
        if event and current["checked_at"] and not current["event_pending"]:
            return
        _sync_repo(current, gh, clients)
        if current["event_pending"]:
            # A second delivery during a download must stay queued.
            conn = get_conn()
            try:
                conn.execute("UPDATE repos SET event_pending=0 WHERE id=? AND event_at=?", (current["id"], current["event_at"]))
                conn.commit()
            finally:
                conn.close()


def _sync_repo(row, gh, clients) -> None:
    """Check one repo for a newer .ipa; store it as a new version and prune old ones."""
    repo = row["repo"]
    pattern = row["pattern"] or DEFAULT_PATTERN
    own = gh is None and clients is None
    work = data_dir() / "tmp" / slug(repo)
    try:
        if gh is None:
            proxy = get_setting("proxy_url") if row["use_proxy"] else None
            if row["use_proxy"] and not proxy:
                raise ValueError("已启用代理，请先在设置中填写代理地址")
            token = get_setting("github_token")
            if clients is None:
                gh = GitHub(token, proxy=proxy)
            else:
                if (token, proxy) not in clients:
                    clients[token, proxy] = GitHub(token, proxy=proxy)
                gh = clients[token, proxy]
        cand = newest_candidate(gh, repo, pattern, row["last_ref"], fresh=bool(row["event_pending"]))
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
    except httpx.RequestError as e:
        mode = "代理" if row["use_proxy"] else "直连"
        _update(repo, last_error=f"{mode}请求失败（{type(e).__name__}）", checked_at=time.time())
    except Exception as e:  # noqa: BLE001 - any failure is surfaced in the admin UI
        _update(repo, last_error=str(e)[:300], checked_at=time.time())
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if own and gh is not None:
            gh.close()


class VersionConflict(IpaError):
    def __init__(self, current, incoming):
        self.key = current["download_key"]
        super().__init__(f"{incoming['name'][:100]} · {incoming['bundle_id']}\n"
                         f"当前 {current['version'][:40]} ({current['build'][:40]})，"
                         f"收到 {incoming['version'][:40]} ({incoming['build'][:40]})。确认更新？")


def _newer(incoming, current):
    for field in ("version", "build"):
        pair = (incoming[field], current[field])
        if not all(re.fullmatch(r"[0-9]+(?:\.[0-9]+)*", v) and len(v) <= 60 for v in pair):
            return False
        new, old = (tuple(map(int, v.split("."))) for v in pair)
        if new != old:
            return new > old
    return False


def store_ipa(ipa_file: Path, cand: dict, repo: str | None = None, *, telegram_job=None) -> dict:
    meta = parse_ipa(ipa_file)
    local = repo is None
    if local:
        bundle = meta["bundle_id"]
        if not isinstance(bundle, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9.-]{0,254}", bundle):
            raise IpaError("IPA 缺少有效的 Bundle ID")
        prefix = "telegram" if telegram_job else "local"
        repo = f"{prefix}:{bundle.lower()}"
    key = secrets.token_hex(16)
    ipa_rel = f"ipas/{slug(repo)}/{key}.ipa"
    icon_rel = f"icons/{key}.png" if meta.get("icon") else ""
    size = ipa_file.stat().st_size
    keep = keep_versions()
    conn = get_conn()
    try:
        conn.execute("BEGIN IMMEDIATE")
        if local:
            other = conn.execute("SELECT repo, is_local FROM repos WHERE repo<>? AND bundle_id=? COLLATE NOCASE",
                                 (repo, bundle)).fetchone()
            if other:
                owner = "GitHub 仓库" if not other["is_local"] else ("手动上传" if telegram_job else "Telegram")
                raise IpaError(f"该 Bundle ID 已由{owner}管理")
            if conn.execute("SELECT 1 FROM versions WHERE repo=? AND ref=?", (repo, cand["ref"])).fetchone():
                raise IpaError("已上传过相同的 IPA 文件")
            if telegram_job:
                current = conn.execute("SELECT * FROM repos WHERE repo=?", (repo,)).fetchone()
                if current and not current["enabled"]:
                    raise IpaError("此应用已停用")
                if current and current["download_key"] != telegram_job["base_key"]:
                    previous = conn.execute("SELECT origin FROM telegram_jobs WHERE digest=? AND state='done' "
                                            "ORDER BY id DESC LIMIT 1", (current["last_ref"],)).fetchone()
                    if (telegram_job["base_key"] or not previous or previous["origin"] != telegram_job["origin"]
                            or not _newer(meta, current)):
                        raise VersionConflict(current, meta)
            conn.execute("INSERT OR IGNORE INTO repos(repo, is_local, pattern) VALUES (?,1,'')", (repo,))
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
        if telegram_job:
            conn.execute("UPDATE telegram_jobs SET state='done', digest=?, detail=?, updated_at=? WHERE id=?",
                         (cand["ref"], f"已入库 · {meta['name'][:100]} {meta['version'][:40]}", int(now), telegram_job["id"]))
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
    clients = {}
    try:
        for row in rows:
            sync_repo(row, clients=clients)
    finally:
        for gh in clients.values():
            gh.close()


def poll_one() -> float:
    """New repos and pending notifications are handled immediately by event_loop."""
    try:
        minutes = float(get_setting("poll_minutes", "30") or 30)
    except ValueError:
        minutes = 30
    period = max(60.0, minutes * 60)
    conn = get_conn()
    try:
        if github_events.healthy():
            row = conn.execute(
                "SELECT *, checked_at + CASE WHEN substr(repo, 1, instr(repo, '/') - 1) = ? COLLATE NOCASE "
                "AND last_error='' THEN 86400 ELSE ? END AS due FROM repos "
                "WHERE enabled=1 AND is_local=0 AND checked_at>0 AND event_pending=0 ORDER BY due, id LIMIT 1",
                (github_events.GITHUB_OWNER, period),
            ).fetchone()
        else:
            row = conn.execute(
                "SELECT *, COUNT(*) OVER () AS enabled_count FROM repos WHERE enabled=1 AND is_local=0 "
                "AND checked_at>0 AND event_pending=0 ORDER BY checked_at, id LIMIT 1"
            ).fetchone()
    finally:
        conn.close()
    if not row:
        return 60
    if "due" in row.keys():
        delay = row["due"] - time.time()
        if delay > 0:
            return min(delay, 60)
        sync_repo(row)
        return 1
    interval = period / row["enabled_count"]
    start = time.monotonic()
    sync_repo(row)
    return max(1.0, interval - (time.monotonic() - start))


def next_event():
    conn = get_conn()
    try:
        return conn.execute("SELECT id FROM repos WHERE enabled=1 AND is_local=0 "
                            "AND (event_pending=1 OR checked_at=0) ORDER BY event_at, id LIMIT 1").fetchone()
    finally:
        conn.close()


async def event_loop() -> None:
    # Check SQLite before waiting so a restart cannot lose acknowledged messages.
    while True:
        try:
            github_events.pending.clear()
            row = next_event()
            if row:
                await asyncio.to_thread(sync_repo, row, event=True)
            else:
                await github_events.pending.wait()
        except GitHubRateLimit as exc:
            await asyncio.sleep(exc.seconds)
        except Exception:
            await asyncio.sleep(30)


async def watch_loop() -> None:
    while True:
        try:
            delay = await asyncio.to_thread(poll_one)
        except GitHubRateLimit as e:
            delay = e.seconds
        except Exception:  # noqa: BLE001 - keep the loop alive
            delay = 60
        await asyncio.sleep(delay)
