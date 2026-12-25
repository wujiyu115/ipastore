import asyncio
import hashlib
import ipaddress
import json
import os
import secrets
import sqlite3
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from anyio import from_thread
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.security import HTTPBasic, HTTPBasicCredentials
from fastapi.staticfiles import StaticFiles

import db
import github_events
import source
import telegram_bot
import telegram_server
import watcher
from github import API, GitHubRateLimit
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


def proxy_url(value) -> str:
    if not isinstance(value, str):
        raise HTTPException(400, "代理地址必须是字符串")
    value = value.strip()
    if not value:
        return ""
    try:
        url = httpx.URL(value)
        if (url.scheme in ("http", "https", "socks5") and url.host and not url.userinfo
                and (url.scheme != "socks5" or url.port is not None)
                and url.raw_path == b"/" and not url.fragment and not any(c.isspace() for c in value)
                and (url.port is None or 0 < url.port <= 65535)):
            return str(url)
    except (httpx.InvalidURL, ValueError):
        pass
    raise HTTPException(400, "请填写 HTTP、HTTPS 或 SOCKS5 代理地址，不含账号、密码或路径。SOCKS5 需指定端口")


def proxy_flag(value) -> int:
    if value not in (0, 1):
        raise HTTPException(400, "use_proxy 必须是 0 或 1")
    return int(value)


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
        tasks = []
        if not os.getenv("IPASTORE_DISABLE_WATCHER"):
            tasks = [asyncio.create_task(fn()) for fn in (
                watcher.watch_loop, telegram_bot.run, github_events.listen, watcher.event_loop,
            )]
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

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
        data["github_events"] = github_events.status()
        proxy = db.get_setting("proxy_url", None)
        data["proxy_url"] = proxy or ""
        data["proxy_configured"] = proxy is not None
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
        use_proxy = proxy_flag(payload.get("use_proxy", bool(db.get_setting("proxy_url"))))
        conn = db.get_conn()
        try:
            cur = conn.execute("INSERT INTO repos(repo, pattern, use_proxy) VALUES (?,?,?)", (repo, pattern, use_proxy))
            conn.commit()
            row = conn.execute("SELECT * FROM repos WHERE id=?", (cur.lastrowid,)).fetchone()
        except sqlite3.IntegrityError:
            raise HTTPException(400, "该仓库已在监听列表")
        finally:
            conn.close()
        from_thread.run_sync(github_events.pending.set)
        return dict(row)

    @app.patch("/api/repos/{repo_id}", dependencies=[Depends(require_admin)])
    def api_update_repo(repo_id: int, payload: dict):
        fields = {}
        if "enabled" in payload:
            fields["enabled"] = 1 if payload["enabled"] else 0
            if not fields["enabled"]:
                fields.update(event_pending=0, event_at=0)
        if "use_proxy" in payload:
            fields["use_proxy"] = proxy_flag(payload["use_proxy"])
        if "pattern" in payload:
            fields["pattern"] = (payload["pattern"] or "").strip()
        if not fields:
            raise HTTPException(400, "nothing to update")
        row = _row_or_404("id", repo_id)
        if row["is_local"] and "use_proxy" in fields:
            raise HTTPException(400, "只有 GitHub 仓库可以设置下载代理")
        if row["is_local"] and "pattern" in fields:
            raise HTTPException(400, "只有 GitHub 仓库可以设置产物匹配规则")
        conn = db.get_conn()
        try:
            cols = ", ".join(f"{k}=?" for k in fields)
            conn.execute(f"UPDATE repos SET {cols} WHERE id=?", (*fields.values(), repo_id))
            conn.commit()
            row = conn.execute("SELECT * FROM repos WHERE id=?", (repo_id,)).fetchone()
        finally:
            conn.close()
        if row["enabled"] and not row["is_local"] and not row["checked_at"]:
            from_thread.run_sync(github_events.pending.set)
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
            raise HTTPException(400, "请从原来源发送或上传新的 IPA 更新此应用")
        await asyncio.to_thread(watcher.sync_repo, row)
        return dict(_row_or_404("id", repo_id))

    @app.post("/api/refresh", dependencies=[Depends(require_admin)])
    async def api_refresh_all():
        await asyncio.to_thread(watcher.sync_all)
        return list_repos()

    @app.get("/api/telegram", dependencies=[Depends(require_admin)])
    def api_telegram():
        return telegram_bot.status()

    @app.put("/api/telegram", dependencies=[Depends(require_admin)])
    async def api_save_telegram(payload: dict):
        try:
            cfg = telegram_bot.validate(payload)
        except (ValueError, telegram_server.ServerError) as e:
            raise HTTPException(400, str(e)) from e
        if cfg != telegram_bot.config():
            db.set_setting("telegram", json.dumps(cfg))
            db.set_setting("telegram_status", "正在应用设置")
            telegram_server.restart.set()
        return telegram_bot.status()

    @app.post("/api/telegram/restart", dependencies=[Depends(require_admin)])
    async def api_restart_telegram():
        if not telegram_bot.config()["enabled"]:
            raise HTTPException(400, "请先启用机器人")
        db.set_setting("telegram_status", "正在重启 Bot API")
        telegram_server.restart.set()
        return {"ok": True}

    @app.post("/api/telegram/test", dependencies=[Depends(require_admin)])
    async def api_test_telegram(payload: dict):
        try:
            cfg = telegram_bot.validate({**payload, "enabled": False})
            telegram_bot.check_credentials(cfg)
            async with telegram_server.test_connection(cfg), httpx.AsyncClient(trust_env=False) as client:
                me = await telegram_bot.call(client, cfg, "getMe")
            return {"username": me["username"]}
        except ValueError as e:
            raise HTTPException(400, str(e)) from e
        except (telegram_bot.BotError, telegram_server.ServerError) as e:
            raise HTTPException(502, str(e)) from e
        except OSError as e:
            raise HTTPException(502, "本地 Bot API 启动失败，请检查镜像和目录权限") from e

    @app.get("/api/settings", dependencies=[Depends(require_admin)])
    def api_get_settings():
        return settings_payload()

    @app.post("/api/settings/test-proxy", dependencies=[Depends(require_admin)])
    def api_test_proxy(payload: dict):
        url = proxy_url(payload.get("proxy_url", ""))
        if not url:
            raise HTTPException(400, "请先填写代理地址")
        try:
            response = httpx.get(API + "/", proxy=url, trust_env=False, timeout=8)
            response.raise_for_status()
        except httpx.HTTPError as e:
            raise HTTPException(502, f"代理访问 GitHub 失败（{type(e).__name__}）") from e
        return {"ok": True}

    @app.put("/api/settings", dependencies=[Depends(require_admin)])
    async def api_put_settings(payload: dict):
        address = proxy_url(payload["proxy_url"]) if "proxy_url" in payload else None
        if "github_events" in payload:
            try:
                github_events.save(payload["github_events"])
            except ValueError as exc:
                raise HTTPException(400, str(exc)) from exc
        if address is not None:
            changed = address != db.get_setting("proxy_url")
            db.set_proxy_url(address)
            if changed and telegram_bot.config()["use_proxy"]:
                telegram_server.restart.set()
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
