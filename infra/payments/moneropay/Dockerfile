# The upstream MoneroPay image is a lone static binary: no shell and no HTTP client, so it cannot be
# health-checked. This adds curl around the same binary, taken from the upstream image pinned by digest.
# Base: the digest used by the wallet and tor images; bump tag + digest together.
ARG DEBIAN_IMAGE=debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0
FROM registry.gitlab.com/moneropay/moneropay:v2.8.1@sha256:e480b174755c3a2c33ba11cbad628ed9f7e6935c3081f954fc9b5e7d7c21ddd2 AS upstream

FROM ${DEBIAN_IMAGE}
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl \
 && rm -rf /var/lib/apt/lists/* \
 && find / -xdev -perm /6000 -type f -exec chmod a-s {} + \
 && groupadd --system --gid 10003 moneropay \
 && useradd --system --uid 10003 --gid 10003 --home-dir /data --no-create-home --shell /usr/sbin/nologin moneropay \
 && install -d -o 10003 -g 10003 -m 0700 /data
COPY --from=upstream /app/moneropay /usr/local/bin/moneropay
# MoneroPay loads its SQL migrations from ./db relative to the working directory.
COPY --from=upstream /app/db /app/db
USER 10003:10003
WORKDIR /app
ENTRYPOINT ["/usr/local/bin/moneropay"]
