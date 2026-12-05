# Native PostGIS test image for local tests on an Apple Silicon Mac (owner, 2026-11-15).
# The pinned image postgis/postgis:16-3.6 is amd64 only. On arm64 it runs under emulation and uses much CPU.
# This image has the same PostGIS package and the same init script. GitHub CI keeps the pinned amd64 image.
# Build: scout/ops/ci/pg-native/build.sh
# postgres 16.14-trixie, last pushed 2026-08-05.
FROM postgres:16.14-trixie@sha256:95206741a5b214807675e14165369d05b93a9cf692223b616d07cca227e74b0b

ARG POSTGIS_PKG=3.6.4+dfsg-2.pgdg13+1
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      "postgresql-16-postgis-3=${POSTGIS_PKG}" \
      "postgresql-16-postgis-3-scripts=${POSTGIS_PKG}" \
 && rm -rf /var/lib/apt/lists/*

# Copied from postgis/postgis:16-3.6 (sha256:d07ce3f0...).
COPY --chmod=644 10_postgis.sh /docker-entrypoint-initdb.d/10_postgis.sh
