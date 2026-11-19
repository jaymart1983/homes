#!/usr/bin/env bash
# Build the signed release of the Scout Android shell in WSL (MOB-03): an .aab for Play internal testing
# and a universal .apk for a direct install.
#
# Usage:
#   export SCOUT_ANDROID_KEYSTORE_PASSWORD   (set it from the password manager, never on the command line)
#   scout/mobile/android/scripts/release-wsl.sh --keystore <path to upload.jks> \
#     --google-services <path to google-services.json> [--alias upload] [--out <dir>] \
#     [-PscoutVersionCode=<n>] [-PscoutVersionName=<name>]
#
# Environment:
#   SCOUT_ANDROID_KEYSTORE_PASSWORD  the password of upload.jks (required)
#   SCOUT_ANDROID_KEY_PASSWORD       the password of the key (optional, default: the keystore password)
#
# Defaults:
#   version code  the UTC time as YYMMDDHH, for example 26111816. Play accepts 2100000000 or less.
#                 Use a higher value for each upload. Two builds in the same hour need -PscoutVersionCode.
#   version name  2.<YYYY.MMDD>, for example 2.2026.1118
#   output        ~/scout-android-release/<version name>-<version code>/
#
# The script writes no password to a file and prints no password. The Gradle build reads the passwords
# from the environment (app/build.gradle). The script copies google-services.json into app/ for the build
# and removes it after the build. Build in a WSL-native copy of the repository: /mnt/c is slow.
set -euo pipefail
set +x

ANDROID_DIR="$(cd "$(dirname "$0")/.." && pwd)"
MOBILE_DIR="$(cd "$ANDROID_DIR/.." && pwd)"
PLAY_MAX_VERSION_CODE=2100000000

log() { printf '[release-wsl] %s\n' "$*"; }
fail() { printf '[release-wsl] ERROR: %s\n' "$*" >&2; exit 1; }
usage() { sed -n '5,9p' "$0" | sed 's/^# \{0,1\}//' >&2; exit 2; }

keystore=""
services=""
alias_name="upload"
out_dir=""
version_code=""
version_name=""
while [[ $# -gt 0 ]]; do
  case "$1" in
    --keystore) keystore="${2:-}"; shift 2 ;;
    --google-services) services="${2:-}"; shift 2 ;;
    --alias) alias_name="${2:-}"; shift 2 ;;
    --out) out_dir="${2:-}"; shift 2 ;;
    -PscoutVersionCode=*) version_code="${1#*=}"; shift ;;
    -PscoutVersionName=*) version_name="${1#*=}"; shift ;;
    -h|--help) usage ;;
    *) fail "Unknown argument. Give the password only in SCOUT_ANDROID_KEYSTORE_PASSWORD. See --help." ;;
  esac
done

[[ -n "$keystore" && -n "$services" ]] || usage
[[ -n "${SCOUT_ANDROID_KEYSTORE_PASSWORD:-}" ]] || fail "Set SCOUT_ANDROID_KEYSTORE_PASSWORD. The script does not take the password as an argument."
[[ -f "$keystore" ]] || fail "The keystore does not exist: $keystore"
[[ -f "$services" ]] || fail "google-services.json does not exist: $services"
keystore="$(cd "$(dirname "$keystore")" && pwd)/$(basename "$keystore")"
services="$(cd "$(dirname "$services")" && pwd)/$(basename "$services")"
[[ "$alias_name" =~ ^[A-Za-z0-9._-]{1,64}$ ]] || fail "The key alias is not valid."

stamp="$(date -u +%Y%m%d%H)"
if [[ -z "$version_code" ]]; then
  version_code="$((10#${stamp:2:8}))"
fi
[[ "$version_code" =~ ^[1-9][0-9]{0,9}$ ]] || fail "The version code must be a whole number from 1."
(( version_code <= PLAY_MAX_VERSION_CODE )) || fail "The version code $version_code is more than the Play limit $PLAY_MAX_VERSION_CODE."
[[ -n "$version_name" ]] || version_name="2.${stamp:0:4}.${stamp:4:4}"
[[ "$version_name" =~ ^[0-9A-Za-z._-]{1,64}$ ]] || fail "The version name is not valid."
[[ -n "$out_dir" ]] || out_dir="$HOME/scout-android-release/$version_name-$version_code"

# Tools.
if [[ -z "${JAVA_HOME:-}" ]]; then
  for candidate in /usr/lib/jvm/java-21-openjdk-amd64 "$HOME/jdk/jdk-21.0.13+9"; do
    if [[ -x "$candidate/bin/java" ]]; then export JAVA_HOME="$candidate"; break; fi
  done
fi
[[ -n "${JAVA_HOME:-}" && -x "$JAVA_HOME/bin/java" ]] || fail "JDK 21 is missing. Run scripts/setup-wsl-toolchain.sh."
# apksigner starts "java" from PATH.
export PATH="$JAVA_HOME/bin:$PATH"
export ANDROID_HOME="${ANDROID_HOME:-$HOME/android-sdk}"
[[ -d "$ANDROID_HOME" ]] || fail "The Android SDK is missing. Run scripts/setup-wsl-toolchain.sh."
apksigner="$(printf '%s\n' "$ANDROID_HOME"/build-tools/*/apksigner | sort -V | tail -1)"
[[ -x "$apksigner" ]] || fail "apksigner is missing. Run scripts/setup-wsl-toolchain.sh."

# google-services.json goes into app/ for the build only.
target_services="$ANDROID_DIR/app/google-services.json"
tmp="$(mktemp -d)"
copied=0
cleanup() {
  rm -rf "$tmp"
  if [[ "$copied" == 1 ]]; then rm -f "$target_services"; fi
}
trap cleanup EXIT
if [[ -e "$target_services" ]]; then
  cmp -s "$services" "$target_services" || fail "app/google-services.json exists and is different. Remove it first."
else
  cp "$services" "$target_services"
  copied=1
fi

# The properties file holds no password. app/build.gradle reads the passwords from the environment.
chmod 700 "$tmp"
printf 'storeFile=%s\nkeyAlias=%s\n' "$keystore" "$alias_name" >"$tmp/signing.properties"

log "Sync the web assets and the plugins into the Android project."
if [[ ! -d "$MOBILE_DIR/node_modules/@capacitor/android" ]]; then
  (cd "$MOBILE_DIR" && npm ci --no-audit --no-fund >/dev/null)
fi
(cd "$MOBILE_DIR" && npm run --silent sync:android)

log "Build version $version_name ($version_code): signed .aab and signed universal .apk."
rm -rf "$ANDROID_DIR/app/build/outputs/bundle/release" "$ANDROID_DIR/app/build/outputs/apk/release"
"$ANDROID_DIR/gradlew" -p "$ANDROID_DIR" --no-daemon --console=plain \
  -PscoutSigningProperties="$tmp/signing.properties" \
  -PscoutVersionCode="$version_code" -PscoutVersionName="$version_name" \
  :app:bundleRelease :app:assembleRelease

aab_src="$ANDROID_DIR/app/build/outputs/bundle/release/app-release.aab"
apk_src="$ANDROID_DIR/app/build/outputs/apk/release/app-release.apk"
[[ -f "$aab_src" ]] || fail "The release bundle is missing."
[[ -f "$apk_src" ]] || fail "The release APK is missing."

mkdir -p "$out_dir"
aab="$out_dir/scout-$version_name-$version_code.aab"
apk="$out_dir/scout-$version_name-$version_code-universal.apk"
cp "$aab_src" "$aab"
cp "$apk_src" "$apk"

"$JAVA_HOME/bin/jarsigner" -verify "$aab" >/dev/null || fail "The .aab has no valid signature."
"$apksigner" verify "$apk" >/dev/null || fail "The .apk has no valid signature."
cert_sha256="$("$apksigner" verify --print-certs "$apk" | sed -n 's/^Signer #1 certificate SHA-256 digest: //p' | head -1)"
[[ -n "$cert_sha256" ]] || fail "apksigner did not give the certificate SHA-256."
aab_cert_sha256="$("$JAVA_HOME/bin/keytool" -printcert -jarfile "$aab" | sed -n 's/^[[:space:]]*SHA256: //p' | head -1)"
upper_colon() { tr 'a-f' 'A-F' | sed 's/../&:/g; s/:$//'; }
cert_colon="$(printf '%s' "$cert_sha256" | upper_colon)"
[[ "$aab_cert_sha256" == "$cert_colon" ]] || fail "The .aab and the .apk have different signing certificates."

log "Done."
printf '  version name     %s\n  version code     %s\n' "$version_name" "$version_code"
printf '  aab              %s\n  aab SHA-256      %s\n' "$aab" "$(sha256sum "$aab" | cut -d' ' -f1)"
printf '  apk              %s\n  apk SHA-256      %s\n' "$apk" "$(sha256sum "$apk" | cut -d' ' -f1)"
printf '  upload cert SHA-256 (assetlinks.json) %s\n' "$cert_colon"
