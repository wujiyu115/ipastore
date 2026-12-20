import asyncio
import secrets
import shutil
import threading
import time
from pathlib import Path

from db import data_dir, get_conn, get_setting
from github import GitHub, fetch_ipa, newest_candidate
from ipa import parse_ipa

DEFAULT_PATTERN = "ipa,ios"
# 轮询线程和手动刷新可能同时触发，串行化避免写同一个临时目录/覆盖文件
_LOCK = threading.Lock()


def slug(repo: str) -> str:
    return repo.replace("/", "__")


def _update(repo: str, **fields) -> None:
    cols = ", ".join(f"{k}=?" for k in fields)
    conn = get_conn()
    try:
        conn.execute(f"UPDATE repos SET {cols} WHERE repo=?", (*fields.values(), repo))
        conn.commit()
    finally:
        conn.close()


def sync_repo(row, gh=None) -> None:
    with _LOCK:
        _sync_repo(row, gh)


def _sync_repo(row, gh=None) -> None:
    """Check one repo for a newer .ipa and replace the stored copy when found."""
    repo = row["repo"]
    pattern = row["pattern"] or DEFAULT_PATTERN
    own = gh is None
    if own:
        gh = GitHub(get_setting("github_token"))
    work = data_dir() / "tmp" / slug(repo)
    try:
        cand = newest_candidate(gh, repo, pattern)
        if not cand:
            _update(repo, last_error="没有可用的 .ipa 产物（构建未成功或 artifact 已过期），检查 pattern", checked_at=time.time())
            return
        if cand["ref"] == row["last_ref"] and row["ipa_path"] and Path(row["ipa_path"]).exists():
            _update(repo, last_error="", checked_at=time.time())
            return
        shutil.rmtree(work, ignore_errors=True)
        ipa_file = fetch_ipa(gh, cand, work, pattern)
        meta = parse_ipa(ipa_file)
        key = row["download_key"] or secrets.token_hex(16)
        ipa_dir = data_dir() / "ipas" / slug(repo)
        ipa_dir.mkdir(parents=True, exist_ok=True)
        ipa_path = ipa_dir / f"{key}.ipa"
        shutil.move(str(ipa_file), ipa_path)
        icon_path = ""
        if meta.get("icon"):
            icons = data_dir() / "icons"
            icons.mkdir(parents=True, exist_ok=True)
            icon_path = str(icons / f"{key}.png")
            Path(icon_path).write_bytes(meta["icon"])
        now = time.time()
        _update(
            repo,
            last_ref=cand["ref"],
            last_error="",
            checked_at=now,
            bundle_id=meta["bundle_id"],
            app_name=meta["name"],
            version=meta["version"],
            build=meta["build"],
            min_os=meta["min_os"],
            icon_path=icon_path,
            ipa_path=str(ipa_path),
            ipa_size=ipa_path.stat().st_size,
            ipa_date=now,
            download_key=key,
            updated_at=now,
        )
    except Exception as e:  # noqa: BLE001 - any failure is surfaced in the admin UI
        _update(repo, last_error=str(e)[:300], checked_at=time.time())
    finally:
        shutil.rmtree(work, ignore_errors=True)
        if own:
            gh.close()


def sync_all() -> None:
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM repos WHERE enabled=1 ORDER BY id").fetchall()
    finally:
        conn.close()
    for row in rows:
        sync_repo(row)


async def watch_loop() -> None:
    while True:
        try:
            await asyncio.to_thread(sync_all)
        except Exception:  # noqa: BLE001 - keep the loop alive
            pass
        try:
            minutes = float(get_setting("poll_minutes", "30") or 30)
        except ValueError:
            minutes = 30
        await asyncio.sleep(max(60.0, minutes * 60))
