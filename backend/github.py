import hashlib
import math
import shutil
import time
import zipfile
from datetime import datetime
from functools import lru_cache
from pathlib import Path

import httpx

API = "https://api.github.com"
UA = "ipastore/1.0"
SCAN_CACHE_SECONDS = 6 * 60 * 60


class GitHubError(Exception):
    pass


class GitHubRateLimit(GitHubError):
    def __init__(self, seconds: int):
        self.seconds = seconds
        super().__init__(f"GitHub 请求额度不足或暂时限流，请 {seconds} 秒后重试")


# Scheduled and manual syncs use the same token and are serialized by watcher._LOCK.
_resume_at = 0.0
_next_request = 0.0


def _pace(request: httpx.Request) -> None:
    global _next_request
    if request.url.host != "api.github.com":
        return
    remaining = math.ceil(_resume_at - time.time())
    if remaining > 0:
        raise GitHubRateLimit(remaining)
    delay = _next_request - time.monotonic()
    if delay > 0:
        time.sleep(delay)
    _next_request = time.monotonic() + 1


def _check_quota(response: httpx.Response) -> None:
    global _resume_at
    if response.request.url.host != "api.github.com":
        return
    headers = response.headers
    now = time.time()
    if int(headers.get("x-ratelimit-remaining", 100)) <= 5:
        _resume_at = max(_resume_at, int(headers.get("x-ratelimit-reset", 0)) + 1)
    if response.status_code not in (403, 429):
        return
    if response.status_code == 429 or "retry-after" in headers or b"rate limit" in response.read().lower():
        _resume_at = max(_resume_at, now + int(headers.get("retry-after", 60)))
    if _resume_at > now:
        raise GitHubRateLimit(math.ceil(_resume_at - now))


def match_pattern(name: str, pattern: str) -> bool:
    pats = [p.strip().lower() for p in (pattern or "").split(",") if p.strip()]
    if not pats:
        return True
    low = (name or "").lower()
    return any(p in low for p in pats)


@lru_cache(maxsize=64)
def _repo_cache(credential: bytes, repo: str) -> dict:
    return {"releases": {}, "artifacts": {}}


class GitHub:
    def __init__(self, token: str = "", transport: httpx.BaseTransport | None = None, *, proxy: str | None = None):
        self.credential = hashlib.sha256(token.encode()).digest()
        headers = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = httpx.Client(
            timeout=120, follow_redirects=True, headers=headers, transport=transport,
            proxy=proxy, trust_env=False,
            event_hooks={"request": [_pace], "response": [_check_quota]},
        )

    def close(self) -> None:
        self._client.close()

    def get(self, url_or_path: str, cache=None):
        url = url_or_path if url_or_path.startswith("http") else API + url_or_path
        headers = {"If-None-Match": cache["etag"]} if cache and cache.get("etag") else {}
        r = self._client.get(url, headers=headers)
        if r.status_code == 304 and headers:
            return cache["body"]
        if r.status_code >= 400:
            try:
                msg = r.json().get("message", "")
            except Exception:  # noqa: BLE001
                msg = r.text[:200]
            raise GitHubError(f"GitHub API {r.status_code}: {msg}")
        body = r.json()
        if cache is not None:
            cache.clear()
            cache.update(etag=r.headers.get("etag"), body=body)
        return body

    def download(self, url: str, dest: Path, accept: str = "") -> None:
        headers = {"Accept": accept} if accept else {}
        with self._client.stream("GET", url, headers=headers) as r:
            if r.status_code >= 400:
                raise GitHubError(f"下载失败 {r.status_code}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("wb") as f:
                for chunk in r.iter_bytes(1024 * 256):
                    f.write(chunk)


def newest_candidate(gh, repo: str, pattern: str, last_ref: str = "", *, fresh=False) -> dict | None:
    """Newest matching release asset or artifact from a successful run."""
    cache = _repo_cache(gh.credential, repo)
    if fresh:
        # The workflow can finish without changing the artifact list's ETag.
        cache["artifacts"].pop("key", None)
    best: dict | None = None
    for rel in gh.get(f"/repos/{repo}/releases?per_page=5", cache["releases"]):
        for asset in rel.get("assets", []):
            name = asset.get("name") or ""
            if not name.lower().endswith(".ipa") or not match_pattern(name, pattern):
                continue
            cand = {
                "kind": "release",
                "ref": f"release:{asset['id']}",
                "time": asset.get("updated_at") or rel.get("published_at") or "",
                "revision": rel.get("tag_name") or "",
                "url": asset["url"],
                "name": name,
            }
            if best is None or cand["time"] > best["time"]:
                best = cand

    first = cache["artifacts"]
    path = f"/repos/{repo}/actions/artifacts?per_page=100&page="
    data = gh.get(path + "1", first)
    # A new first page clears the memo. Recheck deeper pages periodically even on 304.
    key = (pattern, best)
    if first.get("key") == key and time.time() < first["until"]:
        return first["candidate"]
    first.pop("key", None)

    page = 1
    skipped_runs = set()
    pending = False

    def remember(candidate, expires_at=None):
        if first.get("etag") and not pending and (page > 1 or skipped_runs):
            until = time.time() + SCAN_CACHE_SECONDS
            if expires_at:
                until = min(until, datetime.fromisoformat(expires_at).timestamp())
            first.update(key=key, candidate=candidate, until=until)
        return candidate

    while True:
        artifacts = data["artifacts"]
        for art in artifacts:
            if best and art["created_at"] <= best["time"]:
                return remember(best)
            if art.get("expired") or not match_pattern(art["name"], pattern):
                continue
            ref = f"artifact:{art['id']}"
            if ref != last_ref:
                run_id = (art.get("workflow_run") or {}).get("id")
                if not run_id or run_id in skipped_runs:
                    continue
                run = gh.get(f"/repos/{repo}/actions/runs/{run_id}")
                if run.get("conclusion") != "success":
                    pending |= not run.get("conclusion")
                    skipped_runs.add(run_id)
                    continue
            candidate = {
                "kind": "artifact",
                "ref": ref,
                "time": art["created_at"],
                "revision": (art.get("workflow_run") or {}).get("head_sha") or "",
                "url": art["archive_download_url"],
                "name": art["name"],
            }
            return remember(candidate, art.get("expires_at"))
        if len(artifacts) < 100 or page * 100 >= data["total_count"]:
            return remember(best)
        page += 1
        data = gh.get(path + str(page))


def fetch_ipa(gh, cand: dict, work_dir: Path, pattern: str) -> Path:
    work_dir.mkdir(parents=True, exist_ok=True)
    download = work_dir / "download.bin"
    # release assets need octet-stream; artifact zips reject it and want the default JSON media type
    accept = "application/octet-stream" if cand["kind"] == "release" else ""
    gh.download(cand["url"], download, accept=accept)
    out = work_dir / "app.ipa"
    if cand["kind"] == "release":
        download.replace(out)
        return out
    try:
        with zipfile.ZipFile(download) as z:
            ipas = [n for n in z.namelist() if n.lower().endswith(".ipa")]
            if not ipas:
                raise GitHubError("artifact 中没有 .ipa 文件，检查 pattern")
            pick = next((n for n in ipas if match_pattern(Path(n).name, pattern)), ipas[0])
            with z.open(pick) as src, out.open("wb") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
    except zipfile.BadZipFile as e:
        raise GitHubError("artifact 不是有效的 zip") from e
    finally:
        download.unlink(missing_ok=True)
    return out
