import zipfile

import pytest

from helpers import make_ipa
from ipa import IpaError, parse_ipa


def test_parse_ipa_reads_plist_and_icon(tmp_path):
    path = make_ipa(tmp_path / "a.ipa")
    meta = parse_ipa(path)
    assert meta["bundle_id"] == "com.demo.app"
    assert meta["name"] == "Demo"
    assert meta["version"] == "1.2.3"
    assert meta["build"] == "45"
    assert meta["min_os"] == "15.0"
    assert meta["icon"] == b"png-bytes"


def test_parse_ipa_without_icon(tmp_path):
    path = make_ipa(tmp_path / "a.ipa", icon=None)
    assert parse_ipa(path)["icon"] is None


def test_parse_ipa_rejects_invalid_or_oversized_metadata(tmp_path):
    path = tmp_path / "bad.ipa"
    for data in (b"<?xml version='1.0'?><plist>", b"x" * (8 * 1024 * 1024 + 1)):
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("Payload/Test.app/Info.plist", data)
        with pytest.raises(IpaError):
            parse_ipa(path)


def test_parse_ipa_rejects_non_zip(tmp_path):
    bad = tmp_path / "bad.ipa"
    bad.write_bytes(b"not zip")
    with pytest.raises(IpaError):
        parse_ipa(bad)


def test_parse_ipa_rejects_zip_without_payload(tmp_path):
    bad = tmp_path / "empty.ipa"
    with zipfile.ZipFile(bad, "w") as z:
        z.writestr("hello.txt", "hi")
    with pytest.raises(IpaError):
        parse_ipa(bad)
