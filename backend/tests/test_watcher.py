import io
import zipfile

import pytest

import db
import watcher
from github import GitHubError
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


class SyncGH:
    """Fake GitHub: fixed candidate + downloads counting."""

    def __init__(self, artifact_zip: bytes, ts="2026-02-01T00:00:00Z"):
        self.artifact_zip = artifact_zip
        self.ts = ts
        self.download_calls = 0
        self.candidate_calls = 0

    def get(self, path):
        if "/releases" in path:
            return []
        if "/actions/runs?" in path:
            return {"workflow_runs": [{"id": 1, "updated_at": self.ts}]}
        if "/artifacts" in path:
            return {"artifacts": [{"id": 2, "name": "App-iOS", "expired": False,
                                   "created_at": self.ts, "archive_download_url": "https://api/zip/2"}]}
        raise AssertionError(path)

    def download(self, url, dest, accept=""):
        self.download_calls += 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.artifact_zip)


def _artifact_zip(tmp_path) -> bytes:
    ipa = make_ipa(tmp_path / "src.ipa", bundle_id="com.trail.nex", name="TrailNex", version="9.9.9")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(ipa, "TrailNex.ipa")
    return buf.getvalue()


def test_sync_repo_stores_ipa_and_metadata(env):
    gh = SyncGH(_artifact_zip(env))
    watcher.sync_repo(_row(), gh=gh)
    row = _row()
    assert row["last_error"] == ""
    assert row["bundle_id"] == "com.trail.nex"
    assert row["app_name"] == "TrailNex"
    assert row["version"] == "9.9.9"
    assert row["last_ref"] == "artifact:2"
    assert row["download_key"]
    assert row["ipa_size"] > 0
    assert open(row["ipa_path"], "rb").read()
    assert open(row["icon_path"], "rb").read() == b"png-bytes"


def test_sync_repo_skips_unchanged_ref(env):
    gh = SyncGH(_artifact_zip(env))
    watcher.sync_repo(_row(), gh=gh)
    watcher.sync_repo(_row(), gh=gh)
    assert gh.download_calls == 1


def test_sync_repo_records_error(env):
    class BrokenGH:
        def get(self, path):
            raise GitHubError("GitHub API 404: Not Found")

    watcher.sync_repo(_row(), gh=BrokenGH())
    row = _row()
    assert "404" in row["last_error"]
    assert row["ipa_path"] == ""
