# XMR payments — 04. Infrastruktura, sekrety, hardening i wdrożenie

> **Status: PROJEKT (design only), rewizja 2, 2026-12-13.** Autor: rola `devops-engineer`. Nic z tego
> dokumentu nie zostało zastosowane: żaden plik compose, skrypt, Dockerfile ani workflow CI nie został
> zmieniony, żaden obraz nie został zbudowany ani pobrany. Bloki YAML, Dockerfile i bash poniżej to **szkice**
> do przeglądu (`docker-engineer`, `docker-security-engineer`, `network-architect`), a potem do implementacji
> w fazie 3 (master §17).
>
> Dokumenty powiązane (ten sam katalog): **MD** = `../2026-12-12-xmr-payment-gateway-design.md` (rewizja 2),
> **01** = `01-backend-data-model-and-services.md`, **02** = `02-merchant-bot.md`, **03** =
> `03-monero-node-access.md`. Ten plik zastępuje infrastrukturalną część MD §13 i jest uzgodniony z 02 i 03.
> Rozbieżności i doprecyzowania wymienia jawnie §12.
>
> **Decyzja właściciela 2026-12-13: na razie BEZ własnego `monerod`.** Zgodnie z 03: `monero-wallet-rpc`
> (view-only, `--untrusted-daemon`) łączy się z publicznym węzłem `.onion` **przez Tor**. Weryfikacja
> transakcji na drugim, niezależnym węźle (reguła świadka, 03 §4) odbywa się w osobnej usłudze
> `worker-payments` (kolejka `payments`), która **nie ma bezpośredniego egressu**, tylko Tor. Węzły są
> opisane w pliku `MONERO_NODES_FILE`, ich dane logowania to Docker secrets. Własny `monerod` to później
> profil compose `own-node` i zmiana w pliku węzłów, bez przeprojektowania (§2.6).

Konwencje: proza po polsku, identyfikatory po angielsku. `VERIFY` oznacza fakt do potwierdzenia na
przypiętej wersji obrazu albo binarki (faza 3, przed pierwszym `up`). „Hipoteza” to wniosek
niesprawdzony w kodzie ani w działającym systemie. Numery `V-n` i `D-n` odnoszą się do 03 i MD.

**Stan bazowego stosu, na którym opiera się projekt (sprawdzone 2026-12-13).** `docker-compose.yml` w HEAD
(`1727b13`, 2026-12-13 03:36, zgodny z drzewem roboczym) ma sieć `internal` z `internal: true`
(`docker-compose.yml:135-139`) i nową sieć `egress` (`docker-compose.yml:140-141`), do której należą
`web`, `shop`, `worker` i `worker-telegram` (`docker-compose.yml:30,48,65,80`). `scheduler`, `migrate`,
`db` i `redis` są tylko w `internal`. `docker-compose.dev.yml:6,11` dodaje `db` i `redis` do `egress`,
żeby porty 127.0.0.1 działały w trybie hybrydowym. RQ używa serializera JSON z allow-listą wywołań
(`app/jobs/rq_safety.py:18-19`). **Różnica względem poprzedniego HEAD (`e72f19d`):** tam `internal` nie
miała `internal: true` i nie było sieci `egress`. To dawne MD R-12 / S-19 (`MD:749`, `MD:792`) w części
sieciowej i pickle jest więc już załatwione w kodzie (do odnotowania w MD §19).

---

## 0. Streszczenie i decyzje infrastrukturalne

| ID | Decyzja | Uzasadnienie |
|---|---|---|
| I-1 | Overlay `docker-compose.payments.yml` na stos v1 i lustrzany `infra/compose.payments.yml` dla platformy v2 (§1.7) | MD §13 jest pisany pod v1; `infra/compose.yml:1` to nadal „PROPOSED — not deployed” |
| I-2 | Nowe sieci `internal: true`: `payments`, `wallet`, `tor_wallet`, `tor_worker`, `monero`. Jedyny kontener z egressem w ścieżce płatności to **`tor`** (sieć `tor_egress`). `monerod` (profil `own-node`) dostanie `monero_p2p` | 03 §6.6; wymóg „do węzłów tylko przez Tor” jest wymuszony siecią, nie tylko kodem |
| I-3 | `worker-payments` (kolejka `payments`): sieci `internal`, `payments`, `tor_worker`, **bez `egress`**. Ogólny `worker`, `scheduler`, `web`, `shop`, `worker-telegram` i **`bot`** nie dołączają do `payments` | 03 §4.2, §6.6; 02 R-2 (`02-merchant-bot.md:1081`); scheduler tylko kolejkuje (`app/jobs/scheduler.py:56-69`) |
| I-4 | Węzły w pliku `MONERO_NODES_FILE` (Compose `configs:`, montowany tylko do odczytu w wallet-rpc i `worker-payments`). Dane logowania węzłów to Docker secrets `monero_node_<id>`, montowane tylko tam, gdzie są potrzebne | 03 §6.2-6.4 (N-8, D-15) |
| I-5 | Obraz portfela budujemy z oficjalnego archiwum Monero: podpis GPG `hashes.txt` (kopia w repo) + SHA-256 przypięty w Dockerfile. Jeden Dockerfile, targety `wallet` i `daemon` | jedna zweryfikowana binarka dla obu ról |
| I-6 | Obraz `tor` budujemy sami; tylko klient, osobny `SocksPort` na każdą sieć kliencką; port portfela `OnionTrafficOnly` | 03 §3.3 + doprecyzowanie §2.3 |
| I-7 | MoneroPay `v2.8.1` przypięty digestem; SQLite w wolumenie (D-9) | MD `MD:607`, `MD:730` |
| I-8 | `bot` i `worker-payments` nie dziedziczą `env_file: .env`. Dostają jawną listę zmiennych przez interpolację `${VAR}` | MD §8.2, 02 (`02-merchant-bot.md:124-125`) |
| I-9 | Wolumeny nazwane per sieć Monero (`…_stagenet` / `…_mainnet`), a entrypoint sprawdza prefiks adresu i pole `network` pliku węzłów | stagenet i mainnet nie pomylą się przy zmianie env |
| I-10 | Wszystkie komendy przez wrapper `scripts/compose_payments.sh` | samo `docker compose up -d` bez overlayu odtworzyłoby usługi bez sieci płatności |

---

## 1. Topologia i szkic `docker-compose.payments.yml`

### 1.1 Diagram

```
 internal (internal: true)  db  redis  web  shop  worker  worker-telegram  scheduler  migrate  bot  worker-payments
 egress   (non-internal)        web  shop  worker  worker-telegram  bot          ← Telegram, 5SIM, CoinGecko, webhooks

 payments   (internal, 172.30.30.0/24, br-xmr-pay)    worker-payments ──HTTP──► moneropay:5000
 wallet     (internal, 172.30.31.0/24, br-xmr-wal)    moneropay ──JSON-RPC──► monero-wallet-rpc (172.30.31.10:18083)
 tor_wallet (internal, 172.30.33.0/24, br-xmr-torwal) monero-wallet-rpc ──SOCKS (onion only)──► tor (172.30.33.10:9050)
 tor_worker (internal, 172.30.36.0/24, br-xmr-torwrk) worker-payments ──SOCKS socks5h──► tor (172.30.36.10:9050)
 tor_egress (non-internal, 172.30.32.0/24, br-xmr-toregr)  tor ──► sieć Tor ──► węzeł główny .onion, świadkowie
 monero     (internal, 172.30.34.0/24, br-xmr-node)  monero-wallet-rpc  [+ monerod w profilu own-node]
 monero_p2p (non-internal, 172.30.35.0/24, br-xmr-p2p) tylko monerod (profil own-node)
 node_egress (non-internal, 172.30.37.0/24, br-xmr-nodeegr) tylko w overlayu awaryjnym .node-tls.yml (§2.5)
```

Przepływy: bot → `payments.open_invoice` (job, DB) → `worker-payments` → MoneroPay → wallet-rpc → Tor →
węzeł główny. Sonda węzłów i świadek: `worker-payments` → Tor → węzły z pliku. Powiadomienia
`bot.notify` → ogólny `worker` (ma `egress` do Telegrama). `worker-payments` nie ma drogi do RPC portfela
(osobne sieci klienckie Tora, 03 §6.6), a wallet-rpc nie widzi bazy, Redisa ani aplikacji.

### 1.2 Usługi

| Usługa | Obraz | Sieci | Porty hosta | Stan | Rola |
|---|---|---|---|---|---|
| `monero-wallet-rpc` | `xmr-wallet-rpc:<git-sha>` (§1.4) | `wallet` (.10), `tor_wallet` (.20), `monero` | brak | `wallet_data` | portfel view-only, digest auth |
| `moneropay` | `registry.gitlab.com/moneropay/moneropay:v2.8.1@sha256:…` | `payments` (.10), `wallet` (.20) | brak (dev: 127.0.0.1:5005) | `moneropay_data` (SQLite) | `/receive`, `/health` |
| `tor` | `xmr-tor:<git-sha>` (§2.3) | `tor_wallet` (.10), `tor_worker` (.10), `tor_egress` | brak (dev: 127.0.0.1:19050) | `tor_data` | klient Tor, bez relay/exit/ControlPort |
| `worker-payments` | `operations-hub:<tag>`, `flask jobs worker --queue payments` | `internal`, `payments`, `tor_worker` | brak | brak | `payments.*`, `payments.open_invoice`, `payments.witness_check`, `payments.node_probe` |
| `bot` | `operations-hub:<tag>`, `HUB_ROLE=bot` | `internal`, `egress` | brak | brak | merchant bot (long polling) |
| `monerod` | `xmr-monerod:<git-sha>` (target `daemon`) | `monero`, `monero_p2p` | brak | `monerod_data` | **tylko profil `own-node`** |
| `worker`, `scheduler`, `web`, `shop`, `worker-telegram` | bez zmian | bez zmian | bez zmian | bez zmian | `web`/`worker`/`scheduler` dostają tylko zmienne (§3.2) |

Ograniczenie dla backendu (01, 03): **każdy job, który woła MoneroPay albo węzeł Monero, musi mieć
`queue="payments"`** (mechanizm: `app/jobs/core.py:40-42,61-66`), bo tylko `worker-payments` ma te
trasy. **Każdy job, który woła Telegram (`bot.notify`) albo CoinGecko (`price.refresh`), nie może być na
kolejce `payments`**, bo `worker-payments` nie ma `egress`. `order.fulfill` (tylko baza) może zostać na
kolejce domyślnej.

### 1.3 Szkic `docker-compose.payments.yml` (stos v1)

Ścieżki względne liczy się od katalogu pierwszego pliku `-f`, czyli od katalogu głównego repozytorium
(`ai-engineering/canonical/standards/docker-infrastructure.md` §7). Kotwice `x-app` z
`docker-compose.yml:4-20` nie przechodzą między plikami.

```yaml
# docker-compose.payments.yml — DRAFT, see docs/superpowers/specs/xmr/04-infra-deployment.md
# Optional overlay: XMR payments. Without this file the stack runs exactly as before.
# Always through the wrapper (adds --env-file .env --env-file .env.payments and the -f flags):
#   bash scripts/compose_payments.sh config --quiet
#   bash scripts/compose_payments.sh up -d tor monero-wallet-rpc moneropay worker-payments bot
#   bash scripts/compose_payments.sh --profile own-node up -d monerod      # later (section 2.6)
# Secrets: infra/secrets/ (gitignored). Node list: infra/payments/monero-nodes.json (gitignored).

x-pay-hardening: &pay-hardening
  restart: unless-stopped
  cap_drop: [ALL]
  security_opt: ["no-new-privileges:true"]
  read_only: true
  init: true
  tmpfs:
    - /tmp:size=16m,mode=1777
  logging:
    driver: json-file
    options: { max-size: "10m", max-file: "3" }

# App env shared by bot and worker-payments. NO env_file: these processes must not inherit .env.
x-hub-min-env: &hub-min-env
  FLASK_ENV: ${FLASK_ENV:-production}
  POSTGRES_HOST: db
  POSTGRES_DB: ${POSTGRES_DB:?}
  POSTGRES_USER: ${POSTGRES_USER:?}
  POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?}
  REDIS_HOST: redis
  REDIS_PASSWORD: ${REDIS_PASSWORD:?}
  APP_ENCRYPTION_KEY: ${APP_ENCRYPTION_KEY:?}     # bot token is a SecretRef (MD 8.2); see R-I3
  PAYMENTS_ENABLED: ${PAYMENTS_ENABLED:-false}
  MONERO_NETWORK: ${MONERO_NETWORK:?stagenet or mainnet}

x-hub-min: &hub-min
  image: operations-hub:latest                   # same tag as web/worker (docker-compose.yml:6)
  pull_policy: never
  <<: *pay-hardening                             # read_only: VERIFY on the live processes (bot, RQ)
  depends_on:
    migrate: { condition: service_completed_successfully }
    db: { condition: service_healthy }
    redis: { condition: service_healthy }

services:
  # ------------------------------------------------------------------ Tor client (03 section 3.3)
  tor:
    <<: *pay-hardening
    build: { context: infra/payments/tor }
    image: xmr-tor:${XMR_IMAGE_TAG:?set XMR_IMAGE_TAG (git sha) in .env.payments}
    pull_policy: never
    user: "10004:10004"
    volumes:
      - tor_data:/var/lib/tor                     # guard state across restarts
    networks:
      tor_wallet: { ipv4_address: 172.30.33.10 }
      tor_worker: { ipv4_address: 172.30.36.10 }
      tor_egress: {}
    healthcheck:
      test: ["CMD", "bash", "-c", "exec 3<>/dev/tcp/172.30.36.10/9050"]   # port only; no probe to third parties
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 60s
    deploy:
      resources:
        limits: { cpus: "0.25", memory: 128m, pids: 64 }

  # ------------------------------------------------------------------ wallet (view-only)
  monero-wallet-rpc:
    <<: *pay-hardening
    build: { context: infra/payments/wallet, target: wallet }
    image: xmr-wallet-rpc:${XMR_IMAGE_TAG:?}
    pull_policy: never
    user: "10002:10002"
    environment:
      MONERO_NETWORK: ${MONERO_NETWORK:?}
      MONERO_NODES_FILE: /etc/monero/nodes.json
      MONERO_SECRETS_DIR: /run/secrets
      MONERO_WALLET_FILE: ${MONERO_WALLET_FILE:-merchant}
      WALLET_RPC_BIND_IP: 172.30.31.10           # RPC listens on the wallet network only
      WALLET_TOR_PROXY: 172.30.33.10:9050         # format VERIFY (03 V-3)
    configs:
      - source: monero_nodes
        target: /etc/monero/nodes.json
    secrets:
      - xmr_wallet_rpc_password
      - xmr_wallet_password
      # + monero_node_<id> of the ACTIVE primary only, when that node needs a login (03 6.4)
    volumes:
      - wallet_data:/wallet
    networks:
      wallet: { ipv4_address: 172.30.31.10 }
      tor_wallet: { ipv4_address: 172.30.33.20 }
      monero: {}                                  # empty until profile own-node starts monerod
    healthcheck:
      test: ["CMD", "/usr/local/bin/wallet-health"]
      interval: 30s
      timeout: 10s
      retries: 3
      start_period: 180s                          # Tor bootstrap + first refresh
    depends_on:
      tor: { condition: service_healthy }
    deploy:
      resources:
        limits: { cpus: "1.0", memory: 768m, pids: 128 }   # VPS; dev values in section 4.2
        reservations: { memory: 256m }

  # ------------------------------------------------------------------ MoneroPay
  moneropay:
    <<: *pay-hardening
    image: registry.gitlab.com/moneropay/moneropay:v2.8.1@sha256:0000000000000000000000000000000000000000000000000000000000000000   # PIN in phase 3 (1.5)
    user: "10003:10003"                           # VERIFY image default user and /data ownership
    environment:
      # VERIFY every option name against `moneropay -h` on the pinned digest (MD R-3). Intended values:
      #   wallet RPC URL  -> http://monero-wallet-rpc:18083/json_rpc ; user -> moneropay
      #   wallet RPC pass -> /run/secrets/xmr_wallet_rpc_password if a file form exists, else section 3.2
      #   SQLite          -> /data/moneropay.db ; listen -> 0.0.0.0:5000 ; callbacks -> unused (no egress)
      TZ: UTC
    secrets: [xmr_wallet_rpc_password]
    volumes:
      - moneropay_data:/data
    networks:
      payments: { ipv4_address: 172.30.30.10 }
      wallet: { ipv4_address: 172.30.31.20 }
    healthcheck:
      # VERIFY wget in the image; without an HTTP client: disable: true + worker-payments provider health job.
      test: ["CMD", "wget", "-q", "-O", "/dev/null", "http://127.0.0.1:5000/health"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 30s
    depends_on:
      monero-wallet-rpc: { condition: service_healthy }
    deploy:
      resources:
        limits: { cpus: "0.25", memory: 128m, pids: 64 }

  # ------------------------------------------------------------------ payments queue worker (03 4.2)
  worker-payments:
    <<: *hub-min
    command: ["flask", "jobs", "worker", "--queue", "payments"]   # pattern: worker-telegram, docker-compose.yml:81
    environment:
      <<: *hub-min-env
      FLASK_SECRET_KEY: ${WORKER_PAYMENTS_FLASK_SECRET_KEY:?}     # own random value (Q-4)
      MONEROPAY_URL: http://moneropay:5000                        # constant, not editable (MD 1.3 item 4)
      MONERO_NODES_FILE: /etc/monero/nodes.json
      MONERO_SECRETS_DIR: /run/secrets
      MONERO_TOR_SOCKS: socks5h://tor:9050                        # resolves to 172.30.36.10 on tor_worker
      MONERO_NODE_TIMEOUT_SEC: ${MONERO_NODE_TIMEOUT_SEC:-30}
      MONERO_NODE_MAX_BYTES: ${MONERO_NODE_MAX_BYTES:-4194304}
    configs:
      - source: monero_nodes
        target: /etc/monero/nodes.json
    secrets: []                                   # + monero_node_<id> for every node that has `secret` (probe + witness)
    networks: [internal, payments, tor_worker]    # NO egress: Tor is the only way out (03 4.2)
    healthcheck:
      disable: true                               # no HTTP listener (same as worker in docker-compose.yml:72-73)
    deploy:
      resources:
        limits: { cpus: "0.5", memory: 384m, pids: 128 }

  # ------------------------------------------------------------------ merchant bot (MD 8, 02)
  bot:
    <<: *hub-min
    command: ["flask", "bot", "run"]              # HYPOTHESIS: CLI name from 02 / phase 6B
    tmpfs:
      - /tmp:size=32m,mode=1777
    environment:
      <<: *hub-min-env
      HUB_ROLE: bot
      FLASK_SECRET_KEY: ${BOT_FLASK_SECRET_KEY:?}  # own random value (02, 02-merchant-bot.md:124)
      PUBLIC_BASE_URL: ${PUBLIC_BASE_URL:?}        # required with payments (MD 1.3 item 5)
    networks: [internal, egress]                  # NOT payments (02 R-2): invoices via payments.open_invoice job
    healthcheck:
      # image HEALTHCHECK probes :5000/healthz, which the bot does not serve -> heartbeat file (02 / backend)
      test: ["CMD", "python", "-c", "import os,sys,time; sys.exit(0 if time.time() - os.stat('/tmp/heartbeat').st_mtime < 120 else 1)"]
      interval: 30s
      timeout: 5s
      retries: 3
      start_period: 60s
    deploy:
      resources:
        limits: { cpus: "0.25", memory: 256m, pids: 128 }

  # ------------------------------------------------------------------ own node (later, 03 6.5)
  monerod:
    profiles: [own-node]
    <<: *pay-hardening
    build: { context: infra/payments/wallet, target: daemon }
    image: xmr-monerod:${XMR_IMAGE_TAG:?}
    pull_policy: never
    user: "10002:10002"
    command: ["--prune-blockchain", "--restricted-rpc", "--rpc-bind-ip", "172.30.34.10", "--rpc-bind-port", "18081",
              "--confirm-external-bind", "--no-igd", "--log-level", "0"]   # + --stagenet; VERIFY flags
    volumes: ["monerod_data:/data"]
    networks:
      monero: { ipv4_address: 172.30.34.10 }
      monero_p2p: {}
    healthcheck: { disable: true }                # to design in phase 12: get_info.synchronized == true
    deploy:
      resources:
        limits: { cpus: "2.0", memory: 3g, pids: 256 }

  # ------------------------------------------------------------------ existing services: env only
  web:
    environment:
      PAYMENTS_ENABLED: ${PAYMENTS_ENABLED:-false}   # menu; web has no route to MoneroPay or nodes
      MONERO_NETWORK: ${MONERO_NETWORK:?}
  worker:
    environment:                                  # order.fulfill, bot.notify (Telegram via egress)
      PAYMENTS_ENABLED: ${PAYMENTS_ENABLED:-false}
      MONERO_NETWORK: ${MONERO_NETWORK:?}
  scheduler:
    environment:                                  # enqueues payments.reconcile / node_probe (SYSTEM_JOBS)
      PAYMENTS_ENABLED: ${PAYMENTS_ENABLED:-false}
  # shop, worker-telegram: unchanged.

configs:
  monero_nodes:
    file: ./infra/payments/monero-nodes.json      # owner-edited on the server, gitignored (section 3.1)

secrets:
  xmr_wallet_rpc_password: { file: ./infra/secrets/xmr_wallet_rpc_password }   # .gitignore:13
  xmr_wallet_password:     { file: ./infra/secrets/xmr_wallet_password }
  # one entry per node credential named in the nodes file, e.g.:
  # monero_node_w_h:       { file: ./infra/secrets/monero_node_w_h }

networks:
  payments:   { internal: true,  driver_opts: { com.docker.network.bridge.name: br-xmr-pay },     ipam: { config: [ { subnet: 172.30.30.0/24 } ] } }
  wallet:     { internal: true,  driver_opts: { com.docker.network.bridge.name: br-xmr-wal },     ipam: { config: [ { subnet: 172.30.31.0/24 } ] } }
  tor_egress: { internal: false, driver_opts: { com.docker.network.bridge.name: br-xmr-toregr, com.docker.network.bridge.enable_icc: "false" }, ipam: { config: [ { subnet: 172.30.32.0/24 } ] } }
  tor_wallet: { internal: true,  driver_opts: { com.docker.network.bridge.name: br-xmr-torwal },  ipam: { config: [ { subnet: 172.30.33.0/24 } ] } }
  monero:     { internal: true,  driver_opts: { com.docker.network.bridge.name: br-xmr-node },    ipam: { config: [ { subnet: 172.30.34.0/24 } ] } }
  monero_p2p: { internal: false, driver_opts: { com.docker.network.bridge.name: br-xmr-p2p },     ipam: { config: [ { subnet: 172.30.35.0/24 } ] } }
  tor_worker: { internal: true,  driver_opts: { com.docker.network.bridge.name: br-xmr-torwrk },  ipam: { config: [ { subnet: 172.30.36.0/24 } ] } }

volumes:
  wallet_data:    { name: "${XMR_WALLET_VOLUME:?e.g. 5sim-api_xmr_wallet_stagenet}" }
  moneropay_data: { name: "${MONEROPAY_VOLUME:?e.g. 5sim-api_moneropay_stagenet}" }
  tor_data:
  monerod_data:   { name: "${MONEROD_VOLUME:-5sim-api_monerod_stagenet}" }
```

Uwagi do szkicu:
- `<<: *pay-hardening` w `x-hub-min` razem z `tmpfs` bota: klucze ustawione w usłudze nadpisują klucze z
  kotwicy (standardowe scalanie YAML), więc bot ma większy `/tmp`.
- Podsieci 172.30.30-37.0/24 nie kolidują z przydziałem v2 (`infra/compose.yml:733-825`: .0, .2-.5,
  .7-.14; .6 zarezerwowana) ani z monitoringiem (`infra/compose.monitoring.yml:494-515`: .20-.23).
  `internal` i `egress` w v1 nie mają stałych podsieci (`docker-compose.yml:135-141`), więc dostają je z
  domyślnej puli Dockera. **VERIFY przed `up`:** `docker network inspect` na hoście, bo domyślna pula mogła
  przydzielić 172.30.0.0/16 innej sieci i wtedy start zatrzyma `Pool overlaps`.
- Compose `configs:` poza Swarmem to montowanie pliku (jak sekrety, `infra/compose.yml:684-686`): plik musi
  być czytelny dla uid 10002 (wallet) i 10001 (`worker-payments`). Montowanie jest tylko do odczytu.
- `${…:?}` bota i `worker-payments` są sprawdzane przy każdej komendzie na overlayu. W dev `.env` istnieje
  (`scripts/run_local.sh:242`).
- `docker compose config` wypisuje interpolowane hasła (tak samo jak dziś dla `db`, `docker-compose.yml:107-109`):
  nie wklejać tego wyniku nigdzie. CI używa atrap (§8).

### 1.4 Szkic `infra/payments/wallet/Dockerfile` (oficjalny release Monero, GPG + SHA-256)

- getmonero.org publikuje `hashes.txt` podpisany kluczem release managera (binaryFate), ale zawsze tylko
  dla **najnowszego** wydania. Dlatego commitujemy podpisaną kopię dla przypiętej wersji
  (`hashes-<version>.txt`), a build weryfikuje podpis offline. Archiwum nadal pobieramy z
  `downloads.getmonero.org`.
- Klucz publiczny `binaryfate.asc` kopiujemy z `monero-project/monero` (`utils/gpg_keys/`), a odcisk
  przypinamy w `ARG`. **VERIFY:** odcisk `81AC 591F E9C4 B65C 5806 AFC3 F0AF 4D46 2A0B DF92` podaję z
  pamięci. Przed commitem trzeba go porównać w dwóch niezależnych źródłach.
- Wersja i hash są w Dockerfile (plik wersjonowany), nie w `.env`. **VERIFY wersji:** wydania przy hard
  forkach są obowiązkowe (R-I6).

```dockerfile
# infra/payments/wallet/Dockerfile — DRAFT (04-infra-deployment.md 1.4)
# Official Monero CLI release verified twice: GPG signature of the committed hashes file by the pinned key,
# and SHA-256 of the archive == signed hashes file == ARG. Targets: wallet (now), daemon (profile own-node).
# Bump MONERO_VERSION, MONERO_SHA256 and hashes-<version>.txt together.
ARG DEBIAN_IMAGE=debian:bookworm-slim@sha256:<PIN-IN-PHASE-3>

FROM ${DEBIAN_IMAGE} AS fetch
ARG MONERO_VERSION=v0.18.X.Y                                          # VERIFY current release
ARG MONERO_SHA256=<64-hex-from-signed-hashes>
ARG MONERO_SIGNER_FPR=81AC591FE9C4B65C5806AFC3F0AF4D462A0BDF92        # VERIFY (1.4)
ARG MONERO_ARCHIVE=monero-linux-x64-${MONERO_VERSION}.tar.bz2
RUN apt-get update \
 && apt-get install -y --no-install-recommends ca-certificates curl gnupg bzip2 \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY binaryfate.asc hashes-${MONERO_VERSION}.txt ./
RUN set -eu; export GNUPGHOME=/build/gnupg; mkdir -m 700 "$GNUPGHOME"; \
    gpg --batch --quiet --import binaryfate.asc; \
    gpg --batch --status-fd 1 --verify "hashes-${MONERO_VERSION}.txt" 2>/dev/null \
      | grep -Eq "^\[GNUPG:\] VALIDSIG .*${MONERO_SIGNER_FPR}\$"; \
    gpg --batch --quiet --decrypt "hashes-${MONERO_VERSION}.txt" > hashes.verified 2>/dev/null; \
    signed=$(awk -v f="$MONERO_ARCHIVE" '$2 == f { print $1 }' hashes.verified); \
    test "${#signed}" -eq 64 && test "$signed" = "$MONERO_SHA256"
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
 && install -d -o 10002 -g 10002 -m 0700 /wallet /data

FROM base AS wallet
COPY --from=fetch /usr/local/bin/monero-wallet-rpc /usr/local/bin/monero-wallet-cli /usr/local/bin/
COPY --chmod=0755 wallet-entrypoint.sh /usr/local/bin/wallet-entrypoint
COPY --chmod=0755 wallet-health.sh     /usr/local/bin/wallet-health
COPY --chmod=0755 wallet-store.sh      /usr/local/bin/wallet-store
USER 10002:10002
WORKDIR /wallet
VOLUME ["/wallet"]
EXPOSE 18083
HEALTHCHECK --interval=30s --timeout=10s --start-period=180s --retries=3 CMD ["/usr/local/bin/wallet-health"]
ENTRYPOINT ["/usr/local/bin/wallet-entrypoint"]

FROM base AS daemon
COPY --from=fetch /usr/local/bin/monerod /usr/local/bin/
USER 10002:10002
VOLUME ["/data"]
ENTRYPOINT ["/usr/local/bin/monerod", "--non-interactive", "--data-dir", "/data"]
```

Do sprawdzenia: `aie dockerfile audit infra/payments/wallet/Dockerfile`. Zgodność z
`docker-infrastructure.md` §5: build wieloetapowy, przypięta baza, `--no-install-recommends` z
czyszczeniem w tej samej warstwie, brak `curl | sh`, `HEALTHCHECK`, `USER` inny niż root.

#### `wallet-entrypoint.sh` (szkic): plik węzłów, reguły transportu z 03 §3.4, bramka view-only

```bash
#!/usr/bin/env bash
# View-only monero-wallet-rpc against the ACTIVE primary node from MONERO_NODES_FILE (03 6.2-6.3).
# Always --untrusted-daemon. Secrets never in argv/Env/logs: 0600 config file on tmpfs. Logs node id only.
set -Eeuo pipefail
umask 077
die() { echo "wallet-entrypoint: $*" >&2; exit "${2:-78}"; }

: "${MONERO_NETWORK:?}" "${MONERO_NODES_FILE:?}" "${WALLET_RPC_BIND_IP:?}"
MONERO_WALLET_FILE=${MONERO_WALLET_FILE:-merchant}
SECRETS=${MONERO_SECRETS_DIR:-/run/secrets}
case $MONERO_NETWORK in
  mainnet)  netflag=();           addr_re='^[48]' ;;
  stagenet) netflag=(--stagenet); addr_re='^[57]' ;;
  *) die "MONERO_NETWORK must be mainnet or stagenet" 64 ;;
esac
[[ $MONERO_WALLET_FILE =~ ^[A-Za-z0-9_-]{1,64}$ ]] || die "MONERO_WALLET_FILE invalid" 64

# --- node file: same rules as nodes.load() in the app (03 6.3); the wallet needs only the active primary
f=$MONERO_NODES_FILE
jq -e --arg n "$MONERO_NETWORK" '.version == 1 and .network == $n' "$f" >/dev/null || die "nodes file: version/network mismatch"
[[ $(jq '[.nodes[] | select(.role == "primary" and .active == true)] | length' "$f") == 1 ]] || die "nodes file: need exactly one active primary"
node=$(jq -c '.nodes[] | select(.role == "primary" and .active == true)' "$f")
id=$(jq -r .id <<<"$node"); transport=$(jq -r .transport <<<"$node"); url=$(jq -r .url <<<"$node")
[[ $id =~ ^[a-z0-9-]{1,40}$ ]] || die "node id invalid"
case $transport in
  tor)    [[ $url =~ ^http://[a-z2-7]{56}\.onion:[0-9]{1,5}$ ]] || die "node $id: tor needs http://<v3>.onion:port"
          ssl=disabled; proxy=${WALLET_TOR_PROXY:?} ;;
  tls)    [[ $url =~ ^https://[A-Za-z0-9.-]{1,253}:[0-9]{1,5}$ ]] || die "node $id: tls needs https://host:port"
          fps=$(jq -r '(.tls_fingerprints // []) | map(sub("^sha256:"; "")) | join(",")' <<<"$node")
          [[ -n $fps ]] || die "node $id: tls requires pinned fingerprints"
          ssl=enabled; proxy="" ;;    # reachable only with the node-tls overlay (2.5)
  docker) [[ $url =~ ^http://[a-z0-9-]{1,63}:[0-9]{1,5}$ ]] || die "node $id: docker needs http://name:port"
          ssl=disabled; proxy="" ;;
  *) die "node $id: unknown transport" ;;
esac
addr=${url#*://}

rpc_pw=$(tr -d '\r\n' < "$SECRETS/xmr_wallet_rpc_password") || die "wallet RPC secret missing"
[[ $rpc_pw =~ ^[A-Za-z0-9]{32,128}$ ]] || die "RPC password must be 32-128 alphanumerics (openssl rand -hex 32)"
[[ -r $SECRETS/xmr_wallet_password ]] || die "wallet password secret missing"
[[ -f /wallet/$MONERO_WALLET_FILE.keys ]] || die "view-only wallet not found (runbook 5.3)"

conf=/tmp/wallet-rpc.conf                       # VERIFY: config-file keys = long option names
{
  printf 'rpc-login=moneropay:%s\nrpc-bind-ip=%s\nrpc-bind-port=18083\nconfirm-external-bind=1\n' "$rpc_pw" "$WALLET_RPC_BIND_IP"
  printf 'wallet-file=/wallet/%s\npassword-file=%s/xmr_wallet_password\n' "$MONERO_WALLET_FILE" "$SECRETS"
  printf 'daemon-address=%s\ndaemon-ssl=%s\nuntrusted-daemon=1\n' "$addr" "$ssl"     # never trusted (03 3.2)
  [[ $transport == tls ]] && printf 'daemon-ssl-allowed-fingerprints=%s\n' "$fps"     # VERIFY format
  [[ -n $proxy ]] && printf 'proxy=%s\n' "$proxy"                                     # VERIFY format (03 V-3)
  sec=$(jq -r '.secret // empty' <<<"$node")
  if [[ -n $sec ]]; then
    [[ $sec =~ ^monero_node_[a-z0-9_]{1,40}$ && -r $SECRETS/$sec ]] || die "node $id: secret file missing"
    printf 'daemon-login=%s\n' "$(tr -d '\r\n' < "$SECRETS/$sec")"
  fi
  printf 'non-interactive=1\nlog-level=0\nlog-file=/tmp/wallet-rpc.log\nmax-log-file-size=10485760\nshared-ringdb-dir=/tmp/ringdb\n'
} > "$conf"
printf 'user = "moneropay:%s"\ndigest\nsilent\nshow-error\nfail\nmax-time = 8\n' "$rpc_pw" > /tmp/probe.curl
unset rpc_pw
# No --wallet-dir: open_wallet/create_wallet/generate_from_keys are unavailable over RPC.

monero-wallet-rpc --config-file "$conf" "${netflag[@]}" &
pid=$!
trap 'kill -TERM "$pid" 2>/dev/null || true; wait "$pid" || true' TERM INT
rpc() { curl -K /tmp/probe.curl -H 'Content-Type: application/json' \
        -d "{\"jsonrpc\":\"2.0\",\"id\":\"0\",\"method\":\"$1\",\"params\":${2:-{\}}}" "http://${WALLET_RPC_BIND_IP}:18083/json_rpc"; }
for _ in $(seq 1 90); do rpc get_version >/dev/null 2>&1 && break; kill -0 "$pid" 2>/dev/null || die "wallet-rpc exited" 70; sleep 2; done

# View-only gate (MD 4.2, S-18): spend key unavailable (error) or all zeros. Nothing is printed.
if ! rpc query_key '{"key_type":"spend_key"}' 2>/dev/null \
     | jq -e '(.error != null) or ((.result.key // "") | test("^0{64}$"))' >/dev/null; then
  kill -TERM "$pid" 2>/dev/null || true; die "SPEND KEY PRESENT - refusing to serve a spendable wallet (CRITICAL)" 70
fi
rpc get_address '{"account_index":0}' | jq -e --arg re "$addr_re" '.result.address | test($re)' >/dev/null \
  || { kill -TERM "$pid"; die "wallet network does not match MONERO_NETWORK=$MONERO_NETWORK" 70; }
touch /tmp/view-only.ok
echo "wallet-entrypoint: view-only wallet ready on $MONERO_NETWORK via node $id ($transport)"
wait "$pid"
```

`wallet-health.sh`: marker bramki + `get_height > 0`, `curl -K /tmp/probe.curl` (digest, hasło poza argv).
`wallet-store.sh`: `store` przed backupem (§6). Na pierwszym etapie entrypoint **nie** obsługuje
automatycznego failoveru (03 D-16: ręczny).

VERIFY (faza 3, `monero-wallet-rpc --help`): `--config-file` i składnia klucz=wartość, `--proxy` (03 V-3:
`ip:port` czy `socks5://`), `.onion` w `--daemon-address`, `--daemon-ssl-allowed-fingerprints` (format),
`--daemon-login`, `--untrusted-daemon`, `--shared-ringdb-dir`, `--max-log-file-size`; zachowanie
`query_key spend_key` na view-only (bramka akceptuje błąd albo zera); czy `--restricted-rpc` wallet-rpc
blokuje `create_address`. **Nie używamy `--restricted-rpc` w wallet-rpc** do czasu potwierdzenia.

### 1.5 MoneroPay: jak zdobyć i zweryfikować digest

1. Odczyt digestu bez uruchamiania obrazu (właściciel albo CI, dowolna metoda):
   `docker buildx imagetools inspect registry.gitlab.com/moneropay/moneropay:v2.8.1`,
   `skopeo inspect --format '{{.Digest}}' docker://registry.gitlab.com/moneropay/moneropay:v2.8.1` albo
   `crane digest …`. Przypinamy digest indeksu (multi-arch) albo manifestu `linux/amd64` i odnotowujemy, który.
2. Weryfikacja (zapisana w komentarzu przy `image:` z datą i metodą):
   - ten sam digest z dwóch odczytów o różnym czasie i z różnej sieci (laptop i runner CI);
   - zgodność z widokiem Container Registry projektu na GitLabie i z pipeline’em, który wypchnął tag z
     commita `v2.8.1` (wydanie 2025-11-24, `MD:97`);
   - `docker image inspect` (właściciel, faza 3): `Config.User`, `Entrypoint`/`Cmd`, `ExposedPorts`, etykiety.
     Rozstrzyga `user:`, healthcheck i obsługę sekretu (§3.2);
   - `docker run --rm --network none --entrypoint moneropay <digest> -h` → **rzeczywiste nazwy opcji**,
     które zastąpią komentarze VERIFY w overlayu.
3. Pochodzenie: o ile wiem, upstream nie publikuje podpisów cosign ani attestations (VERIFY). Mocniejsza
   alternatywa na mainnet to build ze źródeł z przypiętego commita (`go.sum` weryfikuje zależności) (Q-2).
4. Jeśli obraz działa jako root albo nie ma `/data`, potrzebny jest cienki wrapper (bez powłoki w bazie):

```dockerfile
# infra/payments/moneropay/Dockerfile — only if the upstream image runs as root or lacks /data
FROM debian:bookworm-slim@sha256:<PIN> AS dirs
RUN install -d -m 0700 /out/data
FROM registry.gitlab.com/moneropay/moneropay:v2.8.1@sha256:<PIN>
COPY --from=dirs --chown=10003:10003 /out/data /data
USER 10003:10003
```

### 1.6 Wrapper `scripts/compose_payments.sh` (szkic)

```bash
#!/usr/bin/env bash
# DRAFT: docker compose with the payments overlay and both env files, so no command forgets them.
#   bash scripts/compose_payments.sh [--dev] [--node-tls] [--dry-run] [--profile own-node] <compose args...>
set -Eeuo pipefail
cd "$(dirname "$0")/.."
files=(-f docker-compose.yml) envs=(--env-file .env --env-file .env.payments) extra=() dry=0 dev=0 tls=0
while [[ ${1:-} == --* ]]; do
  case $1 in
    --dev) dev=1 ;;
    --node-tls) tls=1 ;;
    --dry-run) dry=1 ;;
    --profile) [[ ${2:-} == own-node ]] || { echo "only --profile own-node" >&2; exit 2; }; extra+=(--profile own-node); shift ;;
    *) echo "unknown option $1" >&2; exit 2 ;;
  esac; shift
done
((dev)) && files+=(-f docker-compose.dev.yml)
files+=(-f docker-compose.payments.yml)
((tls)) && files+=(-f docker-compose.payments.node-tls.yml)
((dev)) && files+=(-f docker-compose.payments.dev.yml)
[[ -f .env && -f .env.payments ]] || { echo "missing .env or .env.payments (see .env.payments.example)" >&2; exit 1; }
case " $* " in *" down "*" -v "*|*" down "*" --volumes "*) echo "refusing down -v: volumes hold the wallet and payment state" >&2; exit 2 ;; esac
cmd=(docker compose "${envs[@]}" "${files[@]}" "${extra[@]}" "$@")
if ((dry)); then printf '%q ' "${cmd[@]}"; echo; else exec "${cmd[@]}"; fi
```

### 1.7 Odpowiednik dla platformy v2 (`infra/compose.payments.yml`)

- `<<: *hardening` i logowanie `journald` (`infra/compose.yml:37-47`) zamiast `x-pay-hardening`
  (kotwice trzeba powtórzyć w overlayu).
- `worker-payments`: `networks: [data-hub, payments, tor_worker]` (nie `egress-hub`). `bot`:
  `[data-hub, egress-hub]`. `worker`, `scheduler`, `web`, `shop`: bez nowych sieci.
- Obraz aplikacji `operations-hub:${HUB_TAG}`, `pull_policy: never`, jak `x-app` (`infra/compose.yml:49-52`).
- Interpolacja v2 idzie z `--env-file platform.env`, a nie z `../.env`. Wrapper v2 podaje więc też
  `--env-file ../.env` dla zmiennych bota i `worker-payments`, albo zmienne te dostają pliki w
  `infra/secrets/` (forma `*_FILE`, wymaga zmiany w `app/config.py`, Q-4).
- Sekrety i `configs` w `infra/secrets/` i `infra/payments/` jak w v1. Te same podsieci i nazwy mostów,
  więc reguły nftables (§2.2) pasują do obu stosów. v1 i v2 nigdy nie działają jednocześnie
  (`infra/compose.yml:21-23`).
- `infra/deploy/ci-compose-config.sh:64-67` dostaje wywołanie `check` z overlayem (§8).

---

## 2. Sieci, Tor, węzły, własny węzeł później

### 2.1 Zasada

| Sieć | `internal` | Członkowie | Po co |
|---|---|---|---|
| `payments` | **true** | `worker-payments`, `moneropay` | HTTP do MoneroPay. `web`, `shop`, `bot`, ogólny `worker` i `scheduler` nie dołączają |
| `wallet` | **true** | `moneropay`, `monero-wallet-rpc` | JSON-RPC portfela |
| `tor_wallet` | **true** | `monero-wallet-rpc`, `tor` | SOCKS portfela, tylko `.onion` (`OnionTrafficOnly`) |
| `tor_worker` | **true** | `worker-payments`, `tor` | SOCKS sondy i świadka (osobny port, osobna izolacja obwodów) |
| `tor_egress` | false | **tylko `tor`** | jedyne wyjście ścieżki płatności |
| `monero` | **true** | `monero-wallet-rpc` (+ `monerod` w profilu) | RPC własnego węzła później; bez `monerod` sieć jest pusta |
| `monero_p2p` | false | tylko `monerod` (profil) | P2P własnego węzła |
| `node_egress` | false | `monero-wallet-rpc` | **tylko** overlay awaryjny `.node-tls.yml` (§2.5); domyślnie nie istnieje |

MoneroPay nie ma żadnej trasy na zewnątrz, więc niepodpisane callbacki nie mają dokąd trafić (MD §3.5).
`worker-payments` nie ma `egress`, więc wymóg „węzły tylko przez Tor” jest wymuszony siecią (03 §4.2).

### 2.2 Co odsłania `tor_egress` i jak to zawęzić

`tor_egress` to zwykły bridge z NAT. Jego jedyny członek, `tor`, może łączyć się z dowolnym adresem
(przekaźniki Tor używają różnych portów: 443, 9001, …), także z adresami hosta i z LAN (laptop dev: router
domowy; VPS: sieć prywatna dostawcy), i używa DNS hosta (tylko do bootstrapu katalogu, resztę rozwiązuje
sieć Tor).

Co zyskuje atakujący przy przejęciu poszczególnych elementów:
- **wallet-rpc** (parsuje niezaufane dane z węzła; kod C++): klucz view (podgląd wpływów, nie środki),
  możliwość okłamania MoneroPay (kontrolą jest świadek z 03 §4) i **tylko** wyjście SOCKS do `.onion`. Nie
  ma trasy do LAN, hosta, bazy ani aplikacji. Wyprowadzenie klucza view przez własną usługę `.onion`
  atakującego pozostaje możliwe; to ryzyko akceptowane, bo dotyczy prywatności, nie środków (R-I2);
- **tor**: dowolne wyjście przez sieć Tor i przez clearnet z `tor_egress`, ale brak dostępu do danych
  aplikacji. Z sieci wewnętrznych widzi tylko porty SOCKS, które sam wystawia;
- **worker-payments**: baza i Redis (jak każdy proces aplikacji), MoneroPay, Tor (także clearnet przez
  wyjścia Tor). Bez bezpośredniego egressu.

Zawężenie na hoście (zmiana firewalla to decyzja właściciela, polityka §2). Szkic do
`infra/host/nftables.conf.example`, w miejscu „Optional (owner): narrow egress-hub”
(`infra/host/nftables.conf.example:93-95`), wspólny dla v1 i v2 dzięki stałym nazwom mostów:

```nft
    # tor_egress / monero_p2p / node_egress: public internet only - never LAN, host-private or link-local.
    define XMR_EGRESS = { "br-xmr-toregr", "br-xmr-p2p", "br-xmr-nodeegr" }
    ct direction original iifname $XMR_EGRESS ip daddr { 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16, 100.64.0.0/10, 169.254.0.0/16, 127.0.0.0/8 } drop
    # node_egress (overlay node-tls only): Monero RPC ports and 443 only.
    ct direction original iifname "br-xmr-nodeegr" tcp dport != { 443, 18081, 18089, 38081, 38089 } drop
```

Uwagi: ruch do usług na samym hoście idzie łańcuchem `input`, który w v2 ma politykę `drop`
(`infra/host/nftables.conf.example`, łańcuch `input`). Na laptopie dev takich reguł nie ma, a tam działa
wyłącznie stagenet. VERIFY na hoście: kierowanie zapytań embedded DNS Dockera w Dockerze 29.

### 2.3 Kontener `tor` (zgodnie z 03 §3.3, z doprecyzowaniami)

`infra/payments/tor/Dockerfile`: przypięta baza `debian:bookworm-slim@sha256`, pakiet `tor`, użytkownik
uid 10004, `DataDirectory /var/lib/tor` w wolumenie. Źródło pakietu: 03 proponuje repozytorium Debiana. Ja
proponuję `deb.torproject.org` z kluczem przypiętym odciskiem (wzorzec repo PGDG w `Dockerfile:10-18`),
bo wersja z Debiana stable może być zbyt stara dla sieci Tor (VERIFY wersji bookworm względem polityki
wspieranych wersji Tor). Rozbieżność §12 pkt 1.

`torrc` (różnica względem 03: zamiast `SocksPort 0.0.0.0:9050` dwa porty przypięte do adresów sieci
klienckich, więc Tor nie nasłuchuje na `tor_egress`; port portfela tylko `.onion`):

```
SocksPort 172.30.33.10:9050 OnionTrafficOnly         # tor_wallet: wallet-rpc -> primary .onion only (VERIFY flag)
SocksPort 172.30.36.10:9050                          # tor_worker: probe + witness (.onion and, via exits, tls nodes)
SocksPolicy accept 172.30.33.0/24
SocksPolicy accept 172.30.36.0/24
SocksPolicy reject *
ClientOnly 1
ExitRelay 0
ControlPort 0
DataDirectory /var/lib/tor
Log notice stdout
```

Izolacja obwodów per zadanie świadka (losowa nazwa użytkownika SOCKS, `IsolateSOCKSAuth`, domyślny dla
`SocksPort`, VERIFY) działa po stronie klienta aplikacji (03 §3.3) i nie wymaga konfiguracji
infrastruktury. Healthcheck: tylko otwarty port, bez zapytań do stron trzecich. O bootstrapie i dostępności
węzłów informuje sonda `payments.node_probe` (03 §5). Zgoda na Tor na serwerze i w regulaminie hostingu to
03 D-10.

### 2.4 Weryfikacja transakcji (świadek) jako kontrola kompensująca

Infrastruktura implementuje wymagania 03 §4 bez własnej logiki: `worker-payments` ma trasę do świadków
wyłącznie przez Tor (`tor_worker`), plik węzłów tylko do odczytu, sekrety świadków jako Docker secrets i
nie ma trasy do portfela. 03 zastępuje moją rewizję 1 tej sekcji (cross-check z ogólnego `worker` przez
jego egress). Szczegóły: 03 §4, V-1 (czy świadek-demon wystarcza), D-13 (żadnej dostawy na dowodzie
jednego węzła).

Etap 2 (03 §4.9, „świadek-portfel”): drugi kontener `monero-wallet-rpc-witness` z tego samego obrazu,
z osobnym wolumenem, w sieciach `tor_wallet` i nowej `wallet_witness` (internal; członkowie: witness i
`worker-payments`). Wymaga drugiej kopii klucza view na serwerze i drugiego hasła RPC. To szkic na
później, nie część MVP.

### 2.5 Plik węzłów i przełączanie

- Plik `infra/payments/monero-nodes.json` (schemat 03 §6.2) edytuje wyłącznie właściciel na serwerze. Jest
  gitignored, a w repo jest `monero-nodes.example.json` dla stagenet z placeholderami `.onion`. Montowany
  jako Compose `configs` tylko do odczytu w `monero-wallet-rpc` i `worker-payments`.
- Walidacja tymi samymi regułami w dwóch miejscach: `nodes.load()` w aplikacji (03 §6.3) i entrypoint
  portfela (§1.4). Test zgodności obu walidatorów na jednym zestawie przypadków: 03 §8.1.
- **Failover ręczny (03 D-16):** zmiana `active` w pliku + `compose_payments.sh restart monero-wallet-rpc
  worker-payments`. Sonda wykrywa zmianę `config_hash` i zapisuje audyt.
- **Węzeł główny `tls` bez Tora** (gdy Tor zawodzi, 03 R-14): overlay awaryjny
  `docker-compose.payments.node-tls.yml` dodaje wallet-rpc do `node_egress`. Jest uruchamiany wyłącznie
  przez `compose_payments.sh --node-tls` z decyzją właściciela, bo ujawnia IP serwera węzłowi:

```yaml
# docker-compose.payments.node-tls.yml — DRAFT, emergency only (primary node over TLS without Tor)
services:
  monero-wallet-rpc:
    networks:
      node_egress: {}
networks:
  node_egress:
    internal: false
    driver_opts: { com.docker.network.bridge.name: br-xmr-nodeegr, com.docker.network.bridge.enable_icc: "false" }
    ipam: { config: [ { subnet: 172.30.37.0/24 } ] }
```

### 2.6 Własny `monerod` później: profil `own-node` (03 §6.5)

Przygotowane już teraz: target `daemon` z tej samej zweryfikowanej binarki (§1.4), usługa `monerod` z
`profiles: [own-node]` (§1.3), wallet-rpc stale dołączony do pustej sieci `monero` (internal), zarezerwowane
podsieci 172.30.34/35.0/24 i transport `docker` w pliku węzłów. Przejście:
1. decyzja właściciela (dysk ~100 GB dla pruned mainnet, MD R-7; mały VPS raczej nie wystarczy, §4.2);
2. `compose_payments.sh --profile own-node up -d monerod` → synchronizacja (dni na mainnecie);
3. w pliku węzłów `{"id":"own","role":"primary","operator":"self","transport":"docker","url":"http://monerod:18081"}`
   jako aktywny, dotychczasowe węzły główne przeniesione do świadków;
4. `compose_payments.sh restart monero-wallet-rpc worker-payments`.

Bez zmian kodu, obrazów i sieci. Portfel nadal działa z `--untrusted-daemon` (03 §3.2), a świadek domyślnie
zostaje (03 §4.7). Uwaga: `worker-payments` nie jest w sieci `monero`, więc nie sonduje własnego węzła
bezpośrednio. Jeśli sonda ma objąć `operator: self`, `worker-payments` dostaje sieć `monero` w tym samym
kroku (jedna linia w overlayu). Rozbieżność §12 pkt 6.

### 2.7 Sieci bazowe po `1727b13`

`internal` ma `internal: true`, a ruch wychodzący idzie przez `egress` (`docker-compose.yml:135-141`).
Moja rekomendacja z rewizji 1 (podział sieci zamiast przełączania flagi) jest więc wykonana. Uwagi na
przyszłość, poza płatnościami: (1) `egress` jest płaską siecią dla `web`, `shop`, `worker` i
`worker-telegram` (także `bot` z overlayu), więc skompromitowany `shop` dosięga `web:5000` i pozostałych
członków. v2 rozdziela to sieciami `app-hub-public`, `admin-hub` i `data-hub-shop`
(`infra/compose.yml:741-768`). (2) `egress` i `internal` nie mają stałych podsieci ani nazw mostów, więc
nie da się ich dopasować regułami nftables. Żaden kontener płatności poza `bot` nie jest w `egress`.

---

## 3. Sekrety, konfiguracja i zmienne

### 3.1 Pliki

| Plik | W git? | Zawartość | Tworzy |
|---|---|---|---|
| `infra/secrets/xmr_wallet_rpc_password` | nie (`.gitignore:13`) | digest auth `moneropay` → wallet-rpc, `openssl rand -hex 32`, bez `\n` | właściciel |
| `infra/secrets/xmr_wallet_password` | nie | hasło pliku `.keys` portfela view-only | właściciel |
| `infra/secrets/monero_node_<id>` | nie | dane logowania węzła (`user:pass`) albo klucz API (03 §6.4) | właściciel |
| `infra/payments/monero-nodes.json` | **nie: wymaga nowego wpisu w `.gitignore`** (dziś nieobjęty) | lista węzłów (03 §6.2), bez sekretów | właściciel |
| `infra/payments/monero-nodes.example.json` | tak | przykład stagenet | implementacja |
| `.env.payments` | nie (wzorzec `.env.*`, `.gitignore:3`) | nie-sekretne: `MONERO_NETWORK`, `MONERO_WALLET_FILE`, `MONERO_RESTORE_HEIGHT` (informacyjnie), `XMR_IMAGE_TAG`, `XMR_WALLET_VOLUME`, `MONEROPAY_VOLUME`, `MONEROD_VOLUME`, `PAYMENTS_ENABLED`, `MONERO_NODE_TIMEOUT_SEC`, `MONERO_NODE_MAX_BYTES` | właściciel |
| `.env.payments.example` | tak: **wymaga `!.env.payments.example` w `.gitignore`**, bo `.env.*` (`.gitignore:3`) go ignoruje, a wyjątek jest tylko dla `.env.example` (`.gitignore:4`) | klucze z wartościami stagenet | implementacja |
| `.env` (istniejący) | nie | nowe: `BOT_FLASK_SECRET_KEY`, `WORKER_PAYMENTS_FLASK_SECRET_KEY` (losowe, różne od panelowego) | właściciel |

Proponowany fragment `.gitignore` (nie wprowadzony):
```
!.env.payments.example
infra/payments/monero-nodes.json
```

Generowanie (właściciel, nigdy agent; nic nie jest wypisywane):
```bash
install -d -m 0700 infra/secrets && umask 077
openssl rand -hex 32 | tr -d '\n' > infra/secrets/xmr_wallet_rpc_password
openssl rand -hex 32 | tr -d '\n' > infra/secrets/xmr_wallet_password
# Compose (non-Swarm) bind-mounts the file as-is (infra/compose.yml:685): the container uid must read it.
sudo chown 10002:10003 infra/secrets/xmr_wallet_rpc_password && sudo chmod 0440 infra/secrets/xmr_wallet_rpc_password
sudo chown 10002:10002 infra/secrets/xmr_wallet_password     && sudo chmod 0400 infra/secrets/xmr_wallet_password
# node secrets: readable by 10001 (worker-payments) and, for a primary with login, 10002 (wallet)
```

### 3.2 Kto co dostaje

| Usługa | Zmienne | Sekrety / configs | Czego **nie** dostaje |
|---|---|---|---|
| `monero-wallet-rpc` | `MONERO_NETWORK`, `MONERO_NODES_FILE`, `MONERO_SECRETS_DIR`, `MONERO_WALLET_FILE`, `WALLET_RPC_BIND_IP`, `WALLET_TOR_PROXY` | `xmr_wallet_rpc_password`, `xmr_wallet_password`, `monero_node_<aktywny primary>` (gdy ma login); `monero_nodes` | nic z `.env` |
| `moneropay` | URL/użytkownik RPC, ścieżka SQLite, bind (nazwy VERIFY) | `xmr_wallet_rpc_password` | `.env`, Postgres (D-9), węzły |
| `tor` | — | — | wszystko |
| `worker-payments` | `POSTGRES_*`, `REDIS_*`, `APP_ENCRYPTION_KEY`, `FLASK_SECRET_KEY` (własny), `PAYMENTS_ENABLED`, `MONERO_NETWORK`, `MONEROPAY_URL`, `MONERO_NODES_FILE`, `MONERO_SECRETS_DIR`, `MONERO_TOR_SOCKS`, `MONERO_NODE_TIMEOUT_SEC`, `MONERO_NODE_MAX_BYTES` | `monero_node_<id>` każdego węzła z `secret`; `monero_nodes` | 5SIM, SMTP, `TELEGRAM_API_*`, `PANEL_PASSWORD`, `sessions/`, `hub_backups`, sekrety portfela |
| `bot` | `HUB_ROLE=bot`, `POSTGRES_*`, `REDIS_*`, `APP_ENCRYPTION_KEY`, `FLASK_SECRET_KEY` (własny), `PUBLIC_BASE_URL`, `PAYMENTS_ENABLED`, `MONERO_NETWORK` | — | `MONEROPAY_URL` (02), węzły, 5SIM, SMTP, `TELEGRAM_API_*`, wolumeny |
| `worker`, `web`, `scheduler` | jak dziś + `PAYMENTS_ENABLED` (+ `MONERO_NETWORK` dla `web`/`worker`) | — | trasy do MoneroPay i węzłów |

Lista minimalnych zmiennych `worker-payments` i `bot` wymaga potwierdzenia przez backend (01, 02): np.
czy `notify.emit` w `worker-payments` tylko tworzy joby (bez SMTP, bo nie ma egressu).

Hasło RPC w MoneroPay (wybór w fazie 3): (1) MoneroPay czyta je z pliku → tylko Docker secret; (2) obraz
ma powłokę → wrapper eksportuje zmienną z `/run/secrets/…` i robi `exec moneropay` (hasło w środowisku
procesu, nie w `docker inspect`); (3) obraz bez powłoki → `env_file: .env.moneropay` (gitignored, 0600),
druga kopia hasła widoczna w `docker inspect`, synchronizowana przy rotacji (jak dziś hasło Postgresa,
komentarz przy `db` w `infra/compose.yml`).

Logi: wallet-rpc ma `log-level=0` i zapis do tmpfs. Entrypoint loguje tylko `id` węzła (03 §3.2), nigdy
URL, login, klucz ani adres. MoneroPay loguje adresy subaddressów (VERIFY poziomu), więc logi kontenerów
płatności przechodzą przez `aie docker logs` (redakcja) i nie trafiają do zgłoszeń w surowej postaci (MD §14).

---

## 4. Hardening, limity i healthchecki

### 4.1 Hardening

| Kontrola | wallet-rpc | moneropay | tor | worker-payments | bot |
|---|---|---|---|---|---|
| non-root | 10002 | 10003 (VERIFY, §1.5 pkt 4) | 10004 | 10001 (`Dockerfile:26`) | 10001 |
| `cap_drop: [ALL]`, `no-new-privileges` | tak | tak | tak | tak | tak |
| `read_only` + tmpfs `/tmp` | tak; zapis `/wallet` | tak; zapis `/data` | tak; `/var/lib/tor` | tak (VERIFY) | tak (VERIFY) |
| porty hosta | brak | brak (dev 127.0.0.1) | brak (dev 127.0.0.1) | brak | brak |
| bezpośredni egress | **nie** (tylko SOCKS onion) | nie | tak (jedyny) | **nie** | tak (`egress`, Telegram) |
| logi z rotacją | json-file 10m×3 (v2: journald) | jw. | jw. | jw. | jw. |
| docker.sock, privileged, host net/pid/ipc | nigdy | nigdy | nigdy | nigdy | nigdy |

Standard: `ai-engineering/canonical/standards/docker-infrastructure.md` §2 pkt 1-10.

### 4.2 Limity (wartości startowe, do zmierzenia na stagenet: `docker stats` / `aie docker report`)

| Usługa | Laptop dev 16 GB (Ryzen 5 5600H) | Mały VPS (2 vCPU, 4 GB) | Uwagi |
|---|---|---|---|
| `monero-wallet-rpc` | 2.0 CPU / 1536m / pids 128 | 1.0 / 768m (rez. 256m) / 128 | szczyt przy pierwszym skanie od restore height. Przy OOM podnosić, nie zdejmować limitu |
| `moneropay` | 0.5 / 256m / 64 | 0.25 / 128m / 64 | Go + SQLite |
| `tor` | 0.5 / 256m / 64 | 0.25 / 128m / 64 | |
| `worker-payments` | lokalnie (§5) | 0.5 / 384m / 128 | `witness_check` timeout 180 s (03 §4.8) |
| `bot` | lokalnie (§5) | 0.25 / 256m / 128 | jak `scheduler` v2 (`infra/compose.yml:295-300`) |
| `monerod` (profil) | — | min. 2 vCPU / 3 GB + ~100 GB SSD | poza MVP |
| **Suma overlayu** | ~2.0 GB w Dockerze | ~1.7 GB limitów | VPS 4 GB z całym stosem v2 jest blisko granicy (Q-6) |

Wartości dev wchodzą przez `docker-compose.payments.dev.yml`. Dysk: `wallet_data` to dziesiątki MB,
`moneropay_data` i `tor_data` po kilka MB.

### 4.3 Healthchecki i sygnały

| Usługa | Healthcheck | Znaczenie „unhealthy” |
|---|---|---|
| `monero-wallet-rpc` | marker bramki view-only + `get_height > 0` przez digest auth | brak startu, nieudana bramka (spend key lub zła sieć), RPC nie odpowiada |
| `moneropay` | `GET /health` (VERIFY `wget`; bez klienta HTTP: `disable: true` + job zdrowia dostawcy) | portfel lub baza MoneroPay niedostępne |
| `tor` | otwarty port SOCKS | proces nie działa (o obwodach informuje sonda 03 §5) |
| `worker-payments` | `disable: true` (brak listenera, jak `worker`) | sygnał: brak świeżych `monero_node_observations` > 3 min → alert (do 03 §5.5) |
| `bot` | heartbeat `/tmp/heartbeat` < 120 s | pętla pollingu stoi |

Alarm „portfel nie jest view-only” (MD §16): entrypoint kończy się kodem 70, `/health` MoneroPay zgłasza
niedostępny portfel, job zdrowia dostawcy w `worker-payments` generuje alert. Rozróżnienie „nie
view-only” od „nie działa” widać w logu i stanie kontenera (v2: `infra-status`), nie w panelu (aplikacja
nie ma dostępu do portfela). Przy `restart: unless-stopped` nieudana bramka powoduje restart-loop.
Proponuję `restart: on-failure:5` dla wallet-rpc (Q-9).

---

## 5. Środowisko deweloperskie: stagenet w trybie hybrydowym

### 5.1 Co gdzie działa

| Komponent | Gdzie | Jak |
|---|---|---|
| `db`, `redis` | Docker | `docker-compose.dev.yml` (`db`/`redis` w `egress` dla portów, `docker-compose.dev.yml:6,11`) |
| `tor`, `monero-wallet-rpc`, `moneropay` | Docker | overlay płatności + overlay dev |
| węzły stagenet | sieć Tor | plik węzłów z ≥ 1 primary i ≥ 2 świadkami `.onion` stagenet różnych operatorów (03 §8.4); wybiera i zgadza się na ruch właściciel (03 pytanie 4) |
| `web`, `worker`, `scheduler` | `.venv` | `bash scripts/run_local.sh` (`scripts/run_local.sh:244-262`) |
| `worker-payments` | `.venv` | nowy tryb `run_local.sh payments` |
| `bot` | `.venv` | nowy tryb `run_local.sh bot`; **osobny bot testowy**, nigdy produkcyjny |

Lokalne procesy nie mają izolacji sieciowej: lokalny `worker-payments` mógłby wyjść bezpośrednio, gdyby
klient pominął proxy. Wymuszenie „tylko Tor” istnieje w dev wyłącznie w kodzie (`trust_env=False`,
jawne `proxies`, testy 03 §8.3). Sieci wymuszają je dopiero w Dockerze.

### 5.2 `docker-compose.payments.dev.yml` (szkic)

Z sieci wyłącznie `internal` nie da się opublikować portu (`infra/compose.yml:819`), więc w dev MoneroPay
i `tor` dostają osobną sieć nie-internal. Nie dołączamy ich do bazowej `egress`, bo widziałyby tam `web`,
`shop` i workery.

```yaml
# docker-compose.payments.dev.yml — DRAFT, local development only (stagenet). Never on a server.
services:
  moneropay:
    ports: ["127.0.0.1:5005:5000"]                # local worker-payments: MONEROPAY_URL=http://127.0.0.1:5005
    networks: { payments-devpub: {} }
  tor:
    ports: ["127.0.0.1:19050:9050"]               # local worker-payments: MONERO_TOR_SOCKS=socks5h://127.0.0.1:19050
    networks: { payments-devpub: { ipv4_address: 172.30.38.10 } }
    volumes:
      - ./infra/payments/tor/torrc.dev:/etc/tor/torrc:ro   # + SocksPort 172.30.38.10:9050, SocksPolicy accept 172.30.38.0/24
  monero-wallet-rpc:
    deploy: { resources: { limits: { cpus: "2.0", memory: 1536m, pids: 128 } } }
networks:
  payments-devpub:
    internal: false                               # only to publish the two loopback ports above
    driver_opts: { com.docker.network.bridge.name: br-xmr-devpub }
    ipam: { config: [ { subnet: 172.30.38.0/24 } ] }
```

Port 19050, a nie 9050, żeby nie kolidować z ewentualnym Torem hosta. VERIFY: adres źródłowy połączeń
przez opublikowany port (bramka mostu przy `userland-proxy` albo inny), który musi przejść `SocksPolicy`.

Uruchomienie:
```bash
bash scripts/compose_payments.sh --dev up -d db redis tor monero-wallet-rpc moneropay
export MONEROPAY_URL=http://127.0.0.1:5005 MONERO_TOR_SOCKS=socks5h://127.0.0.1:19050 \
       MONERO_NODES_FILE="$PWD/infra/payments/monero-nodes.json" MONERO_SECRETS_DIR="$PWD/infra/secrets" \
       MONERO_NETWORK=stagenet PAYMENTS_ENABLED=true
bash scripts/run_local.sh            # web + worker + scheduler
bash scripts/run_local.sh payments   # second terminal: worker-payments (queue payments)
bash scripts/run_local.sh bot        # third terminal (after phase 6B)
```

Szkic zmiany `scripts/run_local.sh` (nie wprowadzona), symetryczny do trybu `shop` (`scripts/run_local.sh:249-251`):
```bash
if [ "${1:-all}" = "payments" ]; then
  exec "$PY" -m flask jobs worker --queue payments
fi
if [ "${1:-all}" = "bot" ]; then
  HUB_ROLE=bot exec "$PY" -m flask bot run          # HYPOTHESIS: CLI name from 02 / phase 6B
fi
```

### 5.3 Portfel view-only na stagenet (polecenia dla właściciela lub dewelopera)

Klucz view i seed nie trafiają do argv ani historii: CLI pyta o nie interaktywnie.

1. **Portfel pełny sprzedawcy (stagenet, poza serwerem):**
   ```bash
   monero-wallet-cli --stagenet --generate-new-wallet ~/xmr-stagenet/merchant-full \
     --daemon-address <węzeł-stagenet>:38081 --untrusted-daemon
   # w CLI: `address` (zaczyna się od 5), `viewkey` (prywatny klucz view - nie zapisywać w pliku),
   #        `bc_height` -> MONERO_RESTORE_HEIGHT; seed offline (stagenet: wartość testowa)
   ```
   Bez Tora po stronie dewelopera ten krok ujawnia IP laptopa węzłowi stagenet. Można to obejść:
   `--offline` przy tworzeniu i wysokość odczytaną później (VERIFY), albo `torsocks`.
2. **Portfel kupującego do E2E:** `monero-wallet-cli --stagenet --generate-new-wallet ~/xmr-stagenet/buyer …`.
3. **Portfel view-only w wolumenie, offline, tym samym zweryfikowanym obrazem:**
   ```bash
   docker volume create 5sim-api_xmr_wallet_stagenet
   docker run --rm -it --network none --read-only --tmpfs /tmp --user 10002:10002 \
     -v 5sim-api_xmr_wallet_stagenet:/wallet \
     -v "$PWD/infra/secrets/xmr_wallet_password:/run/secrets/xmr_wallet_password:ro" \
     --entrypoint monero-wallet-cli xmr-wallet-rpc:<tag> \
     --stagenet --offline --generate-from-view-key /wallet/merchant \
     --restore-height <MONERO_RESTORE_HEIGHT> --password-file /run/secrets/xmr_wallet_password
   # CLI pyta o adres główny i prywatny klucz view - wklej, nie przekazuj argumentem; potem `exit`.
   # VERIFY: --offline + --generate-from-view-key + --password-file na przypiętej wersji.
   ```
4. `compose_payments.sh --dev up -d tor monero-wallet-rpc`. W logu ma się pojawić
   `view-only wallet ready on stagenet via node <id> (tor)`, a stan kontenera przejść na `healthy`.
5. Test negatywny bramki (stagenet, raz): pełny portfel w osobnym wolumenie testowym → wyjście 70 „SPEND
   KEY PRESENT”. Wolumen usuwa potem właściciel.

Monety stagenet: publiczny **faucet stagenet** na adres `buyer`. Wybiera i obsługuje go właściciel, agent
nic nie pobiera. Alternatywa bez stron trzecich to kopanie na własnym węźle stagenet (profil `own-node`).
Nigdy mainnet do testów.

---

## 6. Backup i odtworzenie

### 6.1 Inwentarz stanu

| Element | Gdzie | Odtwarzalny bez backupu? | Backup |
|---|---|---|---|
| Seed **pełnego** portfela sprzedawcy | offline u właściciela | korzeń wszystkiego | **nigdy** na serwerze (`MD:618-619`) |
| Adres główny + klucz view + restore height | offline u właściciela; restore height także w `.env.payments` | z seeda | z seedem |
| `wallet_data`: `merchant.keys` | wolumen | tak (adres + klucz view) | przy utworzeniu i zmianie hasła |
| `wallet_data`: cache `merchant` | wolumen | tak, ponowny skan od restore height (czas, przez Tor wolniej) | codziennie po `store` |
| `moneropay_data`: SQLite | wolumen | **nie w pełni** (mapowanie adres↔faktura) | co godzinę, kopia online |
| `tor_data` | wolumen | tak | nie (odtwarzalny) |
| `monerod_data` (profil) | wolumen | tak (synchronizacja) | nie |
| `infra/secrets/xmr_*`, `monero_node_*` | host | nie (`.keys` bez hasła jest bezużyteczny) | `infra/backup` `BACKUP_PATHS` obejmuje `infra/secrets` (`infra/backup/backup.env.example:46`) |
| `infra/payments/monero-nodes.json` | host | odtwarzalny ręcznie | **dopisać** do `BACKUP_PATHS` |
| Baza aplikacji (faktury, ledger, `payment_witness_checks`) | Postgres | — | `scripts/backup.sh`. **To źródło prawdy** (MD §3.2) |

### 6.2 `scripts/backup_payments.sh` obok `scripts/backup.sh`

`scripts/backup.sh` robi tylko `pg_dump` przez `docker exec` dla `TARGET=hub|waf` (`scripts/backup.sh:209-229`).
Proponuję osobny skrypt (inny mechanizm) z tymi samymi konwencjami: `backups/`, `umask 077`, `.partial` →
`mv`, `KEEP`, oraz `--dry-run`:

```bash
#!/usr/bin/env bash
# DRAFT scripts/backup_payments.sh — MoneroPay SQLite (online backup API) + wallet files, no downtime.
#   bash scripts/backup_payments.sh [--dry-run]        # KEEP=14 default, like scripts/backup.sh
# Output: backups/payments_<UTC>.tar (0600). Never prints keys, passwords or addresses.
set -Eeuo pipefail
cd "$(dirname "$0")/.."
DRY=0; [[ ${1:-} == --dry-run ]] && DRY=1
KEEP="${KEEP:-14}"; [[ $KEEP =~ ^[1-9][0-9]*$ ]] || { echo "KEEP must be a positive integer" >&2; exit 2; }
: "${XMR_WALLET_VOLUME:?}" "${MONEROPAY_VOLUME:?}" "${WALLET_IMAGE:?xmr-wallet-rpc:<tag>}"
HUB_IMAGE="${HUB_IMAGE:-operations-hub:latest}"
WALLET_CT="${WALLET_CT:-$(bash scripts/compose_payments.sh ps -q monero-wallet-rpc)}"
out="backups/payments_$(date -u +%Y%m%d_%H%M%S).tar"
run() { if ((DRY)); then printf 'dry-run:'; printf ' %q' "$@"; echo; else "$@"; fi; }
mkdir -p backups && chmod 700 backups; umask 077
tmp=$(mktemp -d); trap 'rm -rf -- "$tmp"' EXIT; chmod 0777 "$tmp"
# 1) SQLite: consistent while MoneroPay runs. VERIFY db path and uid in phase 3.
run docker run --rm --network none --read-only --user 10003:10003 \
  -v "${MONEROPAY_VOLUME}:/data" -v "$tmp:/out" --entrypoint python "$HUB_IMAGE" -c \
  'import sqlite3; s=sqlite3.connect("/data/moneropay.db"); d=sqlite3.connect("/out/moneropay.db"); s.backup(d); assert d.execute("PRAGMA integrity_check").fetchone()[0]=="ok"'
# 2) Wallet: flush cache, copy read-only.
run docker exec "$WALLET_CT" /usr/local/bin/wallet-store
run docker run --rm --network none --read-only --user 10002:10002 \
  -v "${XMR_WALLET_VOLUME}:/wallet:ro" -v "$tmp:/out" --entrypoint sh "$WALLET_IMAGE" -c \
  'mkdir /out/wallet && cp -p /wallet/merchant.keys /wallet/merchant /out/wallet/'
((DRY)) && exit 0
(cd "$tmp" && find . -type f ! -name MANIFEST.sha256 -print0 | sort -z | xargs -0 sha256sum > MANIFEST.sha256)
tar -C "$tmp" -cf "$out.partial" . && mv "$out.partial" "$out"
echo "Backup written: $out ($(du -h "$out" | cut -f1))"
ls -1t backups/payments_*.tar 2>/dev/null | tail -n +"$((KEEP + 1))" | while read -r old; do rm -f -- "$old"; echo "Removed old backup: $old"; done
echo "Copy backups off this server (encrypted view-only wallet + payment records)."
```

Kopia cache portfela tuż po `store` może trafić na zapis w trakcie. To akceptowalne, bo cache jest
odtwarzalny skanem, a `.keys` jest statyczny. Offsite: v1 ręcznie jak `hub_*.dump`
(`scripts/backup.sh:230`); v2 jako krok przed `restic backup` w `infra/backup/backup.sh`, żeby
`payments.tar` i `hub.dump` trafiały do jednego snapshotu (spójność, szyfrowanie po stronie klienta), co
godzinę z timera. RPO SQLite ≤ 1 h. Faktury z okresu po kopii nie dadzą się śledzić przez MoneroPay, więc
trafiają do `manual_review` z weryfikacją w CLI portfela (`show_transfers`). RTO to minuty plus ponowny skan.

### 6.3 Test odtworzenia (`scripts/restore_test_payments.sh`, szkic; nigdy na żywych wolumenach)

Kontener jednorazowy `--network none` na kopii: `sha256sum -c MANIFEST.sha256`; SQLite
`PRAGMA integrity_check` = `ok` + liczby wierszy (bez treści); `monero-wallet-cli --offline … --command
address` z porównaniem **tylko prefiksu** (VERIFY `--command`); bramka view-only na kopii (wallet-rpc
offline + `query_key` → odmowa). Wzorzec: `scripts/restore_test.sh:299-307` (tryb throwaway).

### 6.4 Runbook odtworzenia (właściciel; nadpisanie danych wymaga jego zgody)

1. `PAYMENTS_ENABLED=false` (§7.3 poziom 1).
2. `compose_payments.sh stop moneropay monero-wallet-rpc`.
3. Odtworzenie do **nowych** wolumenów (`…_r<data>`) i przełączenie `XMR_WALLET_VOLUME` / `MONEROPAY_VOLUME`.
   Stare wolumeny zostają do decyzji właściciela.
4. Start wallet-rpc i synchronizacja przez Tor.
5. **Licznik subaddressów:** portfel odtworzony ze starszej kopii albo z samych kluczy mógłby ponownie wydać
   indeks przypisany już innej fakturze. Procedura: dla adresu najnowszej faktury z bazy aplikacji
   `get_address_index` → *n*; jeśli portfel zna mniej niż *n*+1 subaddressów, przesunąć licznik
   (`create_address` z `count`, VERIFY) i/lub ustawić lookahead (`--subaddress-lookahead`, VERIFY).
6. Start MoneroPay → `/health` → `GET /receive/:address` dla otwartych faktur; braki → `manual_review`.
7. `PAYMENTS_ENABLED=true`, obserwacja 1 h.

---

## 7. Rollout (stagenet → mainnet) i rollback

### 7.1 Bramki etapów

| Etap | Gdzie | Wejście | Wyjście (dowód) |
|---|---|---|---|
| A | laptop dev, stagenet | fazy 1-2; D-10 (Tor) i zgoda na ruch stagenet (03 pytanie 4) | faza 3: faktura stagenet tworzy subaddress; bramka view-only pozytywna i negatywna; sonda widzi ≥ 3 węzły przez Tor |
| B | laptop dev, stagenet | A | E2E MD §15 + 03 §8.4 (świadek `agree`; świadek wyłączony → `witness_pending`; ręczne przełączenie węzła) |
| C | serwer, **stagenet** | B + przegląd `docker-security-engineer` i `network-architect` + reguły nftables §2.2 | soak ≥ 7 dni; `backup_payments.sh` + test odtworzenia zielone; alerty MD §16 i 03 §5.5 wyzwolone testowo; przegląd gotowości (`operational-readiness`); V-1…V-6 zamknięte |
| D | serwer, **mainnet pilotaż** | C + zgoda właściciela + **nowy** portfel view-only mainnet z portfela offline/hardware + nowe wolumeny `…_mainnet` + plik węzłów mainnet | jeden tani produkt, niskie `payments.max_open_invoices`, bot widoczny tylko dla konta testowego; 10+ płatności bez rozbieżności |
| E | mainnet | D + decyzja właściciela | otwarcie katalogu |

Mainnet nigdy nie używa wolumenów, haseł ani pliku węzłów ze stagenetu. Bramki sieci (prefiks adresu,
pole `network` pliku) to druga linia obrony.

### 7.2 Runbook wdrożenia na serwer (właściciel wykonuje, agent przygotowuje)

1. `bash scripts/backup.sh` → zanotować **nazwę pliku**, nie treść.
2. `compose_payments.sh config --quiet` → 0; `aie compose audit docker-compose.payments.yml`.
3. Build `xmr-wallet-rpc` i `xmr-tor` z tagiem = git SHA (`XMR_IMAGE_TAG`), pobranie MoneroPay po
   digeście. Poprzedni tag aplikacji zostaje do rollbacku.
4. `compose_payments.sh up -d tor` → `healthy`.
5. `compose_payments.sh up -d monero-wallet-rpc` → `healthy` (log: `ready on <sieć> via node <id>`).
6. `compose_payments.sh up -d moneropay` → `healthy`.
7. Migracja aplikacji (`0014`, MD §5) jednorazową usługą `migrate` (`docker-compose.yml:23-26`).
8. `compose_payments.sh up -d worker-payments worker web scheduler` (nowe zmienne; `worker-payments` z
   sieciami płatności) → `aie diag services`; `/healthz`, `/readyz`; panel: MoneroPay zdrowy, tabela
   węzłów z wysokościami (03 §5.5).
9. `compose_payments.sh up -d bot` → `healthy`; `/start` z konta testowego.
10. Smoke: faktura testowa, adres z właściwym prefiksem, wpłata (stagenet, a w etapie D minimalna kwota)
    wykryta, `agree` świadka, `confirmed`, link `/d/` dostarczony przez bota.
11. Obserwacja 1 h: brak nieuzasadnionych `manual_review`, `witness_pending`, `intake_paused`; brak
    restartów (`aie docker health`).

Kryteria rollbacku (którekolwiek): dostawca niezdrowy > 15 min; zamówienie `paid` niedostarczone > 10 min;
nieudana bramka view-only lub sieci; `witness_conflict` lub `forked`; restart-loop dowolnej usługi
płatności; brak świeżych obserwacji węzłów > 10 min.

### 7.3 Rollback (od najłagodniejszego)

| Poziom | Działanie | Polecenie | Skutek |
|---|---|---|---|
| 1 | Bez nowych faktur | `PAYMENTS_ENABLED=false` w `.env.payments`, `compose_payments.sh up -d worker-payments worker web scheduler bot` | bot i checkout odmawiają; **`worker-payments` dalej obserwuje otwarte faktury i okno spóźnień** (wymaganie dla backendu: flaga blokuje tylko tworzenie). Odpowiada pauzie 03 §5.4 |
| 2 | Bez bota | `compose_payments.sh stop bot` | brak interakcji w Telegramie; płatności w toku obsługiwane |
| 3 | Poprzedni obraz aplikacji | poprzedni tag + `compose_payments.sh up -d worker-payments worker web bot` | schemat `0014` zostaje (addytywny; downgrade odmawia przy danych, MD §5) |
| 4 | Zdjęcie overlayu | dopiero gdy brak otwartych faktur i minął `payments.late_watch_days`, albo właściciel akceptuje `manual_review` dla reszty: `compose_payments.sh stop bot worker-payments moneropay monero-wallet-rpc tor`, `compose_payments.sh rm -f bot worker-payments moneropay monero-wallet-rpc tor`, potem `docker compose -f docker-compose.yml up -d worker web scheduler` | wolumeny **zostają** (bez `-v`, bez `--remove-orphans`, bez prune). Joby na kolejce `payments` czekają w Redis/DB do decyzji |

---

## 8. CI (`.github/workflows/ci.yml`)

Stan: `permissions: contents: read` (`ci.yml:9-10`); zadania `test`, `ai-engineering` (`aie check`,
`aie test all`, `aie config audit --fail-on high`, `ci.yml:46-63`), `secrets` (gitleaks, `ci.yml:65-73`),
`panels`, `infra-config` (`ci.yml:121-136`, `infra/deploy/ci-compose-config.sh`). Nowe zadania przypinają
akcje pełnym SHA (`ci.yml:75-77`). `release.yml` wywołuje `ci.yml` (`ci.yml:6-7`), więc nowe bramki
blokują też release.

1. **Compose config z atrapami.** Rozszerzyć `infra/deploy/ci-compose-config.sh` (kopia robocza z atrapami,
   `:14-33`) o atrapy `.env.payments`, `infra/payments/monero-nodes.json` (z przykładu) i zmiennych bota
   oraz `worker-payments`, a potem `check` dla: bazy + `payments.yml`; `+ node-tls.yml`; bazy + `dev.yml` +
   `payments.yml` + `payments.dev.yml`; `--profile own-node`; `infra/compose.yml + infra/compose.payments.yml`.
   `check` tworzy atrapy plików z `secrets:` (`:41-55`), więc trzeba dopisać to samo dla `configs:`.
2. **Asercje polityki na rozwiązanym modelu** (`scripts/check_payments_compose.py`, czyta
   `docker compose … config --format json`) kończą się błędem, gdy:
   - `web`, `shop`, `scheduler`, `worker`, `worker-telegram` lub `bot` są w `payments`, `wallet`, `tor_*`, `monero*`;
   - `worker-payments` jest w `egress` (albo w jakiejkolwiek sieci nie-internal);
   - `payments`, `wallet`, `tor_wallet`, `tor_worker`, `monero` nie mają `internal: true`;
   - członkowie sieci nie-internal są spoza allow-listy: `tor_egress` = {`tor`}, `monero_p2p` = {`monerod`},
     `node_egress` = {`monero-wallet-rpc`} (tylko z `node-tls.yml`), `payments-devpub` (tylko z `dev.yml`);
   - usługa płatności ma `ports` poza `dev.yml`, albo `dev.yml` publikuje na adresie innym niż `127.0.0.1`;
   - obraz zewnętrzny jest bez `@sha256:<64 hex>` albo z digestem z samych zer;
   - brakuje `cap_drop: [ALL]`, `no-new-privileges`, `read_only`, limitów `memory`/`cpus`/`pids`,
     healthchecka (albo `disable: true` z komentarzem);
   - `bot` lub `worker-payments` mają `env_file`, albo w `environment` jest klucz spoza allow-listy (§3.2);
   - `monerod` nie ma profilu `own-node`; występuje `privileged`, `network_mode: host` albo `docker.sock`.
3. **Statyczne audyty:** `aie compose audit docker-compose.payments.yml --fail-on high`,
   `aie dockerfile audit infra/payments/wallet/Dockerfile infra/payments/tor/Dockerfile --fail-on high`.
   Na stałe: dopisać pliki do `COMPOSE` / `DOCKERFILES` w `ai-engineering/aie/tools/config_audit.py:15-16`,
   żeby obejmowało je istniejące `aie config audit` (`ci.yml:62-63`). To zmiana poza moim zakresem plików.
4. **Skrypty:** `bash -n` + `shellcheck -x` dla `infra/payments/wallet/*.sh`, `scripts/compose_payments.sh`,
   `scripts/backup_payments.sh`, `scripts/restore_test_payments.sh` (wzorzec `ci.yml:133-136`), oraz
   przypadki testowe entrypointu (zły transport, dwa aktywne primary, `tls` bez odcisku, zła sieć). Te
   same przypadki co dla `nodes.load()` (03 §8.1).
5. **Spójność pinów Monero:** `MONERO_VERSION` ma plik `hashes-<version>.txt`, a `MONERO_SHA256`
   występuje w nim przy nazwie archiwum (offline).
6. **`.gitignore`:** `git check-ignore` potwierdza, że `.env.payments`, `infra/secrets/xmr_wallet_password`
   i `infra/payments/monero-nodes.json` są ignorowane, a `.env.payments.example` i
   `monero-nodes.example.json` nie są.
7. **Zależność `PySocks` (03 D-11):** jeśli zostanie przyjęta, obejmie ją istniejący `pip-audit -r
   requirements.txt` (`ci.yml:43-44`).
8. **Build obrazów portfela i Tora (opcjonalnie):** `workflow_dispatch` albo filtr `infra/payments/**`;
   pobiera archiwum, weryfikuje GPG i SHA, nie publikuje. Publikacja z SBOM i provenance później w
   `release.yml` (wzorzec `release.yml:5-8`).
9. Bez zmian: gitleaks obejmuje nowe pliki. CI nie dostaje prawdziwych sekretów, pliku węzłów ani
   `.env.payments`, a testy nie łączą się z siecią Monero (03 §8).

Polecenia lokalne = CI (`bash infra/deploy/ci-compose-config.sh`, `python3 scripts/check_payments_compose.py`,
`aie …`). Zasada skill `ci-cd`.

---

## 9. Ryzyka infrastrukturalne

| ID | Ryzyko | Mitigacja |
|---|---|---|
| R-I1 | Złośliwy zdalny węzeł (fabrykacja, ukrycie) | 03 §4-5 (świadek, monitor, pauza); docelowo profil `own-node` |
| R-I2 | Parser wallet-rpc przyjmuje dane z niezaufanego węzła | brak bezpośredniego egressu, SOCKS tylko `.onion`, non-root, read-only, brak dostępu do aplikacji; wyprowadzenie klucza view przez `.onion` atakującego zaakceptowane (prywatność, nie środki) |
| R-I3 | `bot` i `worker-payments` mają `APP_ENCRYPTION_KEY` i pełne konto DB | istniejąca architektura; osobne role DB jako hardening przed mainnetem (Q-5) |
| R-I4 | Pominięty overlay odtwarza usługi bez sieci płatności | wrapper `compose_payments.sh` (§1.6) |
| R-I5 | Kolizja indeksów subaddressów po odtworzeniu | §6.4 pkt 5; jeden snapshot dla obu wolumenów |
| R-I6 | Hard fork wymaga nowej wersji wallet-rpc (i zgodnych węzłów) | bump wersji + hash + podpis w jednym PR; test na stagenet przed forkiem |
| R-I7 | Opcje MoneroPay, Monero i Tor niezweryfikowane na przypiętych wersjach | lista VERIFY §10; faza 3 blokuje się do jej zamknięcia |
| R-I8 | Pula adresów Dockera koliduje z 172.30.30-38.0/24 | `docker network inspect` przed `up` |
| R-I9 | Overlay dev daje MoneroPay i Torowi publikację portów | tylko `.dev.yml`, tylko 127.0.0.1; asercja CI |
| R-I10 | Restart-loop wallet-rpc po nieudanej bramce | `restart: on-failure:5` (Q-9) |
| R-I11 | VPS 4 GB: suma limitów płatności (~1.7 GB) z resztą stosu | pomiar na stagenet (etap C); Q-6 |
| R-I12 | Tor zablokowany przez dostawcę VPS albo regulamin | 03 D-10; overlay awaryjny `node-tls` (z decyzją właściciela) |

## 10. Lista VERIFY na fazę 3 (przed pierwszym `up`)

1. Digest MoneroPay v2.8.1 + `docker image inspect` (user, entrypoint, port, `wget`/powłoka).
2. `moneropay -h`: nazwy opcji (URL, login i hasło RPC, SQLite, bind) i ewentualna forma `*_FILE`.
3. Wersja Monero CLI, hash archiwum, podpisany `hashes.txt`, odcisk klucza binaryFate z dwóch źródeł.
4. `monero-wallet-rpc --help`: `--config-file`, `--proxy` (03 V-3), `.onion` w `--daemon-address`,
   `--daemon-login`, `--daemon-ssl-allowed-fingerprints`, `--untrusted-daemon`, `--shared-ringdb-dir`,
   `--max-log-file-size`, `--subaddress-lookahead`; `create_address` z `count`; `query_key spend_key` na
   view-only; czy `--restricted-rpc` blokuje `create_address`.
5. `monero-wallet-cli --offline --generate-from-view-key … --password-file`; `--command address`.
6. Tor: wersja z wybranego źródła pakietu; flagi `OnionTrafficOnly` i domyślne `IsolateSOCKSAuth`;
   `SocksPolicy` dla połączeń przez opublikowany port w dev.
7. Compose na VPS obsługuje `configs:` z `file:` poza Swarmem i `profiles` (lokalnie potwierdzone:
   Docker 29.10.1, Compose v5.8.1).
8. Brak kolizji podsieci na hoście docelowym.
9. `read_only: true` dla procesów bota i `worker-payments` na żywych kontenerach.

## 11. Otwarte pytania

- **Q-2** Na mainnet obraz MoneroPay z rejestru upstream (digest) czy build ze źródeł taga?
- **Q-4** Osobne `FLASK_SECRET_KEY` dla `bot` i `worker-payments` (zgodne z 02) czy zwolnienie tych ról z
  wymogu w `Config.validate()` (`app/config.py:126-128`)? Dla v2: forma `*_FILE` zmiennych aplikacji?
- **Q-5** Osobne role Postgresa dla `bot` i `worker-payments` przed mainnetem?
- **Q-6** Host płatności: VPS 4 GB z całym stosem v2 jest blisko limitu. Większy plan czy tylko stos v1?
- **Q-9** `restart: on-failure:5` dla wallet-rpc zamiast `unless-stopped`?
- **Q-10** Źródło pakietu Tor: Debian (03) czy `deb.torproject.org` (04)?
- **Q-11** Czy `worker-payments` ma od razu dostać sieć `monero`, żeby sonda objęła własny węzeł bez
  zmiany overlayu przy przejściu na `own-node` (§2.6)?
- **Q-12** Gdzie ma leżeć plik węzłów: `infra/payments/monero-nodes.json` (proponowane) czy
  `infra/secrets/` (już gitignored i już w `BACKUP_PATHS`, ale to nie jest sekret)?
- Pytania z MD (D-1…D-9) i z 03 (D-10…D-16, pytania 1-4) pozostają otwarte.

---

## 12. Uzgodnienie z MD, 02 i 03: zgodności, doprecyzowania, rozbieżności

| # | Temat | MD / 02 / 03 | 04 | Status |
|---|---|---|---|---|
| 1 | Źródło pakietu Tor | 03 §3.3: pakiet Debiana | `deb.torproject.org` z przypiętym kluczem (świeższa wersja) | **rozbieżność** → Q-10 |
| 2 | `SocksPort` | 03 §3.3: `0.0.0.0:9050` + `SocksPolicy` | dwa porty na adresach `tor_wallet`/`tor_worker` (bez nasłuchu na `tor_egress`) + `OnionTrafficOnly` na porcie portfela | doprecyzowanie, zgodne co do celu |
| 3 | Zapis nazw sieci | 03: `tor_wallet`, `tor_worker`, `tor_egress`, `node_egress`, `monero`, `monero_p2p` | te same nazwy; dodane podsieci i nazwy mostów | zgodne |
| 4 | Bot w sieci `payments` | MD §13: tak; 02 R-2 i 03 §3.1: nie | **nie** (`internal` + `egress`) | zgodne z 02/03; zmiana MD §13 |
| 5 | Kto woła MoneroPay i węzły | MD §13: `worker`, `scheduler` | tylko `worker-payments` (kolejka `payments`); `worker` i `scheduler` bez `payments` | zgodne z 03 §6.6; **wymaganie dla 01**: wszystkie joby MoneroPay/węzłów na `queue="payments"`, `bot.notify` i `price.refresh` poza nią (§1.2) |
| 6 | Własny węzeł | MD §13: `monerod` od razu; 03 §6.5: profil `own-node` | profil `own-node`; wallet-rpc stale w pustej sieci `monero` | zgodne z 03; **otwarte:** sonda własnego węzła wymaga `monero` w `worker-payments` (Q-11) |
| 7 | Trusted daemon przy własnym węźle | 04 rew. 1: `trusted` dla własnego | zawsze `--untrusted-daemon` | zgodne z 03 §3.2 (04 skorygowane) |
| 8 | Cross-check | 04 rew. 1: ogólny `worker` przez swój egress | świadek w `worker-payments` przez Tor (03 §4) | zgodne z 03 (04 skorygowane) |
| 9 | Sekrety węzłów | 03 §6.4: Docker secret per węzeł, montowany tylko tam, gdzie potrzebny | to samo. **Konsekwencja:** Compose wymaga statycznej deklaracji każdego sekretu, więc nowy węzeł **z loginem** to edycja overlayu (plik wersjonowany), a nie tylko pliku węzłów. Węzły bez loginu (typowe `.onion`) to wyłącznie edycja pliku | doprecyzowanie 03 §6.5 („czysta konfiguracja”) |
| 10 | `transport: tls` dla węzła głównego | 03 §6.6: `node_egress` „tylko dla węzła tls bez Tora” | osobny overlay awaryjny `--node-tls`, domyślnie nieobecny | doprecyzowanie |
| 11 | Format `--proxy` | 03 V-3: `socks5://host:port`? | `WALLET_TOR_PROXY=172.30.33.10:9050`, format do potwierdzenia | otwarte, ta sama weryfikacja |
| 12 | Dev hybrydowy | 03: brak | Tor i MoneroPay publikowane na 127.0.0.1 przez `payments-devpub`; „tylko Tor” w dev wymusza wyłącznie kod | uzupełnienie |
| 13 | Sieć `internal` (MD R-12) | MD: ryzyko otwarte; 03 §4.2: stan przejściowy | wykonane w HEAD `1727b13` (`internal: true` + `egress`); pickle → JSON (`app/jobs/rq_safety.py`) | do odnotowania w MD §19 |
| 14 | Plik węzłów: gdzie i jak montowany | 03: „plik tylko do odczytu na serwerze” | `infra/payments/monero-nodes.json` jako Compose `configs`, gitignored (nowy wpis), dopisany do `BACKUP_PATHS` | doprecyzowanie → Q-12 |

---

## 13. Addendum 2026-12-13: overlay v2 (`infra/compose.payments.yml`)

> **Status: USTALENIA DLA IMPLEMENTACJI (C4, C5).** Zadanie C0 planu
> `docs/superpowers/plans/2026-12-13-xmr-waf-infra-delegation.md`, rola: architekt infrastruktury. Poza tą
> sekcją nic nie zostało zmienione: żaden plik compose, skrypt ani kod, żaden kontener nie został uruchomiony.
> Eksperyment scalania (§13.2) dotyczył wyłącznie atrap w katalogu tymczasowym. Uruchamiano tylko
> `docker compose … config`, nigdy `up`. Katalog został potem usunięty.
>
> Decyzja 3.0 (sesja główna): overlay płatności jest przeznaczony dla stosu v2 i ma postać
> `infra/compose.payments.yml`. Główny stos to `docker-compose.yml`, który dołącza przez `include`
> `infra/compose.yml` i `infra/local/compose.local.yml` (projekt `platform`, `docker-compose.yml:28-38`).
> Tam, gdzie się różnią, ta sekcja **ma pierwszeństwo** przed §1.1–§1.3, §1.6, §1.7, §2.1, §3.1–§3.2 i §5.2.
> Pozostała część 04 (obrazy, Tor, plik węzłów, backup, rollout, CI) obowiązuje po zmianie nazw opisanej
> w §13.1. Znaczniki: **[M]** to pomiar lub eksperyment z 2026-12-13, **[I]** to wniosek, a VERIFY to fakt,
> który trzeba jeszcze potwierdzić.

### 13.1 Co się zmienia względem §1–§5

| # | Temat | Było | Jest (v2) | Gdzie |
|---|---|---|---|---|
| 1 | Plik overlayu | `docker-compose.payments.yml` (v1) + lustro v2 (§1.7) | tylko `infra/compose.payments.yml`; v1 porzucony (G9) | §13.8 |
| 2 | Sieć danych `worker-payments` | `internal` (v1) albo `data-hub` (§1.7) | **nowa `data-hub-pay`** (db, redis, worker-payments, bot). Minimum awaryjne: `data-hub` | §13.3 pkt 1 |
| 3 | Egress bota | `egress` (v1) albo `egress-hub` (§1.7) | **nowa `egress-bot`** (tylko `bot`, bez ICC) | §13.3 pkt 2 |
| 4 | Podsieci | 172.30.30-38.0/24 „bez kolizji” (§1.3, uwagi) | te same numery kolidują z alokatorem onboardingu (sloty 3-5). Zostają, ale trzeba zarezerwować te sloty | §13.4 |
| 5 | Ścieżki hosta w overlayu | względne (`./infra/...`) | **żadnych ścieżek względnych**: każda pochodzi ze zmiennej z wartością absolutną | §13.2 W-2 |
| 6 | Proxy portfela | `172.30.33.10:9050`, format VERIFY | to samo, ale teraz **obowiązkowo** literał IP (07 V-3) | §13.5 |
| 7 | Profile | tylko `own-node` | `payments-app` (worker-payments), `payments-bot` (bot), `own-node` (monerod) | §13.6 |
| 8 | Obrazy | `xmr-*:${XMR_IMAGE_TAG}` + `build:` | `local/xmr-tor:${XMR_TOR_TAG}`, `local/xmr-wallet-rpc:${XMR_WALLET_TAG}`, `local/xmr-monerod:${XMR_WALLET_TAG}`, w overlayu bez `build:` | `infra/payments/tor/Dockerfile:4`, `infra/payments/wallet/Dockerfile:4-5` |
| 9 | Dev | wrapper dokłada `-f docker-compose.dev.yml` | `docker-compose.dev.yml` to osobny projekt `5sim-dev`, którego nie wolno łączyć przez `-f` (`docker-compose.dev.yml:19-20`). Dev płatności: `infra/compose.payments.dev.yml` | §13.7 |

### 13.2 Scalanie `include` + `-f`: eksperyment i polecenie wrappera

**Metoda [M].** Atrapa w `/tmp/user/1000/claude-1000/c0-merge*` miała układ repo:
- korzeń z `include` (`infra/compose.yml` + `infra/local/compose.local.yml`, `project_directory: infra`,
  `env_file`) i `.env`;
- `infra/compose.payments.yml` z nową usługą, nowymi sieciami, `secrets`, `configs`, profilami oraz
  kluczami `environment`, `networks` i `depends_on` dopisanymi do usług z `include`.

Obrazy były atrapami. Uruchamiano tylko `sg docker -c "docker compose … config"` (Docker 29.10.1,
Compose v5.8.1).

| # | Pytanie | Wynik [M] | Skutek dla C4/C5 |
|---|---|---|---|
| W-1 | Czy `-f docker-compose.yml -f infra/compose.payments.yml` scala overlay z usługami z `include`? | **Tak.** `environment` dopisane do `web` łączy się z wartościami z `infra/compose.yml` i `compose.local.yml` (np. `TRUSTED_PROXIES` zostaje). `networks: [data-hub-pay]` dopisane do `db` daje sumę `data-hub`, `data-hub-shop`, `data-hub-pay`. `depends_on: {db: service_healthy}` z usługi overlayu do usługi z `include` działa. Usługi overlayu mogą używać sieci zdefiniowanych tylko w `include` (`data-hub`, `egress-hub`) bez redeklaracji. Nazwa projektu pozostaje `platform` | overlay tylko dopisuje klucze; nie redeklaruje sieci ani usług bazowych |
| W-2 | Od którego katalogu liczą się ścieżki względne w overlayu? | Od katalogu **pierwszego** pliku `-f`. Lokalnie (`-f docker-compose.yml`): od korzenia repo, więc `./secrets/x` → `<repo>/secrets/x`. Na serwerze (`-f infra/compose.yml`, `infra/deploy/lib.sh:91,290-291`): od `infra/`, więc `<repo>/infra/secrets/x` | ten sam plik nie może zawierać ścieżek względnych. Każda ścieżka hosta pochodzi ze zmiennej (§13.6) |
| W-3 | Czy pomaga `--project-directory infra`? | **Nie.** Psuje `include` (`stat …/infra/infra/local/compose.env: no such file or directory`) | nie używać |
| W-4 | Czy overlay widzi zmienne z `include.env_file` (np. `HUB_TAG` z `infra/local/compose.env`)? | **Nie** (`${HUB_TAG:-X}` → `X`). Overlay widzi tylko środowisko projektu: powłokę i `--env-file`, a bez `--env-file` plik `.env` w katalogu projektu | wrapper podaje pliki env jawnie |
| W-5 | Czy `--env-file` z CLI nadpisuje `include.env_file` w plikach dołączonych? | **Tak.** `HUB_TAG` z pliku CLI zmienia obraz `web`/`worker` z `include`. Zmienna wyeksportowana w powłoce działa tak samo. Przy `--env-file infra/local/compose.env --env-file .env --env-file .env.payments` model bazowy bez overlayu był **identyczny** z gołym `docker compose config` (porównanie JSON) | wrapper powtarza pliki z `include` **w tej samej kolejności**, a `.env.payments` podaje jako ostatni. `.env.payments` nie może zawierać kluczy platformy (asercja §13.9) |
| W-6 | Czy `config` sprawdza, czy istnieją pliki z `secrets:` i `configs:`? | **Nie.** `config --quiet` kończy się kodem 0 mimo brakującego pliku | wrapper sprawdza pliki przed `up`. CI tworzy atrapy (wzorzec `infra/deploy/ci-compose-config.sh:41-55`) |
| W-7 | Co robi `${VAR:?}` w usłudze z nieaktywnym profilem? | **Przerywa całą komendę**, także bez tego profilu | w usługach profilowanych `:?` tylko dla zmiennych, które zawsze istnieją. Nowe klucze (`BOT_FLASK_SECRET_KEY`, `WORKER_PAYMENTS_FLASK_SECRET_KEY`, `PUBLIC_BASE_URL`) jako `${VAR:-}`. Brak wartości blokuje aplikacja (`app/config.py:121-123`) i wrapper |
| W-8 | Co z siecią, której używa tylko usługa z nieaktywnym profilem? | **Znika z modelu.** `monero_p2p` jest obecna tylko z `--profile own-node`. Tak samo sekrety i configs takich usług | w domyślnym zestawie jedyną sieć płatności bez `internal` jest `tor_egress`. CI musi sprawdzać model **ze wszystkimi profilami** |

W atrapie nie było pliku bootstrapu (`$PLATFORM_LOCAL_DIR/created-by-infra-local-bootstrap.sh.env`,
`docker-compose.yml:38`). Jego miejsce w łańcuchu wynika z W-5 i z kolejności w `docker-compose.yml:35-38`
[I]. Potwierdzi to VERIFY V-A4.

**Polecenie dla `scripts/compose_payments.sh`, stos lokalny, katalog roboczy = korzeń repo:**

```bash
docker compose \
  --env-file infra/local/compose.env \
  --env-file .env \
  --env-file "${PLATFORM_LOCAL_DIR:-$HOME/.local/share/5sim-platform}/created-by-infra-local-bootstrap.sh.env" \
  --env-file .env.payments \
  -f docker-compose.yml \
  -f infra/compose.payments.yml \
  [-f infra/compose.payments.dev.yml] [-f infra/compose.payments.node-tls.yml] \
  [--profile payments-app] [--profile payments-bot] [--profile own-node] \
  <polecenie compose>
```

**Serwer.** Deploy wywołuje Compose przez `pd_compose` (`infra/deploy/lib.sh:289-295`):
- `COMPOSE_FILES` = `/opt/5sim-api/infra/compose.yml /opt/5sim-api/infra/compose.payments.yml`;
- plik zmiennych płatności jako nowa opcja `PAYMENTS_ENV_FILE` w `deploy.conf`, dołożona **po**
  `platform.env` i **przed** `PD_RELEASE_ENV`.

Jedna funkcja budująca argumenty powinna obsługiwać oba układy (decyzja C5).

**Wymagania wrappera** (uzupełniają §1.6):
1. odmawia `down -v` / `--volumes` i **`--remove-orphans`**;
2. przyjmuje tylko profile z allow-listy `payments-app|payments-bot|own-node`;
3. przed `up`, `create` i `run` sprawdza, czy pliki sekretów i plik węzłów istnieją i są czytelne (W-6),
   bez wypisywania treści;
4. przy `--profile payments-app|payments-bot` sprawdza, czy właściwy `*_FLASK_SECRET_KEY` nie jest pusty,
   również bez wypisywania;
5. nigdy nie drukuje wyniku `config`, bo zawiera hasła z interpolacji. Dozwolone jest tylko
   `config --quiet` albo `--format json` przekazane do skryptu asercji.

**Goły `docker compose` bez wrappera na stosie z płatnościami:**
- `up -d` odtworzy `web`, `worker` i `scheduler` bez `PAYMENTS_ENABLED`. Skutek jest bezpieczny: płatności
  się wyłączają;
- kontenery płatności zostaną jako „orphans”;
- `up -d --remove-orphans` je **usunie**. Wolumeny zostaną, bo są `external` (§13.6).

C4 dopisuje ostrzeżenie do nagłówka `docker-compose.yml`.

### 13.3 Pytania „network-architect”

1. **Czy `worker-payments` w `data-hub` dosięga `web:5000`?** Tak. `web` należy do `data-hub`
   (`infra/compose.yml:264`) i słucha na `0.0.0.0:5000` (`gunicorn.conf.py:13`). Z tego samego powodu
   `shop` dostał własną `data-hub-shop` (`infra/compose.yml:247-249`, INFRA_V2 §2.2, test 2026-12-09).
   `worker-payments` parsuje niezaufane odpowiedzi węzłów.
   **Decyzja:** nowa sieć `data-hub-pay` (internal), do której należą db, redis, worker-payments i bot.
   `db` i `redis` dostają ją przez dopisanie w overlayu (W-1). `worker-payments` nigdy nie trafia do
   `egress-hub` ani `data-hub-shop`. Jeśli właściciel nie zgodzi się na dopisywanie sieci do `db` i `redis`,
   minimum awaryjne to istniejąca `data-hub` (172.30.11.0/24) z zaakceptowanym ryzykiem.
2. **Czy `bot` w `egress-hub` dosięga `web:5000`?** Tak. `egress-hub` to bridge z ICC
   (`infra/compose.yml:773-779`), a `web` jest jego członkiem (`:264`). Bot przyjmuje dane od dowolnego
   użytkownika Telegrama, więc jest najbardziej wystawionym procesem w nowym zestawie.
   **Decyzja:** `egress-bot` (bez `internal`, `enable_icc: "false"`, tylko `bot`) plus `data-hub-pay`. Bot
   nie dzieli wtedy sieci z `web`, `worker`, `shop`, MoneroPay ani portfelem.
3. **Czy portfel (parser niezaufanych danych w C++) może wołać API MoneroPay?** Tak, jeśli MoneroPay
   słucha na `0.0.0.0:5000`, bo obie usługi są w sieci `wallet`. **VERIFY (`moneropay -h`):** czy istnieje
   opcja adresu nasłuchu. Jeśli tak: bind tylko na `172.30.30.10:5000` (`payments`), a healthcheck na ten
   adres. Jeśli nie: ryzyko akceptowane. Portfel i tak może okłamać MoneroPay, a kontrolą jest świadek
   (03 §4, 07 §4.1).
4. **Czy Tor widzi RPC portfela?** Nie. Entrypoint wiąże RPC tylko z `WALLET_RPC_BIND_IP=172.30.31.10`
   (`infra/payments/wallet/wallet-entrypoint.sh:23,209`), a Tor nie należy do sieci `wallet`.
   `worker-payments` nie ma listenera, więc Tor nic w nim nie osiągnie przez `tor_worker`.
5. **Czy `worker-payments` może ominąć Tora?** Na poziomie sieci nie, bo nie należy do żadnej sieci bez
   `internal`. Klient używa `socks5h`, a `SafeSocks 1` (`infra/payments/tor/torrc:16`) odrzuca żądania
   z samym adresem IP. Lokalne rozwiązanie nazwy (wyciek DNS) kończy się więc błędem, a nie cichym
   połączeniem.
6. **Kto może wyjść do LAN i na hosta?** `tor`, a później także `bot` i `monerod`, przez NAT swojego
   mostu. Zawężają to reguły `XMR_EGRESS` (§2.2). Mosty `br-xmr-*` bez zmian, opcjonalnie dochodzi
   `br-hub-bot`. Zmiana firewalla to decyzja właściciela.
7. **DNS w sieciach `internal`:** wbudowany DNS Dockera działa także tam. Stos v2 już na tym polega
   (`data-hub` jest internal, a aplikacja łączy się z `db`). Dla determinizmu i symetrii z portfelem SOCKS
   workera ma adres IP: `socks5h://172.30.36.10:9050`.

### 13.4 Sieci i podsieci

**Podsieci zajęte** (repo 2026-12-13 + odczyt `aie docker networks` na tym hoście):

| Źródło | Podsieci |
|---|---|
| `infra/compose.yml:737-837` | 172.30.0, .2, .3, .4, .5, .7, .8, .9, .10, .11, .12, .13, .14, .15 (/24). .6 zarezerwowana (dawna `egress-cf`, `:822`). .1 wolna |
| `infra/local/compose.local.yml` | brak własnych sieci. Tylko porty 127.0.0.1 i 192.168.2.207 w istniejących sieciach |
| `infra/compose.monitoring.yml:491-515` | 172.30.20-23, czyli slot onboardingu 1 (`RESERVED_SLOTS`) |
| `infra/test/compose.test.yml` (`v2test`) | te same podsieci co `infra/compose.yml`, mosty `v2t-*` (`:19`). Nie działa równolegle z `platform` |
| `infra/legacy/docker-compose.v1.yml:151,154` | `internal` i `egress` bez stałej podsieci (domyślna pula Dockera) |
| `docker-compose.dev.yml:91` | `dev` bez stałej podsieci (domyślna pula). Projekt `5sim-dev` może działać obok `platform` |
| `infra/deploy/tests/mock/compose.yml:102` | 10.251.0.0/24 |
| **alokator onboardingu** `panels/infra_admin/onboarding.py:60-63,155-157,196-198` | slot *n* (1-59) = 172.30.(16+4n)…(19+4n).0/24, czyli **cały zakres 172.30.20-255**. Zarezerwowany jest tylko slot 1 |
| host [M] | sieci `platform_*` zgodne z `infra/compose.yml`. Poza repo: `kali-tor_management` 172.30.50.0/24 (zakres slotu 8), sieci /16 w 172.17-172.22, 10.152.128.0/18 |

**Kolizja w szkicu 04 (§1.3, uwagi).** Podsieci 172.30.30-38 leżą w slotach onboardingu 3 (28-31),
4 (32-35) i 5 (36-39). Panel może je przydzielić nowej aplikacji, bo `free_slot()` wybiera najniższy wolny
slot. Wtedy start jednego ze stosów skończy się błędem `Pool overlaps`.

**Decyzja:**
- numery ze szkicu zostają, bo są już wpisane w `infra/payments/tor/torrc:7,10` i `torrc.dev`;
- cały blok **172.30.28.0/22 + 172.30.32.0/22 (sloty 3-5)** należy do płatności;
- C5 ustawia `RESERVED_SLOTS = frozenset({1, 3, 4, 5})` (`panels/infra_admin/onboarding.py:63`), z testem
  i komentarzem, tak jak przy monitoringu;
- **VERIFY (właściciel, przed tym krokiem):** żaden aktywny wniosek onboardingu w schemacie `infra` nie ma
  `subnet_slot IN (3,4,5)`.

Odrzucona alternatywa: przenumerowanie do 172.30.16-19 w podsieciach /26. Zużyłoby jedyną wolną lukę
platformy, wymagałoby zmian w torrc i podsieci odbiegałyby od konwencji /24.

| Sieć | Podsieć | Most | `internal` | Członkowie (stałe IP) | Kiedy istnieje |
|---|---|---|---|---|---|
| `egress-bot` | 172.30.28.0/24 | `br-hub-bot` | **false**, `enable_icc: "false"` | bot | profil `payments-bot` (W-8) |
| `data-hub-pay` | 172.30.29.0/24 | `br-hub-pay` | true | db, redis, worker-payments, bot | zawsze, gdy overlay jest użyty |
| `payments` | 172.30.30.0/24 | `br-xmr-pay` | true | moneropay (.10), worker-payments | zawsze |
| `wallet` | 172.30.31.0/24 | `br-xmr-wal` | true | monero-wallet-rpc (.10), moneropay (.20) | zawsze |
| `tor_egress` | 172.30.32.0/24 | `br-xmr-toregr` | **false**, `enable_icc: "false"` | tor | zawsze. **Jedyna sieć bez `internal` w zestawie domyślnym** |
| `tor_wallet` | 172.30.33.0/24 | `br-xmr-torwal` | true | tor (**.10, wymagane**), monero-wallet-rpc (.20) | zawsze |
| `monero` | 172.30.34.0/24 | `br-xmr-node` | true | monerod (.10), monero-wallet-rpc (.20) | zawsze (bez `own-node` jest pusta) |
| `monero_p2p` | 172.30.35.0/24 | `br-xmr-p2p` | **false** | monerod | profil `own-node` (W-8) |
| `tor_worker` | 172.30.36.0/24 | `br-xmr-torwrk` | true | tor (.10), worker-payments | zawsze |
| `node_egress` | 172.30.37.0/24 | `br-xmr-nodeegr` | **false** | monero-wallet-rpc | tylko overlay awaryjny `infra/compose.payments.node-tls.yml` (§2.5) |
| `payments-devpub` | 172.30.38.0/24 | `br-xmr-devpub` | **false** | tor (.10), moneropay | tylko `infra/compose.payments.dev.yml` |
| `wallet_witness` | 172.30.39.0/24 | `br-xmr-witness` | true | monero-wallet-rpc-witness, worker-payments | etap 2 świadka-portfela. Według 07 §4.1 **wymagany przed mainnetem** |

Nazwy mostów mają najwyżej 15 znaków. Odpowiedniki dla v2test (`v2t-xmr-…`, `v2t-hub-bot`, `v2t-hub-pay`)
też się mieszczą: najdłuższy, `v2t-xmr-nodeegr`, ma 15 znaków.

### 13.5 Stały adres Tora dla portfela (07 V-3)

- `monero-wallet-rpc --proxy` przyjmuje wyłącznie literał IP (07 §4.4 pkt 1). Dla C4 obowiązuje
  deterministyczne rozwiązanie: `tor` ma w `tor_wallet` adres `ipv4_address: 172.30.33.10`, a portfel
  dostaje `WALLET_TOR_PROXY: "172.30.33.10:9050"`. Ten sam adres jest w `SocksPort` (`torrc:7`), więc Tor
  nasłuchuje tylko tam.
- Entrypoint przyjmuje też nazwę hosta. Rozwiązuje ją przez `getent ahostsv4`, a gdy się nie uda, kończy się
  kodem 78 (`wallet-entrypoint.sh:162-175`). To zabezpieczenie zapasowe, a nie ścieżka główna.
  **Asercja C5:** `WALLET_TOR_PROXY` w rozwiązanym modelu jest literałem IPv4 równym `ipv4_address` usługi
  `tor` w `tor_wallet`.
- Pozostałe stałe adresy: `tor_worker` .36.10 (`torrc:10`), `wallet` .31.10 (bind RPC), `payments` .30.10
  (MoneroPay, §13.3 pkt 3), `monero` .34.10 (monerod; `infra/payments/wallet/Dockerfile:61`). Stałe adresy
  to kolejny powód, dla którego podsieci nie mogą pochodzić z domyślnej puli.
- Format adresu bez schematu oznacza SOCKS4a: nazwa `.onion` trafia do proxy, a `SafeSocks 1` to
  przepuszcza, bo dostaje nazwę, nie adres IP. To wniosek z 07 §4.4 pkt 2-3 i torrc [I]; nie było
  uruchamiane.

### 13.6 Usługi, profile, zmienne, sekrety i healthchecki

**Profile:**
- **bez profilu**, zawsze z overlayem: `tor`, `monero-wallet-rpc`, `moneropay`. Dochodzą też klucze dopisane
  do `web`, `worker` i `scheduler` oraz sieć `data-hub-pay` w `db` i `redis`;
- **`payments-app`**: `worker-payments`, dopóki nie ma kodu kolejki `payments` (plan 3.3-5). Profil zdejmuje
  właściciel po zielonym E2E etapu B (§7.1);
- **`payments-bot`**: `bot`, dopiero w 6B.6. Osobny profil, bo bot pojawia się później i ma własny egress.
  Dziś `HUB_ROLE=bot` zostałoby odrzucone (`app/config.py:48,126-127`: `HUB_ROLES = ("panel", "shop")`);
- **`own-node`**: `monerod`.

**Ścieżki hosta** (W-2) pochodzą wyłącznie ze zmiennych w `.env.payments` i mają wartości absolutne:
- `XMR_SECRETS_DIR`: lokalnie `$PLATFORM_LOCAL_DIR/secrets` (wzorzec `infra/local/compose.local.yml:117-136`),
  na serwerze katalog sekretów `infra/compose.yml:691-734`, już ujęty w `BACKUP_PATHS`;
- `XMR_NODES_HOST_FILE`: plik węzłów (Q-12).

Plik `.env.payments` zawiera ponadto `XMR_TOR_TAG`, `XMR_WALLET_TAG`, `MONERO_NETWORK`, `MONERO_WALLET_FILE`,
`XMR_WALLET_VOLUME`, `MONEROPAY_VOLUME`, `MONEROD_VOLUME`, `PAYMENTS_ENABLED` oraz limity węzłów.

| Usługa | `environment` | Docker secrets / configs | `env_file` | Healthcheck |
|---|---|---|---|---|
| `tor` | brak | brak | brak | ten sam test co `HEALTHCHECK` obrazu (TCP do każdego `SocksPort` z torrc), powtórzony jawnie w overlayu: 30s / 5s / 3, `start_period` 60s |
| `monero-wallet-rpc` | `MONERO_NETWORK`, `MONERO_NODES_FILE=/etc/monero/nodes.json`, `MONERO_WALLET_FILE`, `WALLET_RPC_BIND_IP=172.30.31.10`, `WALLET_TOR_PROXY=172.30.33.10:9050` | `xmr_wallet_rpc_password`, `xmr_wallet_password` oraz `monero_node_<id>` aktywnego węzła głównego, gdy wymaga loginu (D-15). Config `monero_nodes` | **brak** | `/usr/local/bin/wallet-health` (marker bramki view-only i `get_height > 0`): 30s / 10s / 3, `start_period` 180s. `restart: on-failure:5` (Q-9) |
| `moneropay` | nazwy opcji według `moneropay -h` (VERIFY) | `xmr_wallet_rpc_password` (forma plikowa albo wrapper z §3.2) | **brak** (wariant 3 z §3.2 tylko za zgodą właściciela) | `GET /health` na adres nasłuchu (§13.3 pkt 3): 30s / 5s / 3, 30s. VERIFY, czy obraz ma klienta HTTP. Bez niego `disable: true` + job zdrowia w `worker-payments` |
| `worker-payments` | `FLASK_ENV`, `POSTGRES_HOST=db`, `POSTGRES_DB/USER/PASSWORD=${…:?}`, `REDIS_HOST=redis`, `REDIS_PASSWORD=${…:?}`, `APP_ENCRYPTION_KEY=${…:?}`, `FLASK_SECRET_KEY=${WORKER_PAYMENTS_FLASK_SECRET_KEY:-}` (D-21, W-7), `PAYMENTS_ENABLED`, `MONERO_NETWORK`, `MONEROPAY_URL=http://moneropay:5000`, `MONERO_NODES_FILE`, `MONERO_SECRETS_DIR=/run/secrets`, `MONERO_TOR_SOCKS=socks5h://172.30.36.10:9050`, `MONERO_NODE_TIMEOUT_SEC`, `MONERO_NODE_MAX_BYTES` | `monero_node_<id>` każdego węzła, który ma `secret`. Config `monero_nodes` | **brak** (D-21, plan 3.5a) | `disable: true`, bo nie ma listenera (jak `worker`, `infra/compose.yml:277-278`). Sygnał zastępczy: świeżość `monero_node_observations` (03 §5.5). Docelowo heartbeat jak w `x-heartbeat-health` (`infra/compose.yml:104-109`) |
| `bot` | `HUB_ROLE=bot`, `POSTGRES_*`, `REDIS_*`, `APP_ENCRYPTION_KEY`, `FLASK_SECRET_KEY=${BOT_FLASK_SECRET_KEY:-}`, `PUBLIC_BASE_URL=${PUBLIC_BASE_URL:-}`, `PAYMENTS_ENABLED`, `MONERO_NETWORK`, `FLASK_ENV` | brak | **brak** | ten sam test co `x-heartbeat-health` (`/tmp/heartbeat` młodszy niż 120 s): 30s / 5s / 3, `start_period` 60s |
| `monerod` | flagi w `command` | brak | brak | `disable: true` do fazy 12 (`get_info.synchronized`) |
| `web`, `worker`, `scheduler` | dopisane `PAYMENTS_ENABLED: ${PAYMENTS_ENABLED:-false}`, a w `web` i `worker` także `MONERO_NETWORK` (W-1) | bez zmian | bez zmian (`../.env`) | bez zmian |

**D-15 i hasła bazy.** D-15 dotyczy danych logowania węzłów i ten warunek jest spełniony (Docker secrets).
Hasła Postgresa i Redisa oraz `APP_ENCRYPTION_KEY` trafiają do `bot` i `worker-payments` przez interpolację,
więc są widoczne w `docker inspect`. Tak samo jest dziś z `db` i `redis` w `infra/local/compose.local.yml:67-77`.

Przejście na formę `*_FILE` (sekrety `hub_db_password` i `hub_redis_password`) wymaga zmian w
`app/config.py`, które dziś czyta tylko `os.getenv` (`:22-45`; Q-4). Nie blokuje to stagenetu. Rekomenduję
zrobić to przed mainnetem razem z osobnymi rolami w bazie (D-21).

**Wolumeny:**
- `wallet_data`: `external: true`, `name: ${XMR_WALLET_VOLUME:?}`. Tworzy go runbook §5.3. Gdy wolumenu nie
  ma, start kończy się błędem, zamiast cicho utworzyć pusty portfel;
- `moneropay_data`: `external: true`, `name: ${MONEROPAY_VOLUME:?}`. Tworzy go właściciel przed pierwszym
  `up`. Pusta baza SQLite po literówce w nazwie zgubiłaby mapowanie adres → faktura;
- nazwy mają sieć Monero w nazwie, a nie prefiks projektu: `xmr_wallet_stagenet`, `xmr_moneropay_stagenet`.
  Wzorzec: `external` dla `postgres_data` (`infra/compose.yml:842-847`);
- `tor_data`: wolumen projektu, do odtworzenia od zera;
- `monerod_data`: `${MONEROD_VOLUME:-xmr_monerod_stagenet}`.

Backup z §6 działa bez zmian, bo odwołuje się do wolumenów po nazwie.

**Hardening.** Kotwice z `infra/compose.yml` nie przechodzą do innych plików, więc overlay definiuje
`x-pay-hardening` = `x-hardening` z v2 (`infra/compose.yml:37-44`: `cap_drop: [ALL]`, `no-new-privileges`,
`read_only`, tmpfs `/tmp`, logowanie `journald` z `tag: "{{.Name}}"`) + `init: true`.

Limity z §4.2 idą do `deploy.resources.limits` razem z `pids`, a nie przez `pids_limit`
(`infra/compose.yml:45-46`). Etykiety: `platform.plane: application`, `platform.app: payments`. Dzięki temu
infra-status pokazuje te kontenery bez nowej płaszczyzny w `PLANES` (`panels/infra_admin/design.py:66`).
Usług płatności **nie** dopisujemy do allow-listy restartów (`design.py:57-60`).

### 13.7 Dev (tryb hybrydowy) w v2

`docker-compose.dev.yml` to samodzielny projekt `5sim-dev` (`docker-compose.dev.yml:19-20`). Wariant `--dev`
z §5.2, który go dokłada, przestaje więc obowiązywać. W jego miejsce `infra/compose.payments.dev.yml`
(wrapper `--dev`) na lokalnym stosie `platform`:
- sieć `payments-devpub` (172.30.38.0/24);
- `moneropay` na `127.0.0.1:5005:5000`, `tor` na `127.0.0.1:19050:9050`;
- `torrc.dev` (już istnieje) i limity dev z §4.2.

Procesy z `.venv` (`run_local.sh payments`) korzystają z bazy `5sim-dev` na 127.0.0.1:5432 i z tych dwóch
portów. W trybie dev **nie** włączamy `payments-app` w stosie `platform`. Inaczej dwa workery z dwiema
różnymi bazami faktur korzystałyby z jednego MoneroPay. Asercja C5: porty tylko na `127.0.0.1` i tylko
z `.dev.yml`.

### 13.8 Overlay v1: rekomendacja porzucenia (bramka G9)

Rekomenduję porzucić overlay v1:
- v1 służy już tylko do rollbacku (`docker-compose.yml:24`). Jego sieci nie mają stałych podsieci ani nazw
  mostów (`infra/legacy/docker-compose.v1.yml:148-154`), więc reguły `XMR_EGRESS` i asercje mostów nie
  mają czego dopasować. Utrzymanie v1 oznacza drugi zestaw plików, drugi wrapper i drugą macierz CI (§8
  pkt 1), a nikt by z nich nie korzystał;
- płatności nie mają w v1 żadnych danych, bo wszystkie wolumeny są nowe. Nie ma czego migrować;
- rollback platformy do v1 oznacza poziom 4 z §7.3, czyli płatności wyłączone. Otwarte faktury przechodzą
  do `manual_review`;
- v1 i v2 nigdy nie działają razem (`infra/compose.yml:21-23`).

Do decyzji G9 C4/C5 nie tworzą w korzeniu `docker-compose.payments*.yml`, a §1.3 i §1.6 to materiał
historyczny. Po G9 trzeba usunąć przypadki v1 z §8 pkt 1.

### 13.9 Zmiany poza overlayem (C4/C5; poza zakresem C0, tylko lista)

| Plik | Zmiana | Powód |
|---|---|---|
| `panels/infra_admin/onboarding.py:63` + test | `RESERVED_SLOTS = frozenset({1, 3, 4, 5})` | §13.4 |
| `panels/infra_admin/design.py:35-50` | sieci płatności jako opcjonalny zestaw (jak `onboarding.expected_networks`): `data-hub-pay` oraz `db` i `redis` jako jej członkowie. Bez tego strona Networks zgłosi drift (`design.py:92-95`) | design-first (`design.py:5-6`) |
| `.docs/architecture/INFRA_V2.md` §2.2 i §7.2, `infra/README.md` (tabela sieci) | nowe sieci, sloty 3-5 zarezerwowane | spójność z `design.py` |
| `infra/deploy/lib.sh:289-295`, `deploy.conf.example` | `PAYMENTS_ENV_FILE`; `COMPOSE_FILES` z overlayem | §13.2 |
| `infra/deploy/ci-compose-config.sh` | przypadek lokalny (korzeń + overlay, cztery `--env-file`) i serwerowy (`infra/compose.yml` + overlay), oba ze **wszystkimi** profilami (W-8). Atrapy `configs:` | §13.2 |
| `scripts/check_payments_compose.py` | asercje z §8 pkt 2 na nazwach v2, plus: (a) §13.5; (b) `worker-payments` i `bot` poza `data-hub`, `egress-hub`, `data-hub-shop`, `admin-hub`, `app-hub-public`; (c) `tor_egress` = {tor}, `egress-bot` = {bot}; (d) po interpolacji z atrapą każde `file:` i każde źródło bind jest absolutne i nie pochodzi ze ścieżki względnej; (e) klucze `.env.payments` są rozłączne z kluczami `infra/local/compose.env` i `.env.example` (W-5); (f) podsieci płatności mieszczą się w 172.30.28.0/22 ∪ 172.30.32.0/22 i nie pokrywają się z `infra/compose.yml` ani `infra/compose.monitoring.yml` | §13.2-§13.5 |
| `infra/host/nftables.conf.example` | `XMR_EGRESS` (§2.2), opcjonalnie `br-hub-bot` | §13.3 pkt 6 |
| `docker-compose.yml` (nagłówek) | ostrzeżenie o `--remove-orphans` i odesłanie do wrappera | §13.2 |
| `infra/test/compose.test.yml` (jeśli płatności trafią do v2test) | mosty `v2t-*` dla nowych sieci | wspólny daemon |
| `infra/payments/tor/torrc`, `torrc.dev` | **bez zmian**: adresy są zgodne | — |

### 13.10 Osiągalność: kto do kogo

Sieci Compose nie filtrują portów. „Tak” oznacza wspólną sieć **i** listener po drugiej stronie.

| Z \ Do | db / redis | moneropay :5000 | wallet-rpc :18083 | tor SOCKS :9050 | web :5000 | Internet |
|---|---|---|---|---|---|---|
| `worker-payments` | tak (`data-hub-pay`) | tak (`payments`) | **nie** | tak, .36.10 (`tor_worker`) | **nie** | **nie** (tylko przez Tor) |
| `bot` | tak (`data-hub-pay`) | **nie** (02 R-2) | nie | nie | **nie** | tak (`egress-bot`: Telegram) |
| `moneropay` | nie | — | tak, .31.10 (`wallet`) | nie | nie | **nie** (callbacki nie mają dokąd trafić) |
| `monero-wallet-rpc` | nie | **warunkowo** (`wallet`, jeśli MoneroPay słucha na 0.0.0.0; §13.3 pkt 3) | — | tak, .33.10, tylko `.onion` | nie | **nie** |
| `tor` | nie | nie | nie (RPC tylko na .31.10) | — | nie | tak (`tor_egress`). LAN i host: nftables §2.2 |
| `monerod` (`own-node`) | nie | nie | nie | nie | nie | tak (`monero_p2p`) |
| `web`, `worker`, `worker-telegram`, `scheduler`, `migrate` | tak (`data-hub`, bez zmian) | **nie** | **nie** | **nie** | bez zmian | bez zmian |
| `shop` | tak (`data-hub-shop`) | nie | nie | nie | nie | nie |
| `waf-gateway`, `mgmt-gateway`, panele | nie | nie | nie | nie | bez zmian | bez zmian |

Dodatkowo `monero-wallet-rpc` łączy się z `monerod` (`monero`, .34.10:18081) tylko w profilu `own-node`.
Etap 2 świadka-portfela dodaje połączenie `worker-payments` → `monero-wallet-rpc-witness` w `wallet_witness`.

### 13.11 Ryzyka i VERIFY dodane przez addendum

| ID | Ryzyko | Mitigacja |
|---|---|---|
| R-I13 | Panel przydzieli 172.30.28-39 aplikacji, zanim sloty zostaną zarezerwowane, i start zakończy się `Pool overlaps` | `RESERVED_SLOTS` przed pierwszym `up` overlayu; V-A3 |
| R-I14 | Goły `docker compose up -d --remove-orphans` usunie kontenery płatności | wolumeny `external`; nagłówek `docker-compose.yml`; wrapper |
| R-I15 | `--env-file` z CLI nadpisuje `include.env_file` (W-5), więc klucz platformy w `.env.payments` po cichu zmieni cały stos | asercja §13.9 (e) |
| R-I16 | Hasła DB i Redis widoczne w `docker inspect` dla `bot` i `worker-payments` (interpolacja) | `*_FILE` (Q-4) i osobne role DB (D-21) przed mainnetem |
| R-I17 | Inne sieci na hoście w 172.30.x (tu `kali-tor_management` 172.30.50.0/24, slot 8) | poza płatnościami. Sygnał dla onboardingu: decyzja właściciela |

- **V-A1:** czy `up` tworzy wyłącznie sieci z modelu bez nieaktywnych profili. W-8 sprawdzono tylko na
  modelu (`config`).
- **V-A2:** opcja nasłuchu w `moneropay -h` (§13.3 pkt 3).
- **V-A3:** żaden aktywny wniosek onboardingu nie zajmuje slotów 3-5.
- **V-A4:** łańcuch czterech `--env-file` na prawdziwym stosie. Porównać skryptem
  `compose_payments.sh config --format json` z gołym `docker compose config --format json`, bez drukowania
  wyniku. Usługi bazowe mają być identyczne poza dopisanymi kluczami.

### 13.12 Szkic `infra/compose.payments.yml` (tylko różnice względem §1.3)

```yaml
# infra/compose.payments.yml - DRAFT (04 section 13). XMR payments overlay on the v2 stack (project platform).
# Only through scripts/compose_payments.sh (env-file chain and file checks, 04 13.2). NO relative paths:
# the path base is the repo root locally and infra/ on the server, so every host path is a variable.
x-pay-hardening: &pay-hardening
  restart: unless-stopped
  init: true
  cap_drop: [ALL]
  security_opt: ["no-new-privileges:true"]
  read_only: true
  tmpfs: ["/tmp:size=16m,mode=1777"]
  logging: {driver: journald, options: {tag: "{{.Name}}"}}
  labels: {platform.plane: application, platform.app: payments}

x-hub-min-env: &hub-min-env                       # NO env_file for bot / worker-payments (D-21)
  FLASK_ENV: production
  POSTGRES_HOST: db
  POSTGRES_DB: ${POSTGRES_DB:?}
  POSTGRES_USER: ${POSTGRES_USER:?}
  POSTGRES_PASSWORD: ${POSTGRES_PASSWORD:?}
  REDIS_HOST: redis
  REDIS_PASSWORD: ${REDIS_PASSWORD:?}
  APP_ENCRYPTION_KEY: ${APP_ENCRYPTION_KEY:?}
  PAYMENTS_ENABLED: ${PAYMENTS_ENABLED:-false}
  MONERO_NETWORK: ${MONERO_NETWORK:?}

x-hub-min: &hub-min
  <<: *pay-hardening
  image: operations-hub:${HUB_TAG:?}
  pull_policy: never
  tmpfs: ["/tmp:size=64m,mode=1777"]
  depends_on:
    migrate: {condition: service_completed_successfully}
    db: {condition: service_healthy}
    redis: {condition: service_healthy}

services:
  tor:
    <<: *pay-hardening
    image: local/xmr-tor:${XMR_TOR_TAG:?}
    pull_policy: never
    volumes: ["tor_data:/var/lib/tor"]
    networks:
      tor_wallet: {ipv4_address: 172.30.33.10}   # = WALLET_TOR_PROXY and torrc SocksPort (07 V-3)
      tor_worker: {ipv4_address: 172.30.36.10}
      tor_egress: {}
  monero-wallet-rpc:
    <<: *pay-hardening
    restart: on-failure:5
    image: local/xmr-wallet-rpc:${XMR_WALLET_TAG:?}
    pull_policy: never
    environment:
      MONERO_NETWORK: ${MONERO_NETWORK:?}
      MONERO_NODES_FILE: /etc/monero/nodes.json
      MONERO_WALLET_FILE: ${MONERO_WALLET_FILE:-merchant}
      WALLET_RPC_BIND_IP: 172.30.31.10
      WALLET_TOR_PROXY: 172.30.33.10:9050       # IP literal only (07 V-3)
    configs: [{source: monero_nodes, target: /etc/monero/nodes.json}]
    secrets: [xmr_wallet_rpc_password, xmr_wallet_password]
    volumes: ["wallet_data:/wallet"]
    networks:
      wallet: {ipv4_address: 172.30.31.10}
      tor_wallet: {ipv4_address: 172.30.33.20}
      monero: {ipv4_address: 172.30.34.20}
    depends_on: {tor: {condition: service_healthy}}
  moneropay:                                      # image digest, options and healthcheck: 1.3, 1.5, 13.3 item 3
    networks:
      payments: {ipv4_address: 172.30.30.10}
      wallet: {ipv4_address: 172.30.31.20}
  worker-payments:
    <<: *hub-min
    profiles: [payments-app]
    command: ["flask", "jobs", "worker", "--queue", "payments"]
    environment:
      <<: *hub-min-env
      FLASK_SECRET_KEY: ${WORKER_PAYMENTS_FLASK_SECRET_KEY:-}   # W-7: the app refuses an empty key
      MONEROPAY_URL: http://moneropay:5000
      MONERO_NODES_FILE: /etc/monero/nodes.json
      MONERO_SECRETS_DIR: /run/secrets
      MONERO_TOR_SOCKS: socks5h://172.30.36.10:9050
    configs: [{source: monero_nodes, target: /etc/monero/nodes.json}]
    networks: [data-hub-pay, payments, tor_worker]  # never data-hub, egress-hub, data-hub-shop
    healthcheck: {disable: true}                    # no listener (like worker)
  bot:
    <<: *hub-min
    profiles: [payments-bot]
    environment:
      <<: *hub-min-env
      HUB_ROLE: bot
      FLASK_SECRET_KEY: ${BOT_FLASK_SECRET_KEY:-}
      PUBLIC_BASE_URL: ${PUBLIC_BASE_URL:-}
    networks: [data-hub-pay, egress-bot]            # not egress-hub: web:5000 is reachable there (13.3)
  monerod:
    profiles: [own-node]
    networks:
      monero: {ipv4_address: 172.30.34.10}
      monero_p2p: {}
  db:    {networks: [data-hub-pay]}               # appended to data-hub, data-hub-shop (W-1)
  redis: {networks: [data-hub-pay]}
  web:       {environment: {PAYMENTS_ENABLED: "${PAYMENTS_ENABLED:-false}", MONERO_NETWORK: "${MONERO_NETWORK:?}"}}
  worker:    {environment: {PAYMENTS_ENABLED: "${PAYMENTS_ENABLED:-false}", MONERO_NETWORK: "${MONERO_NETWORK:?}"}}
  scheduler: {environment: {PAYMENTS_ENABLED: "${PAYMENTS_ENABLED:-false}"}}

configs:
  monero_nodes: {file: "${XMR_NODES_HOST_FILE:?absolute path}"}
secrets:
  xmr_wallet_rpc_password: {file: "${XMR_SECRETS_DIR:?absolute path}/xmr_wallet_rpc_password"}
  xmr_wallet_password:     {file: "${XMR_SECRETS_DIR:?}/xmr_wallet_password"}

networks:                                         # subnets and bridges: table in 13.4
  egress-bot:   {internal: false, driver_opts: {com.docker.network.bridge.name: br-hub-bot, com.docker.network.bridge.enable_icc: "false"}, ipam: {config: [{subnet: 172.30.28.0/24}]}}
  data-hub-pay: {internal: true,  driver_opts: {com.docker.network.bridge.name: br-hub-pay},    ipam: {config: [{subnet: 172.30.29.0/24}]}}
  payments:     {internal: true,  driver_opts: {com.docker.network.bridge.name: br-xmr-pay},    ipam: {config: [{subnet: 172.30.30.0/24}]}}
  wallet:       {internal: true,  driver_opts: {com.docker.network.bridge.name: br-xmr-wal},    ipam: {config: [{subnet: 172.30.31.0/24}]}}
  tor_egress:   {internal: false, driver_opts: {com.docker.network.bridge.name: br-xmr-toregr, com.docker.network.bridge.enable_icc: "false"}, ipam: {config: [{subnet: 172.30.32.0/24}]}}
  tor_wallet:   {internal: true,  driver_opts: {com.docker.network.bridge.name: br-xmr-torwal}, ipam: {config: [{subnet: 172.30.33.0/24}]}}
  monero:       {internal: true,  driver_opts: {com.docker.network.bridge.name: br-xmr-node},   ipam: {config: [{subnet: 172.30.34.0/24}]}}
  monero_p2p:   {internal: false, driver_opts: {com.docker.network.bridge.name: br-xmr-p2p},    ipam: {config: [{subnet: 172.30.35.0/24}]}}
  tor_worker:   {internal: true,  driver_opts: {com.docker.network.bridge.name: br-xmr-torwrk}, ipam: {config: [{subnet: 172.30.36.0/24}]}}

volumes:
  wallet_data:    {external: true, name: "${XMR_WALLET_VOLUME:?e.g. xmr_wallet_stagenet}"}
  moneropay_data: {external: true, name: "${MONEROPAY_VOLUME:?e.g. xmr_moneropay_stagenet}"}
  tor_data: {}
  monerod_data:   {name: "${MONEROD_VOLUME:-xmr_monerod_stagenet}"}
```
