#!/usr/bin/env bash
# Local checks of the Scout Android shell (MOB-03).
#
# Usage (from any directory):
#   scout/mobile/android/scripts/check-android.sh            unit tests, lint, debug build, signing guard
#   scout/mobile/android/scripts/check-android.sh --release  also build a signed release bundle with a
#                                                            temporary key and a dummy google-services.json
#
# Needs: JDK 21, the Android SDK (ANDROID_HOME) and npm. The script makes no request to a listing portal.
# Gradle and npm download their pinned packages from Google Maven, Maven Central and the npm registry.
set -euo pipefail

ANDROID_DIR="$(cd "$(dirname "$0")/.." && pwd)"
MOBILE_DIR="$(cd "$ANDROID_DIR/.." && pwd)"
REPO_DIR="$(cd "$MOBILE_DIR/../.." && pwd)"
RELEASE=0
[[ "${1:-}" == "--release" ]] && RELEASE=1

log() { printf '[check-android] %s\n' "$*"; }
fail() { printf '[check-android] ERROR: %s\n' "$*" >&2; exit 1; }

if [[ -z "${JAVA_HOME:-}" ]]; then
  for candidate in /opt/homebrew/opt/openjdk@21/libexec/openjdk.jdk/Contents/Home /usr/lib/jvm/java-21-openjdk-amd64 "$HOME/jdk/jdk-21.0.13+9"; do
    if [[ -x "$candidate/bin/java" ]]; then export JAVA_HOME="$candidate"; break; fi
  done
fi
[[ -n "${JAVA_HOME:-}" && -x "$JAVA_HOME/bin/java" ]] || fail "JDK 21 is missing. Set JAVA_HOME."
for candidate in "$HOME/Library/Android/sdk" "$HOME/android-sdk"; do
  if [[ -z "${ANDROID_HOME:-}" && -d "$candidate" ]]; then export ANDROID_HOME="$candidate"; fi
done
[[ -n "${ANDROID_HOME:-}" && -d "$ANDROID_HOME" ]] || fail "The Android SDK is missing. Set ANDROID_HOME."

log "Sync the web assets and the plugins into the Android project."
if [[ ! -d "$MOBILE_DIR/node_modules/@capacitor/android" ]]; then
  (cd "$MOBILE_DIR" && npm ci --no-audit --no-fund >/dev/null)
fi
(cd "$MOBILE_DIR" && npm run --silent sync:android)

GRADLE=("$ANDROID_DIR/gradlew" -p "$ANDROID_DIR" --no-daemon --console=plain)

log "Unit tests, lint and the debug build."
# AA-01: the car module has plain unit tests and Robolectric screen tests.
"${GRADLE[@]}" :car:testDebugUnitTest :car:lintDebug :app:testDebugUnitTest :app:lintDebug :app:assembleDebug

log "Signing guard: a release build must stop without the signing properties file."
out="$("${GRADLE[@]}" -PscoutSigningProperties=/nonexistent/scout-signing.properties :app:bundleRelease --dry-run 2>&1 || true)"
grep -q "Release signing is not ready" <<<"$out" || fail "A release build started without the signing file."

log "Signing guard: a release build must stop when the signing file is in the repository."
inside="$REPO_DIR/scout/mobile/android/check-android-inside.properties"
trap 'rm -f "$inside"' EXIT
printf 'storeFile=%s\nstorePassword=x\nkeyAlias=x\nkeyPassword=x\n' "$inside" >"$inside"
out="$("${GRADLE[@]}" -PscoutSigningProperties="$inside" :app:bundleRelease --dry-run 2>&1 || true)"
rm -f "$inside"
grep -q "is in the repository" <<<"$out" || fail "A release build accepted a signing file in the repository."

if [[ "$RELEASE" == 1 ]]; then
  tmp="$(mktemp -d)"
  services="$ANDROID_DIR/app/google-services.json"
  [[ -e "$services" ]] && fail "app/google-services.json exists. The release smoke test does not replace a real file."
  trap 'rm -rf "$tmp"; rm -f "$services"' EXIT
  log "Release smoke test with a temporary key (outside the repository) and a dummy google-services.json."
  pass="check-$RANDOM-$RANDOM"
  "$JAVA_HOME/bin/keytool" -genkeypair -noprompt -keystore "$tmp/upload.jks" -storetype PKCS12 \
    -alias upload -keyalg RSA -keysize 3072 -validity 2 -storepass "$pass" -keypass "$pass" \
    -dname "CN=Scout check" >/dev/null 2>&1
  printf 'storeFile=%s\nstorePassword=%s\nkeyAlias=upload\nkeyPassword=%s\n' "$tmp/upload.jks" "$pass" "$pass" >"$tmp/signing.properties"
  cat >"$services" <<'JSON'
{
  "project_info": {"project_number": "000000000000", "project_id": "scout-check", "storage_bucket": "scout-check.appspot.com"},
  "client": [{
    "client_info": {"mobilesdk_app_id": "1:000000000000:android:0000000000000000", "android_client_info": {"package_name": "net.scoutguide.app"}},
    "oauth_client": [],
    "api_key": [{"current_key": "check-only-not-a-key"}],
    "services": {"appinvite_service": {"other_platform_oauth_client": []}}
  }],
  "configuration_version": "1"
}
JSON
  "${GRADLE[@]}" -PscoutSigningProperties="$tmp/signing.properties" -PscoutVersionCode=2 :app:bundleRelease
  aab="$ANDROID_DIR/app/build/outputs/bundle/release/app-release.aab"
  [[ -f "$aab" ]] || fail "The release bundle is missing."
  "$JAVA_HOME/bin/jarsigner" -verify "$aab" >/dev/null || fail "The release bundle has no valid signature."
  rm -f "$aab"
  log "The signed release bundle was built and verified. The script deleted it."
fi

log "All Android checks passed."
