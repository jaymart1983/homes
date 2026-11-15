"""Static checks of the Scout car app (AA-01, scout/mobile/android/car).

The CI Python job runs these checks. The Kotlin unit tests, the Robolectric screen tests, lint and the
build run on the owner's Mac with scout/mobile/android/scripts/check-android.sh, because CI has no
Android SDK. The Desktop Head Unit test and the car test are owner steps
(docs/rebuild/runbooks/aa-01-android-auto.md).
"""

import re
import xml.etree.ElementTree as ET
from pathlib import Path

SCOUT_ROOT = Path(__file__).resolve().parents[2]
ANDROID = SCOUT_ROOT / "mobile" / "android"
CAR = ANDROID / "car"
MAIN = CAR / "src/main"
KOTLIN = MAIN / "kotlin/net/scoutguide/app/car"
A = "{http://schemas.android.com/apk/res/android}"

# The car app must not ask for these. It has no foreground service and no background location.
FORBIDDEN_PERMISSIONS = {
    "android.permission.ACCESS_BACKGROUND_LOCATION",
    "android.permission.FOREGROUND_SERVICE",
    "android.permission.FOREGROUND_SERVICE_LOCATION",
    "android.permission.SYSTEM_ALERT_WINDOW",
    "android.permission.RECEIVE_BOOT_COMPLETED",
    "android.permission.CAMERA",
    # Navigation templates are for turn-by-turn apps only. Scout is a point-of-interest app.
    "androidx.car.app.NAVIGATION_TEMPLATES",
    "androidx.car.app.ACCESS_SURFACE",
}
PORTAL_HOSTS = ("redfin", "zillow", "realtor.com", "homes.com", "trulia", "rdcpix")


def _manifest() -> ET.Element:
    return ET.parse(MAIN / "AndroidManifest.xml").getroot()


def _text(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _sources() -> list[Path]:
    files = sorted(KOTLIN.glob("*.kt"))
    assert len(files) >= 8
    return files


def test_module_is_part_of_the_android_project() -> None:
    assert re.search(r"^include ':car'$", _text(ANDROID / "settings.gradle"), re.M)
    assert "implementation project(':car')" in _text(ANDROID / "app/build.gradle")
    gradle = _text(CAR / "build.gradle")
    assert 'namespace = "net.scoutguide.app.car"' in gradle
    assert "rootProject.ext.minSdkVersion" in gradle and "rootProject.ext.compileSdkVersion" in gradle


def test_each_dependency_has_an_exact_version() -> None:
    gradle = _text(CAR / "build.gradle")
    deps = re.findall(r"^\s*(?:implementation|testImplementation)\s+\"([^\"]+)\"", gradle, re.M)
    assert len(deps) >= 7
    for dep in deps:
        version = dep.rsplit(":", 1)[1]
        assert re.fullmatch(r"\d[\w.]*|\$\w+Version", version), dep
        assert "+" not in version and "SNAPSHOT" not in version, dep
    # proposal-data-first.md 10.6: Car App Library 1.7.0.
    assert '"androidx.car.app:app:1.7.0"' in gradle
    assert '"androidx.car.app:app-projected:1.7.0"' in gradle
    top = _text(ANDROID / "build.gradle")
    assert re.search(r"classpath 'org\.jetbrains\.kotlin:kotlin-gradle-plugin:\d+\.\d+\.\d+'", top)


def test_car_service_is_a_poi_template_app() -> None:
    root = _manifest()
    services = list(root.iter("service"))
    assert [s.get(f"{A}name") for s in services] == [".ScoutCarAppService"]
    service = services[0]
    # The Android Auto host binds the service, so it is exported.
    assert service.get(f"{A}exported") == "true"
    assert service.get(f"{A}foregroundServiceType") is None
    actions = {a.get(f"{A}name") for a in service.iter("action")}
    categories = {c.get(f"{A}name") for c in service.iter("category")}
    assert actions == {"androidx.car.app.CarAppService"}
    assert categories == {"androidx.car.app.category.POI"}
    meta = {m.get(f"{A}name"): m for m in root.iter("meta-data")}
    assert meta["com.google.android.gms.car.application"].get(f"{A}resource") == "@xml/automotive_app_desc"
    assert int(meta["androidx.car.app.minCarApiLevel"].get(f"{A}value") or 0) >= 1
    desc = ET.parse(MAIN / "res/xml/automotive_app_desc.xml").getroot()
    assert [u.get("name") for u in desc.iter("uses")] == ["template"]


def test_permissions() -> None:
    perms = {p.get(f"{A}name") for p in _manifest().iter("uses-permission")}
    assert "androidx.car.app.MAP_TEMPLATES" in perms
    assert "android.permission.ACCESS_FINE_LOCATION" in perms
    assert not (perms & FORBIDDEN_PERMISSIONS), perms & FORBIDDEN_PERMISSIONS
    for path in _sources():
        text = _text(path)
        assert "startForeground" not in text and "ACCESS_BACKGROUND_LOCATION" not in text, path.name


def test_pair_activity_filters() -> None:
    acts = list(_manifest().iter("activity"))
    assert [a.get(f"{A}name") for a in acts] == [".PairActivity"]
    filters = list(acts[0].iter("intent-filter"))
    assert len(filters) == 2
    verified = [f for f in filters if f.get(f"{A}autoVerify") == "true"]
    assert len(verified) == 1
    data: dict[str, str] = {}
    for d in verified[0].iter("data"):
        data.update({k.replace(A, ""): v for k, v in d.attrib.items()})
    assert data == {"scheme": "https", "host": "app.scoutguide.net", "path": "/car/pair"}
    other = next(f for f in filters if f is not verified[0])
    data = {}
    for d in other.iter("data"):
        data.update({k.replace(A, ""): v for k, v in d.attrib.items()})
    assert data == {"scheme": "net.scoutguide.app.car", "host": "pair"}
    # The setup screen is not a second launcher icon.
    names = {c.get(f"{A}name") for f in filters for c in f.iter("category")}
    assert "android.intent.category.LAUNCHER" not in names


def test_pair_links_agree_with_the_server_and_the_web_app() -> None:
    from scout.auth import device_tokens as dt

    pair = _text(KOTLIN / "PairLink.kt")
    assert f'PHONE_SCHEME = "{dt.PHONE_PAIR_SCHEME}"' in pair
    assert f'PAIR_PATH = "{dt.PAIR_PATH}"' in pair
    assert 'APP_HOST = "app.scoutguide.net"' in pair
    # One token form in the server, the car app and the web app.
    assert dt.TOKEN_RE.pattern == "sgd_[A-Za-z0-9_-]{43}"
    assert 'Regex("sgd_[A-Za-z0-9_-]{43}")' in pair
    web = _text(SCOUT_ROOT / "web/src/lib/car/car.ts")
    assert "/^sgd_[A-Za-z0-9_-]{43}$/" in web
    assert f"PHONE_SCHEME = '{dt.PHONE_PAIR_SCHEME}'" in web


def test_the_car_app_calls_only_the_near_route_of_the_production_host() -> None:
    client = _text(KOTLIN / "NearClient.kt")
    assert 'ORIGIN = "https://app.scoutguide.net"' in client
    assert 'PATH = "/api/near"' in client
    assert "instanceFollowRedirects = false" in client
    hosts: set[str] = set()
    for path in _sources():
        text = _text(path)
        hosts.update(re.findall(r"https?://([A-Za-z0-9.-]+)", text))
        assert "http://" not in text, path.name
        # One class only opens a connection.
        if path.name != "NearClient.kt":
            assert "openConnection" not in text and "HttpsURLConnection" not in text, path.name
        assert "WebView" not in text, path.name
        lowered = text.lower()
        for host in PORTAL_HOSTS:
            assert host not in lowered, f"{host} in {path.name}"
    assert hosts == {"app.scoutguide.net"}
    assert "test.scoutguide.net" not in "".join(_text(p) for p in _sources())


def test_near_fields_agree_with_the_server() -> None:
    """Each field that the parser reads is a field of GET /api/near."""
    from scout.api import near

    server = set(near.LISTING_ITEM_FIELDS) | set(near.PLACE_ITEM_FIELDS) | set(near.EVENT_ITEM_FIELDS)
    model = _text(KOTLIN / "NearModel.kt")
    item_part = model[model.index("private fun item(") :]
    read = set(re.findall(r'(?:o\.opt|text|positive)\(\s*(?:o,\s*)?"([a-z_]+)"', item_part))
    assert read, "The test did not find the fields of the parser."
    assert read <= server, read - server
    assert {"kind", "id", "lat", "lon", "distance_m", "alert", "is_new"} <= read
    layers = set(re.findall(r'[A-Z]+\("([a-z]+)"\)', model))
    assert layers == {"listings", "events", "campgrounds", "places"}


def test_host_test_is_recorded() -> None:
    """Row AA-01: the result of isAppDrivenRefreshEnabled() is recorded and the update method agrees."""
    session = _text(KOTLIN / "ScoutCarAppService.kt")
    assert "isAppDrivenRefreshEnabled" in session
    assert "CarAppApiLevels.LEVEL_6" in session
    assert "hostRecord" in session
    assert "made.appDrivenRefresh = hostTest(prefs)" in session
    controller = _text(KOTLIN / "CarController.kt")
    assert "ListUpdatePolicy.decide(" in controller and "appDrivenRefresh = appDrivenRefresh" in controller
    screens = _text(KOTLIN / "CarScreens.kt")
    assert "setOnContentRefreshListener" in screens
    assert "PlaceListMapTemplate" in screens and "CarContext.ACTION_NAVIGATE" in screens


def test_check_script_runs_the_car_tests() -> None:
    script = _text(ANDROID / "scripts/check-android.sh")
    assert ":car:testDebugUnitTest" in script and ":car:lintDebug" in script
