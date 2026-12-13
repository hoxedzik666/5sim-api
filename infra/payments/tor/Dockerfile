# Tor client image for XMR payments (spec 04 2.3, 03 3.3; decision D-20: package from deb.torproject.org,
# repository key pinned by fingerprint). Client only; the torrc in this directory is baked in, dev mounts
# torrc.dev over it. Build from this directory:
#   docker build -t local/xmr-tor:0.4.9.18 infra/payments/tor
#
# Provenance, checked 2026-12-13:
#   - deb.torproject.org.asc = https://deb.torproject.org/torproject.org/<FPR>.asc, committed. Accepted only if it
#     holds exactly one primary key with fingerprint TOR_APT_SIGNER_FPR (the same fingerprint names the key on
#     support.torproject.org/apt/tor-deb-repo). Its signing subkey expires 2027-11-01: after that apt rejects the
#     repository until the file is refreshed from the URL above (re-check the fingerprint when you do).
#   - TOR_DEB_SHA256 = SHA-256 of tor_<TOR_VERSION>_amd64.deb, equal to the SHA256 in the signed Packages index
#     (apt-cache show). Dependencies come from the signed Debian archive.
#   - deb.torproject.org keeps only current versions: when the build fails on a vanished version, bump
#     TOR_VERSION and TOR_DEB_SHA256 together (security releases matter here).
# Base: Debian 13 (trixie) slim, digest of the multi-arch index, pulled 2026-12-13; bump tag + digest together.
ARG DEBIAN_IMAGE=debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0

# ---------------------------------------------------------------- keyring: check the pinned repository key
FROM ${DEBIAN_IMAGE} AS keyring
ARG TOR_APT_SIGNER_FPR=A3C4F0F979CAA22CDBA8F512EE8CBC9E886DDD89
RUN apt-get update \
 && apt-get install -y --no-install-recommends gpg \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY deb.torproject.org.asc key.asc
RUN set -eu; \
    primaries=$(gpg --batch --with-colons --show-keys key.asc 2>/dev/null \
      | awk -F: '$1 == "pub" { want = 1; next } want && $1 == "fpr" { print $10; want = 0 }'); \
    test "$primaries" = "$TOR_APT_SIGNER_FPR"; \
    gpg --batch --dearmor < key.asc > deb.torproject.org-keyring.gpg; \
    echo "Tor repository key OK: $primaries"

# ---------------------------------------------------------------- runtime
FROM ${DEBIAN_IMAGE} AS runtime
ARG TOR_VERSION=0.4.9.18-1~d13.trixie+1
ARG TOR_DEB_SHA256=99008736c3ff326c9e1f620758c6875c70e5fcf80955a069227ba3f0f584a589
COPY --from=keyring /build/deb.torproject.org-keyring.gpg /usr/share/keyrings/deb.torproject.org-keyring.gpg
# The .deb is downloaded, hash-checked against the pin, then installed from the local file.
# setuid/setgid bits are stripped from every file (nothing in this image needs them).
RUN set -eu; \
    apt-get update; \
    apt-get install -y --no-install-recommends ca-certificates; \
    echo "deb [signed-by=/usr/share/keyrings/deb.torproject.org-keyring.gpg] https://deb.torproject.org/torproject.org trixie main" \
      > /etc/apt/sources.list.d/tor.list; \
    apt-get update; \
    mkdir /tmp/tor-deb; cd /tmp/tor-deb; \
    apt-get download "tor=${TOR_VERSION}"; \
    test "$(find . -maxdepth 1 -name 'tor_*.deb' | wc -l)" -eq 1; \
    deb=$(find . -maxdepth 1 -name 'tor_*.deb'); \
    echo "${TOR_DEB_SHA256}  ${deb}" | sha256sum -c -; \
    apt-get install -y --no-install-recommends "${deb}"; \
    cd /; rm -rf /tmp/tor-deb; \
    test "$(dpkg-query -W -f '${Version}' tor)" = "$TOR_VERSION"; \
    rm -rf /var/lib/apt/lists/*; \
    groupadd --system --gid 10004 torclient; \
    useradd --system --uid 10004 --gid 10004 --home-dir /var/lib/tor --no-create-home --shell /usr/sbin/nologin torclient; \
    rm -rf /var/lib/tor /etc/tor/torrc-defaults; \
    install -d -o 10004 -g 10004 -m 0700 /var/lib/tor; \
    find / -xdev -perm /6000 -type f -exec chmod a-s {} +
COPY --chmod=0644 torrc /etc/tor/torrc
USER 10004:10004
# Healthy = every SocksPort in the active torrc accepts TCP. No traffic to third parties; circuit and
# node reachability are reported by the payments.node_probe job (spec 03 section 5).
HEALTHCHECK --interval=30s --timeout=5s --start-period=60s --retries=3 \
  CMD ["/bin/bash", "-c", "set -e; n=0; while read -r k a _; do [[ $k == SocksPort ]] || continue; exec 3<>\"/dev/tcp/${a%:*}/${a##*:}\"; exec 3>&-; n=$((n + 1)); done < /etc/tor/torrc; ((n > 0))"]
# --defaults-torrc /dev/null: only /etc/tor/torrc applies (no distribution defaults such as User/RunAsDaemon).
ENTRYPOINT ["/usr/bin/tor", "--defaults-torrc", "/dev/null", "-f", "/etc/tor/torrc"]
