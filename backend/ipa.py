import plistlib
import struct
import zipfile
import zlib
from xml.parsers.expat import ExpatError


class IpaError(Exception):
    pass


def web_icon(data: bytes) -> bytes:
    """Convert Apple's raw-deflate, BGR(A) app icons to browser-readable PNGs."""
    if data[12:16] != b"CgBI":
        return data
    header = b""
    compressed = bytearray()
    pos = 8
    while pos + 12 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, pos)
        if kind == b"IHDR":
            header = data[pos + 8:pos + 8 + size]
        elif kind == b"IDAT":
            compressed.extend(data[pos + 8:pos + 8 + size])
        pos += size + 12
    if len(header) != 13 or header[8] != 8 or header[9] not in (2, 6) or header[12]:
        return data
    width, height = struct.unpack_from(">II", header)
    channels = 4 if header[9] == 6 else 3
    stride = width * channels + 1
    if not 0 < width <= 2048 or not 0 < height <= 2048:
        return data
    try:
        raw = bytearray(zlib.decompressobj(-15).decompress(compressed, stride * height + 1))
    except zlib.error:
        return data
    if len(raw) != stride * height:
        return data
    # PNG filters work per channel, so the swap also works on filtered scanlines.
    for row in range(0, len(raw), stride):
        red = slice(row + 1, row + stride, channels)
        blue = slice(row + 3, row + stride, channels)
        raw[red], raw[blue] = raw[blue], raw[red]

    def chunk(kind, payload):
        return struct.pack(">I", len(payload)) + kind + payload + struct.pack(">I", zlib.crc32(kind + payload))

    return data[:8] + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def _read_metadata(z: zipfile.ZipFile, name: str) -> bytes:
    if z.getinfo(name).file_size > 8 * 1024 * 1024:
        raise IpaError("IPA 的 Info.plist 或图标超过 8 MB")
    return z.read(name)


def _icon_candidates(info: dict) -> list[str]:
    names: list[str] = []
    icons = info.get("CFBundleIcons") or {}
    primary = (icons.get("CFBundlePrimaryIcon") or {}) if isinstance(icons, dict) else {}
    names += list(primary.get("CFBundleIconFiles") or [])
    alt = info.get("CFBundleIcons~ipad") or {}
    if isinstance(alt, dict):
        alt_primary = alt.get("CFBundlePrimaryIcon") or {}
        names += list(alt_primary.get("CFBundleIconFiles") or [])
    names += list(info.get("CFBundleIconFiles") or [])
    if info.get("CFBundleIconFile"):
        names.append(info["CFBundleIconFile"])
    return [n for n in names if isinstance(n, str) and n]


def _find_icon(z: zipfile.ZipFile, names: list[str], app_dir: str, info: dict) -> bytes | None:
    lookup = {n.lower(): n for n in names if n.lower().startswith(app_dir.lower())}

    def find(candidate: str) -> bytes | None:
        for name in (candidate + ".png", candidate):
            entry = lookup.get((app_dir + name).lower())
            if entry:
                return _read_metadata(z, entry)
        return None

    for base in reversed(_icon_candidates(info)):
        for suffix in ("@3x", "@2x", ""):
            data = find(base + suffix)
            if data:
                return data
    for lower, entry in lookup.items():
        if lower.endswith(".png") and "appicon" in lower:
            return _read_metadata(z, entry)
    return None


def parse_ipa(path) -> dict:
    try:
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            info_name = next(
                (n for n in names if n.startswith("Payload/") and n.endswith(".app/Info.plist") and n.count("/") == 2),
                None,
            )
            if not info_name:
                raise IpaError("不是有效的 IPA：缺少 Payload/*.app/Info.plist")
            info = plistlib.loads(_read_metadata(z, info_name))
            if not isinstance(info, dict):
                raise IpaError("无效的 Info.plist")
            app_dir = info_name.rsplit("/", 1)[0] + "/"
            name = (
                info.get("CFBundleDisplayName")
                or info.get("CFBundleName")
                or info.get("CFBundleExecutable")
                or "App"
            )
            return {
                "bundle_id": info.get("CFBundleIdentifier") or "",
                "name": str(name),
                "version": str(info.get("CFBundleShortVersionString") or ""),
                "build": str(info.get("CFBundleVersion") or ""),
                "min_os": str(info.get("MinimumOSVersion") or ""),
                "icon": _find_icon(z, names, app_dir, info),
            }
    except zipfile.BadZipFile as e:
        raise IpaError("不是有效的 IPA：文件不是 zip") from e
    except (plistlib.InvalidFileException, ExpatError, zlib.error, ValueError, TypeError, AttributeError, RuntimeError) as e:
        raise IpaError("无法读取 IPA 的 Info.plist 或图标") from e
