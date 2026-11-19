"""Static checks of the Scout Android shell (MOB-03, scout/mobile/android).

The CI Python job runs these checks. The Gradle unit tests, lint and builds run in WSL or on the Mac
with scout/mobile/android/scripts/check-android.sh, because CI has no Android SDK.
"""

import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

SCOUT_ROOT = Path(__file__).resolve().parents[2]
MOBILE = SCOUT_ROOT / "mobile"
ANDROID = MOBILE / "android"
APP = ANDROID / "app"
MAIN = APP / "src/main"
MANIFEST = MAIN / "AndroidManifest.xml"
JAVA = MAIN / "java/net/scoutguide/app"
A = "{http://schemas.android.com/apk/res/android}"

# PLAN.md section 7.5: the URL forms that open the app.
DEEP_LINK_PREFIXES = {"/l/", "/p/", "/e/", "/a/"}
DEEP_LINK_PATHS = {"/map"}

# The old APK (com.scout.app) asked for these. The new shell must not.
FORBIDDEN_PERMISSIONS = {
    "android.permission.SYSTEM_ALERT_WINDOW",
    "android.permission.ACCESS_BACKGROUND_LOCATION",
    "android.permission.FOREGROUND_SERVICE",
    "android.permission.FOREGROUND_SERVICE_LOCATION",
    "android.permission.FOREGROUND_SERVICE_DATA_SYNC",
    "android.permission.RECEIVE_BOOT_COMPLETED",
    "android.permission.REQUEST_INSTALL_PACKAGES",
    "android.permission.READ_EXTERNAL_STORAGE",
    "android.permission.WRITE_EXTERNAL_STORAGE",
}

PORTAL_HOSTS = ("redfin.com", "zillow.com", "realtor.com", "homes.com", "trulia.com", "rdcpix.com")


def _manifest() -> ET.Element:
    return ET.parse(MANIFEST).getroot()


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def test_package_and_sdk_levels() -> None:
    gradle = _text(APP / "build.gradle")
    assert 'applicationId "net.scoutguide.app"' in gradle
    assert 'namespace = "net.scoutguide.app"' in gradle
    variables = _text(ANDROID / "variables.gradle")
    assert re.search(r"targetSdkVersion\s*=\s*36\b", variables), "PLAN.md section 10: target API level 36"
    assert re.search(r"compileSdkVersion\s*=\s*3[6-9]\b", variables)
    assert re.search(r"minSdkVersion\s*=\s*24\b", variables), "Capacitor 8 needs API 24 or later"


def test_application_flags() -> None:
    app = _manifest().find("application")
    assert app is not None
    assert app.get(f"{A}allowBackup") == "false"
    assert app.get(f"{A}usesCleartextTraffic") == "false"
    assert app.get(f"{A}networkSecurityConfig") == "@xml/network_security_config"
    assert app.get(f"{A}dataExtractionRules") == "@xml/data_extraction_rules"


def test_permissions_are_minimal() -> None:
    perms = {p.get(f"{A}name") for p in _manifest().iter("uses-permission")}
    assert "android.permission.INTERNET" in perms
    assert "android.permission.POST_NOTIFICATIONS" in perms
    assert not (perms & FORBIDDEN_PERMISSIONS), perms & FORBIDDEN_PERMISSIONS


def test_app_links_filter_matches_url_forms() -> None:
    filters = [f for f in _manifest().iter("intent-filter") if f.get(f"{A}autoVerify") == "true"]
    assert len(filters) == 1, "Exactly one verified App Links filter"
    f = filters[0]
    data = list(f.iter("data"))
    assert {d.get(f"{A}scheme") for d in data if d.get(f"{A}scheme")} == {"https"}
    assert {d.get(f"{A}host") for d in data if d.get(f"{A}host")} == {"app.scoutguide.net"}
    assert {d.get(f"{A}pathPrefix") for d in data if d.get(f"{A}pathPrefix")} == DEEP_LINK_PREFIXES
    assert {d.get(f"{A}path") for d in data if d.get(f"{A}path")} == DEEP_LINK_PATHS
    categories = {c.get(f"{A}name") for c in f.iter("category")}
    assert {"android.intent.category.DEFAULT", "android.intent.category.BROWSABLE"} <= categories


def test_main_activity_is_single_task() -> None:
    acts = [a for a in _manifest().iter("activity") if a.get(f"{A}name") == ".MainActivity"]
    assert len(acts) == 1
    assert acts[0].get(f"{A}launchMode") == "singleTask"


def test_release_network_config_is_https_only() -> None:
    root = ET.parse(MAIN / "res/xml/network_security_config.xml").getroot()
    base = root.find("base-config")
    assert base is not None and base.get("cleartextTrafficPermitted") == "false"
    assert root.find("domain-config") is None, "Release builds permit no cleartext domain"
    sources = {c.get("src") for c in root.iter("certificates")}
    assert sources == {"system"}, "Release builds do not trust user certificates"


def test_debug_cleartext_is_limited_to_local_hosts() -> None:
    root = ET.parse(APP / "src/debug/res/xml/network_security_config.xml").getroot()
    domains = {d.text for d in root.iter("domain")}
    assert domains <= {"10.0.2.2", "localhost", "127.0.0.1"}


def test_backup_rules_exclude_web_view_data() -> None:
    root = ET.parse(MAIN / "res/xml/data_extraction_rules.xml").getroot()
    for section in ("cloud-backup", "device-transfer"):
        node = root.find(section)
        assert node is not None
        assert {e.get("domain") for e in node.iter("exclude")} >= {"root", "file", "database", "sharedpref"}


def test_fcm_defaults_point_to_existing_channel() -> None:
    app = _manifest().find("application")
    assert app is not None
    meta = {m.get(f"{A}name"): m for m in app.iter("meta-data")}
    channel = meta["com.google.firebase.messaging.default_notification_channel_id"].get(f"{A}value")
    assert channel == "@string/scout_channel_alerts_id"
    assert meta["firebase_messaging_auto_init_enabled"].get(f"{A}value") == "false"
    strings = _text(MAIN / "res/values/strings.xml")
    assert '<string name="scout_channel_alerts_id" translatable="false">scout_alerts</string>' in strings
    assert '<string name="scout_channel_files_id" translatable="false">scout_files</string>' in strings
    assert "scout_mail" not in strings


def test_signing_key_stays_outside_the_repository() -> None:
    gradle = _text(APP / "build.gradle")
    assert "Release signing is not ready" in gradle
    assert "isInsideRepo" in gradle
    # No literal password in the build file.
    assert not re.search(r"(storePassword|keyPassword)\s+['\"]", gradle)
    ignore = _text(ANDROID / ".gitignore")
    for pattern in ("*.jks", "*.keystore", "*.p12", "google-services.json"):
        assert pattern in ignore.splitlines(), pattern


@pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")
def test_no_key_or_firebase_file_is_tracked() -> None:
    result = subprocess.run(
        ["git", "ls-files", "--", "mobile/android"],
        cwd=SCOUT_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0:
        pytest.skip("not a git checkout")
    bad = [
        f
        for f in result.stdout.splitlines()
        if f.endswith((".jks", ".keystore", ".p12", ".pk8", "google-services.json", "local.properties"))
    ]
    assert not bad, bad


def test_gradle_wrapper_is_pinned_by_checksum() -> None:
    props = _text(ANDROID / "gradle/wrapper/gradle-wrapper.properties")
    assert re.search(r"^distributionSha256Sum=[0-9a-f]{64}$", props, re.M)
    assert re.search(r"gradle-\d+\.\d+(\.\d+)?-bin\.zip", props)


def test_no_portal_host_in_android_sources() -> None:
    for path in list(JAVA.rglob("*.java")) + list(MAIN.rglob("*.xml")):
        if "assets" in path.parts:
            continue
        text = _text(path).lower()
        for host in PORTAL_HOSTS:
            assert host not in text, f"{host} in {path}"


def _java_set(name: str) -> set[str]:
    src = _text(JAVA / "LinkPolicy.java")
    m = re.search(name + r"\s*=\s*new HashSet<>\(\s*Arrays\.asList\(([^)]*)\)", src, re.S)
    assert m, name
    return set(re.findall(r'"([^"]+)"', m.group(1)))


def test_link_policy_agrees_with_shared_shell_rules() -> None:
    """LinkPolicy.java must use the same lists as scout/mobile/src/links.ts (MOB-02)."""
    java_not_a_view = _java_set("NOT_A_VIEW")
    java_external = _java_set("EXTERNAL_SCHEMES")
    links_ts = MOBILE / "src/links.ts"
    if not links_ts.exists():
        pytest.skip("scout/mobile/src/links.ts is not present")
    ts = _text(links_ts)
    m = re.search(r"NOT_A_VIEW = /\^\\/\(([^)]*)\)", ts)
    assert m, "NOT_A_VIEW in links.ts"
    ts_not_a_view = {p.replace("\\.", ".") for p in m.group(1).split("|")}
    assert java_not_a_view == ts_not_a_view
    m = re.search(r"EXTERNAL_SCHEMES = new Set\(\[([^\]]*)\]\)", ts)
    assert m, "EXTERNAL_SCHEMES in links.ts"
    ts_external = {s.rstrip(":") for s in re.findall(r"'([^']+)'", m.group(1))}
    # Android adds "geo", the map scheme of Android.
    assert java_external == ts_external | {"geo"}
    assert re.search(r"MAX_PATH_LENGTH = 2048", ts)
    assert "MAX_PATH_LENGTH = 2048" in _text(JAVA / "LinkPolicy.java")


def test_shell_script_asset_name_matches_build_script() -> None:
    plugin = _text(JAVA / "ScoutShellPlugin.java")
    assert '"public/scout-shell.js"' in plugin
    build = MOBILE / "scripts/build-shell.mjs"
    if build.exists():
        assert "www/scout-shell.js" in _text(build)


def test_assetlinks_template() -> None:
    """DL-01 serves this file at /.well-known/assetlinks.json with the real SHA-256 values."""
    import json

    data = json.loads(_text(ANDROID / "assetlinks.template.json"))
    assert len(data) == 1
    entry = data[0]
    assert entry["relation"] == ["delegate_permission/common.handle_all_urls"]
    assert entry["target"]["namespace"] == "android_app"
    assert entry["target"]["package_name"] == "net.scoutguide.app"
    assert len(entry["target"]["sha256_cert_fingerprints"]) == 2


def test_push_channels_have_no_mail_channel() -> None:
    """The Mail feature is removed. The shell makes scout_alerts and scout_files and deletes scout_mail."""
    channels = _text(JAVA / "PushChannels.java")
    assert "R.string.scout_channel_alerts_id" in channels
    assert "R.string.scout_channel_files_id" in channels
    assert 'REMOVED_MAIL_CHANNEL_ID = "scout_mail"' in channels
    assert "deleteNotificationChannel(REMOVED_MAIL_CHANNEL_ID)" in channels
    assert not (JAVA / "MailPush.java").exists()
    push_ts = _text(MOBILE / "src/push.ts")
    assert "/api/mail/" not in push_ts
    assert "export const NOTIFICATIONS_PATH = '/api/notifications?unread=1';" in push_ts


RELEASE = ANDROID / "scripts/release-wsl.sh"


def test_release_script_takes_the_password_only_from_the_environment() -> None:
    script = _text(RELEASE)
    assert "SCOUT_ANDROID_KEYSTORE_PASSWORD" in script
    assert "PLAY_MAX_VERSION_CODE=2100000000" in script
    assert ":app:bundleRelease :app:assembleRelease" in script
    # The script never writes or prints a password.
    assert "storePassword" not in script and "keyPassword" not in script
    assert not re.search(r"(echo|printf)[^\n]*PASSWORD", script)
    gradle = _text(APP / "build.gradle")
    assert "System.getenv('SCOUT_ANDROID_KEYSTORE_PASSWORD')" in gradle


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")
def test_release_script_refuses_a_password_argument_and_a_missing_password(tmp_path: Path) -> None:
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path)}
    secret = "pw-should-not-echo-1234"
    bad = subprocess.run(
        ["bash", str(RELEASE), "--password", secret], capture_output=True, text=True, env=env, check=False
    )
    assert bad.returncode != 0
    assert secret not in bad.stdout + bad.stderr
    missing = subprocess.run(
        ["bash", str(RELEASE), "--keystore", "/x.jks", "--google-services", "/x.json"],
        capture_output=True,
        text=True,
        env=env,
        check=False,
    )
    assert missing.returncode != 0
    assert "Set SCOUT_ANDROID_KEYSTORE_PASSWORD" in missing.stderr


def test_wsl_toolchain_script_pins_versions_and_checksums() -> None:
    script = _text(ANDROID / "scripts/setup-wsl-toolchain.sh")
    assert re.search(r'^TEMURIN_SHA256="[0-9a-f]{64}"$', script, re.M)
    assert re.search(r'^CMDLINE_TOOLS_SHA256="[0-9a-f]{64}"$', script, re.M)
    assert 'PLATFORM="platforms;android-36"' in script
    assert re.search(r'^BUILD_TOOLS="build-tools;36\.\d+\.\d+"$', script, re.M)
