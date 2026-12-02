#!/usr/bin/env python3
"""Ajustements natifs appliques apres `npx cap add android|ios` (CI et local).

Les dossiers mobile/android et mobile/ios sont regeneres a chaque build : tout
ce qui doit y figurer (permissions, textes de confidentialite, numeros de
version) est donc applique par ce script, de facon idempotente.

Usage:
  python3 scripts/patch_native.py android --version-code 12 --version-name 1.0.0
  python3 scripts/patch_native.py ios
"""
import argparse
import plistlib
import re
import sys
from pathlib import Path

ANDROID_PERMISSIONS = (
    '<uses-permission android:name="android.permission.CAMERA" />',
    '<uses-permission android:name="android.permission.POST_NOTIFICATIONS" />',
)
ANDROID_FEATURES = (
    '<uses-feature android:name="android.hardware.camera" android:required="false" />',
)

IOS_PLIST_VALUES = {
    "NSCameraUsageDescription": (
        "ProfitOS utilise l'appareil photo pour photographier vos justificatifs "
        "et notes de frais."
    ),
    "NSPhotoLibraryUsageDescription": (
        "ProfitOS accède à vos photos uniquement pour joindre un justificatif "
        "ou une note de frais que vous choisissez."
    ),
    # HTTPS uniquement => chiffrement exempte, evite la question export a chaque envoi.
    "ITSAppUsesNonExemptEncryption": False,
    "UIBackgroundModes": ["remote-notification"],
}

IOS_ENTITLEMENTS = {"aps-environment": "production"}


def patch_android_manifest(path: Path) -> bool:
    text = path.read_text(encoding="utf-8")
    original = text
    lines = []
    for line in ANDROID_PERMISSIONS + ANDROID_FEATURES:
        name = re.search(r'android:name="([^"]+)"', line).group(1)
        if f'android:name="{name}"' not in text:
            lines.append("    " + line)
    if lines:
        if "<application" not in text:
            raise SystemExit(f"{path}: balise <application> introuvable")
        text = text.replace("<application", "\n".join(lines).lstrip() + "\n\n    <application", 1)
    if text != original:
        path.write_text(text, encoding="utf-8")
        return True
    return False


def patch_android_gradle(path: Path, version_code: int, version_name: str) -> bool:
    text = path.read_text(encoding="utf-8")
    new, n1 = re.subn(r"versionCode\s*=?\s*\d+", f"versionCode {version_code}", text, count=1)
    new, n2 = re.subn(r'versionName\s*=?\s*"[^"]*"', f'versionName "{version_name}"', new, count=1)
    if not (n1 and n2):
        raise SystemExit(f"{path}: versionCode/versionName introuvables")
    if new != text:
        path.write_text(new, encoding="utf-8")
        return True
    return False


def patch_ios_plist(path: Path) -> bool:
    with path.open("rb") as fh:
        data = plistlib.load(fh)
    before = dict(data)
    for key, value in IOS_PLIST_VALUES.items():
        if key == "UIBackgroundModes":
            modes = list(data.get(key, []))
            for item in value:
                if item not in modes:
                    modes.append(item)
            data[key] = modes
        else:
            data.setdefault(key, value)
    if data != before:
        with path.open("wb") as fh:
            plistlib.dump(data, fh)
        return True
    return False


def write_ios_entitlements(path: Path) -> bool:
    payload = plistlib.dumps(IOS_ENTITLEMENTS)
    if path.exists() and path.read_bytes() == payload:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return True


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="platform", required=True)
    a = sub.add_parser("android")
    a.add_argument("--root", default="android")
    a.add_argument("--version-code", type=int, required=True)
    a.add_argument("--version-name", default="1.0.0")
    i = sub.add_parser("ios")
    i.add_argument("--root", default="ios/App")
    args = parser.parse_args(argv)

    root = Path(args.root)
    if args.platform == "android":
        changed = patch_android_manifest(root / "app/src/main/AndroidManifest.xml")
        changed |= patch_android_gradle(root / "app/build.gradle", args.version_code, args.version_name)
    else:
        changed = patch_ios_plist(root / "App/Info.plist")
        changed |= write_ios_entitlements(root / "App/App.entitlements")
    print(f"patch_native {args.platform}: {'modifié' if changed else 'déjà à jour'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
