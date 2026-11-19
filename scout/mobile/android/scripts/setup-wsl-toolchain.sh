#!/usr/bin/env bash
# Install the toolchain of the Scout Android shell in WSL Ubuntu 24.04 (MOB-03).
#
# Usage: scout/mobile/android/scripts/setup-wsl-toolchain.sh
#
# It installs these pinned versions. Run it again to repair an install. It skips each part that is correct.
#   JDK 21:            apt openjdk-21-jdk-headless (only with sudo without a password),
#                      else Eclipse Temurin 21.0.13+9 in ~/jdk (SHA-256 check)
#   Command-line tools: cmdline-tools 19.0 (build 13114758) in ~/android-sdk/cmdline-tools/latest (SHA-256 check)
#   SDK packages:      platforms;android-36 (revision 2), build-tools;36.1.0, build-tools;35.0.0 (the default
#                      of AGP 8.13 for each module), platform-tools 37.0.1
#
# The script accepts the Android SDK licenses for this computer (yes | sdkmanager --licenses).
# It needs curl, unzip and sha256sum. It makes no request to a listing portal.
# After the install, add the two lines that it prints to ~/.bashrc, or let check-android.sh find the paths.
set -euo pipefail

SDK="${ANDROID_HOME:-$HOME/android-sdk}"
JDK_DIR="$HOME/jdk"

APT_JDK_VERSION="21.0.13.0.3+1-1~24.04.1"
TEMURIN_TAG="jdk-21.0.13+9"
TEMURIN_URL="https://github.com/adoptium/temurin21-binaries/releases/download/jdk-21.0.13%2B9/OpenJDK21U-jdk_x64_linux_hotspot_21.0.13_9.tar.gz"
TEMURIN_SHA256="d7f5d5cf865a2902b70ff549b97586a7d3f234e016f041ab447ea740c7d66d1c"

CMDLINE_TOOLS_VERSION="19.0"
CMDLINE_TOOLS_URL="https://dl.google.com/android/repository/commandlinetools-linux-13114758_latest.zip"
CMDLINE_TOOLS_SHA256="7ec965280a073311c339e571cd5de778b9975026cfcbe79f2b1cdcb1e15317ee"

PLATFORM="platforms;android-36"
PLATFORM_REVISION="2"
BUILD_TOOLS="build-tools;36.1.0"
# AGP 8.13.0 builds each module (also the Capacitor plugins) with its default build tools 35.0.0.
AGP_BUILD_TOOLS="build-tools;35.0.0"
PLATFORM_TOOLS_VERSION="37.0.1"

log() { printf '[setup-wsl-toolchain] %s\n' "$*"; }
fail() { printf '[setup-wsl-toolchain] ERROR: %s\n' "$*" >&2; exit 1; }

for tool in curl unzip sha256sum tar; do
  command -v "$tool" >/dev/null || fail "$tool is missing. Install it with apt."
done
[[ "$(uname -m)" == "x86_64" ]] || fail "This script supports x86_64 only."

download() { # url, sha256, target file
  curl -fsSL --retry 3 -o "$3" "$1"
  echo "$2  $3" | sha256sum -c --quiet - || { rm -f "$3"; fail "The SHA-256 of $1 is not correct."; }
}

# 1. JDK 21.
JAVA_HOME_OUT=""
if [[ -x /usr/lib/jvm/java-21-openjdk-amd64/bin/javac ]]; then
  JAVA_HOME_OUT=/usr/lib/jvm/java-21-openjdk-amd64
  log "JDK 21 from apt is present."
elif sudo -n true 2>/dev/null; then
  log "Install openjdk-21-jdk-headless=$APT_JDK_VERSION with apt."
  sudo -n apt-get install -y --no-install-recommends "openjdk-21-jdk-headless=$APT_JDK_VERSION"
  JAVA_HOME_OUT=/usr/lib/jvm/java-21-openjdk-amd64
elif [[ -x "$JDK_DIR/$TEMURIN_TAG/bin/javac" ]]; then
  JAVA_HOME_OUT="$JDK_DIR/$TEMURIN_TAG"
  log "Temurin $TEMURIN_TAG is present."
else
  log "apt needs sudo with a password. Install Temurin $TEMURIN_TAG in $JDK_DIR."
  mkdir -p "$JDK_DIR"
  tmp="$(mktemp -d)"
  download "$TEMURIN_URL" "$TEMURIN_SHA256" "$tmp/jdk.tar.gz"
  tar -xzf "$tmp/jdk.tar.gz" -C "$JDK_DIR"
  rm -rf "$tmp"
  JAVA_HOME_OUT="$JDK_DIR/$TEMURIN_TAG"
fi
export JAVA_HOME="$JAVA_HOME_OUT"
"$JAVA_HOME/bin/java" -version 2>&1 | head -1

# 2. Command-line tools.
SDKMANAGER="$SDK/cmdline-tools/latest/bin/sdkmanager"
if [[ -x "$SDKMANAGER" ]] && grep -q "^Pkg.Revision=$CMDLINE_TOOLS_VERSION" "$SDK/cmdline-tools/latest/source.properties" 2>/dev/null; then
  log "Command-line tools $CMDLINE_TOOLS_VERSION are present."
else
  log "Install the command-line tools $CMDLINE_TOOLS_VERSION in $SDK."
  mkdir -p "$SDK/cmdline-tools"
  tmp="$(mktemp -d)"
  download "$CMDLINE_TOOLS_URL" "$CMDLINE_TOOLS_SHA256" "$tmp/cmdline-tools.zip"
  unzip -q "$tmp/cmdline-tools.zip" -d "$tmp"
  rm -rf "$SDK/cmdline-tools/latest"
  mv "$tmp/cmdline-tools" "$SDK/cmdline-tools/latest"
  rm -rf "$tmp"
fi

# 3. SDK packages. sdkmanager checks the SHA-1 of each package from the Google repository.
export ANDROID_HOME="$SDK"
log "Accept the SDK licenses."
yes 2>/dev/null | "$SDKMANAGER" --sdk_root="$SDK" --licenses >/dev/null || true
log "Install $PLATFORM, $BUILD_TOOLS, $AGP_BUILD_TOOLS and platform-tools."
"$SDKMANAGER" --sdk_root="$SDK" --install "$PLATFORM" "$BUILD_TOOLS" "$AGP_BUILD_TOOLS" "platform-tools" >/dev/null

prop() { grep -E "^$2=" "$SDK/$1/source.properties" | cut -d= -f2; }
[[ "$(prop platforms/android-36 Pkg.Revision)" == "$PLATFORM_REVISION" ]] \
  || log "WARNING: platforms;android-36 has revision $(prop platforms/android-36 Pkg.Revision), not $PLATFORM_REVISION."
[[ "$(prop platform-tools Pkg.Revision)" == "$PLATFORM_TOOLS_VERSION" ]] \
  || log "WARNING: platform-tools is $(prop platform-tools Pkg.Revision), not $PLATFORM_TOOLS_VERSION. sdkmanager installs only the newest stable version."

log "Installed:"
"$SDKMANAGER" --sdk_root="$SDK" --list_installed 2>/dev/null | sed -n '/^ *Path/,$p'
log "Add these lines to ~/.bashrc:"
printf '  export JAVA_HOME=%s\n  export ANDROID_HOME=%s\n' "$JAVA_HOME_OUT" "$SDK"
