from github import fetch_ipa, match_pattern, newest_candidate


class FakeGH:
    def __init__(self, routes=None, downloads=None):
        self.routes = routes or {}
        self.downloads = downloads or {}
        self.download_calls = 0

    def get(self, path):
        return self.routes[path]

    def download(self, url, dest, accept=""):
        self.download_calls += 1
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.downloads[url])


def test_match_pattern_any_value():
    assert match_pattern("TrailNex-iOS", "ipa,ios")
    assert match_pattern("app.ipa", "ipa,ios")
    assert not match_pattern("app-apk", "ipa,ios")
    assert match_pattern("anything", "")


def test_newest_candidate_picks_newer_artifact_over_release():
    gh = FakeGH({
        "/repos/me/app/releases?per_page=5": [
            {"published_at": "2026-01-01T00:00:00Z", "assets": [
                {"id": 1, "name": "app.ipa", "url": "https://api/assets/1", "updated_at": "2026-01-01T00:00:00Z"},
            ]},
        ],
        "/repos/me/app/actions/runs?status=success&per_page=8": {"workflow_runs": [
            {"id": 9, "created_at": "2026-02-01T00:00:00Z", "updated_at": "2026-02-01T00:00:00Z"},
        ]},
        "/repos/me/app/actions/runs/9/artifacts?per_page=30": {"artifacts": [
            {"id": 77, "name": "App-iOS", "expired": False, "created_at": "2026-02-01T00:00:00Z",
             "archive_download_url": "https://api/zip/77"},
            {"id": 78, "name": "App-apk", "expired": False, "created_at": "2026-02-01T00:00:00Z",
             "archive_download_url": "https://api/zip/78"},
        ]},
    })
    cand = newest_candidate(gh, "me/app", "ipa,ios")
    assert cand["ref"] == "artifact:77"
    assert cand["kind"] == "artifact"


def test_newest_candidate_skips_expired_and_older_run():
    gh = FakeGH({
        "/repos/me/app/releases?per_page=5": [],
        "/repos/me/app/actions/runs?status=success&per_page=8": {"workflow_runs": [
            {"id": 2, "updated_at": "2026-02-02T00:00:00Z"},
            {"id": 1, "updated_at": "2026-01-01T00:00:00Z"},
        ]},
        "/repos/me/app/actions/runs/2/artifacts?per_page=30": {"artifacts": [
            {"id": 5, "name": "App-iOS", "expired": True, "created_at": "2026-02-02T00:00:00Z",
             "archive_download_url": "https://api/zip/5"},
        ]},
        "/repos/me/app/actions/runs/1/artifacts?per_page=30": {"artifacts": [
            {"id": 4, "name": "App-iOS", "expired": False, "created_at": "2026-01-01T00:00:00Z",
             "archive_download_url": "https://api/zip/4"},
        ]},
    })
    cand = newest_candidate(gh, "me/app", "ipa,ios")
    assert cand["ref"] == "artifact:4"


def test_newest_candidate_none_when_nothing_matches():
    gh = FakeGH({
        "/repos/me/app/releases?per_page=5": [],
        "/repos/me/app/actions/runs?status=success&per_page=8": {"workflow_runs": []},
    })
    assert newest_candidate(gh, "me/app", "ipa,ios") is None


def test_fetch_ipa_release_asset(tmp_path):
    gh = FakeGH(downloads={"https://api/assets/1": b"REAL-IPA"})
    out = fetch_ipa(gh, {"kind": "release", "url": "https://api/assets/1"}, tmp_path, "ipa")
    assert out.read_bytes() == b"REAL-IPA"


def test_fetch_ipa_extracts_from_artifact_zip(tmp_path):
    import io
    import zipfile

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("build/App.ipa", b"ARTIFACT-IPA")
    gh = FakeGH(downloads={"https://api/zip/77": buf.getvalue()})
    out = fetch_ipa(gh, {"kind": "artifact", "url": "https://api/zip/77"}, tmp_path, "ipa")
    assert out.read_bytes() == b"ARTIFACT-IPA"


def test_fetch_ipa_artifact_without_ipa_raises(tmp_path):
    import io
    import zipfile

    import pytest
    from github import GitHubError

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("app.apk", b"apk")
    gh = FakeGH(downloads={"https://api/zip/1": buf.getvalue()})
    with pytest.raises(GitHubError):
        fetch_ipa(gh, {"kind": "artifact", "url": "https://api/zip/1"}, tmp_path, "ipa")
