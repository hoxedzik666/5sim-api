# Monero wallet image: view-only monero-wallet-rpc (target `wallet`, default) and monerod (target `daemon`,
# compose profile own-node). Spec: docs/superpowers/specs/xmr/04-infra-deployment.md 1.4, 03 sections 3 and 6.
# Build from this directory (the build context holds only the files below, no secrets):
#   docker build -t local/xmr-wallet-rpc:v0.18.5.5 infra/payments/wallet
#   docker build --target daemon -t local/xmr-monerod:v0.18.5.5 infra/payments/wallet
#
# The official Monero CLI release is verified twice before anything from it is used:
#   1. hashes-<version>.txt (a copy of https://www.getmonero.org/downloads/hashes.txt, committed because the
#      site only serves the hashes of the newest release) must carry a valid signature whose PRIMARY key
#      fingerprint is MONERO_SIGNER_FPR. binaryfate.asc is monero-project/monero utils/gpg_keys/binaryfate.asc.
#   2. SHA-256 of the downloaded archive == MONERO_SHA256 == the value in the signed part of the hashes file.
# Pins checked 2026-12-13 (key fingerprint: getmonero.org advanced verification guide + key file from the
# monero repo; hashes signed 2026-12-07). Bump MONERO_VERSION, MONERO_SHA256 and hashes-<version>.txt
# together; network upgrades (hard forks) make new releases mandatory.
# Base: Debian 13 (trixie) slim, digest of the multi-arch index, pulled 2026-12-13; bump tag + digest together.
ARG DEBIAN_IMAGE=debian:trixie-slim@sha256:8aa5a7bf5a1955bddbe7d74fcdd0b91ab30e74362a8b73af672b0481b35b44a0

# ---------------------------------------------------------------- fetch: verify signature, hash, unpack
FROM ${DEBIAN_IMAGE} AS fetch
ARG MONERO_VERSION=v0.18.5.5
ARG MONERO_SHA256=143522112e46ff2a878e96986302da732fa51a34411e4a3a75e75c3775f82978
ARG MONERO_SIGNER_FPR=81AC591FE9C4B65C5806AFC3F0AF4D462A0BDF92
ARG MONERO_ARCHIVE=monero-linux-x64-${MONERO_VERSION}.tar.bz2
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg bzip2 \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY binaryfate.asc hashes-${MONERO_VERSION}.txt ./
# gpg --decrypt writes only the signed part and exits non-zero on a bad signature; the status lines must show
# a VALIDSIG whose last field (primary key fingerprint) is the pinned one, and no bad/expired/revoked state.
RUN set -eu; \
    export GNUPGHOME=/build/gnupg; mkdir -m 700 "$GNUPGHOME"; \
    gpg --batch --quiet --import binaryfate.asc; \
    gpg --batch --status-file gpg.status --output hashes.verified --decrypt "hashes-${MONERO_VERSION}.txt" 2>/dev/null; \
    grep -Eq "^\[GNUPG:\] VALIDSIG [0-9A-F]{40} .* ${MONERO_SIGNER_FPR}\$" gpg.status; \
    if grep -Eq '^\[GNUPG:\] (BADSIG|ERRSIG|EXPSIG|EXPKEYSIG|REVKEYSIG)' gpg.status; then exit 1; fi; \
    test "$(awk -v f="$MONERO_ARCHIVE" '$2 == f' hashes.verified | wc -l)" -eq 1; \
    signed=$(awk -v f="$MONERO_ARCHIVE" '$2 == f { print $1 }' hashes.verified); \
    test "${#signed}" -eq 64; \
    test "$signed" = "$MONERO_SHA256"; \
    echo "signed hashes file OK for $MONERO_ARCHIVE"
RUN set -eu; \
    curl -fsSL --proto '=https' --proto-redir '=https' --tlsv1.2 -o "$MONERO_ARCHIVE" \
      "https://downloads.getmonero.org/cli/${MONERO_ARCHIVE}"; \
    echo "${MONERO_SHA256}  ${MONERO_ARCHIVE}" | sha256sum -c -; \
    mkdir out bin; \
    tar -xjf "$MONERO_ARCHIVE" -C out --strip-components=1 --no-same-owner; \
    install -m 0755 out/monero-wallet-rpc out/monero-wallet-cli out/monerod bin/

# ---------------------------------------------------------------- base: runtime tools
# curl + jq: the entrypoint's RPC probes (view-only gate, healthcheck, store). bash is part of the base.
# setuid/setgid bits are stripped from every file (nothing in these images needs them).
FROM ${DEBIAN_IMAGE} AS base
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl jq \
 && rm -rf /var/lib/apt/lists/* \
 && find / -xdev -perm /6000 -type f -exec chmod a-s {} +

# ---------------------------------------------------------------- daemon: monerod, only for profile own-node
# No HEALTHCHECK here: the RPC bind address comes from compose (172.30.34.10); compose defines the check.
# Own uid 10005 (not the wallet's 10002): the node never shares file access with the wallet volume.
FROM base AS daemon
RUN groupadd --system --gid 10005 monerod \
 && useradd --system --uid 10005 --gid 10005 --home-dir /data --no-create-home --shell /usr/sbin/nologin monerod \
 && install -d -o 10005 -g 10005 -m 0700 /data
COPY --from=fetch /build/bin/monerod /usr/local/bin/
USER 10005:10005
WORKDIR /data
EXPOSE 18081
ENTRYPOINT ["/usr/local/bin/monerod", "--non-interactive", "--data-dir", "/data"]

# ---------------------------------------------------------------- wallet: view-only wallet RPC (default target)
# /wallet must be a named volume (compose: wallet_data); /tmp must be a tmpfs (config with secrets lives there).
# No VOLUME instruction on purpose: it would create anonymous volumes for every `docker run`.
# wallet-health is the entrypoint script under a second name (it dispatches on its program name).
FROM base AS wallet
RUN groupadd --system --gid 10002 monero \
 && useradd --system --uid 10002 --gid 10002 --home-dir /wallet --no-create-home --shell /usr/sbin/nologin monero \
 && install -d -o 10002 -g 10002 -m 0700 /wallet
COPY --from=fetch /build/bin/monero-wallet-rpc /build/bin/monero-wallet-cli /usr/local/bin/
COPY --chmod=0755 wallet-entrypoint.sh /usr/local/bin/wallet-entrypoint
COPY --chmod=0755 wallet-entrypoint.sh /usr/local/bin/wallet-health
COPY --chmod=0755 wallet-store.sh /usr/local/bin/wallet-store
USER 10002:10002
WORKDIR /wallet
EXPOSE 18083
HEALTHCHECK --interval=30s --timeout=10s --start-period=180s --retries=3 CMD ["/usr/local/bin/wallet-health"]
ENTRYPOINT ["/usr/local/bin/wallet-entrypoint"]
