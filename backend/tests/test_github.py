import io
import zipfile

import httpx
import pytest

import github
from github import GitHub, GitHubError, GitHubRateLimit, fetch_ipa, match_pattern, newest_candidate


RELEASES = "/repos/me/app/releases?per_page=5"
ARTIFACTS = "/repos/me/app/actions/artifacts?per_page=100&page="
RUN = "/repos/me/app/actions/runs/"


class FakeGH:
    def __init__(self, routes=None, downloads=None):
        self.routes = routes or {}
        self.downloads = downloads or {}
        self.calls = []

    credential = b"fake-test"

    def get(self, path, cache=None):
        self.calls.append(path)
        return self.routes[path]

    def download(self, url, dest, accept=""):
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(self.downloads[url])


def artifact(art_id, run_id, name="App-iOS", expired=False):
    return {"id": art_id, "name": name, "expired": expired, "workflow_run": {"id": run_id},
            "created_at": "2026-02-01T00:00:00Z", "archive_download_url": f"https://api/zip/{art_id}"}


def release(updated_at):
    return {"assets": [{"id": 1, "name": "app.ipa", "url": "https://api/assets/1", "updated_at": updated_at}]}


@pytest.fixture
def clock(monkeypatch):
    from types import SimpleNamespace

    sleeps = []
    github._repo_cache.cache_clear()
    monkeypatch.setattr(github, "_resume_at", 0)
    monkeypatch.setattr(github, "_next_request", 0)
    monkeypatch.setattr(github, "time", SimpleNamespace(time=lambda: 1000, monotonic=lambda: 10, sleep=sleeps.append))
    return sleeps


@pytest.mark.parametrize("proxy", [None, "http://proxy.test:8887"])
def test_github_uses_only_selected_proxy(monkeypatch, proxy):
    options = {}
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: options.update(kwargs))
    GitHub(proxy=proxy)
    assert options["proxy"] == proxy
    assert options["trust_env"] is False
    assert options["follow_redirects"] is True


def test_pace_across_clients_and_stop_before_quota_runs_out(clock):
    responses = iter([
        httpx.Response(200, json=[]),
        httpx.Response(200, json=[], headers={"X-RateLimit-Remaining": "5", "X-RateLimit-Reset": "1120"}),
    ])
    transport = httpx.MockTransport(lambda request: next(responses))
    first = GitHub(transport=transport)
    second = GitHub(transport=transport)
    try:
        first.get("/first")
        second.get("/second")
        assert clock == [1]
        with pytest.raises(GitHubRateLimit) as error:
            first.get("/blocked")
        assert error.value.seconds == 121
    finally:
        first.close()
        second.close()


@pytest.mark.parametrize("status,headers,message,wait", [
    (429, {"Retry-After": "90"}, "slow down", 90),
    (403, {}, "secondary rate limit", 60),
    (403, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "1500"}, "API rate limit exceeded", 501),
])
def test_rate_limit_pauses_further_requests(clock, status, headers, message, wait):
    responses = iter([httpx.Response(status, headers=headers, json={"message": message})])
    gh = GitHub(transport=httpx.MockTransport(lambda request: next(responses)))
    try:
        for _ in range(2):
            with pytest.raises(GitHubRateLimit) as error:
                gh.get("/repos/me/app/actions/artifacts")
            assert error.value.seconds == wait
    finally:
        gh.close()


def test_unchanged_lists_skip_deeper_pages_across_clients(clock, monkeypatch):
    calls = []
    pages = {
        RELEASES: [],
        ARTIFACTS + "1": {"total_count": 101, "artifacts": [artifact(i, i, "apk") for i in range(100)]},
        ARTIFACTS + "2": {"total_count": 101, "artifacts": [dict(artifact(1, 1), expires_at="2030-01-01T00:00:00Z")]},
        RUN + "1": {"conclusion": "success"},
    }

    def respond(request):
        path = request.url.raw_path.decode()
        calls.append((path, request.headers.get("If-None-Match")))
        if calls[-1][1] == '"v1"':
            return httpx.Response(304)
        return httpx.Response(200, json=pages[path], headers={"ETag": '"v1"'})

    def poll(token, pattern, fresh=False):
        calls.clear()
        gh = GitHub(token, httpx.MockTransport(respond))
        try:
            return newest_candidate(gh, "me/app", pattern, fresh=fresh)
        finally:
            gh.close()

    assert poll("first", "ios")["ref"] == "artifact:1"
    assert len(calls) == 4
    assert poll("first", "ios")["ref"] == "artifact:1"
    assert calls == [(RELEASES, '"v1"'), (ARTIFACTS + "1", '"v1"')]
    assert poll("first", "ios", fresh=True)["ref"] == "artifact:1"
    assert (ARTIFACTS + "2", None) in calls
    monkeypatch.setattr(github.time, "time", lambda: 1000 + github.SCAN_CACHE_SECONDS)
    assert poll("first", "ios")["ref"] == "artifact:1"
    assert (ARTIFACTS + "2", None) in calls
    assert poll("first", "other") is None
    assert calls[-1] == (ARTIFACTS + "2", None)
    assert poll("second", "ios")["ref"] == "artifact:1"
    assert all(etag is None for _, etag in calls)


def test_unchanged_lists_recheck_pending_run_and_notice_new_artifact(clock):
    responses = iter([
        httpx.Response(200, json=[], headers={"ETag": "r"}),
        httpx.Response(200, json={"artifacts": [artifact(1, 1)]}, headers={"ETag": "a"}),
        httpx.Response(200, json={"conclusion": None}),
        httpx.Response(304), httpx.Response(304), httpx.Response(200, json={"conclusion": "success"}),
        httpx.Response(304), httpx.Response(200, json={"artifacts": [artifact(2, 2)]}, headers={"ETag": "b"}),
        httpx.Response(200, json={"conclusion": "success"}),
    ])
    gh = GitHub(transport=httpx.MockTransport(lambda request: next(responses)))
    try:
        assert newest_candidate(gh, "me/app", "ios") is None
        assert newest_candidate(gh, "me/app", "ios")["ref"] == "artifact:1"
        assert newest_candidate(gh, "me/app", "ios")["ref"] == "artifact:2"
    finally:
        gh.close()


def test_match_pattern_any_value():
    assert match_pattern("TrailNex-iOS", "ipa,ios")
    assert match_pattern("app.ipa", "ipa,ios")
    assert not match_pattern("app-apk", "ipa,ios")
    assert match_pattern("anything", "")


def test_newest_candidate_picks_newer_artifact_over_release():
    gh = FakeGH({
        RELEASES: [release("2026-01-01T00:00:00Z")],
        ARTIFACTS + "1": {"artifacts": [artifact(77, 9), artifact(76, 8)]},
        RUN + "9": {"conclusion": "success"},
    })
    cand = newest_candidate(gh, "me/app", "ipa,ios")
    assert cand["ref"] == "artifact:77"
    assert cand["kind"] == "artifact"


def test_paginate_past_unrelated_artifacts_and_check_only_matching_runs():
    gh = FakeGH({
        RELEASES: [],
        ARTIFACTS + "1": {"total_count": 106, "artifacts": [artifact(i, i, "App-apk") for i in range(106, 6, -1)]},
        ARTIFACTS + "2": {"total_count": 106, "artifacts": [
            artifact(6, 5, expired=True), artifact(5, 4), artifact(4, 4),
            artifact(3, 3), artifact(2, 2), artifact(1, 1),
        ]},
        RUN + "4": {"conclusion": "failure"},
        RUN + "3": {"conclusion": None},
        RUN + "2": {"conclusion": "success"},
    })
    assert newest_candidate(gh, "me/app", "ipa,ios")["ref"] == "artifact:2"
    assert gh.calls == [RELEASES, ARTIFACTS + "1", ARTIFACTS + "2", RUN + "4", RUN + "3", RUN + "2"]


def test_newer_release_stops_pagination_before_run_lookup():
    gh = FakeGH({
        RELEASES: [release("2026-03-01T00:00:00Z")],
        ARTIFACTS + "1": {"total_count": 200, "artifacts": [artifact(i, i) for i in range(100)]},
    })
    assert newest_candidate(gh, "me/app", "ipa,ios")["ref"] == "release:1"
    assert len(gh.calls) == 2


def test_newest_candidate_none_when_nothing_matches():
    gh = FakeGH({
        RELEASES: [],
        ARTIFACTS + "1": {"total_count": 100, "artifacts": [artifact(i, i, "apk") for i in range(100)]},
    })
    assert newest_candidate(gh, "me/app", "ipa,ios") is None
    assert len(gh.calls) == 2


def test_fetch_ipa_release_asset(tmp_path):
    gh = FakeGH(downloads={"https://api/assets/1": b"REAL-IPA"})
    out = fetch_ipa(gh, {"kind": "release", "url": "https://api/assets/1"}, tmp_path, "ipa")
    assert out.read_bytes() == b"REAL-IPA"


def test_fetch_ipa_extracts_from_artifact_zip(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("build/App.ipa", b"ARTIFACT-IPA")
    gh = FakeGH(downloads={"https://api/zip/77": buf.getvalue()})
    out = fetch_ipa(gh, {"kind": "artifact", "url": "https://api/zip/77"}, tmp_path, "ipa")
    assert out.read_bytes() == b"ARTIFACT-IPA"


def test_fetch_ipa_artifact_without_ipa_raises(tmp_path):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("app.apk", b"apk")
    gh = FakeGH(downloads={"https://api/zip/1": buf.getvalue()})
    with pytest.raises(GitHubError):
        fetch_ipa(gh, {"kind": "artifact", "url": "https://api/zip/1"}, tmp_path, "ipa")
