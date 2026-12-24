from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from db import data_dir, get_conn, get_setting


BEIJING = timezone(timedelta(hours=8))


def build_source(base_url: str) -> dict:
    """Render the 轻松签 / 全能签 compatible source JSON."""
    base = base_url.rstrip("/")
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT r.*, v.artifact_time, v.revision FROM repos r "
            "LEFT JOIN versions v ON v.repo=r.repo AND v.ref=r.last_ref "
            "WHERE r.enabled=1 AND r.ipa_path<>'' ORDER BY r.id"
        ).fetchall()
    finally:
        conn.close()
    apps = []
    for r in rows:
        if not r["ipa_path"] or not (data_dir() / r["ipa_path"]).exists():
            continue
        key = r["download_key"]
        has_icon = bool(r["icon_path"]) and (data_dir() / r["icon_path"]).exists()
        version_date = datetime.fromtimestamp(r["ipa_date"] or 0, BEIJING)
        release = r["last_ref"].startswith("release:")
        description = []
        if r["ipa_date"]:
            description.append(f"更新时间：{version_date:%Y-%m-%d %H:%M:%S}（北京时间）")
        if r["artifact_time"]:
            version_date = datetime.fromisoformat(r["artifact_time"]).astimezone(BEIJING)
            label = "发布时间" if release else "构建时间"
            description.append(f"{label}：{version_date:%Y-%m-%d %H:%M:%S}（北京时间）")
        details = [f"Build {r['build']}"] if r["build"] else []
        if r["revision"]:
            details.append(f"标签：{r['revision']}" if release else f"提交：{r['revision'][:7]}")
        if details:
            description.append(" · ".join(details))
        name = r["app_name"] or r["repo"].split("/")[-1]
        origin = r["repo"]
        if r["is_local"]:
            origin = "Telegram" if origin.startswith("telegram:") else "手动上传"
        apps.append({
            "name": name,
            "bundleIdentifier": r["bundle_id"],
            "developerName": origin.split("/")[0],
            "version": r["version"],
            "versionDate": version_date.isoformat(timespec="seconds"),
            "versionDescription": "\n".join(description),
            "downloadURL": f"{base}/dl/{key}/{quote(name.replace('/', '-'))}.ipa",
            "localizedDescription": f"{name}（{origin}）",
            "iconURL": f"{base}/icon/{key}.png" if has_icon else "",
            "tintColor": "018084",
            "isLanZouCloud": 0,
            "size": int(r["ipa_size"] or 0),
            "type": 1,
        })
    return {
        "name": get_setting("source_name") or "我的 IPA 源",
        "identifier": get_setting("source_identifier") or "com.ipastore.source",
        "sourceURL": f"{base}/source.json",
        "sourceicon": get_setting("source_icon"),
        "message": get_setting("source_message"),
        "apps": apps,
    }
