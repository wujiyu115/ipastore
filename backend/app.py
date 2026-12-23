import asyncio
import hashlib
import ipaddress
import os
import secrets
import sqlite3
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles

import db
import source
import watcher
from github import GitHubRateLimit
from ipa import IpaError, web_icon

_basic = HTTPBasic(auto_error=False)
SETTING_KEYS = (
    "source_name",
    "source_identifier",
    "source_message",
    "source_icon",
    "public_base_url",
    "poll_minutes",
    "keep_versions",
)


def is_lan_client(host: str | None) -> bool:
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host.split("%", 1)[0])
    except ValueError:
        return False
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    return ip.is_private or ip.is_loopback or ip.is_link_local


def require_admin(request: Request, credentials: HTTPBasicCredentials | None = Depends(_basic)):
    # Behind caddy the socket peer is always private, so trust the forwarded client IP.
    forwarded = (request.headers.get("x-forwarded-for") or "").split(",")[0].strip()
    host = forwarded or (request.client.host if request.client else "")
    allowed = is_lan_client(host)
    if not allowed:
        password = request.app.state.admin_password
        allowed = bool(credentials and (
            secrets.compare_digest(credentials.username, "admin") and
            secrets.compare_digest(credentials.password.encode(), password.encode())
        ))
    if not allowed:
        raise HTTPException(401, "authentication required",
                            headers={"WWW-Authenticate": 'Basic realm="IPASTORE"'})
    if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get("sec-fetch-site") in {
        "cross-site", "same-site"
    }:
        raise HTTPException(403, "cross-origin edit denied")


def public_base(request: Request) -> str:
    configured = db.get_setting("public_base_url").strip().rstrip("/")
    if configured:
        return configured
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme).split(",")[0].strip()
    host = request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc
    return f"{proto}://{host}"


def _version_or_404(key: str):
    conn = db.get_conn()
    try:
        row = conn.execute("SELECT * FROM versions WHERE download_key=?", (key,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(404, "not found")
    return row


def _row_or_404(where: str, value):
    conn = db.get_conn()
    try:
        row = conn.execute(f"SELECT * FROM repos WHERE {where}=?", (value,)).fetchone()
    finally:
        conn.close()
    if not row:
        raise HTTPException(404, "not found")
    return row


def create_app() -> FastAPI:
    db.init_db()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = None
        if not os.getenv("IPASTORE_DISABLE_WATCHER"):
            task = asyncio.create_task(watcher.watch_loop())
        yield
        if task:
            task.cancel()

    app = FastAPI(title="IPA Store", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware, allow_origins=["*"], allow_credentials=False,
        allow_methods=["*"], allow_headers=["*"])
    app.state.admin_password = os.getenv("IPASTORE_ADMIN_PASSWORD") or db.get_or_create_setting(
        "admin_password", secrets.token_urlsafe(18))

    @app.exception_handler(GitHubRateLimit)
    async def rate_limited(request: Request, exc: GitHubRateLimit):
        return JSONResponse({"detail": str(exc)}, status_code=429, headers={"Retry-After": str(exc.seconds)})

    @app.get("/healthz")
    def health():
        return {"status": "ok"}

    # ---- public: source feed + ipa/icon downloads ----

    @app.get("/source.json")
    def source_json(request: Request):
        return source.build_source(public_base(request))

    @app.get("/dl/{key}/{filename}")
    def download(key: str, filename: str):
        row = _version_or_404(key)
        path = db.file_path(row["ipa_path"]) if row["ipa_path"] else None
        if not path or not path.exists():
            raise HTTPException(404, "not found")
        return FileResponse(path, media_type="application/octet-stream",
                            filename=f"{row['app_name'] or 'app'}.ipa")

    @app.get("/icon/{key}.png")
    def icon(key: str):
        row = _version_or_404(key)
        path = db.file_path(row["icon_path"]) if row["icon_path"] else None
        if not path or not path.exists():
            raise HTTPException(404, "not found")
        return Response(web_icon(path.read_bytes()), media_type="image/png",
                        headers={"Cache-Control": "private, max-age=86400"})

    # ---- admin API ----

    def list_repos():
        conn = db.get_conn()
        try:
            rows = conn.execute(
                "SELECT r.*, "
                "(SELECT COUNT(*) FROM versions v WHERE v.repo=r.repo) AS versions_count, "
                "(SELECT COALESCE(SUM(v.ipa_size),0) FROM versions v WHERE v.repo=r.repo) AS versions_size "
                "FROM repos r ORDER BY r.id"
            ).fetchall()
        finally:
            conn.close()
        return {"repos": [dict(r) for r in rows]}

    def settings_payload() -> dict:
        data = {k: db.get_setting(k) for k in SETTING_KEYS}
        data["keep_versions"] = data["keep_versions"] or str(db.keep_versions())
        data["github_token_set"] = bool(db.get_setting("github_token"))
        return data

    @app.get("/api/repos", dependencies=[Depends(require_admin)])
    def api_list_repos():
        return list_repos()

    @app.post("/api/upload", dependencies=[Depends(require_admin)])
    async def api_upload(request: Request):
        if request.headers.get("content-type") != "application/octet-stream":
            raise HTTPException(415, "请上传 IPA 文件")
        digest = hashlib.sha256()
        with tempfile.TemporaryDirectory(dir=db.data_dir()) as tmp:
            path = Path(tmp) / "upload.ipa"
            with path.open("wb") as out:
                async for chunk in request.stream():
                    digest.update(chunk)
                    await asyncio.to_thread(out.write, chunk)
            try:
                return await asyncio.to_thread(watcher.store_ipa, path, {"ref": "upload:" + digest.hexdigest()})
            except IpaError as e:
                raise HTTPException(400, str(e)) from e

    @app.post("/api/repos", dependencies=[Depends(require_admin)])
    def api_add_repo(payload: dict):
        repo = (payload.get("repo") or "").strip()
        for prefix in ("https://github.com/", "http://github.com/", "github.com/"):
            if repo.startswith(prefix):
                repo = repo[len(prefix):]
        repo = repo.strip("/")
        if repo.count("/") != 1 or any(not part for part in repo.split("/")):
            raise HTTPException(400, "repo 格式应为 owner/name")
        pattern = (payload.get("pattern") or watcher.DEFAULT_PATTERN).strip()
        conn = db.get_conn()
        try:
            cur = conn.execute("INSERT INTO repos(repo, pattern) VALUES (?,?)", (repo, pattern))
            conn.commit()
            row = conn.execute("SELECT * FROM repos WHERE id=?", (cur.lastrowid,)).fetchone()
        except sqlite3.IntegrityError:
            raise HTTPException(400, "该仓库已在监听列表")
        finally:
            conn.close()
        return dict(row)

    @app.patch("/api/repos/{repo_id}", dependencies=[Depends(require_admin)])
    def api_update_repo(repo_id: int, payload: dict):
        fields = {}
        if "enabled" in payload:
            fields["enabled"] = 1 if payload["enabled"] else 0
        if "pattern" in payload:
            fields["pattern"] = (payload["pattern"] or "").strip()
        if not fields:
            raise HTTPException(400, "nothing to update")
        row = _row_or_404("id", repo_id)
        if row["is_local"] and "pattern" in fields:
            raise HTTPException(400, "手动上传的应用没有匹配规则")
        conn = db.get_conn()
        try:
            cols = ", ".join(f"{k}=?" for k in fields)
            conn.execute(f"UPDATE repos SET {cols} WHERE id=?", (*fields.values(), repo_id))
            conn.commit()
            row = conn.execute("SELECT * FROM repos WHERE id=?", (repo_id,)).fetchone()
        finally:
            conn.close()
        return dict(row)

    @app.delete("/api/repos/{repo_id}", dependencies=[Depends(require_admin)])
    def api_delete_repo(repo_id: int):
        row = _row_or_404("id", repo_id)
        conn = db.get_conn()
        try:
            for v in conn.execute("SELECT ipa_path, icon_path FROM versions WHERE repo=?", (row["repo"],)).fetchall():
                for field in ("ipa_path", "icon_path"):
                    if v[field]:
                        db.file_path(v[field]).unlink(missing_ok=True)
            conn.execute("DELETE FROM versions WHERE repo=?", (row["repo"],))
            conn.execute("DELETE FROM repos WHERE id=?", (repo_id,))
            conn.commit()
        finally:
            conn.close()
        return {"ok": True}

    @app.post("/api/repos/{repo_id}/refresh", dependencies=[Depends(require_admin)])
    async def api_refresh_repo(repo_id: int):
        row = _row_or_404("id", repo_id)
        if row["is_local"]:
            raise HTTPException(400, "请上传新的 IPA 更新此应用")
        await asyncio.to_thread(watcher.sync_repo, row)
        return dict(_row_or_404("id", repo_id))

    @app.post("/api/refresh", dependencies=[Depends(require_admin)])
    async def api_refresh_all():
        await asyncio.to_thread(watcher.sync_all)
        return list_repos()

    @app.get("/api/settings", dependencies=[Depends(require_admin)])
    def api_get_settings():
        return settings_payload()

    @app.put("/api/settings", dependencies=[Depends(require_admin)])
    def api_put_settings(payload: dict):
        for key in SETTING_KEYS:
            if key in payload:
                db.set_setting(key, str(payload[key] or ""))
        if payload.get("clear_github_token"):
            db.delete_setting("github_token")
        elif payload.get("github_token"):
            db.set_setting("github_token", str(payload["github_token"]).strip())
        return settings_payload()

    # ---- SPA ----

    static_folder = os.getenv("FRONTEND") or os.path.join(os.path.dirname(os.path.abspath(__file__)), "../frontend/dist")
    if os.path.exists(static_folder):
        static_assets = os.path.join(static_folder, "assets")
        if os.path.exists(static_assets):
            app.mount("/assets", StaticFiles(directory=static_assets), name="assets")

        @app.get("/{full_path:path}", dependencies=[Depends(require_admin)])
        async def serve_spa(full_path: str):
            if full_path.startswith("api/"):
                return JSONResponse({"message": "Not Found"}, status_code=404)
            if ".." in full_path or full_path.startswith("/") or "\\" in full_path:
                return JSONResponse({"message": "Access Denied"}, status_code=403)
            file_path = os.path.join(static_folder, full_path)
            real = os.path.realpath(file_path)
            root = os.path.realpath(static_folder)
            if real != root and not real.startswith(root + os.sep):
                return JSONResponse({"message": "Access Denied"}, status_code=403)
            if os.path.isfile(file_path):
                return FileResponse(file_path)
            index_path = os.path.join(static_folder, "index.html")
            if os.path.exists(index_path):
                return FileResponse(index_path, media_type="text/html")
            return JSONResponse({"message": "Frontend not found"}, status_code=404)

    return app


app = create_app()
