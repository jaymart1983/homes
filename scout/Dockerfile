# syntax=docker/dockerfile:1
# One package, two images (proposal-data-first.md 2.2). The target "app" is the phase 0 image.
# Each base image is pinned by digest. Each digest is 14 days old or more on 2026-11-14.
# No stage installs a browser (E-3). scout/ops/ci/no-browser.sh checks the result.

ARG PYTHON_IMAGE=python:3.12-slim-bookworm@sha256:e697c81897302a4c4333bade000d98038fbb21eb064f8ee1fd42d02ebcd9d337
ARG NODE_IMAGE=node:26-bookworm-slim@sha256:bc0a2afd3b74ce12222fc8bab99271e66257f021078f5f4a5d687a77d280c1d9
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.6@sha256:af22a52f5eafef3d78e551599d405c02df61919d18028f0cea8eda93bc9986d0
# P0-08a: the Tunnel connector (cloudflared 2026.10.7) and dbmate 2.37.0 for the one-time migrate step.
ARG CLOUDFLARED_IMAGE=cloudflare/cloudflared:2026.10.7@sha256:4955524aeaa379e154023d5a027c250f7b35041a2e7e950cf13f144bc9b9c5ba
ARG DBMATE_IMAGE=ghcr.io/amacneil/dbmate:2.37.0@sha256:0101fcc9999596f4a6930e5627296cd91f3bfa225e3e8c1699fc00881e439cc6

FROM ${UV_IMAGE} AS uv
FROM ${CLOUDFLARED_IMAGE} AS cloudflared
FROM ${DBMATE_IMAGE} AS dbmate

# Stage 1: build the static web app.
FROM ${NODE_IMAGE} AS web
WORKDIR /src/web
COPY web/package.json web/package-lock.json web/.npmrc ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# Stage 2: install the locked Python dependencies into a virtual environment.
FROM ${PYTHON_IMAGE} AS python-deps
COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PYTHON_DOWNLOADS=never UV_PROJECT_ENVIRONMENT=/opt/venv
WORKDIR /src
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-dev --no-install-project
COPY scout/ ./scout/
RUN uv sync --locked --no-dev --no-editable

# DB-BACKUP: the signing key of the PostgreSQL apt repository (PGDG). The Debian package postgresql-common
# holds the key file. Only this stage installs that package. The app stage copies the key file only.
FROM ${PYTHON_IMAGE} AS pgdg-key
RUN apt-get update \
    && apt-get install -y --no-install-recommends postgresql-common \
    && cp /usr/share/postgresql-common/pgdg/apt.postgresql.org.asc /pgdg.asc

# Stage 3: the app image. A non-root user runs it.
FROM ${PYTHON_IMAGE} AS app
ENV PATH=/opt/venv/bin:$PATH PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
RUN groupadd --system --gid 10001 scout \
    && useradd --system --uid 10001 --gid scout --no-create-home --shell /usr/sbin/nologin scout
# DB-BACKUP: pg_dump and pg_restore 16 for the worker job ops.db_backup (scout/ops/runbooks/db-backup.md).
# The client major version is the server major version (postgis/postgis:16-3.6). Debian bookworm has 15 only.
# Exact pins: postgresql-client-16 16.15 and libpq5 18.6 (both from August 2026, the versions of the db image).
# PGDG keeps some older versions in its pool. When a pin is gone, choose the newest version that is 7 days old.
COPY --from=pgdg-key /pgdg.asc /usr/share/keyrings/pgdg.asc
RUN echo "deb [signed-by=/usr/share/keyrings/pgdg.asc] https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" \
        >/etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends \
        postgresql-client-16=16.15-1.pgdg12+2 libpq5=18.6-1.pgdg12+2 postgresql-client-common=294.pgdg12+2 \
    && rm -rf /var/lib/apt/lists/* \
    && /usr/lib/postgresql/16/bin/pg_dump --version
COPY --from=python-deps /opt/venv /opt/venv
COPY --from=web /src/web/build /opt/scout/web
# P0-08a: static binaries for the Tunnel and the migrate step, the migrations, and the host ops files.
# The ops files in the image let the owner copy the scripts of one release with "docker run".
COPY --from=cloudflared /usr/local/bin/cloudflared /usr/local/bin/cloudflared
COPY --from=dbmate /usr/local/bin/dbmate /usr/local/bin/dbmate
COPY db/migrations /opt/scout/db/migrations
# P0-05: the area seed and the legacy import SQL for the cutover runbook (scout/ops/runbooks/db-cutover.md).
COPY db/seeds /opt/scout/db/seeds
COPY db/migrate_legacy /opt/scout/db/migrate_legacy
COPY ops /opt/scout/ops
# REF-01: the seed files (for example data/ref_layers.yaml). The worker reads them from /opt/scout/data.
COPY data /opt/scout/data
USER scout:scout
EXPOSE 8000
HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import urllib.request as u; u.urlopen('http://127.0.0.1:8000/healthz', timeout=4)"]
CMD ["uvicorn", "scout.main:app", "--host", "0.0.0.0", "--port", "8000", "--proxy-headers"]
