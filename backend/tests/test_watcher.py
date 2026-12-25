import io
import zipfile

import pytest

import db
import source
import watcher
from github import GitHubError, GitHubRateLimit
from helpers import make_ipa


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    db.init_db()
    conn = db.get_conn()
    conn.execute("INSERT INTO repos(repo, pattern) VALUES ('me/app', 'ipa,ios')")
    conn.commit()
    conn.close()
    return tmp_path


def _row(repo="me/app"):
    conn = db.get_conn()
    try:
        return dict(conn.execute("SELECT * FROM repos WHERE repo=?", (repo,)).fetchone())
    finally:
        conn.close()


def _versions(repo="me/app"):
    conn = db.get_conn()
    try:
        return [dict(r) for r in conn.execute("SELECT * FROM versions WHERE repo=? ORDER BY id", (repo,)).fetchall()]
    finally:
        conn.close()


class SyncGH:
    """Fake GitHub: one candidate artifact, id configurable to simulate new builds."""

    def __init__(self, artifact_zip: bytes, ts="2026-02-01T00:00:00Z", artifact_id=2):
        self.artifact_zip = artifact_zip
        self.ts = ts
        self.artifact_id = artifact_id
        self.download_calls = 0
        self.calls = []

    credential = b"sync-test"

    def get(self, path, cache=None):
        self.calls.append(path)
        if "/releases" in path:
            return []
        if path.endswith("/actions/runs/1"):
            return {"conclusion": "success"}
        if "/actions/artifacts?" in path:
            return {"artifacts": [{"id": self.artifact_id, "name": "App-iOS", "expired": False,
                                   "workflow_run": {"id": 1, "head_sha": "abcdef1234567890"},
                                   "created_at": self.ts,
                                   "archive_download_url": f"https://api/zip/{self.artifact_id}"}]}
        raise AssertionError(path)

    def download(self, url, dest, accept=""):
        self.download_calls += 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.artifact_zip)


def _artifact_zip(tmp_path, version="9.9.9") -> bytes:
    ipa = make_ipa(tmp_path / "src.ipa", bundle_id="com.trail.nex", name="TrailNex", version=version)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(ipa, "TrailNex.ipa")
    return buf.getvalue()


def test_sync_repo_stores_ipa_and_metadata(env, monkeypatch):
    gh = SyncGH(_artifact_zip(env))
    monkeypatch.setattr(watcher.time, "time", lambda: 1769904065)
    watcher.sync_repo(_row(), gh=gh)
    row = _row()
    assert row["last_error"] == ""
    assert row["bundle_id"] == "com.trail.nex"
    assert row["app_name"] == "TrailNex"
    assert row["version"] == "9.9.9"
    assert row["last_ref"] == "artifact:2"
    assert row["download_key"]
    assert row["ipa_size"] > 0
    assert (db.data_dir() / row["ipa_path"]).stat().st_size > 0
    assert (db.data_dir() / row["icon_path"]).read_bytes() == b"png-bytes"
    versions = _versions()
    assert len(versions) == 1
    assert versions[0]["download_key"] == row["download_key"]
    assert versions[0]["version"] == "9.9.9"
    app = source.build_source("https://ipa.example.com")["apps"][0]
    assert app["versionDate"] == "2026-02-01T08:00:00+08:00"
    assert app["versionDescription"].splitlines() == [
        "更新时间：2026-02-01 08:01:05（北京时间）",
        "构建时间：2026-02-01 08:00:00（北京时间）",
        f"Build {row['build']} · 提交：abcdef1",
    ]


def test_sync_repo_skips_unchanged_ref(env):
    gh = SyncGH(_artifact_zip(env))
    queued = _row()
    watcher.sync_repo(queued, gh=gh)
    assert len(gh.calls) == 3
    original = _row()
    conn = db.get_conn()
    conn.execute("ALTER TABLE versions DROP COLUMN artifact_time")
    conn.execute("ALTER TABLE versions DROP COLUMN revision")
    conn.commit()
    conn.close()
    db.init_db()
    gh.calls.clear()
    watcher.sync_repo(queued, gh=gh)
    assert len(gh.calls) == 2
    assert gh.download_calls == 1
    assert len(_versions()) == 1
    assert _versions()[0]["revision"] == "abcdef1234567890"
    assert _versions()[0]["artifact_time"] == gh.ts
    assert _row()["download_key"] == original["download_key"]
    assert _row()["ipa_date"] == original["ipa_date"]


def test_poll_one_staggers_enabled_repos_and_accounts_for_sync_time(env, monkeypatch):
    conn = db.get_conn()
    conn.execute("INSERT INTO repos(repo, enabled) VALUES ('me/off', 0)")
    conn.executemany("INSERT INTO repos(repo) VALUES (?)", [(f"me/{n}",) for n in range(9)])
    conn.execute("UPDATE repos SET checked_at=1")
    conn.commit()
    conn.close()
    calls = []

    def sync(row):
        calls.append(row["repo"])
        watcher._update(row["repo"], checked_at=100)

    monkeypatch.setattr(watcher, "sync_repo", sync)
    monkeypatch.setattr(watcher.time, "monotonic", iter([10, 12, 190, 195]).__next__)
    assert watcher.poll_one() == 178
    assert calls == ["me/app"]
    assert watcher.poll_one() == 175
    assert calls == ["me/app", "me/0"]


def test_rate_limit_keeps_repo_due_for_retry(env):
    class LimitedGH:
        credential = b"limited-test"

        def get(self, path, cache=None):
            raise GitHubRateLimit(120)

    with pytest.raises(GitHubRateLimit):
        watcher.sync_repo(_row(), gh=LimitedGH())
    assert _row()["checked_at"] == 0
    assert _row()["last_error"] == ""


def test_sync_all_reuses_and_closes_clients_by_route(env, monkeypatch):
    db.set_proxy_url("http://proxy.test:8080")
    conn = db.get_conn()
    conn.execute("INSERT INTO repos(repo, use_proxy) VALUES ('me/second', 1), ('me/direct', 0)")
    conn.commit()
    conn.close()
    clients = []

    class EmptyGH:
        credential = b"empty-test"

        def __init__(self, token, *, proxy):
            clients.append(self)
            self.proxy = proxy
            self.calls = []
            self.closed = False

        def get(self, path, cache=None):
            assert not self.closed
            self.calls.append(path)
            return [] if "/releases?" in path else {"artifacts": []}

        def close(self):
            self.closed = True

    monkeypatch.setattr(watcher, "GitHub", EmptyGH)
    watcher.sync_all()
    proxied, direct = clients
    assert proxied.proxy == "http://proxy.test:8080" and len(proxied.calls) == 4
    assert direct.proxy is None and len(direct.calls) == 2
    assert all("me/direct" in path for path in direct.calls)
    assert proxied.closed and direct.closed


def test_poll_and_download_use_saved_route_without_direct_retry(env, monkeypatch):
    import httpx

    stale = _row()
    db.set_proxy_url("http://proxy.test:8080")
    routes = []

    class ProxiedGH(SyncGH):
        def __init__(self, token, *, proxy):
            routes.append(proxy)
            super().__init__(_artifact_zip(env))

        def download(self, url, dest, accept=""):
            raise httpx.ProxyError("proxy offline")

        def close(self):
            pass

    monkeypatch.setattr(watcher, "GitHub", ProxiedGH)
    watcher.sync_repo(stale)
    assert "代理请求失败" in _row()["last_error"]
    watcher.poll_one()
    assert routes == ["http://proxy.test:8080"] * 2
    db.set_proxy_url("")
    watcher.poll_one()
    assert "填写代理地址" in _row()["last_error"]
    assert len(routes) == 2


def test_sync_repo_records_error(env):
    class BrokenGH:
        credential = b"error-test"

        def get(self, path, cache=None):
            raise GitHubError("GitHub API 404: Not Found")

    watcher.sync_repo(_row(), gh=BrokenGH())
    row = _row()
    assert "404" in row["last_error"]
    assert row["ipa_path"] == ""


def test_keeps_n_versions_and_prunes_old_files(env):
    db.set_setting("keep_versions", "2")
    for i, ver in enumerate(("1.0.0", "2.0.0", "3.0.0")):
        gh = SyncGH(_artifact_zip(env, ver), artifact_id=i + 1, ts=f"2026-02-0{i + 1}T00:00:00Z")
        watcher.sync_repo(_row(), gh=gh)
    versions = _versions()
    assert [v["version"] for v in versions] == ["2.0.0", "3.0.0"]
    for v in versions:
        assert (db.data_dir() / v["ipa_path"]).exists()
        assert (db.data_dir() / v["icon_path"]).exists()
    assert len(list((db.data_dir() / "ipas" / "me__app").glob("*.ipa"))) == 2
    assert len(list((db.data_dir() / "icons").glob("*.png"))) == 2
    assert _row()["version"] == "3.0.0"


def test_keep_versions_default_is_three(env):
    assert db.keep_versions() == 3
    db.set_setting("keep_versions", "0")
    assert db.keep_versions() == 1
    db.set_setting("keep_versions", "abc")
    assert db.keep_versions() == 3
