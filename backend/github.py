import shutil
import zipfile
from pathlib import Path

import httpx

API = "https://api.github.com"
UA = "ipastore/1.0"


class GitHubError(Exception):
    pass


def match_pattern(name: str, pattern: str) -> bool:
    pats = [p.strip().lower() for p in (pattern or "").split(",") if p.strip()]
    if not pats:
        return True
    low = (name or "").lower()
    return any(p in low for p in pats)


class GitHub:
    def __init__(self, token: str = "", transport: httpx.BaseTransport | None = None):
        headers = {"User-Agent": UA, "Accept": "application/vnd.github+json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        self._client = httpx.Client(timeout=120, follow_redirects=True, headers=headers, transport=transport)

    def close(self) -> None:
        self._client.close()

    def get(self, url_or_path: str):
        url = url_or_path if url_or_path.startswith("http") else API + url_or_path
        r = self._client.get(url)
        if r.status_code >= 400:
            try:
                msg = r.json().get("message", "")
            except Exception:  # noqa: BLE001
                msg = r.text[:200]
            raise GitHubError(f"GitHub API {r.status_code}: {msg}")
        return r.json()

    def download(self, url: str, dest: Path, accept: str = "") -> None:
        headers = {"Accept": accept} if accept else {}
        with self._client.stream("GET", url, headers=headers) as r:
            if r.status_code >= 400:
                raise GitHubError(f"下载失败 {r.status_code}")
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("wb") as f:
                for chunk in r.iter_bytes(1024 * 256):
                    f.write(chunk)


def newest_candidate(gh, repo: str, pattern: str) -> dict | None:
    """Newest .ipa release asset or Actions artifact of a repo, newest first by time."""
    best: dict | None = None
    for rel in gh.get(f"/repos/{repo}/releases?per_page=5"):
        for asset in rel.get("assets", []):
            name = asset.get("name") or ""
            if not name.lower().endswith(".ipa") or not match_pattern(name, pattern):
                continue
            cand = {
                "kind": "release",
                "ref": f"release:{asset['id']}",
                "time": asset.get("updated_at") or rel.get("published_at") or "",
                "url": asset["url"],
                "name": name,
            }
            if best is None or cand["time"] > best["time"]:
                best = cand
    runs = gh.get(f"/repos/{repo}/actions/runs?status=success&per_page=8").get("workflow_runs", [])
    for run in runs:
        run_time = run.get("updated_at") or run.get("created_at") or ""
        if best and run_time <= best["time"]:
            break
        arts = gh.get(f"/repos/{repo}/actions/runs/{run['id']}/artifacts?per_page=30").get("artifacts", [])
        matched = [a for a in arts if not a.get("expired") and match_pattern(a.get("name") or "", pattern)]
        if not matched:
            continue
        art = max(matched, key=lambda x: x.get("created_at") or "")
        cand = {
            "kind": "artifact",
            "ref": f"artifact:{art['id']}",
            "time": art.get("created_at") or run_time,
            "url": art["archive_download_url"],
            "name": art.get("name") or "",
        }
        if best is None or cand["time"] > best["time"]:
            best = cand
        break
    return best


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
