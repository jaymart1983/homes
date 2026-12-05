#!/usr/bin/env bash
# Build the native PostGIS test image scout-pg-native:16-3.6 on this computer.
# lib.sh uses this image for local tests when the host is arm64 and CI is not set.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
docker build -t scout-pg-native:16-3.6 .
