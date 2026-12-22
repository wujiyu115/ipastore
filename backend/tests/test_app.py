import importlib
import json

import pytest


def _client(tmp_path, monkeypatch, forwarded_for="192.168.31.50", auth=None):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True, exist_ok=True)
    (dist / "index.html").write_text("<html>spa</html>", encoding="utf-8")
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("IPASTORE_ADMIN_PASSWORD", "test-admin")
    monkeypatch.setenv("IPASTORE_DISABLE_WATCHER", "1")
    monkeypatch.setenv("FRONTEND", str(dist))
    import db
    importlib.reload(db)
    db.init_db()
    import app as appmod
    importlib.reload(appmod)
    from fastapi.testclient import TestClient

    class _ForceClient:
        def __init__(self, target):
            self.target = target

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope = {**scope, "client": ("testclient", 50000)}
                if forwarded_for:
                    scope["headers"] = [*scope["headers"], (b"x-forwarded-for", forwarded_for.encode())]
            await self.target(scope, receive, send)

    c = TestClient(_ForceClient(appmod.app))
    if auth:
        c.auth = auth
    return c


def test_healthz_and_public_source(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch, forwarded_for="8.8.8.8")
    assert c.get("/healthz").json() == {"status": "ok"}
    r = c.get("/source.json")
    assert r.status_code == 200
    assert r.json()["apps"] == []


def test_admin_requires_auth_for_public_client(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch, forwarded_for="8.8.8.8")
    assert c.get("/api/repos").status_code == 401
    assert c.get("/api/settings").status_code == 401
    c.auth = ("admin", "test-admin")
    assert c.get("/api/repos").status_code == 200


def test_admin_allowed_for_lan_client(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch, forwarded_for="192.168.31.50")
    assert c.get("/api/repos").status_code == 200


def test_add_update_delete_repo(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    r = c.post("/api/repos", json={"repo": "https://github.com/me/app", "pattern": "ipa,ios"})
    assert r.status_code == 200
    repo = r.json()
    assert repo["repo"] == "me/app"
    assert c.post("/api/repos", json={"repo": "me/app"}).status_code == 400
    assert c.post("/api/repos", json={"repo": "bad"}).status_code == 400

    r = c.patch(f"/api/repos/{repo['id']}", json={"enabled": False, "pattern": "ipa"})
    assert r.json()["enabled"] == 0 and r.json()["pattern"] == "ipa"
    assert c.delete(f"/api/repos/{repo['id']}").json() == {"ok": True}
    assert c.get("/api/repos").json()["repos"] == []


def test_settings_hides_token(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    r = c.put("/api/settings", json={"source_name": "我的源", "github_token": "ghp_secret"})
    body = r.json()
    assert body["source_name"] == "我的源"
    assert body["github_token_set"] is True
    assert "github_token" not in body
    r = c.put("/api/settings", json={"clear_github_token": True})
    assert r.json()["github_token_set"] is False


def test_manual_refresh_reports_rate_limit(tmp_path, monkeypatch):
    import watcher
    from github import GitHubRateLimit

    def limited():
        raise GitHubRateLimit(90)

    c = _client(tmp_path, monkeypatch)
    monkeypatch.setattr(watcher, "sync_all", limited)
    result = c.post("/api/refresh")
    assert result.status_code == 429
    assert result.headers["Retry-After"] == "90"
    assert "90 秒" in result.json()["detail"]


def test_refresh_without_repo_404(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    assert c.post("/api/repos/999/refresh").status_code == 404


def test_download_and_icon_endpoints(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    import db
    data = db.data_dir()
    (data / "ipas").mkdir(parents=True, exist_ok=True)
    (data / "ipas" / "a.ipa").write_bytes(b"IPA-BYTES")
    (data / "icons").mkdir(parents=True, exist_ok=True)
    (data / "icons" / "a.png").write_bytes(b"PNG")
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO versions(repo, ref, download_key, app_name, ipa_path, icon_path) VALUES ('me/app','artifact:1',?,?,?,?)",
        ("k" * 16, "Demo", "ipas/a.ipa", "icons/a.png"),
    )
    conn.commit()
    conn.close()
    r = c.get(f"/dl/{'k' * 16}/Demo.ipa")
    assert r.status_code == 200 and r.content == b"IPA-BYTES"
    r = c.get(f"/icon/{'k' * 16}.png")
    assert r.status_code == 200 and r.content == b"PNG"
    assert c.get("/dl/unknown/Demo.ipa").status_code == 404


def test_settings_keep_versions(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    assert c.get("/api/settings").json()["keep_versions"] == "3"
    assert c.put("/api/settings", json={"keep_versions": "5"}).json()["keep_versions"] == "5"


def test_migrates_legacy_absolute_paths_into_versions(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "cache"))
    import db
    db.init_db()
    conn = db.get_conn()
    conn.execute(
        "INSERT INTO repos(repo, last_ref, download_key, app_name, ipa_path, icon_path, ipa_size) "
        "VALUES ('me/app','artifact:9','oldkey','Demo','/old/data/ipas/me__app/x.ipa','/old/data/icons/x.png',10)"
    )
    conn.commit()
    conn.close()
    db.init_db()
    conn = db.get_conn()
    row = conn.execute("SELECT ipa_path, icon_path FROM repos WHERE repo='me/app'").fetchone()
    assert row["ipa_path"] == "ipas/me__app/x.ipa"
    assert row["icon_path"] == "icons/x.png"
    v = conn.execute("SELECT * FROM versions WHERE repo='me/app'").fetchone()
    assert v["download_key"] == "oldkey" and v["ref"] == "artifact:9"
    assert conn.execute("SELECT COUNT(*) c FROM versions").fetchone()["c"] == 1
    conn.close()


def test_spa_fallback_serves_index(tmp_path, monkeypatch):
    c = _client(tmp_path, monkeypatch)
    r = c.get("/some/route")
    assert r.status_code == 200 and "spa" in r.text
    assert c.get("/api/nope").status_code == 404
