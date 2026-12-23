#!/usr/bin/env bash
# Shared helpers for CI scripts. Source this file; do not run it directly.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
export REPO_DIR

# Pinned tool images by digest.
POSTGIS_IMAGE="postgis/postgis:16-3.6@sha256:d07ce3f06f657b6516c7511412232e97174d7e9dcf4c9fe520109b682b44a201"
DBMATE_IMAGE="ghcr.io/amacneil/dbmate:2.37.0@sha256:0101fcc9999596f4a6930e5627296cd91f3bfa225e3e8c1699fc00881e439cc6"
GITLEAKS_IMAGE="zricethezav/gitleaks:v8.30.1@sha256:c00b6bd0aeb3071cbcb79009cb16a60dd9e0a7c60e2be9ab65d25e6bc8abbb7f"
SHELLCHECK_IMAGE="koalaman/shellcheck:v0.11.0@sha256:61862eba1fcf09a484ebcc6feea46f1782532571a34ed51fedf90dd25f925a8d"
PG_PLATFORM="linux/amd64"
export POSTGIS_IMAGE DBMATE_IMAGE GITLEAKS_IMAGE SHELLCHECK_IMAGE PG_PLATFORM

log() { printf '[ci] %s\n' "$*"; }
fail() { printf '[ci] FAILED: %s\n' "$*" >&2; exit 1; }
