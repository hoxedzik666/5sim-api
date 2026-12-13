# XMR payments — 04. Infrastruktura, sekrety, hardening i wdrożenie

> **Status: PROJEKT (design only), 2026-12-13.** Autor: rola `devops-engineer`. Nic z tego dokumentu nie
> zostało zastosowane: żaden plik compose, skrypt, Dockerfile ani workflow CI nie został zmieniony, żaden
> obraz nie został zbudowany ani pobrany. Wszystkie bloki YAML, Dockerfile i bash poniżej to **szkice**
> do przeglądu (`docker-engineer`, `docker-security-engineer`, `network-architect`), a potem do
> implementacji w fazie 3 (master design §17).
>
> Dokument nadrzędny: `docs/superpowers/specs/2026-12-12-xmr-payment-gateway-design.md` (rewizja 2),
> dalej „MD”. Ten plik zastępuje i rozwija MD §13 (Docker) w części infrastrukturalnej.
>
> **Decyzja właściciela 2026-12-13: na razie BEZ własnego `monerod`.** `monero-wallet-rpc` (portfel
> view-only, z którego korzysta MoneroPay) łączy się ze **zdalnym** węzłem Monero. Zmienia to MD D-2
> (`MD:723`) i kontrolę „Złośliwy węzeł → własny monerod” (`MD:636`). Kompensację opisuje §2.4. Przejście
> na własny węzeł ma później być **zmianą konfiguracji (env + jeden dodatkowy overlay)**, bez
> przeprojektowania (§2.6).

Konwencje: proza po polsku, identyfikatory po angielsku. `VERIFY` oznacza fakt, którego nie da się
potwierdzić bez obrazu albo binarki w przypiętej wersji (sprawdzane w fazie 3, przed pierwszym `up`).
„Hipoteza” oznacza wniosek, którego nie sprawdzono w kodzie ani w działającym systemie.

---

## 0. Streszczenie i decyzje infrastrukturalne

| ID | Decyzja | Uzasadnienie |
|---|---|---|
| I-1 | Overlay `docker-compose.payments.yml` na stos v1 (`docker-compose.yml`) i lustrzany `infra/compose.payments.yml` dla platformy v2 (§1.6) | MD §13 jest pisany pod v1; `infra/compose.yml:1` to wciąż „PROPOSED — not deployed” |
| I-2 | Sieci `payments` i `wallet` mają `internal: true`. **Wyłącznie** `monero-wallet-rpc` ma egress, przez osobną sieć `xmr-egress` (albo, w wariancie z Torem, tylko kontener `tor-proxy`) | zdalny węzeł wymaga ruchu wychodzącego; nikt inny w ścieżce płatności go nie potrzebuje |
| I-3 | `web`, `shop` **i `scheduler`** nie dołączają do `payments` | scheduler tylko kolejkuje joby (`app/jobs/scheduler.py:56-69`, `infra/compose.yml:294`). To **odchylenie od MD §13** (`MD:611`), które proponuję przyjąć |
| I-4 | Adres węzła, sieć (stagenet/mainnet), SSL i proxy to zmienne w `.env.payments`. Własny `monerod` to później overlay `docker-compose.monerod.yml` z `networks: !override` | przełączenie bez zmian w kodzie i bez przebudowy obrazu (§2.6) |
| I-5 | Obraz portfela budujemy sami z oficjalnego archiwum Monero: podpis GPG `hashes.txt` + SHA-256 przypięty w repo; jeden Dockerfile z dwoma targetami (`wallet`, później `daemon`) | jedna zweryfikowana binarka dla obu ról |
| I-6 | MoneroPay `v2.8.1` przypięty digestem; SQLite w wolumenie (D-9) | MD `MD:607`, `MD:730` |
| I-7 | Bot nie dziedziczy `env_file: .env`. Dostaje jawną listę zmiennych przez interpolację `${VAR}` | MD §8.2 (`MD:527-528`); jedno źródło prawdy, bez kopii `.env` |
| I-8 | Wolumeny nazwane **per sieć Monero** (`…_stagenet`, `…_mainnet`), a entrypoint sprawdza prefiks adresu | portfel stagenet nie trafi przypadkiem na mainnet i odwrotnie |
| I-9 | **Kontrola kompensująca dla zdalnego węzła:** niezależna weryfikacja `tx_hash` w ≥ 2 innych węzłach, zanim zamówienie przejdzie do `paid` (wymaganie dla backendu, §2.4) | złośliwy węzeł albo skompromitowany wallet-rpc może pokazać fałszywą wpłatę |

---

## 1. Topologia i szkic `docker-compose.payments.yml`

### 1.1 Diagram

```
                     ┌──────────────── internal (v1: bez internal:true, docker-compose.yml:131-132) ───────────────┐
                     │  db   redis   web   shop   scheduler   worker-telegram   worker   bot   migrate              │
                     └──────────────────────────────────────────────────────────┬────────┬────────────────────────┘
                                                                                │        │
 payments (internal: true, 172.30.30.0/24, br-xmr-pay)                          │        │
   ┌────────────────────────────────────────────────────────────────────────────┴────────┴──┐
   │ worker   bot   moneropay(:5000)                                                          │
   └──────────────────────────┬──────────────────────────────────────────────────────────────┘
                              │
 wallet (internal: true, 172.30.31.0/24, br-xmr-wal)
   ┌──────────────────────────┴──────────────────────┐
   │ moneropay   monero-wallet-rpc(172.30.31.10:18083)│
   └──────────────────────────────────┬───────────────┘
                                      │
 xmr-egress (internal: false, 172.30.32.0/24, br-xmr-egr)   ← jedyny member: monero-wallet-rpc
                                      │
                                      ▼
                      zdalny węzeł Monero (RPC 18081/18089 mainnet, 38081/38089 stagenet)

 Wariant Tor (§2.3): wallet-rpc → xmr-tor (internal) → tor-proxy → xmr-egress → sieć Tor → węzeł .onion
 Przyszłość (§2.6):  wallet-rpc → monero (internal) → monerod → monero-p2p (egress)
```

`bot` potrzebuje egressu do `api.telegram.org`. W v1 daje mu go sieć `internal`, w v2 sieć `egress-hub`.
Nie dostaje go przez `payments`.

### 1.2 Usługi

| Usługa | Obraz | Sieci | Porty hosta | Stan | Rola |
|---|---|---|---|---|---|
| `monero-wallet-rpc` | `xmr-wallet-rpc:<git-sha>` (nasz build, §1.4) | `wallet` (stały IP .10), `xmr-egress` | brak | `wallet_data` | portfel view-only, RPC z digest auth |
| `moneropay` | `registry.gitlab.com/moneropay/moneropay:v2.8.1@sha256:…` | `payments`, `wallet` | brak (w dev: 127.0.0.1:5005, §5) | `moneropay_data` (SQLite) | API faktur `/receive`, `/health` |
| `bot` | `operations-hub:<tag>` (obraz aplikacji), `HUB_ROLE=bot` | `internal`, `payments` | brak | brak | merchant bot (long polling) |
| `worker` | bez zmian | + `payments` | bez zmian | bez zmian | `payments.*`, `order.fulfill`, `bot.notify` |
| `scheduler`, `worker-telegram`, `web`, `shop` | bez zmian | **bez** `payments` | bez zmian | bez zmian | `web` dostaje tylko zmienną `PAYMENTS_ENABLED` (menu panelu) |
| `tor-proxy` (opcjonalnie) | `xmr-tor-proxy:<git-sha>` (nasz build) | `xmr-tor`, `xmr-egress` | brak | `tor_data` (opcjonalnie) | SOCKS5 tylko dla wallet-rpc |

### 1.3 Szkic `docker-compose.payments.yml` (stos v1)

Ścieżki względne liczy się od katalogu **pierwszego** pliku `-f`, czyli od katalogu głównego repozytorium
(`ai-engineering/canonical/standards/docker-infrastructure.md` §7). Kotwice YAML (`x-app`) nie
przechodzą między plikami, więc `bot` jest zdefiniowany w całości.

```yaml
# docker-compose.payments.yml — DRAFT, see docs/superpowers/specs/xmr/04-infra-deployment.md
# Optional overlay: XMR payments (MoneroPay + view-only monero-wallet-rpc against a REMOTE node) and the
# merchant bot. Without this file the stack runs exactly as before.
#
# Always run through the wrapper (it adds both env files and both -f flags, so a plain
# `docker compose up -d` cannot silently recreate worker without the payments network):
#   bash scripts/compose_payments.sh config --quiet
#   bash scripts/compose_payments.sh up -d monero-wallet-rpc moneropay
#
# Interpolation sources (--env-file, in this order): .env (app values the bot needs, never read by
# agents) and .env.payments (NON-secret payments settings, gitignored, template .env.payments.example).
# Secrets: Docker file secrets from infra/secrets/ (gitignored), see section 3 of the design doc.

x-pay-hardening: &pay-hardening
  restart: unless-stopped
  cap_drop: [ALL]
  security_opt: ["no-new-privileges:true"]
  read_only: true
  init: true                              # tini as PID 1: signal forwarding, zombie reaping
  tmpfs:
    - /tmp:size=16m,mode=1777
  logging:
    driver: json-file
    options: { max-size: "10m", max-file: "3" }

x-pay-env: &pay-env
  MONEROPAY_URL: http://moneropay:5000    # constant, not editable in the panel (MD 1.3 item 4)
  PAYMENTS_ENABLED: ${PAYMENTS_ENABLED:-false}

services:
  # ------------------------------------------------------------------ wallet (view-only)
  monero-wallet-rpc:
    <<: *pay-hardening
    build:
      context: infra/payments/wallet      # small context: Dockerfile, signed hashes, key, scripts
      target: wallet
    image: xmr-wallet-rpc:${XMR_IMAGE_TAG:?set XMR_IMAGE_TAG (git sha) in .env.payments}
    pull_policy: never                    # local image only; built explicitly in the runbook
    user: "10002:10002"
    environment:
      MONERO_NETWORK: ${MONERO_NETWORK:?stagenet or mainnet}
      MONERO_DAEMON_ADDRESS: ${MONERO_DAEMON_ADDRESS:?host:port of the remote node}
      MONERO_DAEMON_TRUSTED: ${MONERO_DAEMON_TRUSTED:-false}      # remote node: always false
      MONERO_DAEMON_SSL: ${MONERO_DAEMON_SSL:-enabled}            # enabled | autodetect | disabled
      MONERO_DAEMON_SSL_FINGERPRINTS: ${MONERO_DAEMON_SSL_FINGERPRINTS:-}
      MONERO_PROXY: ${MONERO_PROXY:-}                              # e.g. 172.30.33.10:9050 (Tor variant)
      MONERO_WALLET_FILE: ${MONERO_WALLET_FILE:-merchant}
      WALLET_RPC_BIND_IP: 172.30.31.10                             # listen on the wallet network only
    secrets: [xmr_wallet_rpc_password, xmr_wallet_password]
    volumes:
      - wallet_data:/wallet
    networks:
      wallet:
        ipv4_address: 172.30.31.10
      xmr-egress: {}
    healthcheck:
      test: ["CMD", "/usr/local/bin/wallet-health"]
      interval: 30s
      timeout: 10s
      retries: 3
      start_period: 120s
    deploy:
      resources:
        limits: { cpus: "1.0", memory: 768m, pids: 128 }          # VPS values; dev in section 4.2
        reservations: { memory: 256m }

  # ------------------------------------------------------------------ MoneroPay
  moneropay:
    <<: *pay-hardening
    # Digest resolved and verified in phase 3 (section 1.5). Bump tag and digest together.
    image: registry.gitlab.com/moneropay/moneropay:v2.8.1@sha256:0000000000000000000000000000000000000000000000000000000000000000
    user: "10003:10003"                   # VERIFY image default user and /data ownership (1.5)
    environment:
      # VERIFY every option name against `moneropay -h` on the pinned digest (MD R-3: the options page
      # is partly outdated vs CHANGELOG 2.7.0). Intended values:
      #   wallet RPC URL   -> http://monero-wallet-rpc:18083/json_rpc
      #   wallet RPC user  -> moneropay
      #   wallet RPC pass  -> from /run/secrets/xmr_wallet_rpc_password if a *_FILE form exists,
      #                       otherwise see section 3.2 (wrapper entrypoint or .env.moneropay)
      #   SQLite database  -> /data/moneropay.db
      #   listen address   -> 0.0.0.0:5000
      #   callbacks        -> not used (MD 3.5); no egress exists anyway
      TZ: UTC
    secrets: [xmr_wallet_rpc_password]
    volumes:
      - moneropay_data:/data
    networks:
      payments:
        ipv4_address: 172.30.30.10
      wallet:
        ipv4_address: 172.30.31.20
    healthcheck:
      # VERIFY that the image ships wget (or curl). If it has no HTTP client, set `disable: true` and
      # rely on the worker's provider health job + alert (MD 12, 16); see section 4.3.
      test: ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:5000/health"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 30s
    depends_on:
      monero-wallet-rpc:
        condition: service_healthy
    deploy:
      resources:
        limits: { cpus: "0.25", memory: 128m, pids: 64 }

  # ------------------------------------------------------------------ merchant bot (MD 8)
  bot:
    image: operations-hub:latest          # same tag as web/worker (docker-compose.yml:6)
    pull_policy: never
    command: ["flask", "bot", "run"]      # HYPOTHESIS: CLI name is defined by backend in phase 6B
    restart: unless-stopped
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    read_only: true                       # VERIFY on the running bot (same caveat as infra/compose.yml:61-62)
    init: true
    tmpfs:
      - /tmp:size=32m,mode=1777
    logging:
      driver: json-file
      options: { max-size: "10m", max-file: "3" }
    # NO env_file: the bot must not inherit the whole .env (5SIM key, SMTP, Telegram API hash ...).
    environment:
      <<: *pay-env
      HUB_ROLE: bot
      FLASK_ENV: ${FLASK_ENV:-production}
      POSTGRES_HOST: db
      POSTGRES_DB: ${POSTGRES_DB:?}
      POSTGRES_USER: ${POSTGRES_USER:?}
      POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?}
      REDIS_HOST: redis
      REDIS_PASSWORD: ${REDIS_PASSWORD:?}
      APP_ENCRYPTION_KEY: ${APP_ENCRYPTION_KEY:?}      # needed: bot token is a SecretRef (MD 8.2)
      FLASK_SECRET_KEY: ${BOT_FLASK_SECRET_KEY:?}      # own value, not the panel's (open question Q-4)
      PUBLIC_BASE_URL: ${PUBLIC_BASE_URL:?}            # required with payments (MD 1.3 item 5)
    networks: [internal, payments]        # internal: db, redis and egress to api.telegram.org
    healthcheck:
      # The image HEALTHCHECK probes :5000/healthz, which the bot does not serve. Heartbeat file as
      # in infra/compose.yml x-heartbeat-health: backend must touch /tmp/heartbeat every <= 30 s.
      test: ["CMD", "python", "-c", "import os,sys,time; sys.exit(0 if time.time() - os.stat('/tmp/heartbeat').st_mtime < 120 else 1)"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 60s
    depends_on:
      migrate:
        condition: service_completed_successfully
      db:
        condition: service_healthy
      redis:
        condition: service_healthy
    deploy:
      resources:
        limits: { cpus: "0.25", memory: 256m, pids: 128 }

  # ------------------------------------------------------------------ existing services (merge)
  worker:
    networks: [internal, payments]        # union with the base list
    environment:
      <<: *pay-env

  web:
    environment:
      PAYMENTS_ENABLED: ${PAYMENTS_ENABLED:-false}   # menu only; web has no route to MoneroPay
  # scheduler, shop, worker-telegram: intentionally unchanged (I-3).

secrets:
  xmr_wallet_rpc_password:
    file: ./infra/secrets/xmr_wallet_rpc_password     # infra/secrets/ is gitignored (.gitignore:13)
  xmr_wallet_password:
    file: ./infra/secrets/xmr_wallet_password

networks:
  payments:
    internal: true                        # worker, bot, moneropay
    driver_opts:
      com.docker.network.bridge.name: br-xmr-pay
    ipam:
      config:
        - subnet: 172.30.30.0/24
  wallet:
    internal: true                        # moneropay <-> monero-wallet-rpc only
    driver_opts:
      com.docker.network.bridge.name: br-xmr-wal
    ipam:
      config:
        - subnet: 172.30.31.0/24
  xmr-egress:
    internal: false                       # ONLY monero-wallet-rpc (or tor-proxy): remote node access
    driver_opts:
      com.docker.network.bridge.name: br-xmr-egr
      com.docker.network.bridge.enable_icc: "false"
    ipam:
      config:
        - subnet: 172.30.32.0/24

volumes:
  wallet_data:
    name: ${XMR_WALLET_VOLUME:?e.g. 5sim-api_xmr_wallet_stagenet}
  moneropay_data:
    name: ${MONEROPAY_VOLUME:?e.g. 5sim-api_moneropay_stagenet}
```

Uwagi do szkicu:

- Podsieci 172.30.30–35.0/24 nie kolidują z przydziałem v2 (`infra/compose.yml:733-825`: .0, .2–.5,
  .7–.14; .6 zarezerwowana) ani z monitoringiem (`infra/compose.monitoring.yml:494-515`: .20–.23).
  **VERIFY przed pierwszym `up`:** `docker network inspect` istniejących sieci na hoście. Domyślna pula
  Dockera mogła przydzielić całe 172.30.0.0/16 innej sieci (np. `5sim-api_internal`), a wtedy
  `Pool overlaps` zatrzyma start.
- `worker` w overlayu dostaje tylko dodatkową sieć i dwie zmienne. Reszta przychodzi z `x-app`
  (`docker-compose.yml:4-20`), a Compose łączy `networks` i `environment` z plikiem bazowym.
- `bot` korzysta z interpolacji `${VAR}` z `.env` w katalogu projektu. To ten sam mechanizm, którego
  już używa `db` (`docker-compose.yml:102-105`). Kontener dostaje wyłącznie wymienione zmienne.
  `docker compose config` wypisuje je jawnie, tak samo jak dziś hasło Postgresa: nie wklejać tego
  wyniku nigdzie. CI używa atrap (§8).
- `${VAR:?}` przy usłudze `bot` jest sprawdzane przy **każdej** komendzie na overlayu, także
  `up -d moneropay`. W dev `.env` i tak istnieje (`scripts/run_local.sh:242`), więc to nie blokuje.
- Wrapper `scripts/compose_payments.sh` (szkic w §7.4) jest potrzebny, bo zwykłe
  `docker compose up -d` bez overlayu odtworzy `worker` bez sieci `payments`.

### 1.4 Szkic `infra/payments/wallet/Dockerfile` (oficjalny release Monero, GPG + SHA-256)

Założenia:
- getmonero.org publikuje `hashes.txt` podpisany kluczem release managera (binaryFate). Plik zawsze
  opisuje tylko **najnowsze** wydanie. Dlatego podpisaną kopię dla przypiętej wersji **commitujemy**
  (`hashes-<version>.txt`), a build sprawdza jej podpis offline. Archiwum nadal pobieramy z
  `downloads.getmonero.org`.
- Klucz publiczny commitujemy jako `binaryfate.asc`, skopiowany z repozytorium `monero-project/monero`
  (`utils/gpg_keys/binaryfate.asc`). Odcisk przypinamy w `ARG`. **VERIFY:** odcisk
  `81AC 591F E9C4 B65C 5806 AFC3 F0AF 4D46 2A0B DF92` podaję z pamięci. Przed commitem trzeba go
  porównać w dwóch niezależnych źródłach (strona getmonero.org „Verify binaries” i repozytorium).
- Wersję i hash przypinamy w Dockerfile, czyli w pliku wersjonowanym, a nie w `.env`. To jedno źródło
  prawdy (skill `infrastructure-as-code`).
- **VERIFY wersji:** wydania 0.18.x są obowiązkowe przy hard forkach (np. planowany FCMP++). Przed fazą 3
  trzeba wybrać aktualne wydanie i śledzić ogłoszenia o forkach (§9, R-I6).

```dockerfile
# infra/payments/wallet/Dockerfile — DRAFT (docs/superpowers/specs/xmr/04-infra-deployment.md 1.4)
# Official Monero CLI release, verified twice: (1) GPG signature of the committed hashes file by the
# pinned release key, (2) SHA-256 of the archive equals both the signed hashes file and the ARG below.
# Targets: `wallet` (monero-wallet-rpc + monero-wallet-cli) now; `daemon` (monerod) later (2.6).
# Bump MONERO_VERSION, MONERO_SHA256 and hashes-<version>.txt together.

ARG DEBIAN_IMAGE=debian:bookworm-slim@sha256:<PIN-IN-PHASE-3>

FROM ${DEBIAN_IMAGE} AS fetch
ARG MONERO_VERSION=v0.18.X.Y                      # VERIFY current release before phase 3
ARG MONERO_SHA256=<64-hex-from-signed-hashes>
ARG MONERO_SIGNER_FPR=81AC591FE9C4B65C5806AFC3F0AF4D462A0BDF92   # VERIFY (see doc 1.4)
ARG MONERO_ARCHIVE=monero-linux-x64-${MONERO_VERSION}.tar.bz2
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg bzip2 \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY binaryfate.asc hashes-${MONERO_VERSION}.txt ./
# 1) signature: the hashes file must carry a VALIDSIG from exactly the pinned fingerprint
RUN set -eu; export GNUPGHOME=/build/gnupg; mkdir -m 700 "$GNUPGHOME"; \
    gpg --batch --quiet --import binaryfate.asc; \
    gpg --batch --status-fd 1 --verify "hashes-${MONERO_VERSION}.txt" 2>/dev/null \
      | grep -Eq "^\[GNUPG:\] VALIDSIG .*${MONERO_SIGNER_FPR}\$"; \
    gpg --batch --quiet --decrypt "hashes-${MONERO_VERSION}.txt" > hashes.verified 2>/dev/null; \
    signed=$(awk -v f="$MONERO_ARCHIVE" '$2 == f { print $1 }' hashes.verified); \
    test "${#signed}" -eq 64 && test "$signed" = "$MONERO_SHA256"
# 2) archive: download, compare with the pinned hash, extract only what we ship
RUN set -eu; \
    curl -fsSL --proto '=https' --tlsv1.2 -o "$MONERO_ARCHIVE" "https://downloads.getmonero.org/cli/${MONERO_ARCHIVE}"; \
    echo "${MONERO_SHA256}  ${MONERO_ARCHIVE}" | sha256sum -c -; \
    mkdir out; tar -xjf "$MONERO_ARCHIVE" -C out --strip-components=1; \
    install -m 0755 out/monero-wallet-rpc out/monero-wallet-cli out/monerod /usr/local/bin/

FROM ${DEBIAN_IMAGE} AS base
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl jq \
 && rm -rf /var/lib/apt/lists/* \
 && useradd --system --uid 10002 --user-group --home-dir /wallet --shell /usr/sbin/nologin monero \
 && install -d -o 10002 -g 10002 -m 0700 /wallet

FROM base AS wallet
COPY --from=fetch /usr/local/bin/monero-wallet-rpc /usr/local/bin/monero-wallet-cli /usr/local/bin/
COPY --chmod=0755 wallet-entrypoint.sh /usr/local/bin/wallet-entrypoint
COPY --chmod=0755 wallet-health.sh     /usr/local/bin/wallet-health
COPY --chmod=0755 wallet-store.sh      /usr/local/bin/wallet-store
USER 10002:10002
WORKDIR /wallet
VOLUME ["/wallet"]
EXPOSE 18083
HEALTHCHECK --interval=30s --timeout=10s --start-period=120s --retries=3 CMD ["/usr/local/bin/wallet-health"]
ENTRYPOINT ["/usr/local/bin/wallet-entrypoint"]

# Later (2.6): own node from the same verified archive.
FROM base AS daemon
COPY --from=fetch /usr/local/bin/monerod /usr/local/bin/
RUN install -d -o 10002 -g 10002 -m 0700 /data
USER 10002:10002
VOLUME ["/data"]
ENTRYPOINT ["/usr/local/bin/monerod", "--non-interactive", "--data-dir", "/data"]
```

Do sprawdzenia: `aie dockerfile audit infra/payments/wallet/Dockerfile`. Zgodność z
`docker-infrastructure.md` §5: build wieloetapowy, przypięta baza, `--no-install-recommends` z
czyszczeniem w tej samej warstwie, brak `curl | sh`, `HEALTHCHECK`, `USER` inny niż root. Hardening
z §2 standardu zapewnia compose.

#### `wallet-entrypoint.sh` (szkic): konfiguracja bez sekretów w argv i twarda kontrola view-only

```bash
#!/usr/bin/env bash
# Start monero-wallet-rpc for a VIEW-ONLY wallet and refuse to run if the wallet can spend.
# Secrets never appear in argv, Env or logs: the RPC password goes into a 0600 config file on tmpfs.
set -Eeuo pipefail
umask 077

die() { echo "wallet-entrypoint: $*" >&2; exit "${2:-78}"; }

: "${MONERO_NETWORK:?}" "${MONERO_DAEMON_ADDRESS:?}" "${WALLET_RPC_BIND_IP:?}"
MONERO_WALLET_FILE=${MONERO_WALLET_FILE:-merchant}
case $MONERO_NETWORK in
  mainnet)  netflag=();            addr_re='^[48]' ;;
  stagenet) netflag=(--stagenet);  addr_re='^[57]' ;;
  *) die "MONERO_NETWORK must be mainnet or stagenet" 64 ;;
esac
[[ $MONERO_DAEMON_ADDRESS =~ ^[A-Za-z0-9.-]{1,253}:[0-9]{1,5}$ ]] || die "MONERO_DAEMON_ADDRESS must be host:port" 64
[[ $MONERO_WALLET_FILE =~ ^[A-Za-z0-9_-]{1,64}$ ]] || die "MONERO_WALLET_FILE invalid" 64
[[ ${MONERO_DAEMON_SSL:-enabled} =~ ^(enabled|autodetect|disabled)$ ]] || die "MONERO_DAEMON_SSL invalid" 64
[[ -z ${MONERO_PROXY:-} || $MONERO_PROXY =~ ^[0-9.]{7,15}:[0-9]{1,5}$ ]] || die "MONERO_PROXY must be ip:port" 64

rpc_pw_file=/run/secrets/xmr_wallet_rpc_password
[[ -r $rpc_pw_file && -r /run/secrets/xmr_wallet_password ]] || die "wallet secrets missing"
rpc_pw=$(tr -d '\r\n' < "$rpc_pw_file")
[[ $rpc_pw =~ ^[A-Za-z0-9]{32,128}$ ]] || die "RPC password must be 32-128 alphanumerics (openssl rand -hex 32)"
[[ -f /wallet/$MONERO_WALLET_FILE.keys ]] || die "view-only wallet /wallet/$MONERO_WALLET_FILE not found (runbook 5.3)"

conf=/tmp/wallet-rpc.conf      # VERIFY: config-file keys = long option names without dashes
{
  printf 'rpc-login=moneropay:%s\n' "$rpc_pw"
  printf 'rpc-bind-ip=%s\nrpc-bind-port=18083\nconfirm-external-bind=1\n' "$WALLET_RPC_BIND_IP"
  printf 'wallet-file=/wallet/%s\npassword-file=/run/secrets/xmr_wallet_password\n' "$MONERO_WALLET_FILE"
  printf 'daemon-address=%s\ndaemon-ssl=%s\n' "$MONERO_DAEMON_ADDRESS" "${MONERO_DAEMON_SSL:-enabled}"
  [[ -n ${MONERO_DAEMON_SSL_FINGERPRINTS:-} ]] && printf 'daemon-ssl-allowed-fingerprints=%s\n' "$MONERO_DAEMON_SSL_FINGERPRINTS"
  if [[ ${MONERO_DAEMON_TRUSTED:-false} == true ]]; then echo 'trusted-daemon=1'; else echo 'untrusted-daemon=1'; fi
  [[ -n ${MONERO_PROXY:-} ]] && printf 'proxy=%s\n' "$MONERO_PROXY"          # VERIFY option on pinned version
  printf 'non-interactive=1\nlog-level=0\nlog-file=/tmp/wallet-rpc.log\nmax-log-file-size=10485760\n'
  printf 'shared-ringdb-dir=/tmp/ringdb\n'
} > "$conf"
# curl config for local probes: same secret, never in argv
printf 'user = "moneropay:%s"\ndigest\nsilent\nshow-error\nfail\nmax-time = 8\n' "$rpc_pw" > /tmp/probe.curl
unset rpc_pw
# NOTE: no --wallet-dir => open_wallet/create_wallet/generate_from_keys are unavailable over RPC.

monero-wallet-rpc --config-file "$conf" "${netflag[@]}" &
pid=$!
trap 'kill -TERM "$pid" 2>/dev/null || true; wait "$pid" || true' TERM INT

rpc() { curl -K /tmp/probe.curl -H 'Content-Type: application/json' \
        -d "{\"jsonrpc\":\"2.0\",\"id\":\"0\",\"method\":\"$1\",\"params\":${2:-{\}}}" \
        "http://${WALLET_RPC_BIND_IP}:18083/json_rpc"; }

for _ in $(seq 1 90); do rpc get_version >/dev/null 2>&1 && break; kill -0 "$pid" 2>/dev/null || die "wallet-rpc exited during start" 70; sleep 2; done

# View-only gate (MD 4.2, S-18): spend key must be unavailable (error) or all zeros. Nothing is printed.
if ! rpc query_key '{"key_type":"spend_key"}' 2>/dev/null \
     | jq -e '(.error != null) or ((.result.key // "") | test("^0{64}$"))' >/dev/null; then
  kill -TERM "$pid" 2>/dev/null || true
  die "SPEND KEY PRESENT - refusing to serve a spendable wallet (CRITICAL)" 70
fi
# Network gate: primary address prefix must match MONERO_NETWORK.
rpc get_address '{"account_index":0}' | jq -e --arg re "$addr_re" '.result.address | test($re)' >/dev/null \
  || { kill -TERM "$pid"; die "wallet network does not match MONERO_NETWORK=$MONERO_NETWORK" 70; }

touch /tmp/view-only.ok
echo "wallet-entrypoint: view-only wallet ready on $MONERO_NETWORK"
wait "$pid"
```

`wallet-health.sh`: marker z bramki view-only + `get_height` > 0 przez digest auth.

```bash
#!/usr/bin/env bash
set -Eeuo pipefail
[[ -f /tmp/view-only.ok ]] || exit 1
curl -K /tmp/probe.curl -H 'Content-Type: application/json' \
  -d '{"jsonrpc":"2.0","id":"0","method":"get_height"}' "http://${WALLET_RPC_BIND_IP}:18083/json_rpc" \
  | jq -e '.result.height > 0' >/dev/null
```

`wallet-store.sh`: wywołuje `store` (zapis cache portfela przed backupem, §6) tą samą metodą `rpc`.

Do sprawdzenia w fazie 3 (VERIFY, `monero-wallet-rpc --help` na przypiętej wersji):
`--config-file` i składnia klucz=wartość, `--proxy`, `--daemon-ssl-allowed-fingerprints`,
`--untrusted-daemon`, `--shared-ringdb-dir`, `--max-log-file-size`, zachowanie `query_key spend_key`
na portfelu view-only (błąd „watch-only” albo same zera; bramka akceptuje oba warianty). Trzeba też
sprawdzić, czy `create_address` (z którego korzysta MoneroPay) działa bez `--restricted-rpc`.
**Nie używamy `--restricted-rpc` w wallet-rpc** do czasu potwierdzenia, że nie blokuje `create_address`.

### 1.5 MoneroPay: jak zdobyć i zweryfikować digest

1. Rozwiązanie digestu taga (dowolne z poniższych, bez uruchamiania obrazu; właściciel lub CI):
   - `docker buildx imagetools inspect registry.gitlab.com/moneropay/moneropay:v2.8.1` (pole `Digest`
     indeksu albo manifestu),
   - `skopeo inspect --format '{{.Digest}}' docker://registry.gitlab.com/moneropay/moneropay:v2.8.1`,
   - `crane digest registry.gitlab.com/moneropay/moneropay:v2.8.1`.
   Przypinamy digest **indeksu** (multi-arch) albo manifestu `linux/amd64` i odnotowujemy, który.
2. Weryfikacja (wszystko jest zapisywane w komentarzu przy `image:` razem z datą):
   - ten sam digest z dwóch odczytów o różnym czasie i z różnej sieci (np. laptop i runner CI);
   - zgodność z widokiem Container Registry projektu `moneropay/moneropay` na GitLabie i z pipeline’em
     CI, który wypchnął tag z commita taga `v2.8.1` (data zbliżona do wydania 2025-11-24, `MD:97`);
   - `docker image inspect` po pobraniu (**owner**, faza 3): `Config.User`, `Entrypoint`/`Cmd`,
     `ExposedPorts`, etykiety. To rozstrzyga `user:`, healthcheck i obsługę sekretów (§3.2);
   - `docker run --rm --network none --entrypoint moneropay <digest> -h` → **rzeczywiste nazwy opcji**
     (env/flagi), które wpisujemy w overlay zamiast komentarzy VERIFY.
3. Pochodzenie: upstream nie publikuje (o ile wiem, VERIFY) podpisów obrazów (cosign) ani
   attestations. Mocniejsza alternatywa na mainnet: **budowa z kodu źródłowego** taga (commit SHA
   przypięty, `go.sum` weryfikuje zależności) we własnym Dockerfile. Kosztem jest utrzymanie.
   Rekomendacja: obraz upstream z digestem na stagenet; decyzja o buildzie ze źródeł przed mainnetem (Q-2).
4. Jeśli obraz działa jako root albo nie ma katalogu `/data`, potrzebny jest cienki wrapper (nie
   wymaga powłoki w obrazie bazowym):

```dockerfile
# infra/payments/moneropay/Dockerfile — only if the upstream image runs as root or lacks /data
FROM debian:bookworm-slim@sha256:<PIN> AS dirs
RUN install -d -m 0700 /out/data
FROM registry.gitlab.com/moneropay/moneropay:v2.8.1@sha256:<PIN>
COPY --from=dirs --chown=10003:10003 /out/data /data
USER 10003:10003
```

### 1.6 Odpowiednik dla platformy v2 (`infra/compose.payments.yml`)

Różnice względem szkicu v1, w konwencjach `infra/compose.yml`:
- `<<: *hardening` i logowanie `journald` (`infra/compose.yml:37-47`) zamiast `x-pay-hardening`.
  Kotwice z `infra/compose.yml` nie są widoczne w overlayu, więc trzeba je powtórzyć.
- `worker`: `networks: [data-hub, egress-hub, payments]`. `scheduler` zostaje tylko na `data-hub`
  (`infra/compose.yml:294`).
- `bot`: `networks: [data-hub, payments, egress-hub]`, obraz `operations-hub:${HUB_TAG}`,
  `pull_policy: never`. Zmienne jak w v1. W v2 interpolacja idzie z `--env-file platform.env`, a nie z
  `../.env`, więc wrapper v2 podaje także `--env-file ../.env` dla zmiennych bota albo bot dostaje własny
  plik `infra/secrets/bot.env` (Q-4).
- Sekrety `xmr_*` w `infra/secrets/` jak pozostałe (`infra/compose.yml:684-686`): jeden plik na wartość,
  bez końcowego znaku nowej linii, czytelny dla uid kontenera.
- Sieci jak w §1.3 (te same podsieci i nazwy mostów), więc reguły nftables (§2.2) działają w v1 i v2.
- `infra/deploy/ci-compose-config.sh:64-67` dostaje trzecie wywołanie `check` z overlayem (§8).

---

## 2. Sieci, egress do zdalnego węzła, Tor, własny węzeł później

### 2.1 Zasada

| Sieć | `internal` | Członkowie | Po co |
|---|---|---|---|
| `payments` | **true** | `worker`, `bot`, `moneropay` | HTTP do MoneroPay. `web` i `shop` nie dołączają (S-7, S-15) |
| `wallet` | **true** | `moneropay`, `monero-wallet-rpc` | JSON-RPC portfela. Aplikacja nie ma dostępu do portfela |
| `xmr-egress` | false | `monero-wallet-rpc` **albo** `tor-proxy` | ruch wychodzący do zdalnego węzła |
| `xmr-tor` (wariant) | **true** | `monero-wallet-rpc`, `tor-proxy` | SOCKS5 |
| `monero`, `monero-p2p` (przyszłość) | true / false | `monerod` (+ wallet-rpc na `monero`) | §2.6 |

MoneroPay nie ma żadnej trasy na zewnątrz, więc niepodpisane callbacki nie mogą nigdzie trafić (MD §3.5).
To dodatkowa warstwa obrony, nie tylko konfiguracja.

### 2.2 Co odsłania `xmr-egress` i jak to zawęzić

Sieć `internal: false` to zwykły bridge z NAT. `monero-wallet-rpc` może z niej:
1. łączyć się z **dowolnym** hostem w internecie (nie tylko z węzłem);
2. łączyć się z adresami hosta (bramka mostu, IP LAN hosta) i z siecią LAN. Na laptopie deweloperskim
   to router domowy i inne urządzenia, na VPS sieć prywatna dostawcy;
3. wykonywać zapytania DNS przez resolver Dockera, czyli resolver hosta.

Dlaczego to ma znaczenie: wallet-rpc **parsuje niezaufane dane** z węzła, którego nie kontrolujemy
(kod C++). Błąd parsera wykorzystany przez złośliwy węzeł daje atakującemu: (a) klucz view, czyli
podgląd wpływów, ale nie środki; (b) możliwość okłamania MoneroPay co do wpłat, czyli to samo co
złośliwy węzeł (kontrola w §2.4); (c) punkt wyjścia do LAN i hosta przez punkt 2. Nie daje dostępu do
bazy aplikacji, Redisa ani `web`, bo te są w innych sieciach.

Zawężenie (zmiana firewalla wymaga decyzji właściciela, polityka §2). Szkic dla
`infra/host/nftables.conf.example`, w miejscu „Optional (owner): narrow egress-hub”
(`infra/host/nftables.conf.example:93-95`), działa dla v1 i v2, bo nazwy mostów są stałe:

```nft
    # xmr-egress: wallet-rpc may reach only Monero RPC ports on PUBLIC addresses (no LAN, no host).
    set xmr_rpc_ports { type inet_service; elements = { 18081, 18089, 38081, 38089 } }
    ct direction original iifname "br-xmr-egr" ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10, 169.254.0.0/16, 127.0.0.0/8 } drop
    ct direction original iifname "br-xmr-egr" oifname != "br-xmr-egr" udp dport 53 accept   # Docker DNS forwarder; see note
    ct direction original iifname "br-xmr-egr" oifname != "br-xmr-egr" tcp dport != @xmr_rpc_ports drop
```

Uwagi: (1) to łańcuch `forward`, więc ruch do usług **na samym hoście** (bramka mostu) przechodzi przez
`input` i jest już zablokowany polityką `drop` w v2 (`infra/host/nftables.conf.example` łańcuch
`input`). Na laptopie dev takiego zestawu reguł nie ma. (2) Wariant Tor: `tor-proxy` potrzebuje
dowolnych portów TCP do przekaźników (443, 9001, …), więc reguła portów obejmuje wtedy tylko adresy
prywatne. Reguły „drop RFC1918” trzeba pilnować dalej. (3) Węzeł wskazany po nazwie DNS wymaga DNS.
Węzeł podany jako IP pozwala całkiem zablokować DNS. VERIFY na hoście: jak Docker 29 kieruje zapytania
embedded DNS (z namespace’u kontenera czy hosta).

### 2.3 Wariant z Torem (opcjonalny overlay `docker-compose.payments.tor.yml`)

Ukrywa IP serwera przed operatorem węzła i zostawia wallet-rpc **bez żadnej trasy** na zewnątrz.

```yaml
# docker-compose.payments.tor.yml — DRAFT. Use together with docker-compose.payments.yml.
services:
  monero-wallet-rpc:
    networks: !override                   # Compose >= 2.24.4 (local: v5.8.1); VERIFY on the VPS
      wallet:
        ipv4_address: 172.30.31.10
      xmr-tor:
        ipv4_address: 172.30.33.20
    environment:
      MONERO_PROXY: 172.30.33.10:9050     # .onion daemon address in MONERO_DAEMON_ADDRESS
      MONERO_DAEMON_SSL: disabled         # onion already authenticates and encrypts
    depends_on:
      tor-proxy:
        condition: service_healthy

  tor-proxy:
    build: { context: infra/payments/tor }
    image: xmr-tor-proxy:${XMR_IMAGE_TAG:?}
    pull_policy: never
    restart: unless-stopped
    user: "10004:10004"
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    read_only: true
    tmpfs: ["/tmp:size=16m,mode=1777"]
    volumes: ["tor_data:/var/lib/tor"]    # keeps guard state across restarts (faster, fewer guard changes)
    networks:
      xmr-tor:
        ipv4_address: 172.30.33.10
      xmr-egress: {}
    healthcheck:
      test: ["CMD", "bash", "-c", "exec 3<>/dev/tcp/172.30.33.10/9050"]   # port check only; no external probe
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 60s
    deploy:
      resources:
        limits: { cpus: "0.25", memory: 128m, pids: 64 }

networks:
  xmr-tor:
    internal: true
    driver_opts: { com.docker.network.bridge.name: br-xmr-tor }
    ipam: { config: [ { subnet: 172.30.33.0/24 } ] }

volumes:
  tor_data:
```

Obraz `infra/payments/tor/Dockerfile`: przypięta baza `debian:bookworm-slim@sha256`, pakiet `tor` z
`deb.torproject.org` (klucz repozytorium przypięty odciskiem, jak repo PGDG w `Dockerfile:10-18`), bo
wersja z Debiana bywa zbyt stara dla sieci Tor (VERIFY). `torrc`:

```
SocksPort 172.30.33.10:9050
SocksPolicy accept 172.30.33.0/24
SocksPolicy reject *
ClientOnly 1
DataDirectory /var/lib/tor
Log notice stdout
```

Koszty i ryzyka: wyższe opóźnienia i wolniejszy pierwszy skan portfela, a węzły `.onion` są mniej
stabilne. `tor-proxy` to ogólne wyjście SOCKS dla każdego członka `xmr-tor`, czyli tylko wallet-rpc.
VERIFY: obsługa adresu `.onion` w `--daemon-address` razem z `--proxy` w przypiętej wersji.
Rekomendacja: **stagenet bez Tora**, a decyzja dla mainnetu należy do właściciela (Q-3).

### 2.4 Kontrola kompensująca: niezależna weryfikacja transakcji (wymaganie dla backendu)

Bez własnego węzła wallet-rpc ufa jednemu zdalnemu węzłowi. **Hipoteza do potwierdzenia przez
`security-reviewer`:** wallet nie waliduje w pełni łańcucha (MD §3.3, `MD:176-177`), więc złośliwy
węzeł może pokazać wpłatę, której nie ma w prawdziwym łańcuchu, razem z „potwierdzeniami”. Fałszywe
bloki to tanie dane, nie praca. Wtedy towar zostałby wydany za nic. 10 potwierdzeń (D-8) tego **nie**
mityguje.

Propozycja (do MD §7.1, `verification.evaluate`, i do pliku backendu w tym katalogu):
- przed przejściem faktury do `confirmed` worker pyta **≥ 2 niezależne** węzły (inni operatorzy niż
  węzeł portfela; lista w env `MONERO_VERIFY_NODES`, nieedytowalna w panelu, zasada S-3) o każdy
  `tx_hash` (`get_transactions`, w restricted RPC dostępne, VERIFY) i porównuje `block_height` oraz hash
  bloku na tej wysokości (`get_block_header_by_height`);
- hash transakcji zobowiązuje jej treść, więc istnienie tego samego `tx_hash` w tym samym bloku u
  niezależnych węzłów potwierdza wyjścia, które widzi nasz portfel;
- niezgodność albo brak odpowiedzi → `manual_review` + alert krytyczny („rozbieżność węzłów”), nigdy
  automatyczny fulfillment.

Strona infrastruktury: worker ma już egress (v1: `internal`; v2: `egress-hub`, `infra/compose.yml:769`),
więc nie potrzebuje nowej sieci. Przy wariancie z Torem zapytania weryfikacyjne szłyby clearnetem z IP
serwera (Q-3). Pomoc daje też **wyższa liczba potwierdzeń dla dużych kwot**, ale nie zastępuje
cross-checku.

### 2.5 Wybór zdalnego węzła

- Stagenet: publiczny węzeł stagenet z listy społeczności (np. monero.fail z filtrem stagenet). Właściciel
  wybiera **dwa** węzły różnych operatorów: jeden dla portfela, jeden do cross-checku. Agent nic nie pobiera.
- Mainnet: preferowane węzły operatorów znanych właścicielowi, z SSL i przypiętym odciskiem certyfikatu
  (`MONERO_DAEMON_SSL_FINGERPRINTS`) albo `.onion`. Portfel zawsze `untrusted-daemon`.
- Przełączenie węzła (awaria): zmiana `MONERO_DAEMON_ADDRESS` w `.env.payments` +
  `compose_payments.sh up -d monero-wallet-rpc`. Restart portfela to krótka przerwa w wykrywaniu wpłat,
  bez utraty danych. Automatyczny failover (lista węzłów + `set_daemon`) poza MVP.

### 2.6 Własny `monerod` później: zmiana konfiguracji, nie przeprojektowanie

Już teraz w projekcie: (a) obraz `daemon` z tego samego zweryfikowanego archiwum (§1.4); (b) adres
węzła, `trusted`, SSL i proxy wyłącznie w env; (c) zarezerwowane podsieci 172.30.34.0/24 (`monero`) i
172.30.35.0/24 (`monero-p2p`). Przejście = dodanie overlayu i zmiana czterech zmiennych:

```yaml
# docker-compose.monerod.yml — FUTURE DRAFT (owner decision needed: disk ~100 GB pruned mainnet, MD R-7)
services:
  monerod:
    build: { context: infra/payments/wallet, target: daemon }
    image: xmr-monerod:${XMR_IMAGE_TAG:?}
    pull_policy: never
    restart: unless-stopped
    user: "10002:10002"
    cap_drop: [ALL]
    security_opt: ["no-new-privileges:true"]
    read_only: true
    tmpfs: ["/tmp:size=16m,mode=1777"]
    command: ["--prune-blockchain", "--restricted-rpc", "--rpc-bind-ip", "172.30.34.10", "--rpc-bind-port", "18081",
              "--confirm-external-bind", "--no-igd", "--log-level", "0"]   # + --stagenet on stagenet; VERIFY flags
    volumes: ["monerod_data:/data"]
    networks:
      monero: { ipv4_address: 172.30.34.10 }
      monero-p2p: {}
    deploy: { resources: { limits: { cpus: "2.0", memory: 3g, pids: 256 } } }

  monero-wallet-rpc:
    networks: !override
      wallet: { ipv4_address: 172.30.31.10 }
      monero: {}
    depends_on:
      monerod: { condition: service_healthy }   # healthcheck: get_info synchronized == true (to design)

networks:
  monero:      { internal: true,  driver_opts: { com.docker.network.bridge.name: br-xmr-node }, ipam: { config: [ { subnet: 172.30.34.0/24 } ] } }
  monero-p2p:  { internal: false, driver_opts: { com.docker.network.bridge.name: br-xmr-p2p },  ipam: { config: [ { subnet: 172.30.35.0/24 } ] } }
volumes:
  monerod_data:
```

`.env.payments`: `MONERO_DAEMON_ADDRESS=monerod:18081` (stagenet `:38081`), `MONERO_DAEMON_TRUSTED=true`,
`MONERO_DAEMON_SSL=disabled`, `MONERO_PROXY=`. Aplikacja, MoneroPay i portfel się nie zmieniają.
`xmr-egress` znika z wallet-rpc dzięki `!override`, a cross-check z §2.4 może zostać jako druga linia obrony.

### 2.7 Istniejąca sieć `internal` bez `internal: true` (tylko rekomendacja)

`docker-compose.yml:131-132` definiuje `internal:` bez `internal: true`, więc wszystkie usługi v1
(także `db` i `redis`) mają trasę na zewnątrz, a wszystkie kontenery widzą się nawzajem (MD R-12,
`MD:749`; standard `docker-infrastructure.md` §3). **Nie zmieniam tego.** Rekomendacja: nie przełączać
samej flagi, bo `web`, `worker` i `worker-telegram` stracą egress do 5SIM i Telegrama. Właściwa zmiana
to podział jak w v2 (`data-hub` internal + `egress-hub`, `infra/compose.yml:755-775`) jako osobne
zadanie hardeningowe. W v1 płatności i tak są izolowane, bo `moneropay` i wallet-rpc nie dołączają do
`internal`. Pozostaje jednak fakt, że `bot` i `worker` (członkowie `payments`) siedzą w płaskiej sieci
z `shop`. Skompromitowany `shop` dociera więc do `worker` i `bot` (które nie mają portów nasłuchu), ale
**nie** do MoneroPay.

---

## 3. Sekrety i zmienne

### 3.1 Pliki

| Plik | W git? | Zawartość | Tworzy |
|---|---|---|---|
| `infra/secrets/xmr_wallet_rpc_password` | nie (`.gitignore:13`) | hasło digest auth `moneropay` do wallet-rpc, `openssl rand -hex 32`, bez końcowego `\n` | właściciel |
| `infra/secrets/xmr_wallet_password` | nie | hasło szyfrujące plik `.keys` portfela view-only | właściciel |
| `.env.payments` | nie (wzorzec `.env.*`, `.gitignore:3`) | **nie-sekretne** ustawienia: `MONERO_NETWORK`, `MONERO_DAEMON_*`, `MONERO_PROXY`, `MONERO_WALLET_FILE`, `MONERO_RESTORE_HEIGHT` (informacyjnie, do odtworzenia), `XMR_IMAGE_TAG`, `XMR_WALLET_VOLUME`, `MONEROPAY_VOLUME`, `PAYMENTS_ENABLED`, `MONERO_VERIFY_NODES` | właściciel |
| `.env.payments.example` | **tak** | te same klucze z wartościami przykładowymi stagenet | implementacja. **Wymaga `!.env.payments.example` w `.gitignore`**, bo dziś wzorzec `.env.*` (`.gitignore:3`) by go zignorował; wyjątek jest tylko dla `.env.example` (`.gitignore:4`) |
| `.env` (istniejący) | nie | nowe: `BOT_FLASK_SECRET_KEY` (Q-4); `PAYMENTS_ENABLED` może być tu albo w `.env.payments` | właściciel |

Generowanie (właściciel, nigdy agent; bez wypisywania wartości):
```bash
install -d -m 0700 infra/secrets
umask 077
openssl rand -hex 32 | tr -d '\n' > infra/secrets/xmr_wallet_rpc_password
openssl rand -hex 32 | tr -d '\n' > infra/secrets/xmr_wallet_password
# Compose (non-Swarm) bind-mounts the file as-is (infra/compose.yml:685): the container uid must read it.
sudo chown 10002:10003 infra/secrets/xmr_wallet_rpc_password && sudo chmod 0440 infra/secrets/xmr_wallet_rpc_password
sudo chown 10002:10002 infra/secrets/xmr_wallet_password     && sudo chmod 0400 infra/secrets/xmr_wallet_password
```
(gid 10003 = MoneroPay, który też musi czytać hasło RPC, jeśli obsługuje plik; patrz §3.2.)

### 3.2 Kto co dostaje

| Usługa | Zmienne | Sekrety (pliki) | Czego **nie** dostaje |
|---|---|---|---|
| `monero-wallet-rpc` | `MONERO_*`, `WALLET_RPC_BIND_IP` | `xmr_wallet_rpc_password`, `xmr_wallet_password` | nic z `.env` aplikacji |
| `moneropay` | URL portfela, użytkownik RPC, ścieżka SQLite, bind (nazwy VERIFY) | `xmr_wallet_rpc_password` | nic z `.env`; brak dostępu do Postgresa (D-9) |
| `bot` | `HUB_ROLE=bot`, `POSTGRES_*`, `REDIS_*`, `APP_ENCRYPTION_KEY`, `BOT_FLASK_SECRET_KEY`→`FLASK_SECRET_KEY`, `PUBLIC_BASE_URL`, `MONEROPAY_URL`, `PAYMENTS_ENABLED` | — | `FIVESIM_API_KEY`, `SMTP_*`, `TELEGRAM_API_ID/HASH`, `PANEL_PASSWORD`, `ADMIN_EMAIL`, wolumeny `sessions/` i `hub_backups` |
| `worker` | jak dziś (`env_file: .env`) + `MONEROPAY_URL`, `PAYMENTS_ENABLED`, (`MONERO_VERIFY_NODES`) | — | sekrety portfela |
| `web` | jak dziś + `PAYMENTS_ENABLED` | — | trasa do MoneroPay |

Hasło RPC w MoneroPay: kolejność preferencji, wybór w fazie 3 po `moneropay -h` i `docker image inspect`:
1. MoneroPay czyta je z pliku (forma `*_FILE` albo flaga ze ścieżką) → tylko Docker secret.
2. Obraz ma powłokę → cienki wrapper z entrypointem, który eksportuje zmienną z `/run/secrets/…` i robi
   `exec moneropay`. Hasło jest wtedy w środowisku procesu, ale nie w `docker inspect`.
3. Obraz bez powłoki (scratch/distroless) → `env_file: .env.moneropay` (gitignored, 0600) z drugą kopią
   hasła. Hasło widać w `docker inspect`, czyli widzi je każdy z dostępem do Dockera (= root). Kopie
   trzeba synchronizować przy rotacji, tak jak dziś hasło Postgresa (`infra/compose.yml` komentarz przy `db`).

`bot` i `APP_ENCRYPTION_KEY`: bot potrzebuje klucza Fernet do odszyfrowania tokenu bota (`SecretRef`), a z
nim i z pełnym kontem Postgresa może odczytać **wszystkie** sekrety i payloady magazynu. To ryzyko
wynikające z obecnej architektury (jeden klucz, jedno konto DB), nie z overlayu (R-I3, Q-5).

Logi: wallet-rpc `log-level=0` do pliku na tmpfs. Entrypoint nie wypisuje adresów, kluczy ani haseł.
MoneroPay loguje adresy subaddressów (VERIFY poziomu), więc zgodnie z MD §14 (`MD:651-652`) logi
kontenerów płatności nie trafiają do zgłoszeń bez redakcji (`aie docker logs` redaguje).

---

## 4. Hardening, limity i healthchecki

### 4.1 Tabela hardeningu

| Kontrola | wallet-rpc | moneropay | bot | tor-proxy |
|---|---|---|---|---|
| non-root | uid 10002 (Dockerfile + `user:`) | 10003 (VERIFY obrazu, §1.5 pkt 4) | 10001 (obraz aplikacji, `Dockerfile:26`) | 10004 |
| `cap_drop: [ALL]` | tak | tak | tak | tak |
| `no-new-privileges` | tak | tak | tak | tak |
| `read_only` + tmpfs `/tmp` | tak; zapisy tylko `/wallet` | tak; zapisy tylko `/data` | tak (VERIFY na żywym procesie) | tak; `/var/lib/tor` wolumen |
| porty hosta | brak | brak (dev: 127.0.0.1) | brak | brak |
| `init: true` | tak | tak | tak | — |
| logi z rotacją | json-file 10m×3 (v2: journald) | jw. | jw. | jw. |
| docker.sock, privileged, host net | nigdy | nigdy | nigdy | nigdy |

Standard: `ai-engineering/canonical/standards/docker-infrastructure.md` §2 pkt 1–10.

### 4.2 Limity zasobów (wartości startowe, do zmierzenia na stagenet: `docker stats` / `aie docker report`)

| Usługa | Laptop dev 16 GB (Ryzen 5 5600H) | Mały VPS (2 vCPU, 4 GB RAM) | Uwagi |
|---|---|---|---|
| `monero-wallet-rpc` | cpus 2.0, mem 1536m, pids 128 | cpus 1.0, mem 768m (rezerwacja 256m), pids 128 | szczyt przy pierwszym skanie od restore height. Przy OOM podnieść, nie zdejmować limitu |
| `moneropay` | 0.5 / 256m / 64 | 0.25 / 128m / 64 | proces Go + SQLite |
| `bot` | 0.5 / 384m / 128 | 0.25 / 256m / 128 | jak `scheduler` w v2 (`infra/compose.yml:295-300`) |
| `tor-proxy` | 0.5 / 256m / 64 | 0.25 / 128m / 64 | tylko wariant Tor |
| `monerod` (przyszłość) | — | min. 2 vCPU / 3 GB + ~100 GB SSD (pruned mainnet) | poza zakresem; mały VPS raczej nie wystarczy |
| **Suma overlayu** | ~2.7 GB limitu | ~1.3 GB limitu | VPS 4 GB z resztą stosu v2 jest blisko granicy (Q-6) |

Wartości dev wchodzą przez `docker-compose.payments.dev.yml` (§5.2), bazowy overlay ma wartości VPS.
Dysk: `wallet_data` to dziesiątki MB, `moneropay_data` to MB w MVP. Do monitorowania wzrostu.

### 4.3 Healthchecki i sygnały

| Usługa | Healthcheck | Co oznacza „unhealthy” |
|---|---|---|
| `monero-wallet-rpc` | `wallet-health`: marker bramki view-only **i** `get_height > 0` przez digest auth | portfel nie wystartował, nie przeszedł bramki albo RPC nie odpowiada |
| `moneropay` | `GET /health` (200 przy sprawnym wallet-rpc i bazie). VERIFY dostępności `wget` w obrazie; bez klienta HTTP `disable: true` z komentarzem | MoneroPay lub portfel niedostępny |
| `bot` | plik heartbeat < 120 s (backend dotyka `/tmp/heartbeat`; wzorzec `x-heartbeat-health` z `infra/compose.yml`) | pętla pollingu stoi |
| `tor-proxy` | port 9050 otwarty (bez ruchu do stron trzecich) | proces Tor nie działa (nie mówi nic o obwodach) |

Ścieżka alarmu „portfel nie jest view-only” (MD §16): entrypoint kończy wallet-rpc kodem 70, kontener
przechodzi w restart-loop, `/health` MoneroPay zgłasza niedostępny portfel, a job zdrowia dostawcy w
workerze generuje alert. Rozróżnienie „nie view-only” od „nie działa” jest widoczne w logu kontenera i w
stanie kontenera (v2: `infra-status`). Panel tego nie rozróżni, bo aplikacja nie ma dostępu do portfela,
i tak ma zostać. `restart: unless-stopped` przy kodzie 70 będzie restartował w nieskończoność. Hipoteza
do decyzji: `restart: on-failure:5` dla wallet-rpc, żeby nie zapętlać i nie zapisywać logu w kółko.

Wysokość bloku (alarm „węzeł bez nowego bloku > 20 min”, `MD:681`): wallet-rpc `get_height` widzi tylko
sam portfel. Porównanie z wysokością z węzłów cross-checku (§2.4) robi worker.

---

## 5. Środowisko deweloperskie: stagenet w trybie hybrydowym

### 5.1 Co gdzie działa

| Komponent | Gdzie | Jak |
|---|---|---|
| `db`, `redis` | Docker | jak dziś (`docker-compose.dev.yml:1-19`, porty 127.0.0.1) |
| `monero-wallet-rpc`, `moneropay` | Docker | overlay płatności + overlay dev |
| zdalny węzeł stagenet | internet | `MONERO_DAEMON_ADDRESS=<węzeł-stagenet>:38081` (wybór właściciela, §2.5) |
| `web`, `worker`, `scheduler` | lokalnie z `.venv` | `scripts/run_local.sh` (`scripts/run_local.sh:244-262`) |
| `bot` | lokalnie z `.venv` | nowy tryb `bash scripts/run_local.sh bot` (szkic poniżej); **osobny bot testowy** w Telegramie, nigdy produkcyjny |

### 5.2 `docker-compose.payments.dev.yml` (szkic)

Lokalny worker musi dosięgnąć MoneroPay. Z sieci wyłącznie `internal` nie da się opublikować portu
(`infra/compose.yml:819`), więc w dev MoneroPay dostaje dodatkową sieć nie-internal. Daje to MoneroPay
egress, ale **tylko w dev**.

```yaml
# docker-compose.payments.dev.yml — DRAFT, local development only (stagenet). Never on a server.
services:
  moneropay:
    ports:
      - "127.0.0.1:5005:5000"             # local worker/bot: MONEROPAY_URL=http://127.0.0.1:5005
    networks:
      payments-devpub: {}
  monero-wallet-rpc:
    deploy:
      resources:
        limits: { cpus: "2.0", memory: 1536m, pids: 128 }
networks:
  payments-devpub:
    internal: false                       # only to publish the port above
```

Uruchomienie (bez `bot` w Dockerze; `${…:?}` bota wymaga `.env`, który w dev istnieje):
```bash
docker compose --env-file .env --env-file .env.payments \
  -f docker-compose.yml -f docker-compose.dev.yml -f docker-compose.payments.yml -f docker-compose.payments.dev.yml \
  up -d db redis monero-wallet-rpc moneropay
export MONEROPAY_URL=http://127.0.0.1:5005 PAYMENTS_ENABLED=true
bash scripts/run_local.sh            # web + worker + scheduler
bash scripts/run_local.sh bot        # second terminal (after phase 6B)
```

Szkic zmiany `scripts/run_local.sh` (nie wprowadzona), symetryczny do trybu `shop` (`scripts/run_local.sh:249-251`):
```bash
if [ "${1:-all}" = "bot" ]; then
  export MONEROPAY_URL="${MONEROPAY_URL:-http://127.0.0.1:5005}"
  HUB_ROLE=bot exec "$PY" -m flask bot run      # HYPOTHESIS: CLI name from phase 6B
fi
```
Tryb `all` też musi eksportować `MONEROPAY_URL`, bo worker go używa.

### 5.3 Portfel view-only na stagenet (polecenia dla właściciela lub dewelopera)

Klucz view i seed nie mogą trafić do argv ani historii powłoki: CLI pyta o nie interaktywnie.

1. **Portfel pełny sprzedawcy (stagenet, tylko na maszynie dewelopera, poza serwerem):**
   ```bash
   monero-wallet-cli --stagenet --generate-new-wallet ~/xmr-stagenet/merchant-full \
     --daemon-address <węzeł-stagenet>:38081 --untrusted-daemon
   # w CLI: `address` (adres główny, zaczyna się od 5), `viewkey` (prywatny klucz view - nie zapisywać w pliku),
   #        `bc_height` -> zanotuj jako MONERO_RESTORE_HEIGHT; seed zapisz offline (stagenet: wartość testowa)
   ```
2. **Portfel kupującego do testów E2E** (osobny): `monero-wallet-cli --stagenet --generate-new-wallet ~/xmr-stagenet/buyer …`.
3. **Portfel view-only w wolumenie, offline, tym samym zweryfikowanym obrazem:**
   ```bash
   docker volume create 5sim-api_xmr_wallet_stagenet
   docker run --rm -it --network none --read-only --tmpfs /tmp --user 10002:10002 \
     -v 5sim-api_xmr_wallet_stagenet:/wallet \
     -v "$PWD/infra/secrets/xmr_wallet_password:/run/secrets/xmr_wallet_password:ro" \
     --entrypoint monero-wallet-cli xmr-wallet-rpc:<tag> \
     --stagenet --offline --generate-from-view-key /wallet/merchant \
     --restore-height <MONERO_RESTORE_HEIGHT> --password-file /run/secrets/xmr_wallet_password
   # CLI pyta o: adres główny (Standard address) i prywatny klucz view - wklej, nie przekazuj argumentem.
   # Po utworzeniu: `exit`. VERIFY: --offline razem z --generate-from-view-key i --password-file na przypiętej wersji.
   ```
4. Start: `compose … up -d monero-wallet-rpc`. W logu ma się pojawić
   `wallet-entrypoint: view-only wallet ready on stagenet`, a zdrowie przejść na `healthy`.
5. Test negatywny bramki (tylko stagenet, raz): utworzyć **pełny** portfel w osobnym wolumenie
   testowym i sprawdzić, że entrypoint kończy się kodem 70 z „SPEND KEY PRESENT”. Wolumen potem usuwa
   właściciel.

Monety stagenet: publiczny **faucet stagenet** (społecznościowy; właściciel wybiera i sam z niego
korzysta, nie robimy tego automatycznie) na adres portfela `buyer`. Alternatywa bez stron trzecich:
kopanie na własnym węźle stagenet (wymaga `monerod`, §2.6). Monety stagenet nie mają wartości. Nigdy nie
używać mainnetu do testów.

---

## 6. Backup i odtworzenie

### 6.1 Co jest stanem i skąd się odtwarza

| Element | Gdzie | Odtwarzalny bez backupu? | Backup |
|---|---|---|---|
| Seed **pełnego** portfela sprzedawcy | offline u właściciela (papier lub hardware) | — (to korzeń wszystkiego) | **nigdy** na serwerze (MD `MD:618-619`) |
| Adres główny + klucz view + restore height | offline u właściciela; restore height także w `.env.payments` | z seeda | razem z seedem |
| `wallet_data`: `merchant.keys` | wolumen | tak (adres + klucz view) | przy utworzeniu + przy zmianie hasła |
| `wallet_data`: cache `merchant` | wolumen | tak, przez ponowny skan od restore height (czas) | codziennie po `store` |
| `moneropay_data`: SQLite | wolumen | **nie w pełni**: mapowanie adres↔faktura i stan MoneroPay | co godzinę, kopia online (bez zatrzymania) |
| Hasła `infra/secrets/xmr_*` | host | nie (`.keys` bez hasła jest bezużyteczny) | `infra/backup` `BACKUP_PATHS` już obejmuje `infra/secrets` (`infra/backup/backup.env.example:46`) |
| Baza aplikacji (faktury, ledger) | Postgres | — | `scripts/backup.sh` jak dziś. **To ona jest źródłem prawdy** (MD §3.2) |

### 6.2 Jak to wpiąć w `scripts/backup.sh`

`scripts/backup.sh` robi tylko `pg_dump` przez `docker exec` dla `TARGET=hub|waf` (`scripts/backup.sh:209-229`).
Rekomenduję **osobny** skrypt `scripts/backup_payments.sh` zamiast trzeciego `TARGET` (inny mechanizm
niż `pg_dump`), z tymi samymi konwencjami: `backups/`, `umask 077`, plik `.partial` → `mv`, `KEEP`, plus
`--dry-run`:

```bash
#!/usr/bin/env bash
# DRAFT scripts/backup_payments.sh — consistent copy of MoneroPay SQLite (online) and the wallet files.
#   bash scripts/backup_payments.sh [--dry-run]        # KEEP=14 default, like scripts/backup.sh
# Output: backups/payments_<UTC>.tar (0600): moneropay.db, wallet/merchant.keys, wallet/merchant, MANIFEST.sha256
# Never prints keys, passwords or addresses. Does not stop any service.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
DRY=0; [[ ${1:-} == --dry-run ]] && DRY=1
KEEP="${KEEP:-14}"; [[ $KEEP =~ ^[1-9][0-9]*$ ]] || { echo "KEEP must be a positive integer" >&2; exit 2; }
WALLET_CT="${WALLET_CT:-$(docker compose ps -q monero-wallet-rpc)}"
: "${XMR_WALLET_VOLUME:?}" "${MONEROPAY_VOLUME:?}"      # from .env.payments (wrapper exports them)
HUB_IMAGE="${HUB_IMAGE:-operations-hub:latest}"; WALLET_IMAGE="${WALLET_IMAGE:?xmr-wallet-rpc:<tag>}"
stamp=$(date -u +%Y%m%d_%H%M%S); out="backups/payments_${stamp}.tar"
run() { if ((DRY)); then printf 'dry-run:'; printf ' %q' "$@"; echo; else "$@"; fi; }

mkdir -p backups && chmod 700 backups; umask 077
tmp=$(mktemp -d); trap 'rm -rf -- "$tmp"' EXIT; chmod 0777 "$tmp"   # writable by the container uids only for this run
# 1) MoneroPay SQLite: online backup API (consistent while MoneroPay runs). VERIFY db path/uid in phase 3.
run docker run --rm --network none --read-only --user 10003:10003 \
  -v "${MONEROPAY_VOLUME}:/data" -v "$tmp:/out" --entrypoint python "$HUB_IMAGE" -c \
  'import sqlite3; s=sqlite3.connect("/data/moneropay.db"); d=sqlite3.connect("/out/moneropay.db"); s.backup(d); assert d.execute("PRAGMA integrity_check").fetchone()[0]=="ok"'
# 2) Wallet: flush the cache, then copy files read-only.
run docker exec "$WALLET_CT" /usr/local/bin/wallet-store
run docker run --rm --network none --read-only --user 10002:10002 \
  -v "${XMR_WALLET_VOLUME}:/wallet:ro" -v "$tmp:/out" --entrypoint sh "$WALLET_IMAGE" -c \
  'mkdir /out/wallet && cp -p /wallet/merchant.keys /wallet/merchant /out/wallet/'
((DRY)) && exit 0
(cd "$tmp" && find . -type f ! -name MANIFEST.sha256 -print0 | sort -z | xargs -0 sha256sum > MANIFEST.sha256)
tar -C "$tmp" -cf "$out.partial" . && mv "$out.partial" "$out"
echo "Backup written: $out ($(du -h "$out" | cut -f1))"
ls -1t backups/payments_*.tar 2>/dev/null | tail -n +"$((KEEP + 1))" | while read -r old; do rm -f -- "$old"; echo "Removed old backup: $old"; done
echo "Copy backups off this server (they contain the encrypted view-only wallet and payment records)."
```

Uwagi: kopiowanie cache portfela tuż po `store` może trafić na zapis w trakcie. Cache jest
odtwarzalny skanem, więc to ryzyko akceptowalne; `.keys` jest statyczny. `HUB_IMAGE` daje Pythona z
modułem `sqlite3` bez nowego obrazu pomocniczego. Kopia offsite:
- v1: ręczna kopia `backups/` poza serwer, jak dla `hub_*.dump` (`scripts/backup.sh:230`);
- v2: krok przed `restic backup` w `infra/backup/backup.sh` (dodatkowy cel w staging), żeby
  `payments.tar` i `hub.dump` trafiały do **jednego** snapshotu restic (spójny punkt w czasie,
  szyfrowanie po stronie klienta). Harmonogram: timer godzinowy jak dla bazy, retencja według polityki
  restic.

RPO: SQLite MoneroPay ≤ 1 h. Faktury utworzone po ostatniej kopii nie dadzą się śledzić przez MoneroPay
po odtworzeniu, więc aplikacja przeniesie je do `manual_review`, a właściciel zweryfikuje je w CLI
portfela (`show_transfers`). RTO: minuty plus ponowny skan portfela.

### 6.3 Test odtworzenia (`scripts/restore_test_payments.sh`, szkic, nigdy na żywych wolumenach)

Kontener jednorazowy `--network none`, nowy pusty wolumen tymczasowy:
1. `sha256sum -c MANIFEST.sha256`;
2. SQLite: `PRAGMA integrity_check` = `ok` + liczba wierszy tabel (bez treści);
3. portfel: `monero-wallet-cli --offline --wallet-file /tmp/w/merchant --password-file … --command address`
   z porównaniem **tylko prefiksu** sieci, bez wypisywania adresu (VERIFY `--command`);
4. ten sam skrypt powtórzyć dla bramki view-only: na kopii uruchomić wallet-rpc offline i `query_key` → odmowa.

### 6.4 Runbook odtworzenia (właściciel; nadpisanie danych wymaga jego zgody)

1. `PAYMENTS_ENABLED=false` (§7.3, poziom 1): bot i checkout przestają wystawiać faktury.
2. `compose_payments.sh stop moneropay monero-wallet-rpc`.
3. Odtworzenie do **nowych** wolumenów (`…_stagenet_r<data>`) i przełączenie `XMR_WALLET_VOLUME` /
   `MONEROPAY_VOLUME` w `.env.payments`. Nic nie jest nadpisywane, stare wolumeny zostają do decyzji.
4. Start wallet-rpc i synchronizacja (ponowny skan od wysokości cache albo `MONERO_RESTORE_HEIGHT`).
5. **Licznik subaddressów** (kolizja adresów): portfel odtworzony z kopii starszej niż ostatnia faktura,
   albo z samych kluczy, mógłby **ponownie wydać indeks**, który MoneroPay lub aplikacja już przypisały
   innej fakturze. Procedura: dla adresu najnowszej faktury z bazy aplikacji `get_address_index` →
   indeks *n*; jeśli portfel zna mniej niż *n*+1 subaddressów, przesunąć licznik (`create_address` z
   `count`, VERIFY parametru) i/lub ustawić lookahead (`--subaddress-lookahead`, VERIFY) tak, żeby
   wykrywał wpłaty na wszystkie wydane adresy.
6. Start MoneroPay → `/health` → dla każdej otwartej faktury `GET /receive/:address`. Brak rekordu →
   lista do `manual_review`.
7. `PAYMENTS_ENABLED=true`, obserwacja 1 h.

---

## 7. Rollout (stagenet → mainnet) i rollback

### 7.1 Bramki etapów

| Etap | Gdzie | Wejście | Wyjście (dowód) |
|---|---|---|---|
| A | laptop dev, stagenet | fazy 1–2 zielone | faza 3: faktura stagenet tworzy subaddress; bramka view-only negatywna i pozytywna (§5.3 pkt 5) |
| B | laptop dev, stagenet | A | E2E MD §15 (pełna, częściowa + dopłata, nadpłata, wygaśnięcie, spóźniona, restart MoneroPay, zakup przez bota) + cross-check §2.4 z jednym celowo niezgodnym węzłem (test) |
| C | serwer, **stagenet** | B + przegląd `docker-security-engineer` i `network-architect` | soak ≥ 7 dni; `backup_payments.sh` + `restore_test_payments.sh` zielone; alerty MD §16 wyzwolone testowo; przegląd gotowości (skill `operational-readiness`) |
| D | serwer, **mainnet pilotaż** | C + zgoda właściciela + **nowy** portfel view-only mainnet z portfela offline/hardware właściciela + nowe wolumeny `…_mainnet` | jeden tani produkt, `payments.max_open_invoices` niskie, bot widoczny tylko dla testowego konta; 10+ prawdziwych płatności bez rozbieżności |
| E | mainnet | D + decyzja właściciela | otwarcie katalogu bota |

Mainnet nigdy nie używa wolumenów ani haseł ze stagenetu. Bramka sieci w entrypoincie (prefiks adresu)
to tylko druga linia obrony.

### 7.2 Runbook wdrożenia jednego etapu na serwer (właściciel wykonuje; agent przygotowuje)

1. `bash scripts/backup.sh` (baza hub) → zanotować **nazwę pliku**, nie treść.
2. `compose_payments.sh config --quiet` → 0. Dodatkowo `aie compose audit docker-compose.payments.yml`.
3. Build obrazu portfela z tagiem = git SHA (`XMR_IMAGE_TAG`); pobranie MoneroPay po digeście.
   Poprzedni tag aplikacji zostaje dostępny do rollbacku.
4. `compose_payments.sh up -d monero-wallet-rpc` → `healthy` (log: „view-only wallet ready on <sieć>”).
5. `compose_payments.sh up -d moneropay` → `healthy`.
6. Migracja aplikacji (`0014`, MD §5) jednorazową usługą `migrate` (`docker-compose.yml:23-26`), dopiero potem:
7. `compose_payments.sh up -d worker web` (odtworzenie z siecią `payments` i nowymi zmiennymi) →
   `aie diag services`; `/healthz`, `/readyz`; strona Dostawcy w panelu: MoneroPay zdrowy (przez job workera).
8. `compose_payments.sh up -d bot` → `healthy` (heartbeat); `/start` z konta testowego.
9. Smoke: faktura testowa, adres z właściwym prefiksem, wpłata stagenet (na mainnecie w etapie D:
   minimalna kwota) wykryta i potwierdzona, link `/d/` dostarczony.
10. Obserwacja 1 h: brak `manual_review` bez przyczyny, brak restartów (`aie docker health`).

Kryteria rollbacku (którekolwiek): dostawca niezdrowy > 15 min; zamówienie `paid` niedostarczone > 10 min
bez wyjaśnienia; bramka view-only lub sieci nie przechodzi; rozbieżność węzłów w cross-checku; restart-loop
dowolnej usługi płatności; nieoczekiwane `manual_review`.

### 7.3 Rollback (od najłagodniejszego)

| Poziom | Działanie | Polecenie | Skutek |
|---|---|---|---|
| 1 | Wyłączenie nowych faktur | `PAYMENTS_ENABLED=false` w `.env.payments`, potem `compose_payments.sh up -d worker web bot` | bot i checkout odmawiają nowych zamówień; **reconcile dalej obserwuje otwarte faktury i okno spóźnień** (wymaganie dla backendu: flaga blokuje tylko tworzenie). Overlay zostaje |
| 2 | Zatrzymanie bota | `compose_payments.sh stop bot` | brak interakcji w Telegramie; płatności w toku dalej obsługiwane |
| 3 | Rollback obrazu aplikacji | poprzedni tag `operations-hub` + `compose_payments.sh up -d worker web bot` | schemat `0014` zostaje (addytywny; downgrade odmawia przy danych, MD §5) |
| 4 | Zdjęcie overlayu | dopiero gdy **brak** otwartych faktur i minęło `payments.late_watch_days` (7 dni) albo właściciel akceptuje `manual_review` dla reszty: `compose_payments.sh stop bot moneropay monero-wallet-rpc`, `compose_payments.sh rm -f bot moneropay monero-wallet-rpc`, potem `docker compose -f docker-compose.yml up -d worker web` (worker wraca bez `payments`) | wolumeny **zostają** (bez `-v`, bez `--remove-orphans`, bez prune). Usunięcie wolumenów to osobna decyzja właściciela po backupie |

### 7.4 Wrapper `scripts/compose_payments.sh` (szkic)

```bash
#!/usr/bin/env bash
# DRAFT: run docker compose with the payments overlay and both env files, so no command forgets them.
#   bash scripts/compose_payments.sh [--dev] [--tor] [--dry-run] <compose args...>
set -Eeuo pipefail
cd "$(dirname "$0")/.."
files=(-f docker-compose.yml) envs=(--env-file .env --env-file .env.payments) dry=0
while [[ ${1:-} == --* ]]; do
  case $1 in
    --dev) files+=(-f docker-compose.dev.yml); dev=1 ;;
    --tor) tor=1 ;;
    --dry-run) dry=1 ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac; shift
done
files+=(-f docker-compose.payments.yml)
[[ ${tor:-0} == 1 ]] && files+=(-f docker-compose.payments.tor.yml)
[[ ${dev:-0} == 1 ]] && files+=(-f docker-compose.payments.dev.yml)
[[ -f .env && -f .env.payments ]] || { echo "missing .env or .env.payments (see .env.payments.example)" >&2; exit 1; }
case ${1:-} in down) [[ " $* " == *" -v "* || " $* " == *" --volumes "* ]] && { echo "refusing down -v" >&2; exit 2; } ;; esac
cmd=(docker compose "${envs[@]}" "${files[@]}" "$@")
if ((dry)); then printf '%q ' "${cmd[@]}"; echo; else exec "${cmd[@]}"; fi
```

---

## 8. CI: co dodać (`.github/workflows/ci.yml`)

Stan: na górze `permissions: contents: read` (`ci.yml:9-10`); zadania `test`, `ai-engineering`
(`aie check`, `aie test all`, `aie config audit --fail-on high`, `ci.yml:46-63`), `secrets` (gitleaks,
`ci.yml:65-73`), `panels` i `infra-config` (`ci.yml:121-136`, `infra/deploy/ci-compose-config.sh`). Nowe
zadania przypinają akcje pełnym SHA (`ci.yml:75-77`). `release.yml` wywołuje `ci.yml` (`ci.yml:6-7`), więc
nowe bramki automatycznie blokują też release.

Propozycje (od najtańszych):

1. **Compose config overlayu z atrapami.** W `infra/deploy/ci-compose-config.sh` (kopia robocza z
   atrapami `.env`, sekretów i env, `ci-compose-config.sh:14-33`) dodać atrapę `.env.payments` oraz
   wywołania `check` dla: `docker-compose.yml + docker-compose.payments.yml`, `+ .tor.yml`, `+ .dev.yml`,
   `+ docker-compose.monerod.yml` (gdy istnieje), oraz `infra/compose.yml + infra/compose.payments.yml`.
   Funkcja `check` już tworzy atrapy plików sekretów z sekcji `secrets:` (`ci-compose-config.sh:41-55`).
   Atrapa musi zawierać też zmienne, których wymaga `bot` (`${POSTGRES_PASSWORD:?}` itd.).
2. **Asercje polityki na rozwiązanym modelu.** `scripts/check_payments_compose.py` czyta
   `docker compose … config --format json` (z atrapami) i kończy się błędem, gdy:
   - `web`, `shop` lub `scheduler` są w `payments`, `wallet`, `xmr-*`;
   - `payments`, `wallet`, `xmr-tor`, `monero` nie mają `internal: true`;
   - w sieci nie-internal (`xmr-egress`, `monero-p2p`) jest ktoś spoza {`monero-wallet-rpc`, `tor-proxy`, `monerod`};
   - jakakolwiek usługa płatności ma `ports` (poza overlayem `.dev.yml`, który sprawdzamy osobno: tylko `127.0.0.1`);
   - obraz zewnętrzny bez `@sha256:<64 hex>` albo z digestem z samych zer (placeholder);
   - brak `cap_drop: [ALL]`, `no-new-privileges`, `read_only`, limitów `memory`/`cpus`/`pids`, healthchecka;
   - `bot` ma `env_file`, albo w `environment` jest klucz spoza allow-listy (np. `FIVESIM_API_KEY`, `SMTP_*`);
   - `privileged`, `network_mode: host`, montowanie `docker.sock`.
3. **Statyczny audyt:** `aie compose audit docker-compose.payments.yml --fail-on high` i
   `aie dockerfile audit infra/payments/wallet/Dockerfile --fail-on high`. Na stałe: dopisać pliki do
   list `COMPOSE` / `DOCKERFILES` w `ai-engineering/aie/tools/config_audit.py:15-16`, żeby obejmowało je
   istniejące `aie config audit --fail-on high` (`ci.yml:62-63`). To zmiana poza moim zakresem plików,
   do wykonania przez właściciela narzędzia.
4. **Skrypty:** `bash -n` + `shellcheck -x` dla `infra/payments/wallet/*.sh`,
   `scripts/compose_payments.sh`, `scripts/backup_payments.sh`, `scripts/restore_test_payments.sh`
   (wzorzec `ci.yml:133-136`).
5. **Spójność pinów Monero:** test sprawdzający, że `MONERO_VERSION` w Dockerfile ma odpowiadający
   `hashes-<version>.txt`, a `MONERO_SHA256` występuje w tym pliku przy nazwie archiwum (bez sieci; podpis
   weryfikuje build).
6. **`.gitignore`:** test, że `git check-ignore .env.payments infra/secrets/xmr_wallet_password` zwraca
   „ignored”, a `.env.payments.example` nie (po dodaniu `!.env.payments.example`).
7. **Build obrazu portfela (opcjonalny, nie przy każdym PR):** `workflow_dispatch` albo filtr ścieżki
   `infra/payments/**`. Pobiera archiwum z `downloads.getmonero.org`, weryfikuje GPG i SHA i nie
   publikuje. Publikację z SBOM i provenance można dodać później do `release.yml` (wzorzec `release.yml:5-8`).
8. Bez zmian: gitleaks (`ci.yml:65-73`) obejmuje nowe pliki. CI nigdy nie dostaje prawdziwych sekretów
   portfela ani `.env.payments`.

Polecenia lokalne = te same co w CI (`bash infra/deploy/ci-compose-config.sh`,
`python3 scripts/check_payments_compose.py`, `aie …`). Zasada skill `ci-cd`.

---

## 9. Ryzyka infrastrukturalne

| ID | Ryzyko | Mitigacja |
|---|---|---|
| R-I1 | **Złośliwy lub skompromitowany zdalny węzeł pokazuje fałszywą wpłatę** (zastępuje kontrolę `MD:636`) | cross-check §2.4 (wymaganie dla backendu); węzły znanych operatorów, SSL z pinem; docelowo własny `monerod` (§2.6) |
| R-I2 | Parser wallet-rpc przyjmuje niezaufane dane z internetu | osobna sieć egress, non-root, read-only, brak dostępu do bazy aplikacji, nftables (§2.2), opcjonalnie Tor |
| R-I3 | `bot` ma `APP_ENCRYPTION_KEY` i pełne konto DB | istniejąca architektura; osobna rola DB lub klucz dla bota jako przyszły hardening (Q-5) |
| R-I4 | Zapomniany `-f docker-compose.payments.yml` odtwarza `worker` bez sieci płatności | wrapper §7.4; ewentualnie `COMPOSE_FILE` w środowisku operatora |
| R-I5 | Kolizja indeksów subaddressów po odtworzeniu | procedura §6.4 pkt 5, spójne kopie (jeden snapshot) |
| R-I6 | Hard fork Monero wymaga aktualizacji wallet-rpc (i zgodnego węzła) | obserwacja ogłoszeń; bump wersji + hash + podpis to jeden PR; test na stagenet przed forkiem |
| R-I7 | Opcje MoneroPay i Monero niezweryfikowane na przypiętych wersjach | lista VERIFY (§10); faza 3 blokuje się, dopóki nie zostanie odhaczona |
| R-I8 | Pula adresów Dockera koliduje z 172.30.30–35.0/24 | `docker network inspect` przed `up` (§1.3) |
| R-I9 | Overlay dev daje MoneroPay egress | tylko `.dev.yml`; asercja CI, że bazowy overlay go nie ma |
| R-I10 | Restart-loop wallet-rpc przy nieudanej bramce zalewa logi | `restart: on-failure:5` (hipoteza do decyzji, §4.3) |

## 10. Lista VERIFY na fazę 3 (przed pierwszym `up`)

1. Digest MoneroPay v2.8.1 + `docker image inspect` (user, entrypoint, port, obecność `wget`/powłoki).
2. `moneropay -h`: nazwy opcji (URL, login i hasło RPC, SQLite, bind) i ewentualna forma `*_FILE`.
3. Wersja Monero CLI, hash archiwum, podpisany `hashes.txt`, odcisk klucza binaryFate z dwóch źródeł.
4. `monero-wallet-rpc --help`: `--config-file`, `--proxy`, `--daemon-ssl*`, `--untrusted-daemon`,
   `--shared-ringdb-dir`, `--max-log-file-size`, `--subaddress-lookahead`; `create_address` z `count`;
   zachowanie `query_key spend_key` na view-only; czy `--restricted-rpc` blokuje `create_address`.
5. `monero-wallet-cli --offline --generate-from-view-key … --password-file`; `--command address`.
6. Compose na VPS ≥ 2.24.4 (dla `!override`); lokalnie potwierdzone: Docker 29.10.1, Compose v5.8.1.
7. Brak kolizji podsieci na hoście docelowym.
8. `read_only: true` dla procesu bota (Python, tmp) na żywym kontenerze.

## 11. Otwarte pytania do właściciela i architektów

- **Q-1** Przyjąć cross-check `tx_hash` w ≥ 2 niezależnych węzłach (§2.4) jako warunek fulfillmentu na
  mainnecie, dopóki nie ma własnego `monerod`? Wymaga zmiany w MD §7.1 i pliku backendu.
- **Q-2** Na mainnet obraz MoneroPay z rejestru upstream (digest) czy budowa ze źródeł taga?
- **Q-3** Tor dla portfela na mainnecie: tak/nie? Jeśli tak, czy cross-check też ma iść przez Tor (wtedy
  `tor-proxy` musiałby być osiągalny z workera)?
- **Q-4** Bot z własnym `FLASK_SECRET_KEY` (`BOT_FLASK_SECRET_KEY`) zamiast panelowego? Backend musi
  potwierdzić, że ścieżka bota nic tym kluczem nie podpisuje dla innych procesów. Albo zwolnić
  `HUB_ROLE=bot` z wymogu w `Config.validate()` (`app/config.py:126-128`).
- **Q-5** Osobna rola Postgresa dla bota (tylko potrzebne tabele) jako hardening przed mainnetem?
- **Q-6** Docelowy host dla płatności: VPS 4 GB z całym stosem v2 jest blisko limitu (§4.2). Większy
  plan, czy płatności tylko na stosie v1?
- **Q-7** Odchylenie I-3: `scheduler` **bez** sieci `payments` (w MD §13 był w niej). Akceptacja?
- **Q-8** Checkout web (faza 7) w procesie `shop`: `shop` nie ma trasy do MoneroPay (MD `MD:612`), więc
  fakturę dla `/checkout` musi tworzyć job w workerze, a `/o/<token>` pokazuje adres po jego wykonaniu.
  Potwierdzić z backendem.
- **Q-9** `restart: on-failure:5` dla wallet-rpc zamiast `unless-stopped` (§4.3)?
