import plistlib
import zipfile
import zlib
from xml.parsers.expat import ExpatError


class IpaError(Exception):
    pass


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
