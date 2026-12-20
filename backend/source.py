from datetime import datetime
from urllib.parse import quote

from db import data_dir, get_conn, get_setting


def build_source(base_url: str) -> dict:
    """Render the 轻松签 / 全能签 compatible source JSON."""
    base = base_url.rstrip("/")
    conn = get_conn()
    try:
        rows = conn.execute(
            "SELECT * FROM repos WHERE enabled=1 AND ipa_path<>'' ORDER BY id"
        ).fetchall()
    finally:
        conn.close()
    apps = []
    for r in rows:
        if not r["ipa_path"] or not (data_dir() / r["ipa_path"]).exists():
            continue
        key = r["download_key"]
        has_icon = bool(r["icon_path"]) and (data_dir() / r["icon_path"]).exists()
        updated = datetime.fromtimestamp(r["ipa_date"] or 0).astimezone().isoformat(timespec="seconds")
        name = r["app_name"] or r["repo"].split("/")[-1]
        apps.append({
            "name": name,
            "bundleIdentifier": r["bundle_id"],
            "developerName": r["repo"].split("/")[0],
            "version": r["version"],
            "versionDate": updated,
            "versionDescription": f"Build {r['build']}" if r["build"] else "",
            "downloadURL": f"{base}/dl/{key}/{quote(name)}.ipa",
            "localizedDescription": f"{name}（{r['repo']}）",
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
