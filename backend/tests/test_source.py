import json
import time

import db
import source
from helpers import make_ipa


def _seed(tmp_path, **overrides):
    conn = db.get_conn()
    watcher_defaults = {
        "repo": "me/app",
        "enabled": 1,
        "pattern": "ipa,ios",
        "bundle_id": "com.demo.app",
        "app_name": "Demo",
        "version": "1.2.3",
        "build": "45",
        "ipa_path": str(tmp_path / "a.ipa"),
        "icon_path": str(tmp_path / "a.png"),
        "ipa_size": 123,
        "ipa_date": time.time(),
        "download_key": "k" * 16,
    }
    watcher_defaults.update(overrides)
    conn.execute(
        "INSERT INTO repos(repo, enabled, pattern, bundle_id, app_name, version, build, ipa_path, icon_path, ipa_size, ipa_date, download_key) "
        "VALUES (:repo,:enabled,:pattern,:bundle_id,:app_name,:version,:build,:ipa_path,:icon_path,:ipa_size,:ipa_date,:download_key)",
        watcher_defaults,
    )
    conn.commit()
    conn.close()


def _files(tmp_path):
    make_ipa(tmp_path / "a.ipa")
    (tmp_path / "a.png").write_bytes(b"png")


def test_build_source_matches_qingsongqian_schema(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    db.init_db()
    _files(tmp_path)
    _seed(tmp_path)
    db.set_setting("source_name", "测试源")
    data = source.build_source("https://ipa.example.com/")
    assert data["name"] == "测试源"
    assert data["sourceURL"] == "https://ipa.example.com/source.json"
    app = data["apps"][0]
    assert app["name"] == "Demo"
    assert app["bundleIdentifier"] == "com.demo.app"
    assert app["version"] == "1.2.3"
    assert app["size"] == 123
    assert app["downloadURL"].startswith("https://ipa.example.com/dl/" + "k" * 16 + "/")
    assert app["downloadURL"].endswith(".ipa")
    assert app["iconURL"] == "https://ipa.example.com/icon/" + "k" * 16 + ".png"
    assert app["isLanZouCloud"] == 0
    assert app["type"] == 1
    json.dumps(data)  # must be serialisable


def test_build_source_skips_disabled_and_missing_files(tmp_path, monkeypatch):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "t.db"))
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    db.init_db()
    _files(tmp_path)
    _seed(tmp_path, enabled=0)
    assert source.build_source("https://x")["apps"] == []
    _seed(tmp_path, repo="me/other", ipa_path=str(tmp_path / "missing.ipa"))
    assert [a["downloadURL"] for a in source.build_source("https://x")["apps"]] == []
