# syntax=docker/dockerfile:1
# Multi-stage distroless non-root build for Homes (homelab-ops/platform Go + SvelteKit 5 PWA).
# Enforces E-3 (zero browser binaries in image) and read-only rootfs compatibility.

# Stage 1: Build SvelteKit 5 static PWA (pinned Node 26)
FROM node:26-bookworm-slim@sha256:bc0a2afd3b74ce12222fc8bab99271e66257f021078f5f4a5d687a77d280c1d9 AS web
WORKDIR /src/web
COPY web/package.json web/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY web/ ./
RUN npm run build

# Stage 2: Build static Go binary with //go:embed SvelteKit assets
FROM golang:1.26-alpine@sha256:4d2cf55d41880773be5cf6ad35fbdd53d3555d44e476a7892594482eac973bbe AS builder
WORKDIR /src
COPY go.mod go.sum ./
COPY vendor/ ./vendor/
COPY cmd/ ./cmd/
COPY internal/ ./internal/
COPY web/embed.go ./web/embed.go
COPY --from=web /src/web/build ./web/build
RUN CGO_ENABLED=0 GOOS=linux go build -mod=vendor -trimpath -ldflags="-s -w" -o /out/homes ./cmd/homes

# Stage 3: Minimal distroless non-root runtime (~25-40 MB RAM, zero browsers, zero shell)
FROM gcr.io/distroless/static-debian12:nonroot@sha256:afa5c872c891853ca7fcf1f12c3edb23f7eeef36189728842dd51042ff57f7ab
ARG APP_COMMIT=""
ENV APP_COMMIT=${APP_COMMIT}
COPY --from=builder /out/homes /homes
EXPOSE 8080
USER nonroot:nonroot
ENTRYPOINT ["/homes"]
