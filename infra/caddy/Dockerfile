# Caddy with the Cloudflare DNS plugin, so it can get a real certificate through a DNS challenge
# for a hostname that points at a private (home network) address. See docs/setup/phone.md.
FROM caddy:2-builder AS builder
RUN xcaddy build --with github.com/caddy-dns/cloudflare

FROM caddy:2
COPY --from=builder /usr/bin/caddy /usr/bin/caddy
COPY Caddyfile /etc/caddy/Caddyfile
