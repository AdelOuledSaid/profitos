import json
import plistlib
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
MOBILE = ROOT / "mobile"
SCRIPT = MOBILE / "scripts" / "patch_native.py"

MANIFEST = """<?xml version="1.0" encoding="utf-8"?>
<manifest xmlns:android="http://schemas.android.com/apk/res/android">

    <application android:label="ProfitOS">
    </application>

    <uses-permission android:name="android.permission.INTERNET" />
</manifest>
"""
GRADLE = """android {
    defaultConfig {
        applicationId "fr.profitos.app"
        versionCode 1
        versionName "1.0"
    }
}
"""


def run(*args):
    return subprocess.run([sys.executable, "-I", str(SCRIPT), *args], capture_output=True, text=True, check=True)


def test_android_patch_adds_camera_permission_and_version_idempotently(tmp_path):
    (tmp_path / "app/src/main").mkdir(parents=True)
    manifest = tmp_path / "app/src/main/AndroidManifest.xml"
    gradle = tmp_path / "app/build.gradle"
    manifest.write_text(MANIFEST)
    gradle.write_text(GRADLE)

    run("android", "--root", str(tmp_path), "--version-code", "42", "--version-name", "1.2.3")
    first = manifest.read_text()
    assert first.count("android.permission.CAMERA") == 1
    assert first.count("android.permission.POST_NOTIFICATIONS") == 1
    assert 'android:required="false"' in first
    assert first.index("android.permission.CAMERA") < first.index("<application")
    assert "versionCode 42" in gradle.read_text()
    assert 'versionName "1.2.3"' in gradle.read_text()

    out = run("android", "--root", str(tmp_path), "--version-code", "42", "--version-name", "1.2.3")
    assert "déjà à jour" in out.stdout
    assert manifest.read_text() == first


def test_ios_patch_adds_privacy_strings_encryption_flag_and_push_entitlement(tmp_path):
    (tmp_path / "App").mkdir()
    plist = tmp_path / "App/Info.plist"
    plist.write_bytes(plistlib.dumps({"CFBundleName": "App", "NSCameraUsageDescription": "Déjà défini"}))

    run("ios", "--root", str(tmp_path))
    data = plistlib.loads(plist.read_bytes())
    assert data["NSCameraUsageDescription"] == "Déjà défini"  # valeur existante respectée
    assert data["NSPhotoLibraryUsageDescription"]
    assert data["ITSAppUsesNonExemptEncryption"] is False
    assert data["UIBackgroundModes"] == ["remote-notification"]
    assert plistlib.loads((tmp_path / "App/App.entitlements").read_bytes()) == {"aps-environment": "production"}

    out = run("ios", "--root", str(tmp_path))
    assert "déjà à jour" in out.stdout


def test_capacitor_is_version_8_or_later_for_store_requirements():
    pkg = json.loads((MOBILE / "package.json").read_text())
    for name in ("@capacitor/core", "@capacitor/cli", "@capacitor/ios", "@capacitor/android", "@capacitor/push-notifications"):
        spec = pkg.get("dependencies", {}).get(name) or pkg["devDependencies"][name]
        assert int(spec.lstrip("^~").split(".")[0]) >= 8, name
    assert pkg["engines"]["node"] == ">=22"
    assert "@capacitor/assets" in pkg["devDependencies"]


def test_workflows_use_node22_patch_script_and_stay_valid_yaml():
    yaml = pytest.importorskip("yaml")
    for name, platform in (("android", "android"), ("ios", "ios")):
        text = (ROOT / ".github/workflows" / f"{name}-capacitor.yml").read_text()
        yaml.safe_load(text)
        assert "node-version: '22'" in text
        assert f"scripts/patch_native.py {platform}" in text
        assert f"capacitor-assets generate --{platform}" in text
    ios = (ROOT / ".github/workflows/ios-capacitor.yml").read_text()
    assert "Xcode_26" in ios
    assert "CURRENT_PROJECT_VERSION" in ios
    for secret in ("APPSTORE_API_KEY_ID", "APPSTORE_API_ISSUER_ID", "APPSTORE_API_KEY_P8", "APPLE_TEAM_ID"):
        assert secret in ios
    android = (ROOT / ".github/workflows/android-capacitor.yml").read_text()
    assert "--version-code" in android and "github.run_number" in android


def test_store_assets_have_required_sizes_and_no_alpha():
    Image = pytest.importorskip("PIL.Image")
    icon = Image.open(MOBILE / "assets/icon-only.png")
    assert icon.size == (1024, 1024) and icon.mode == "RGB"  # Apple refuse la transparence
    for name in ("splash.png", "splash-dark.png"):
        assert Image.open(MOBILE / "assets" / name).size == (2732, 2732)


def test_app_exposes_mobile_user_agent_and_store_docs_exist():
    cfg = json.loads((MOBILE / "capacitor.config.json").read_text())
    assert cfg["appendUserAgent"] == "ProfitOSMobile"
    doc = (MOBILE / "APP_STORE.md").read_text()
    assert "ni validation par Apple" in doc
    assert "politique-confidentialite" in doc
    assert "Non vérifié" in doc
