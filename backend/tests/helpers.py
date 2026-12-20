import os
import plistlib
import sys
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def make_ipa(path, bundle_id="com.demo.app", name="Demo", version="1.2.3", build="45", icon=b"png-bytes"):
    with zipfile.ZipFile(path, "w") as z:
        info = {
            "CFBundleIdentifier": bundle_id,
            "CFBundleDisplayName": name,
            "CFBundleShortVersionString": version,
            "CFBundleVersion": build,
            "MinimumOSVersion": "15.0",
            "CFBundleIcons": {"CFBundlePrimaryIcon": {"CFBundleIconFiles": ["AppIcon60x60"]}},
        }
        z.writestr("Payload/Demo.app/Info.plist", plistlib.dumps(info))
        if icon is not None:
            z.writestr("Payload/Demo.app/AppIcon60x60@2x.png", icon)
    return path
