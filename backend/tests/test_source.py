import json
import time

import db
import source
from helpers import make_ipa


def _seed(tmp_path, **overrides):
    conn = db.get_conn()
    defaults = {
        "repo": "me/app",
        "enabled": 1,
        "pattern": "ipa,ios",
        "bundle_id": "com.demo.app",
        "app_name": "Demo",
        "version": "1.2.3",
        "build": "45",
        "ipa_path": "ipas/me__app/a.ipa",
        "icon_path": "icons/a.png",
        "ipa_size": 123,
        "ipa_date": time.time(),
        "download_key": "k" * 16,
    }
    defaults.update(overrides)
    conn.execute(
        "INSERT INTO repos(repo, enabled, pattern, bundle_id, app_name, version, build, ipa_path, icon_path, ipa_size, ipa_date, download_key) "
        "VALUES (:repo,:enabled,:pattern,:bundle_id,:app_name,:version,:build,:ipa_path,:icon_path,:ipa_size,:ipa_date,:download_key)",
        defaults,
    )
    conn.commit()
    conn.close()


def _files():
    data = db.data_dir()
    (data / "ipas" / "me__app").mkdir(parents=True, exist_ok=True)
    (data / "icons").mkdir(parents=True, exist_ok=True)
    make_ipa(data / "ipas" / "me__app" / "a.ipa")
    (data / "icons" / "a.png").write_bytes(b"png")


def test_build_source_matches_qingsongqian_schema(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    db.init_db()
    _files()
    _seed(tmp_path, ipa_date=1769904000)
    db.set_setting("source_name", "测试源")
    data = source.build_source("https://ipa.example.com/")
    assert data["name"] == "测试源"
    assert data["sourceURL"] == "https://ipa.example.com/source.json"
    app = data["apps"][0]
    assert app["name"] == "Demo"
    assert app["bundleIdentifier"] == "com.demo.app"
    assert app["version"] == "1.2.3"
    assert app["versionDate"] == "2026-02-01T08:00:00+08:00"
    assert app["versionDescription"] == "更新时间：2026-02-01 08:00:00（北京时间）\nBuild 45"
    assert "提交" not in app["versionDescription"]
    assert app["size"] == 123
    assert app["downloadURL"].startswith("https://ipa.example.com/dl/" + "k" * 16 + "/")
    assert app["downloadURL"].endswith(".ipa")
    assert app["iconURL"] == "https://ipa.example.com/icon/" + "k" * 16 + ".png"
    assert app["isLanZouCloud"] == 0
    assert app["type"] == 1
    json.dumps(data)  # must be serialisable


def test_release_uses_asset_timestamp_and_tag(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    db.init_db()
    _files()
    _seed(tmp_path, build="", ipa_date=1769990400)
    conn = db.get_conn()
    conn.execute("UPDATE repos SET last_ref='release:1'")
    conn.execute("INSERT INTO versions(repo, ref, download_key, artifact_time, revision) "
                 "VALUES ('me/app', 'release:1', 'k', '2026-02-01T21:30:05Z', 'v1.2.3')")
    conn.commit()
    conn.close()
    app = source.build_source("https://x")["apps"][0]
    assert app["versionDate"] == "2026-02-02T05:30:05+08:00"
    assert app["versionDescription"].splitlines() == [
        "更新时间：2026-02-02 08:00:00（北京时间）",
        "发布时间：2026-02-02 05:30:05（北京时间）",
        "标签：v1.2.3",
    ]


def test_build_source_skips_disabled_and_missing_files(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    db.init_db()
    _files()
    _seed(tmp_path, enabled=0)
    assert source.build_source("https://x")["apps"] == []
    _seed(tmp_path, repo="me/other", ipa_path="ipas/missing.ipa")
    assert [a["downloadURL"] for a in source.build_source("https://x")["apps"]] == []
