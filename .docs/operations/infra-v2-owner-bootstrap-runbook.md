# Owner Bootstrap Runbook — produkcyjne wdrożenie stacku `infra/` (INFRA_V2)

> **Status:** konsolidacja wykonawcza. Źródłem prawdy pozostają pliki kanoniczne (patrz §Źródła);
> ten dokument porządkuje je w kolejność z bramami i dodaje cutover `v2test → prod`.
> **Cel:** postawić realny, WAF-fronted stack za `hub-admin.internal` (i `waf.internal`,
> `infra.internal`), a dopiero po jego weryfikacji usunąć testowy `v2test`.

## 0. Granice odpowiedzialności (twarde)

Per `ai-engineering/canonical/policies/agent-security-policy.md`, `infra/README.md` (l. 105, 131),
nagłówek `infra/install-local.sh` (l. 4–16) i INFRA_V2 §9:

- **OWNER (Ty), na hoście:** tworzenie sekretów, PKI, WireGuard/nftables, Cloudflare, wszystko, co
  wpływa na dostępność i bezpieczeństwo. **Sekrety tworzy owner, nigdy agent**, bez pojawiania się
  wartości na ekranie ani w historii powłoki.
- **AGENT (ja):** walidacja (`aie …`), przegląd configów (nginx/compose/Dockerfile), skrypty
  nie-sekretne, ten runbook, pomoc przy `platform.env` (bez sekretów), przegląd smoke/rollback.
  **Nie** tworzę sekretów, **nie** generuję PKI, **nie** stawiam produkcji, **nie** burzę `v2test`
  bez Twojej zgody.

`infra/install-local.sh` **nie jest** instalatorem produkcyjnym — podnosi tylko testowy projekt
`v2test` z atrapami. Produkcja = ten runbook + `infra/deploy/*`.

## 1. Wymagania wstępne

- Hardened host (Debian 13), Docker, `wireguard-tools`, `nftables`, `openssl`, konto Cloudflare + tunnel.
- Zbudowane obrazy: `operations-hub:$HUB_TAG`, `waf-gateway:$WAF_TAG`, `platform-panels:$PANEL_TAG`.
- `infra/platform.env` (gitignored, **bez sekretów**): `HUB_TAG`, `WAF_TAG`, `PANEL_TAG`,
  `POSTGRES_DB`, `POSTGRES_USER`, `WAF_KEY_ID`, `WAF_MODE` (domyślnie `monitor`), `WG_ADDR`,
  `INFRA_ALLOW_RESTARTS` (domyślnie 1), `PUBLIC_HOST` (D12), `HUB_PG_VOLUME`, `HUB_BACKUPS_VOLUME`,
  a z overlayem monitoringu `JOURNAL_GID`. Na VPS deploy czyta go jako `/etc/platform/platform.env`
  (`infra/deploy/deploy.conf.example`).
- `../.env` (sekrety aplikacji huba) — Twoje realne wartości, w tym `TELEGRAM_API_ID/HASH`
  i `FIVESIM_API_KEY`. `POSTGRES_PASSWORD`/`REDIS_PASSWORD` muszą być równe `hub_db_password`/
  `hub_redis_password` (niżej).

## 2. Sekrety (inwentarz — tworzy OWNER)

Wszystkie w `infra/secrets/<name>` na hoście: katalog `0700 root`, pliki `0444`, **jedna wartość,
bez końcowego newline**, znaki `[A-Za-z0-9_-]`, ≥ 32 znaki (o ile nie zaznaczono inaczej).
Pełna tabela czytelników/wymagań: `infra/README.md` §Secrets (l. 111–129). Generatory
(nie-sekretne, bez pokazywania wartości) — wprost z README (l. 133–144):

```bash
cd infra && install -d -m 0700 secrets && umask 0222
for n in waf_db_password waf_panel_db_password waf_publisher_db_password event_sink_db_password \
         infra_admin_db_password waf_redis_gateway_password waf_redis_publisher_password \
         waf_redis_panel_password waf_redis_sink_password waf_panel_secret_key \
         infra_admin_secret_key infra_status_token; do
  [ -e "secrets/$n" ] || openssl rand -hex 32 | tr -d '\n' > "secrets/$n"
done
for n in waf_panel_fernet_key infra_admin_fernet_key; do
  [ -e "secrets/$n" ] || openssl rand -base64 32 | tr '+/' '-_' | tr -d '\n' > "secrets/$n"
done
```

Osobno, ręcznie: `tunnel_token` (z panelu Cloudflare), `hub_db_password`/`hub_redis_password`
(**równe** `POSTGRES_PASSWORD`/`REDIS_PASSWORD` z `../.env`), oraz `waf_config_signing_key`
(krok 4). Rotacja: README l. 146–150.

## 3. Bootstrap — fazy (owner), z bramami

Kolejność i komendy z `infra/README.md` §Bootstrap runbook (l. 152–206). Każda faza jest Twoim krokiem.

1. **Host (faza 0):** `scripts/backup.sh`; nftables (`host/nftables.conf.example`, ustaw `PUB_IF`),
   WireGuard (`wireguard/wg0.conf.example`), sshd na `10.66.0.1`, `host/docker-after-wg.conf`,
   `host/docker-daemon.json`, limity journald. Wszystko robi `host/bootstrap-debian13.sh`
   (domyślnie dry-run). **Testuj z sesji konsolowej** (nie przez SSH, które może się odciąć).
2. **WireGuard — dodanie peera:** na urządzeniu `wg genkey | tee priv | wg pubkey`; na hoście
   `[Peer]` z `AllowedIPs = 10.66.0.NN/32` (kolejny wolny od .10), `wg genpsk`,
   `wg syncconf wg0 <(wg-quick strip wg0)`, wpis do `/etc/platform/wg-peers.map`.
3. **Sekrety:** §2 powyżej + `tunnel_token` + `hub_*` (= `../.env`).
4. **Klucz podpisu (D4):** na zaufanej maszynie poza repo:
   `python -m panels.waf_panel.keys generate --out-dir <dir> --key-id <id>` → `<id>.pem` do
   `infra/secrets/waf_config_signing_key` (0444), commit `<id>.pub` jako `waf/keys/<id>.pub`,
   ustaw `WAF_KEY_ID=<id>`, przebuduj obraz gatewaya.
5. **PKI (D3):** wg `infra/pki/README.md` — server CA (name-constrained na `.internal`), osobne
   client CA, certyfikat serwera (CSR), **jeden certyfikat na osobę/urządzenie**, `export-mgmt`
   do `infra/mgmt/tls/` (`server.key` uid 65534, 0400). Zainstaluj `server-ca.crt` i `.p12` na
   urządzeniach, wpisy hosts z `wireguard/client.conf.example`.
6. **Host status:** `host/platform-status.sh` + unity + `/etc/platform/*`,
   `systemctl enable --now platform-status.timer`.
7. **Obrazy:** `docker build -f waf/docker/Dockerfile -t waf-gateway:$WAF_TAG .`,
   `docker build -f panels/Dockerfile -t platform-panels:$PANEL_TAG .`, hub jak dotąd.
8. **WAF control + panele (fazy 3–4):**
   `docker compose --env-file infra/platform.env -f infra/compose.yml up -d waf-db waf-redis`
   → `up panels-migrate` (one-shot; **musi zakończyć się 0**)
   → `up -d event-sink waf-publisher waf-panel infra-status socket-proxy infra-admin mgmt-gateway`
   → następnie usługi huba (`migrate`, potem `web shop worker worker-telegram scheduler`).
   **DATA SAFETY (README l. 201–206):** wolumen bazy huba to istniejący external volume — **nigdy**
   nie uruchamiaj `db` tego stacku i starego stacku jednocześnie. Zrób backup `waf_db_data`
   (`TARGET=waf DB_CONTAINER=platform-waf-db-1 bash scripts/backup.sh`) i huba
   (`DB_CONTAINER=platform-db-1 bash scripts/backup.sh`) **przed fazą 4** i przetestuj restore do bazy scratch.
9. **Pierwszy owner per panel** (TTY, hasło przez getpass, TOTP w przeglądarce przy 1. logowaniu):
   `docker compose -f infra/compose.yml exec waf-panel python -m panels.waf_panel.cli create-owner --email <e-mail>`
   oraz analogicznie `infra-admin` / `panels.infra_admin.cli`. Owner huba — przez `/setup` (kod z `flask setup code`).
10. **Weryfikacja z ZEWNĄTRZ WireGuarda:** 443/80 i `10.66.0.1` zamknięte; z peera **bez** certyfikatu
    klienta połączenie odrzucone (444) **przed** jakąkolwiek stroną logowania.
11. **Monitoring (D9):** `sudo bash infra/monitoring/integration/secrets.sh` + token/chat bota Telegram
    ręcznie; role monitor (`{hub,waf}-monitor-role.sql`); `up -d` z `-f compose.monitoring.yml`;
    odpal jeden testowy alert.
12. **Backupy (D10):** `.docs/operations/backup-and-restore.md` (bucket z wersjonowaniem/object lock,
    hasło restic w dwóch bezpiecznych miejscach, `infra/backup/install.sh --enable`).

## 4. Walidacja (bramy — może odpalić agent)

Z korzenia repo (`infra/README.md` §Validate, l. 237–255). Silnik ładuje `../.env` i pliki sekretów,
a **agent nie czyta `.env`** — więc agent waliduje na kopii z atrapami (trik z README l. 249–255).

```bash
python3 ai-engineering/bin/aie compose audit infra/compose.yml
python3 ai-engineering/bin/aie nginx lint infra/mgmt/nginx.conf
python3 ai-engineering/bin/aie nginx lint infra/gateway/waf.conf --map /etc/openresty/infra=infra/gateway
python3 ai-engineering/bin/aie dockerfile audit panels/Dockerfile
python3 ai-engineering/bin/aie config audit --fail-on high
bash -n infra/pki/pki.sh infra/host/platform-status.sh infra/waf-db/initdb/10-roles.sh && sh -n infra/waf-redis/start.sh
nft -c -f infra/host/nftables.conf.example
```

Zaakceptowane znane wyniki (nie blokują): CRITICAL `docker-socket` na `socket-proxy` (wyjątek
ownera D1), MEDIUM `lua-package-path`/LOW `server-tokens` na fragmentach gatewaya — README §Known audit results.

## 5. Cutover `v2test → prod` i teardown (kolejność z tej sesji: najpierw realny, potem usuń v2test)

1. Postaw prod (§3) i **zweryfikuj** (§3 krok 10 + smoke §6). `hub-admin.internal`/`waf.internal`/
   `infra.internal` muszą działać przez **produkcyjny** `mgmt-gateway` (mTLS).
2. Zaloguj się do panelu huba przez `hub-admin.internal`; potwierdź w `/settings/`, że
   „Telegram API ID and hash are set: OK" (bo prod czyta realny `../.env`).
3. **Dopiero teraz** usuń testowy `v2test` (wybrane: pełny teardown z wolumenami):
   ```bash
   V2TEST_DIR=/tmp/user/1000/v2test-infra infra/install-local.sh down --purge
   # jeśli zostaną wolumeny docelowego projektu testowego:
   sg docker -c "docker compose -p v2test down -v --remove-orphans"
   ```
   Uwaga: to **nieodwracalne** (bazy/stan `v2test` znikają) i odcina `hub-admin.internal` od stacku
   testowego — dlatego robimy to po tym, jak prod już ten adres obsługuje.

## 6. Bieżące release/rollback (po bootstrapie)

Skrypty `infra/deploy/*` (oznaczone „PROPOSED"; patrz `.docs/operations/deploy-and-rollback.md`,
INFRA_V2_CONTRACTS D11). Konfiguracja: `/etc/platform/deploy.conf` (`deploy.conf.example`).

```bash
infra/deploy/preflight.sh [<tag>]                 # read-only: dysk, compose config, sekrety po nazwie, wg0, PUBLIC_HOST
infra/deploy/deploy.sh <tag> --manifest <file|->  # [--first-deploy] [--dry-run]; lock→preflight→pull→data up→backup→migracje→up→health→smoke; auto-rollback 6–7
infra/deploy/smoke.sh [<tag>]                     # read-only GET: gateway /healthz (Host: $PUBLIC_HOST), /readyz shop+web, /healthz paneli
infra/deploy/rollback.sh previous [--dry-run]     # tylko obrazy; migracje forward-only → przy niezgodności schematu: restore backupu
```

Exit-kody i semantyka auto-rollbacku: nagłówki tych skryptów. Migracje są **forward-only** —
niekompatybilny rollback schematu wymaga restore z backupu (`.docs/operations/backup-and-restore.md`).

## 7. Co mogę zrobić teraz jako agent (bez przekraczania granicy)

- Odpalić audyty z §4 na kopii z atrapami i zraportować wyniki.
- Przejrzeć/poprawić `infra/platform.env` (bez sekretów), `mgmt/nginx.conf`, `gateway/waf.conf`,
  `compose.yml`/overlaye, `host/nftables.conf.example`.
- Przygotować dalsze procedury (monitoring, backup-restore) i checklisty.
- **Nie**: tworzyć sekretów/PKI, stawiać prod, odpalać teardown `v2test` bez Twojej zgody.

Równolegle: logowanie kont Telegram działa już teraz na realnym buildzie `http://127.0.0.1:5000`
(nie trzeba czekać na całą produkcję).

## 8. infra v2 jako główny build lokalny (promocja — 2026-12-12)

Decyzja ownera: **infra v2 jest głównym buildem lokalnym** (stary pojedynczy stack `:5000` z
`docker-compose.yml` nie jest już podstawowym środowiskiem; w chwili promocji nie działał).

**Zrobione (agent, bez sekretów):**
- Obrazy przetagowane `:v2test` → `:latest` (`operations-hub`, `waf-gateway`, `platform-panels`) —
  `:latest` wskazuje teraz na zmodernizowany build infra v2 (bazy przypięte po digeście, §7 modernizacji).
- Stack uruchomiony i healthy jako projekt `v2test` (de facto jedyne działające środowisko).

**Durable real hub (owner dokleja 1× realne creds — reszta jest trwała):**
`hub.env` w `$V2TEST_DIR` jest STABILNY — `cmd_prepare` (infra/test/run.sh) jest no-opem, gdy istnieje
`$V2TEST_DIR/.prepared`, więc `up`/`up --rebuild` go nie regeneruje; regeneruje go tylko świeży
`prepare` lub `down --purge`. Jego `APP_ENCRYPTION_KEY` jest stały → sesje Telegrama przetrwają
restarty. Dane huba leżą w trwałym wolumenie `v2test_postgres_data`. Aby hub za `hub-admin.internal`
logował REALNE konta:
1. Owner dokleja realne klucze do `hub.env` (wartości nigdy przez agenta ani w historii):
   ```bash
   printf 'TELEGRAM_API_ID=<id>\nTELEGRAM_API_HASH=<hash>\nFIVESIM_API_KEY=<key>\n' \
     >> /tmp/user/1000/v2test-infra/hub.env        # FIVESIM opcjonalnie; APP_ENCRYPTION_KEY już jest
   ```
2. Recreate huba, by podchwycił env (compose wykrywa zmianę env_file i odtwarza kontenery):
   ```bash
   sg docker -c "V2TEST_DIR=/tmp/user/1000/v2test-infra infra/install-local.sh up"
   ```
3. Sprawdź `https://hub-admin.internal/settings/` → „Telegram API ID and hash are set: OK".

**Caveaty trwałości i bezpieczeństwa:**
- **Nie** uruchamiaj starego stacku `:5000` (`docker-compose.yml`) równolegle — celuje w zewnętrzny
  wolumen `5sim-api_postgres_data`; dwa serwery PostgreSQL na jednym katalogu danych = korupcja. infra
  v2 (tryb v2test) używa własnego `v2test_postgres_data`; trzymaj jeden stack naraz.
- **Nie** rób `down --purge` — kasuje `hub.env` (klucz szyfrowania) i materiał scratch → utrata kont/sesji.
- Plan WAF/panele działa na **wygenerowanych sekretach testowych** (run.sh), nie na realnym PKI.
  Pełna produkcja (realne PKI/mTLS, WireGuard, Cloudflare, realne sekrety) to nadal owner bootstrap z
  §3 — osobny, owner-only.

## Źródła (kanoniczne)

- `infra/README.md` — §Secrets, §Bootstrap runbook, §Validate, §Docker socket (D1), §Rollout mapping
- `infra/pki/README.md`, `infra/pki/pki.sh` — PKI (owner-run, poza repo)
- `infra/deploy/{preflight,deploy,smoke,rollback,ssh-gate,lib,manifest}.sh`, `deploy.conf.example`
- `infra/CLOUDFLARE.md` — ścieżki do originu, checklist dashboardu
- `.docs/architecture/INFRA_V2.md`, `INFRA_V2_CONTRACTS` (D1–D12), `.docs/architecture/ADR.md`
- `.docs/operations/backup-and-restore.md`, `.docs/operations/deploy-and-rollback.md`
- `ai-engineering/canonical/policies/agent-security-policy.md` — granica agent/owner
- `infra/install-local.sh` — tylko lokalny/testowy `v2test` (NIE produkcja)
