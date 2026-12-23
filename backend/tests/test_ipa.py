import struct
import zipfile
import zlib

import pytest

from helpers import make_ipa
from ipa import IpaError, parse_ipa, web_icon


def test_web_icon_converts_filtered_cgbi_scanlines():
    def chunk(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))

    signature = b"\x89PNG\r\n\x1a\n"
    header = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 2, 8, 6, 0, 0, 0))
    end = chunk(b"IEND", b"")
    raw = zlib.compress(bytes([0, 1, 2, 3, 255, 2, 3, 4, 5, 0]))[2:-4]
    icon = signature + chunk(b"CgBI", b"") + header + chunk(b"IDAT", raw[:4]) + chunk(b"IDAT", raw[4:]) + end
    expected = zlib.compress(bytes([0, 3, 2, 1, 255, 2, 5, 4, 3, 0]))
    assert web_icon(icon) == signature + header + chunk(b"IDAT", expected) + end
    assert web_icon(icon[:28]) == icon[:28]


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
