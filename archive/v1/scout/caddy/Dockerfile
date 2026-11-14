# Caddy with the Cloudflare DNS plugin (Let's Encrypt DNS-01, no public :80).
# Use the latest stable Caddy for builder+runtime: 2.8.4 fails to compile the
# current caddy-dns/cloudflare (undefined zapslog.HandlerOptions).
FROM caddy:builder AS builder
RUN xcaddy build --with github.com/caddy-dns/cloudflare

FROM caddy:latest
COPY --from=builder /usr/bin/caddy /usr/bin/caddy
