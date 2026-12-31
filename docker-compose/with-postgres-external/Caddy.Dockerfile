# Caddy with the major DNS-provider modules compiled in (for ACME DNS-01).
#
# The stock caddy:2 image only ships the HTTP-01 challenge, which can't issue
# wildcard certs. Broch needs wildcard TLS for tunnel subdomains, so we use
# DNS-01 — which means baking the DNS-provider modules into the binary via
# xcaddy. The ACTIVE provider is selected at runtime in tls.caddy, so one image
# serves any of these without a rebuild.
#
# Need a provider not listed here? Add it from
# https://github.com/orgs/caddy-dns/repositories and rebuild.
#
# This build must include caddy-dynamicdns and the supported DNS providers
# (Cloudflare, Azure DNS, Route 53), and acmeproxy, at this version, for a hostname
# under on-broch.io. The Caddyfile's global options block imports
# dynamic-dns.caddy, which — in DnsAutoRecords=Auto — uses the `dynamic_dns` option
# from caddy-dynamicdns; without that module compiled in, Caddy fails to parse the
# global block and won't start.

FROM caddy:2-builder AS builder

RUN xcaddy build \
    --with github.com/caddy-dns/cloudflare \
    --with github.com/caddy-dns/azure \
    --with github.com/caddy-dns/route53 \
    --with github.com/mholt/caddy-dynamicdns \
    --with github.com/caddy-dns/acmeproxy@v1.1.1

FROM caddy:2

COPY --from=builder /usr/bin/caddy /usr/bin/caddy
