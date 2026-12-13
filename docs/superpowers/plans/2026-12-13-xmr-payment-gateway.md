# Plan implementacji: bramka płatności XMR i bot sprzedażowy Telegram

> **Plik docelowy:** `docs/superpowers/plans/2026-12-13-xmr-payment-gateway.md`
> **Status:** plan do akceptacji właściciela, 2026-12-13. Kodu nie zmieniono. Plan powstał w trybie tylko do odczytu, po commitach `67bdccc` i `41f6dcc`.
> **Źródła:** master `docs/superpowers/specs/2026-12-12-xmr-payment-gateway-design.md` (rewizja 3; **§21 ma pierwszeństwo** przed §0–§20) oraz szkice `docs/superpowers/specs/xmr/01…06`, `AGENTS.md` i `CLAUDE.md`.
> **Decyzje właściciela z 2026-12-13:** zaakceptowane D-1, D-2', D-3, D-4, D-5, D-7, D-8, D-9, D-10, D-11, D-12, D-13, D-15, D-16, D-17, D-18, D-19, D-20, D-21 i D-22. Przy D-6 nie dochodzi żadna zależność, bo koder PNG piszemy sami. XMR Checkout i API XMRBazaar są poza MVP. XMRBazaar dostaje wyłączony konektor i ręczne zamówienia.
> **Konwencja:** proza po polsku, identyfikatory po angielsku. **[Z]** oznacza założenie albo niewiadomą do sprawdzenia przy implementacji. **[PROP]** oznacza nazwę pliku lub funkcji, której specyfikacja nie przesądza. To moja propozycja i implementujący może ją zmienić, jeśli zachowa kontrakt.

---

## 0. Zasady wykonania (obowiązują w każdym zadaniu)

1. **TDD.** Najpierw piszemy wymienione testy i sprawdzamy, że są czerwone. Potem implementacja, potem zielone testy. Testy nie łączą się z siecią: nie ma prawdziwego MoneroPay, Telegrama, węzłów Monero ani xmrbazaar.com. Używamy atrap.
2. **Koniec każdego zadania** przechodzi przez skill `verify-before-reporting`: przegląd `git diff`, ruff, mypy, pytest na zakresie zadania i raport z listą tego, czego nie sprawdzono. Nigdy nie piszemy „przeszło” bez uruchomienia.
3. **Zmiany schematu** robimy wyłącznie przez skill `safe-schema-change`. Nie edytujemy migracji, która była już gdziekolwiek zastosowana. Przed każdym downgrade na danych uruchamiamy `bash scripts/backup.sh`.
4. **Konwencje projektu:**
   - teksty UI przez `t("key")`, z kluczami w `app/i18n/pl.json` **i** `app/i18n/en.json`;
   - każda trasa panelu i `/api/v1` ma `require("<perm>")`;
   - mutacje mają CSRF, same-origin i `audit.record(...)`;
   - sekrety tylko przez `app/common/crypto.py` (Fernet);
   - praca w tle to joby `@handler` z kluczem idempotencji;
   - ruch wychodzący tylko przez `app/services/outbound.py`;
   - zero `float` w `app/services/payments/**` i `app/services/orders.py`.
5. **Jeden plik, jeden autor naraz.** Dwa agenty implementacyjne nigdy nie edytują równolegle tego samego pliku. Pliki wspólne serializujemy w kolejności zadań. Są to: `app/models.py`, `app/config.py`, `app/jobs/handlers.py`, `app/jobs/scheduler.py`, `app/services/outbound.py`, `app/services/orders.py`, `app/services/payments/orchestrator.py`, `app/services/delivery.py` oraz oba pliki `app/i18n/*.json`. Każde zadanie wymienia swoje pliki, a kolumna „Równolegle z” bierze to pod uwagę.
6. **Commity robi tylko właściciel albo sesja główna na jego wyraźną prośbę.** Agenty nie commitują. Jedno zadanie to w przybliżeniu jeden PR.
7. **Sieć, Docker i dane.** Każdy ruch do sieci Monero lub Tor, każde pobranie obrazu lub archiwum Monero i każde uruchomienie stosu testowego `v2test` to bramka właściciela (§5). Destrukcyjne polecenia Docker i bazy danych wymagają zgody (`AGENTS.md`).
8. **Bez sekretów w logach, jobach i audycie.** Nie trafiają tam tokeny `/d/` ani `/o/`, adresy zwrotów ani dane logowania węzłów. `tx_hash` i adresy w logach skracamy do postaci `8…8`.

---

## 1. Stan wyjściowy (sprawdzony w repozytorium 2026-12-13)

- **HEAD = `41f6dcc`, poprzedni `67bdccc`.** `flask db heads` = `0013` (`migrations/versions/0013_file_product.py`). Płatności dostają `0014` z `down_revision='0013'`.
- **Zadanie 0.6 (P-1) jest ZROBIONE.** Commit właściciela `67bdccc` przełączył `app/common/ratelimit.py` na `EXPIRE … NX` (stałe okno) i dodał `tests/test_ratelimit.py`. Cały `tests/` przeszedł. Plan nie dodaje już parametru `fixed=` z 02 §7.1, bo stałe okno jest teraz domyślne dla wszystkich wywołań.
- **Znany błąd przed planem (nie nasz):** `mypy` zgłasza `app/services/delivery.py:579: Name "payload" already defined on line 575 [no-redef]`. Jest w zacommitowanym kodzie z pracy nad dostawą plików. Rozwiązuje go zadanie wstępne **0.8**, a nie zadania płatności.
- **Infrastruktura v2 jest już głównym stosem.** Od `67bdccc` główny `docker-compose.yml` to `include` dla `infra/compose.yml` i `infra/local/compose.local.yml` (projekt `platform`). Stos v1 leży w `infra/legacy/docker-compose.v1.yml`, a `docker-compose.dev.yml` to samodzielny projekt `5sim-dev`.
  - Szkic 04 celuje głównie w overlay v1 (`docker-compose.payments.yml`) i tylko opisuje lustro v2 (`infra/compose.payments.yml`, 04 §1.7). Faza 3 zaczyna się więc od decyzji 3.0.
  - Polecenie bazy z `CLAUDE.md` (`-f docker-compose.yml -f docker-compose.dev.yml up -d db redis`) jest **nieaktualne**. Obecnie działa `docker compose -f docker-compose.dev.yml up -d`, zgodnie z nagłówkiem tego pliku. Aktualizacja `CLAUDE.md` należy do właściciela.
- **`waf/apps/apps.example.json` (`41f6dcc`)** jest teraz sformatowany wielowierszowo i ma więcej aplikacji niż `waf/apps/apps.json`. Szkic 05 §2.1 zakładał identyczną treść obu plików, więc zadanie 7.1 musi to uwzględnić.
- **Pliki cudzych prac, których żadne zadanie płatności nie edytuje:**
  - `app/services/file_delivery.py`, `tests/test_file_delivery.py`, `app.css` (katalog główny), `app/services/operations.py` (zacommitowane w `67bdccc`, ale należą do innych prac);
  - przeniesienia skryptów instalacyjnych, niezacommitowane w drzewie roboczym: `D install.sh`, `inst.sh`, `5sim_infra_bootstrap.sh`, `configure-5sim-homearpa-lab.sh`, `repair-backup-install.sh` oraz nowe pliki `?? scripts/install.sh`, `scripts/inst.sh` i pozostałe;
  - stos platformy: `infra/local/*`, `infra/lib/*`, `infra/legacy/*` i `infra/compose.yml`. Zmieniamy je tylko w zadaniu 3.5 i tylko w uzgodnieniu z właścicielem stosu, jeśli decyzja 3.0 tego wymaga.

---

## 2. Polecenia weryfikacji (wspólne dla zadań)

```bash
# Lint i typy (CLAUDE.md). Do czasu zadania 0.8 jedyny dopuszczalny błąd mypy to znany delivery.py:579.
.venv/bin/ruff check . && .venv/bin/mypy app

# Jednorazowa baza testowa (wzorzec działający na tej maszynie). <N>/<port> unikalne per zadanie, np. xmr-t11 / 55411
sg docker -c "docker run -d --rm --name xmr-t<N> -e POSTGRES_USER=appuser -e POSTGRES_PASSWORD=testpw -e POSTGRES_DB=appdb_test -p 127.0.0.1:<port>:5432 postgres:16-alpine"
# PYTEST = poniższy prefiks (conftest czyści <POSTGRES_DB>_test, czyli appdb_test)
POSTGRES_HOST=localhost POSTGRES_PORT=<port> POSTGRES_USER=appuser POSTGRES_PASSWORD=testpw POSTGRES_DB=appdb \
  .venv/bin/python -m pytest -q tests/<plik>.py
# Pełna regresja przed oddaniem zadania:
POSTGRES_HOST=localhost POSTGRES_PORT=<port> POSTGRES_USER=appuser POSTGRES_PASSWORD=testpw POSTGRES_DB=appdb \
  .venv/bin/python -m pytest -q tests/
sg docker -c "docker stop xmr-t<N>"          # kontener --rm usuwa się sam

# Migracje na bazie jednorazowej (zadania schematu):
POSTGRES_HOST=localhost POSTGRES_PORT=<port> POSTGRES_USER=appuser POSTGRES_PASSWORD=testpw POSTGRES_DB=appdb_test \
  FLASK_APP=wsgi .venv/bin/flask db upgrade
POSTGRES_HOST=localhost POSTGRES_PORT=<port> POSTGRES_USER=appuser POSTGRES_PASSWORD=testpw POSTGRES_DB=appdb_test \
  FLASK_APP=wsgi .venv/bin/flask db heads

# WAF / ai-engineering (aie)
python3 ai-engineering/bin/aie test lua
python3 ai-engineering/bin/aie waf rules-validate waf/rules/core.json --fail-on medium
python3 ai-engineering/bin/aie waf score-test --mode monitor   # oraz --mode challenge, --mode enforce
python3 ai-engineering/bin/aie waf fp-report
python3 ai-engineering/bin/aie waf fixtures validate --file waf/fixtures/benign.json   # i attacks.json
python3 ai-engineering/bin/aie check && python3 ai-engineering/bin/aie test all && python3 ai-engineering/bin/aie config audit --fail-on high
# Docker (statycznie)
python3 ai-engineering/bin/aie compose audit <plik> ; python3 ai-engineering/bin/aie dockerfile audit <plik> --fail-on high
```

W opisach zadań `PYTEST tests/x.py` oznacza prefiks z bloku wyżej.

---

## 3. Graf zależności i tory równoległe

```
0.6 ✔ ─┐
0.7 (spike, bramka G-NET1) ─────────────────────────────────────────────► wpływa na 4.4 / 12.5
0.8 (mypy) ─► 1.2, 6.1
0.9 (ADR-020, dokumentacja) ─ niezależne
1.1 (modele + 0014) ─┬─► 1.2 ─────────────────────────────┐
                     ├─► 1.3 ─┬─► 1.5 ─┐                  │
                     ├─► 1.4 ─┘        │                  │
                     └─► 1.6 (po 1.3)  │                  │
2.1, 2.2, 2.3, 2.4 (po 1.1/1.3) ───────┤                  │
3.0 (decyzja) ─► 3.4 ─► 3.5 ─► 3.6 (G-NET2)               │
2.3 ─► 3.1 ; 3.2 ─► 3.3 ─► 4.3 ─► 4.4                     │
1.5 + 2.2 ─► 4.1 ─► 4.2 ;  0.8 + 1.1 + 2.2 ─► 6.1 ─► 6.2 (po 4.1)
4.2 + 4.4 + 6.2 ─► 4.5 ─► 4.6 ─► 6.3 ─► 4.7 (e2e stagenet, G-NET2)
6B.0 ─► 6B.1 ─► 6B.2 ─► 6B.3a/6B.3b ─► 6B.4 ─► 6B.5 ─► 6B.6 (G-BOT)
8.1/8.2 ─► 8.3 ─► 8.4 ─► 8.5 ; 11.1 ─► 11.2 ; 7.0 ─► 7.1 (G-WAF1) ─► 7.2 ─► 7.3/7.4 ─► 7.5 ─► 7.6
10.1 ─► 10.2 ; 12.x na końcu (G-MAIN)
```

**Uwaga o kolejności.** Numery faz to grupy logiczne z mastera §17 i §21.6. O wykonaniu decyduje graf. Dwa zadania z fazy 6 muszą wejść **przed** zadaniem 4.5: `_build_link` (6.1) i `orders.fulfill` z handlerem `order.fulfill` (6.2). Powód: `orders.apply_invoice_outcome('paid')` tworzy job `order.fulfill`, a `create_job` odrzuca nieznany typ joba (`app/jobs/core.py`, `HANDLERS`). Ta sama zasada działa przy `bot.notify`. W fazach 4–5 hook `notify_customer` tworzy job tylko dla zamówień `channel='telegram'`. Przed fazą 6B takie zamówienia nie powstają, bo nie ma bota. Handler `bot.notify` dochodzi w 6B.4.

**Tory, które mogą biec równolegle** (różne pliki):
- **A (backend, dane):** 1.1, potem równolegle 1.2, 1.3 i 1.4. 1.6 startuje po 1.3, a 1.5 po 1.3 i 1.4.
- **B (backend, wspólne):** 2.1 (`auth.py`), 2.2 (`notify.py`) i 2.4 (nowe pliki) równolegle. 2.3 zaczyna się po 1.3, bo zmienia `config.py`.
- **C (infra):** 3.0, 3.4 i 3.5 obok torów A i B. Pliki są rozłączne z `app/`, poza `scripts/run_local.sh` w 3.5.
- **D (WAF):** 7.0 może ruszyć wcześnie, równolegle z fazami 4–6, bo dotyka tylko `waf/`, `ai-engineering/` i `panels/`. Zmiana `gunicorn.conf.py` (7.0b) też może iść wcześnie.

---

## 4. Fazy i zadania

### Faza 0: przygotowanie

#### 0.6 Poprawka P-1 `ratelimit.hit` (stałe okno), **ZROBIONE** (`67bdccc`)
- Zmiana `app/common/ratelimit.py` (`EXPIRE … NX`) i nowy `tests/test_ratelimit.py`. Cały `tests/` był zielony.
- Konsekwencje dla planu: limity bota (02 §7.2) i step-up (01 §5.2) używają zwykłego `ratelimit.hit(...)` bez nowego parametru. Ryzyko R-7 z 05 (blokada strony `/o/` z meta-refresh) maleje: przy 120 trafieniach na 300 s i odświeżaniu co 15 s jest to 20 trafień na okno.

#### 0.7 Spike V-1/V-4 (+ V-2), **S–M**, bramka **G-NET1** (zgoda na ruch stagenet przez Tor)
- **Cel:** zamknąć dwie krytyczne niewiadome z 03 §10, zanim powstanie kod świadka.
  - **V-1:** czy `wallet2` sam liczy hash tx i bloku z bloba dostarczonego przez węzeł. Odpowiedź z lektury kodu przypiętej wersji Monero (`src/wallet/wallet2.cpp`, ścieżki `process_new_blockchain_entry` i `pull_blocks`) **[Z: konkretne funkcje do potwierdzenia w lekturze]**.
  - **V-4:** czy publiczne węzły stagenet `--restricted-rpc` odpowiadają na `get_block` (M1) i `/get_transactions` (M2) przez Tor.
  - **V-2 (opcjonalnie):** format endpointu i uwierzytelnienia NOWNodes oraz lista metod (pod D-12).
- **Pliki:** brak zmian w kodzie. Wynik dopisuje sesja główna jako kolumnę „Wynik (2026-12-xx)” w tabeli `docs/superpowers/specs/xmr/03-monero-node-access.md` §10.
- **Kroki (tylko po zgodzie właściciela):**
  1. Lokalny klient Tor właściciela, bez instalacji przez agenta.
  2. `curl --socks5-hostname 127.0.0.1:9050 -H 'Content-Type: application/json' -d '{"jsonrpc":"2.0","id":"0","method":"get_info"}' http://<onion>:38089/json_rpc`, potem `get_block {"height":H}`, potem `POST /get_transactions {"txs_hashes":[…],"prune":true}`. Robimy to na co najmniej 3 węzłach różnych operatorów z monero.fail (stagenet) i zapisujemy tylko kody, pola i czasy.
  3. Lektura kodu Monero dla V-1.
- **Gotowe gdy:** V-1 i V-4 mają wynik „tak/nie/częściowo” z dowodem (cytat ścieżki w kodzie Monero i zapis odpowiedzi bez danych wrażliwych).
- **Rozgałęzienie:**
  - V-1 negatywne: świadek-portfel (03 §4.9, D-14) staje się warunkiem mainnetu (12.5). Nie blokuje stagenetu.
  - V-4 negatywne dla M1 **i** M2 powszechnie: świadek-portfel wchodzi do MVP, a zadanie 4.4 trzeba przeplanować.
- **Właściciel:** `backend-engineer` (research). **Recenzent:** `security-reviewer`.

#### 0.8 Zadanie wstępne: mypy `no-redef` w `delivery.py:579`, **S**
- **Cel:** czysty `mypy app` przed zadaniami, które dotykają `app/services/delivery.py` (1.2, 6.1). Błąd pochodzi z pracy nad dostawą plików, więc to nie jest zadanie płatności. Zmianę zatwierdza właściciel tamtej pracy.
- **Plik:** `app/services/delivery.py`. Tylko zmiana nazwy zmiennej w gałęzi `file` (linie 575–579, np. `file_payload`), bez zmiany zachowania. `app/services/file_delivery.py` zostaje nietknięty.
- **Testy:** istniejące `tests/test_delivery.py` i `tests/test_file_delivery.py` mają nadal przechodzić. Nowych testów nie trzeba.
- **Weryfikacja:** `.venv/bin/mypy app` bez błędów; `PYTEST tests/test_delivery.py tests/test_file_delivery.py`.
- **Gotowe gdy:** mypy jest czyste, a testy zielone.
- **Właściciel:** `backend-engineer`. **Recenzent:** `code-reviewer`.

#### 0.9 ADR-020 i decyzje w dokumentacji, **S**
- **Cel:** zapisać decyzje D-1…D-22 i K-1…K-12 jako ADR-020.
- **Pliki:** `.docs/architecture/ADR.md`. Ostatni wpis to ADR-019, więc dopisujemy ADR-020 na końcu.
- **Gotowe gdy:** ADR-020 odsyła do mastera §21 i do tego planu.
- **Właściciel:** sesja główna. **Recenzent:** `code-reviewer`. Może biec równolegle ze wszystkim.

---

### Faza 1: model danych, `0014`, triggery księgi, tabele przejść, `evaluate()`

#### 1.1 Modele, migracja `0014_payments`, szkielet pakietu, sprzątanie w testach, **L** (jeden PR; migracji po zastosowaniu nie dzielimy)
- **Cel:** cały schemat płatności w jednej migracji addytywnej. Dochodzą też tabele bota z 02 §3.2 i §6.3, które 02 §11 przypisuje do `0014`.
- **Pliki:**
  - **zmiana** `app/models.py`:
    - stałe statusów;
    - modele `BotCustomer`, `BotUpdate`, `BotRunnerState` (singleton `id=1`), `BotOrderMessage`, `Order`, `PaymentInvoice`, `PaymentWitnessCheck`, `PaymentTransaction`, `PaymentEvent`, `LedgerJournal`, `LedgerEntry`, `PaymentRefund`, `MoneroNodeObservation`;
    - `Product.bot_visible`;
    - `StockItem.reserved_order_id` z `use_alter=True`, dwoma nowymi CHECK i częściowym unikalnym indeksem `uq_stock_items_reserved_order`;
    - `__all__`.
  - **nowy** `migrations/versions/0014_payments.py`:
    - kolejność z 01 §2.1, `SET LOCAL lock_timeout='5s'`;
    - `NOT VALID` + `VALIDATE` dla `stock_items`;
    - triggery 01 §2.4: (a) append-only z blokadą TRUNCATE na `payment_events`, `payment_witness_checks`, `ledger_journals`, `ledger_entries`; (b) `ledger_journals_stamp` (`txid = pg_current_xact_id()`, K-6), `ledger_entries_same_transaction`, odroczone `ledger_entries_balanced` i `ledger_journals_have_entries`; (c) `payment_invoices_immutable`; (d) `payment_transactions_witness_once`;
    - rekomendowane D-8: `payments_no_delete` na `orders`, `payment_invoices`, `payment_transactions`, `payment_refunds`. Ostateczną decyzję podejmuje `postgres-reviewer`;
    - `INSERT` wiersza `bot_runner_state(id=1)`;
    - downgrade odmawia, gdy w `orders` lub tabelach księgi są dane (01 §2.5).
  - **nowy** `app/services/__init__.py` już istnieje. **Nowy** `app/services/payments/__init__.py`: wyjątki `PaymentsDisabled`, `RateUnavailable`, `ProviderUnavailable`, `ProviderContractError`, `IllegalTransition`, `LedgerError`, `LimitExceeded` (01 §3.0 p. 5). Powstają tutaj, żeby 1.2–1.4 mogły biec równolegle bez wspólnego pliku.
  - **zmiana** `tests/conftest.py`: w `_clean` przed `TRUNCATE` wywołujemy `ALTER TABLE … DISABLE TRIGGER USER` dla tabel z triggerami, a po nim `ENABLE` (01 §4.7). **[Z]** Użytkownik testowy musi być właścicielem tabel. Na bazie jednorazowej `appuser` jest właścicielem.
- **Testy najpierw:**
  - `tests/test_payments_schema.py` z pełną listą z 01 §6.1: `test_0014_creates_tables_columns_and_triggers`, `test_0014_downgrade_refuses_with_orders`, `test_0014_downgrade_roundtrip_when_empty`, `test_stock_item_cannot_hold_link_and_order_reservation`, `test_order_reservation_requires_reserved_status`, `test_one_reserved_item_per_order`, `test_live_invoice_unique_per_order_but_failed_allowed`, `test_invoice_provider_and_integration_immutable`, `test_invoice_terms_and_address_frozen_once_set`, `test_append_only_tables_refuse_update_delete_truncate` (parametryzowany), `test_tx_witness_columns_set_once`, `test_invoice_flags_allow_witness_values`, `test_witness_check_txs_must_be_array`, `test_ledger_unbalanced_journal_fails_at_commit`, `test_ledger_single_entry_and_empty_journal_fail`, `test_ledger_cannot_append_to_old_journal`, `test_ledger_journal_inside_savepoint_accepted`, `test_ledger_txid_cannot_be_forged`, `test_order_fulfilled_requires_link`, `test_conftest_cleanup_handles_append_only_tables`;
  - dodatkowo: `test_bot_runner_state_is_singleton` i `test_bot_order_messages_restrict_order_delete`; przy D-8 też `test_financial_rows_never_deleted`;
  - istniejący round-trip w `tests/test_i18n_and_migrations.py` (schodzi do `0006` i wraca) ma przejść.
- **Kroki:**
  1. Skill `safe-schema-change`.
  2. Modele.
  3. Ręcznie napisana migracja: bez autogenerate dla triggerów, nazwy ograniczeń dosłownie z 01 §1.
  4. Zmiana w conftest.
  5. Testy.
- **Weryfikacja:** baza jednorazowa i `flask db upgrade`, potem `flask db heads` = `0014`; `PYTEST tests/test_payments_schema.py tests/test_i18n_and_migrations.py`; pełne `tests/`; ruff i mypy.
- **Gotowe gdy:** wszystkie testy zielone, round-trip działa, `postgres-reviewer` zatwierdził PL/pgSQL. Szczególnie sprawdza rzutowanie `pg_current_xact_id()::text::bigint` i `CREATE CONSTRAINT TRIGGER … DEFERRABLE INITIALLY DEFERRED`, czego 01 §8 wprost nie sprawdzało.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `postgres-reviewer` (bramka), `code-reviewer`.
- **Równolegle z:** 0.7, 0.9, tor C. Nie biegnie równolegle z żadnym innym zadaniem dotykającym `app/models.py`.

#### 1.2 Odmowa usuwania i resetu przy istniejących zamówieniach (P-8), **S**
- **Cel:** `delete_product` zwraca 409 `product_has_orders`, a `platform_reset.busy_reason` zwraca `reset_payments_present` (01 §4.3, §4.4, D-22).
- **Pliki:**
  - `app/services/delivery.py`: tylko `product_delete_impact` (licznik `orders`) i `delete_product`;
  - `app/services/platform_reset.py`;
  - `app/modules/delivery.py` (`_product_delete`);
  - `app/i18n/pl.json` i `app/i18n/en.json` (`error.product_has_orders`, `error.reset_payments_present`).
- **Testy najpierw:** `tests/test_delivery.py::test_delete_product_with_orders_is_409` (usługa i trasa HTTP, nic nie zostaje usunięte); `tests/test_platform_reset.py::test_platform_reset_refused_with_orders`.
- **Weryfikacja:** `PYTEST tests/test_delivery.py tests/test_platform_reset.py tests/test_i18n_and_migrations.py`; ruff i mypy.
- **Gotowe gdy:** 409 zamiast 500, a reset odmawia działania.
- **Właściciel:** `backend-engineer`. **Recenzent:** `code-reviewer`.
- **Zależy od:** 1.1, 0.8. **Równolegle z:** 1.3, 1.4 (inne pliki).

#### 1.3 `policy.py` i flagi konfiguracji, **M**
- **Cel:** polityka płatności, wycena i sprzedawalność (01 §3.1).
- **Pliki:**
  - **nowy** `app/services/payments/policy.py` z: `Policy` (z polami `witness_*` i `expiry_requires_healthy`), `Rate`, `load`, `update`, `node_health`, `payments_enabled`, `ensure_enabled`, `current_rate`, `confirm_rate`, `quote_atomic`, `format_xmr`, `sellable`. `node_health` jest fail-closed: brak lub stary `payments.node_state` daje `intake_paused=True` (D-27);
  - **zmiana** `app/config.py`: `PAYMENTS_ENABLED`, `MONERO_NETWORK` (domyślnie `stagenet`). Inne zmienne dochodzą w 2.3 i 3.2.
- **Testy najpierw:**
  - `tests/test_payments_policy.py` (01 §6.2): `test_quote_atomic_rounds_up`, `test_quote_atomic_never_undercharges` (10 000 par, stały seed), `test_quote_atomic_rejects_bad_input`, `test_quote_atomic_keeps_global_decimal_context`, `test_format_xmr_twelve_places`, `test_load_defaults_and_clamps`, `test_node_health_missing_or_stale_is_paused`, `test_current_rate_missing_stale_held`, `test_update_policy_audits_and_alerts_critical`, `test_settings_schema_has_no_payment_keys`, `test_sellable_rules` (`file` i `telegram_account` domyślnie niesprzedawalne: D-3, K-10);
  - `tests/test_payments_static.py::test_no_float_in_payment_code` (AST). Drugi test z 01 §6.9 dochodzi w 4.5.
- **Uwaga:** `update` i `confirm_rate` wołają `notify.emit(..., deferred=…)`. Do czasu 2.2 woła się je bez `deferred` albo test 1.3 podmienia `notify` przez `monkeypatch`. Zadanie 2.2 dopina wariant z odroczeniem.
- **Weryfikacja:** `PYTEST tests/test_payments_policy.py tests/test_payments_static.py`; ruff i mypy.
- **Gotowe gdy:** testy zielone, a w żadnym `SETTINGS_SCHEMA` nie ma klucza `payments.*` (`app/modules/admin.py`).
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer` (wycena, fail-closed), `code-reviewer`.
- **Równolegle z:** 1.2, 1.4.

#### 1.4 `ledger.py`, **M**
- **Cel:** księgowanie z walidacją w Pythonie, idempotencją po `idem_key` i saldami (01 §3.2, klucze z D-12).
- **Pliki:** **nowy** `app/services/payments/ledger.py` (`LedgerOp`, `post`, `balance`, `suspense_credit`, `refund_liability_credit`).
- **Testy najpierw:** `tests/test_payments_ledger.py`: `test_post_writes_balanced_journal`, `test_post_is_idempotent`, `test_post_validates_before_db`, `test_balances_per_invoice_and_order`, `test_invariants_across_scenarios`.
- **Weryfikacja:** `PYTEST tests/test_payments_ledger.py tests/test_payments_schema.py`.
- **Gotowe gdy:** testy zielone, a niezbalansowany dziennik nigdy nie dociera do bazy.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `postgres-reviewer`, `code-reviewer`.
- **Równolegle z:** 1.2, 1.3.

#### 1.5 Typy łańcucha, `verification.evaluate` i tabele przejść, **L**
- **Cel:** czysta funkcja `evaluate()` (01 §3.3 z dowodem świadka, 03 §7.2–7.3) oraz tabele `INVOICE_TRANSITIONS` (master §6.1 + D-15) i `ORDER_TRANSITIONS` (§6.2).
- **Pliki:**
  - **nowy** `app/services/payments/chain/__init__.py` i **[PROP]** `app/services/payments/chain/types.py`: `NodeConfig`, `ChainInfo`, `BlockView`, `TxView`, `TxWitness`, `WitnessEvidence`, `NodeHealth`. 03 §7.2 podaje tylko katalog, nie plik;
  - **nowy** `app/services/payments/verification.py` (`TxSnapshot`, `InvoiceSnapshot`, `Decision`, `evaluate`);
  - **nowy** `app/services/payments/orchestrator.py`: na tym etapie tylko `INVOICE_TRANSITIONS` i helper CAS **[PROP: `_cas_invoice(invoice_id, frm, to)`]**, który rzuca `IllegalTransition` przed SQL i dopisuje `payment_events`;
  - **nowy** `app/services/orders.py`: tylko `ORDER_TRANSITIONS` i helper CAS zamówienia.
  - Kolejność blokad K-1: najpierw `orders`, potem `payment_invoices`. Zapisujemy ją w docstringach modułów.
- **Testy najpierw:**
  - `tests/test_payments_verification.py` z całą macierzą 01 §6.4, w tym: `test_exact_payment_confirms`, `test_first_seen_fully_confirmed_walks_whole_path`, `test_partial_then_topup`, `test_overpay_flags_and_books_liability`, `test_unlock_time_reviews_at_zero_conf`, `test_double_spend_reviews`, `test_regression_reviews_and_keeps_row`, `test_late_by_height`, `test_mempool_seen_before_deadline_is_on_time` (K-9), `test_no_evidence_stays_confirming_and_requests_witness` (D-13), `test_witness_conflict_reviews`, `test_forked_blocks_confirmation_only`, `test_height_change_after_counted_is_regression` (K-11), `test_every_decision_path_uses_allowed_edges` i pozostałe z listy;
  - dodatkowy test **D-13**: `test_no_policy_setting_allows_single_node_delivery`. Dla każdej kombinacji `Policy` z `witness_required=True` brak świeżego `agree` daje zero `settle`. Udokumentowane wyłączenie dotyczy tylko węzła głównego `operator: self`;
  - `tests/test_payments_transitions.py`: `test_invoice_transitions_match_spec`, `test_order_transitions_match_spec`, `test_cas_rejects_edge_outside_table`, `test_cas_false_when_status_moved`.
- **Weryfikacja:** `PYTEST tests/test_payments_verification.py tests/test_payments_transitions.py tests/test_payments_static.py`.
- **Gotowe gdy:** macierz jest zielona, `evaluate` nie dotyka bazy ani zegara (zegar przychodzi parametrem `now`), `postgres-reviewer` zatwierdził CAS.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer` (bramka: reguły weryfikacji), `postgres-reviewer` (CAS), `code-reviewer`.
- **Zależy od:** 1.3, 1.4.

#### 1.6 Utwardzenie `price.refresh` i okresy jobów systemowych, **S/M**
- **Cel:** D-11 z 01: `prev_rate`, flaga `held` przy skoku kursu powyżej `max_rate_jump_pct` i okres 300 s, gdy `PAYMENTS_ENABLED`. `SYSTEM_JOBS` ma być funkcją konfiguracji, a nie stałą krotką.
- **Pliki:**
  - `app/jobs/handlers.py`: tylko `price.refresh`, które zapisuje `{"rate","fetched_at","prev_rate","held"}`. `ui_helpers._xmr_rate` czyta tylko `rate` i `fetched_at`, więc zmiana jest wstecznie zgodna;
  - `app/jobs/scheduler.py`: **[PROP]** `system_jobs(config)`, w której `payments.reconcile`, `payments.node_probe` i `bot.watchdog` pojawiają się dopiero w zadaniach, które rejestrują te handlery.
- **Testy najpierw:** w `tests/test_pricing.py`: `test_price_refresh_keeps_prev_rate`, `test_price_refresh_holds_on_jump_and_alerts`; w `tests/test_jobs.py`: `test_system_jobs_price_period_300_when_payments_enabled`, `test_system_jobs_unchanged_when_payments_disabled`.
- **Weryfikacja:** `PYTEST tests/test_pricing.py tests/test_jobs.py tests/test_shop.py`.
- **Gotowe gdy:** testy zielone, a przy wyłączonych płatnościach zachowanie się nie zmienia.
- **Właściciel:** `backend-engineer`. **Recenzent:** `code-reviewer`.
- **Zależy od:** 1.3. **Równolegle z:** 1.4, 1.5.

---

### Faza 2: interfejs dostawcy, atrapa MoneroPay, step-up MFA, walidacja adresu (Keccak)

#### 2.1 RBAC i step-up MFA, **M**
- **Cel:** nowe uprawnienia i `verify_step_up` (jeden świeży krok TOTP na jedną akcję) według 01 §5.
- **Pliki:**
  - `app/common/auth.py`: dopisanie `payments.view` / `payments.manage` / `refunds.request` / `bot.manage` / `payments.settle` / `refunds.approve` / `payments.configure` do `ROLE_PERMISSIONS`; `STEP_UP_PERMISSIONS`; `wrapper.required_permission` w `require()`; `verify_step_up`, `require_fresh_totp`, `created_by_chain`. Funkcja `created_by_chain` czyta łańcuch `user.created` z `audit_events` (D-5 z 01). 01 nie wskazuje pliku, więc **[PROP]** `auth.py`;
  - `app/i18n/pl.json` i `en.json`: kody `step_up_locked`, `step_up_unavailable`, `step_up_invalid`, `step_up_replayed`.
- **Testy najpierw:** `tests/test_step_up.py`: `test_step_up_fresh_code_audited`, `test_step_up_rejects_login_code_replay`, `test_step_up_one_code_one_action`, `test_step_up_consumed_even_if_action_fails`, `test_step_up_rate_limit_and_fail_closed`, `test_created_by_chain_two_levels`, `test_require_sets_required_permission`. Test `test_step_up_routes_complete` dochodzi w 8.4, kiedy istnieją trasy.
- **Weryfikacja:** `PYTEST tests/test_step_up.py tests/test_auth.py tests/test_security.py`.
- **Gotowe gdy:** testy zielone, a dotychczasowe `require` działa bez zmian.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer` (bramka), `code-reviewer`.
- **Równolegle z:** 2.2, 2.4.

#### 2.2 Odroczone powiadomienia w `notify.py`, **S/M**
- **Cel:** wariant bez commita: `notify_later(..., deferred=)`, `emit(..., deferred=)`, `stock_empty(..., deferred=)` oraz `push_deferred`, który tłumi `ApiError` z `push`. Do tego nowe zdarzenia `order_needs_review`, `payment_anomaly`, `refund_approved` i `policy_changed` (critical lub warning, wyłącznie metadane). `job_failed` ma traktować `order.fulfill` jako `critical`.
- **Pliki:** `app/services/notify.py`.
- **Testy najpierw:** w `tests/test_notifications.py`: `test_notify_later_deferred_does_not_commit`, `test_push_deferred_swallows_queue_down`, `test_job_failed_order_fulfill_is_critical`, `test_new_payment_events_carry_no_address_or_token`. Istniejące testy (ostatni egzemplarz, alerty) zostają bez zmian.
- **Weryfikacja:** `PYTEST tests/test_notifications.py tests/test_delivery.py tests/test_jobs.py`.
- **Gotowe gdy:** domyślne `deferred=None` zachowuje dzisiejsze zachowanie (01 §4.5).
- **Właściciel:** `backend-engineer`. **Recenzent:** `code-reviewer`.
- **Równolegle z:** 2.1, 2.4.

#### 2.3 Interfejs dostawcy, rejestr, klient HTTP bez przekierowań i atrapa MoneroPay, **M/L**
- **Cel:** kontrakt z master §4.2 i warstwa transportu dla MoneroPay.
- **Pliki:**
  - **nowe** `app/services/payments/providers/__init__.py`, `base.py` (`PaymentProvider` Protocol, `ProviderInvoice`, `ProviderInvoiceState`, `ProviderTx`, `ProviderHealth`) i `registry.py` (`active()`; przy wyłączonych płatnościach `PaymentsDisabled`);
  - **zmiana** `app/services/outbound.py`: nowy klient **[PROP: `provider_request(method, path, json=None)`]**. URL tylko z env, `allow_redirects=False`, strumień z limitem 256 KiB, timeout 10 s, wymagany `Content-Type: application/json`. `_check_destination` nie jest tu użyty, bo URL pochodzi z env, a nie od użytkownika. Wymaga to komentarza i zgody recenzenta;
  - **zmiana** `app/services/providers.py`: wpis `moneropay` w `PROVIDERS` z `base_url` tylko do odczytu. **[Z]** Trzeba sprawdzić w `app/modules/integrations.py`, czy pole da się wyłączyć z edycji dla tego dostawcy (S-3);
  - **zmiana** `app/config.py`: `MONEROPAY_URL`. `validate()` przy `PAYMENTS_ENABLED` wymaga `PUBLIC_BASE_URL`, a w produkcji `https://`;
  - **nowy** `tests/payments_fakes.py`: `FakeProvider` (w procesie, programowalne stany według master §1.4) i `FakeMoneroPayServer` (`http.server.ThreadingHTTPServer` na `127.0.0.1`, scenariusze: redirect, oversized, wrong content type, extra fields).
- **Testy najpierw:** `tests/test_payments_provider.py`: `test_provider_client_refuses_redirect`, `test_provider_client_caps_body_256k`, `test_provider_client_requires_json_content_type`, `test_provider_url_only_from_env`, `test_registry_disabled_raises`, `test_payments_enabled_requires_public_base_url`, `test_moneropay_integration_base_url_not_editable`.
- **Weryfikacja:** `PYTEST tests/test_payments_provider.py tests/test_providers.py tests/test_secrets.py`.
- **Gotowe gdy:** testy zielone i operator nie może podmienić URL dostawcy.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer` (bramka: SSRF, S-3), `code-reviewer`.
- **Zależy od:** 1.3 (kolejność w `config.py`).

#### 2.4 Keccak-256 i walidacja adresu Monero (D-17), **M**
- **Cel:** `refunds.validate_address(address, *, network)`: base58 Monero, prefiksy standard i subaddress (integrated odrzucane), suma kontrolna to pierwsze 4 bajty **Keccak-256**, a nie `hashlib.sha3_256`.
- **Pliki:**
  - **nowy [PROP]** `app/services/payments/keccak.py` (Keccak-f[1600], około 60 linii, bez nowej zależności);
  - **nowy** `app/services/payments/refunds.py` na razie tylko z `validate_address`. Faza 11 go rozbuduje. Kody błędów: `invalid_length | invalid_chars | wrong_network | bad_checksum`.
- **Testy najpierw:** `tests/test_monero_address.py`:
  - `test_keccak256_empty_vector`: `keccak256(b"") = c5d2460186f7233c927e7db2dcc703c0e500b653ca82273b7bfad8045d85a470`;
  - `test_keccak256_differs_from_sha3`;
  - `test_keccak256_long_vectors`: wiele bloków, granice 135, 136 i 137 bajtów;
  - `test_validate_address_vectors`: mainnet i stagenet, standard i subaddress;
  - `test_rejects_integrated`, `test_wrong_network`, `test_bad_checksum`, `test_invalid_chars_and_length`.
  - **[Z]** Wektory adresów mają pochodzić z repozytorium `monero-project`, a prywatny wektor zrobiony z portfela stagenet właściciela można dodać w 3.6. Pobranie ich wymaga dostępu do sieci (do odczytu), na co zgodę daje właściciel. Alternatywnie właściciel dostarcza wektory.
- **Weryfikacja:** `.venv/bin/python -m pytest -q tests/test_monero_address.py` (bez bazy); ruff i mypy.
- **Gotowe gdy:** wektory zielone, a `tests/test_payments_static.py` obejmuje nowe pliki.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer`, `code-reviewer`.
- **Równolegle z:** 2.1, 2.2, 2.3.

---

### Faza 3: adapter MoneroPay, overlay, Tor, `worker-payments` (stagenet)

#### 3.0 Ustalenie bazowego stosu infrastruktury (decyzja), **S**, bramka **G-INFRA0**
- **Cel:** od `67bdccc` głównym stosem jest v2 (`docker-compose.yml` z `include` dla `infra/compose.yml`). Właściciel wybiera cel overlayu: **(a)** `infra/compose.payments.yml` dla v2 (rekomendacja, bo v1 jest już legacy) albo **(b)** `docker-compose.payments.yml` dla v1. Druga kwestia: czy wrapper łączy `-f docker-compose.yml -f <overlay>` z mechanizmem `include`. **[Z]** Scalanie `include` i `-f` trzeba sprawdzić przez `docker compose … config`.
- Przy okazji potwierdzamy D-22: większy host albo brak stosu v2 na tym hoście.
- **Pliki:** brak zmian. Decyzję sesja główna dopisuje do mastera §21 albo do ADR-020.
- **Właściciel:** `devops-engineer` (analiza, `docker compose config` tylko z atrapami). **Recenzenci:** `network-architect`, `docker-security-engineer`.

#### 3.1 Adapter MoneroPay, **M**
- **Cel:** `create_invoice` (`POST /receive`), `get_invoice` (`GET /receive/:address`) i `check_health` (`GET /health`). Normalizacja przez allow-listę (master §4.2). Nieprawidłowy kontrakt kończy się `ProviderContractError`.
- **Pliki:** **nowy** `app/services/payments/providers/moneropay.py`; rejestracja w `registry.py`.
- **Testy najpierw:** `tests/test_moneropay_adapter.py`, na `FakeMoneroPayServer` z 2.3: `test_receive_creates_subaddress`, `test_get_invoice_normalises_allowlist`, `test_extra_fields_ignored`, `test_negative_or_oversized_amounts_contract_error`, `test_tx_hash_must_be_64_hex`, `test_redirect_is_contract_error`, `test_complete_flag_not_exposed_as_truth`, `test_health_wallet_height_optional` (V-5).
- **Weryfikacja:** `PYTEST tests/test_moneropay_adapter.py tests/test_payments_provider.py`.
- **Gotowe gdy:** testy zielone. **[Z]** Kontrakt potwierdzamy na przypiętej wersji w 3.6 (R-3).
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer`, `code-reviewer`.
- **Zależy od:** 2.3. **Równolegle z:** 3.2, 3.4.

#### 3.2 Plik węzłów i jego walidacja, **M**
- **Cel:** `nodes.load(path)` z regułami 03 §6.3:
  - transport `tor` (onion v3), `tls` (przypięty odcisk) albo `docker`;
  - dokładnie jeden aktywny `primary`;
  - co najmniej 2 świadków;
  - rozłączne zbiory operatorów;
  - `network` pliku równe `MONERO_NETWORK`;
  - sekrety istnieją w `MONERO_SECRETS_DIR`;
  - `witness_required=false` tylko przy `operator: self`.
- **Pliki:**
  - **nowy [PROP]** `app/services/payments/chain/nodes.py`;
  - `app/config.py`: `MONERO_NODES_FILE`, `MONERO_TOR_SOCKS`, `MONERO_NODE_TIMEOUT_SEC`, `MONERO_NODE_MAX_BYTES`, `MONERO_SECRETS_DIR`;
  - **nowy** `infra/payments/monero-nodes.example.json` (stagenet, placeholdery);
  - `.gitignore`: `!.env.payments.example`, `infra/payments/monero-nodes.json`.
- **[Z] Miejsce walidacji przy starcie.** 03 każe sprawdzać plik w `Config.validate()` „w roli z płatnościami”, ale `worker-payments` działa z `HUB_ROLE=panel`. Propozycja: wywołać `nodes.load()` przy starcie workera kolejki `payments` i w handlerach z tej kolejki (fail-closed). Ostatecznie rozstrzyga `code-reviewer`.
- **Testy najpierw:** `tests/test_monero_nodes.py`: `test_rejects_clearnet_http`, `test_tls_requires_fingerprint`, `test_rejects_onion_v2`, `test_two_active_primaries`, `test_shared_operator_across_pools`, `test_fewer_than_two_witnesses`, `test_missing_secret_file`, `test_network_mismatch`, `test_example_file_is_valid_for_stagenet`.
- **Weryfikacja:** `.venv/bin/python -m pytest -q tests/test_monero_nodes.py`; `git check-ignore infra/payments/monero-nodes.json` (musi być ignorowany).
- **Gotowe gdy:** testy zielone, a `.gitignore` jest poprawny.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer`, `code-reviewer`.
- **Zależy od:** 2.3 (kolejność w `config.py`).

#### 3.3 `outbound.monero_rpc`, PySocks (D-11) i `DaemonWitness`, **M**
- **Cel:** klient węzła według 03 §4.2:
  - `trust_env=False` i jawne `proxies` `socks5h://`;
  - bez `getaddrinfo` dla `.onion`;
  - limit 4 MiB, `allow_redirects=False`, wymagany JSON;
  - Digest auth z Docker secret;
  - losowy użytkownik SOCKS na każde zadanie (izolacja obwodów).
  - `DaemonWitness` implementuje `chain_info`, `block_at` i `lookup_txs`.
- **Pliki:**
  - `app/services/outbound.py` (`monero_rpc`);
  - **nowy [PROP]** `app/services/payments/chain/daemon.py`;
  - `requirements.txt`: `PySocks` z wersją w komentarzu. **[Z]** Trzeba sprawdzić, czy `uv.lock` wymaga regeneracji (projekt ma `pyproject.toml` i `uv.lock`). Instalacja przez `uv pip install --python .venv/bin/python -r requirements-dev.txt`, a zależność zmienia się za zgodą właściciela (D-11 zaakceptowane);
  - **nowy** `tests/monero_fakes.py` (`fake_monerod` na `ThreadingHTTPServer`, scenariusze z 03 §8.2).
- **Testy najpierw:** `tests/test_monero_rpc.py`: `test_trust_env_disabled`, `test_tor_transport_never_resolves_dns`, `test_socks_user_differs_between_jobs`, `test_oversized_redirect_wrong_types_are_contract_error`, `test_secret_never_in_url_logs_or_errors`, `test_txhash_lookup_tor_only`, `test_restricted_refusal_detected`.
- **Weryfikacja:** `.venv/bin/python -m pytest -q tests/test_monero_rpc.py`; `.venv/bin/pip-audit -r requirements.txt`, jeśli jest dostępne (w CI jest).
- **Gotowe gdy:** testy zielone, a zależność przeszła audyt.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer` (bramka), `code-reviewer`.
- **Zależy od:** 3.2, 2.3 (`outbound.py`).

#### 3.4 Obrazy portfela i Tora, **L**, bramka **G-DL** (pobranie archiwum Monero i obrazów bazowych)
- **Cel:**
  - obraz `monero-wallet-rpc` z oficjalnego wydania Monero: GPG `hashes.txt` i przypięty SHA-256, targety `wallet` i `daemon`;
  - entrypoint z regułami transportu, zawsze `--untrusted-daemon`, bramką view-only (kod wyjścia 70) i sekretami w pliku `0600` na tmpfs;
  - obraz `tor` (tylko klient) z `deb.torproject.org` i przypiętym kluczem (D-20), dwoma `SocksPort` oraz `OnionTrafficOnly` na porcie portfela.
- **Pliki (nowe):** `infra/payments/wallet/Dockerfile`, `infra/payments/wallet/wallet-entrypoint.sh`, `infra/payments/wallet/wallet-store.sh`, `infra/payments/wallet/hashes-<version>.txt`, `infra/payments/tor/Dockerfile`, `infra/payments/tor/torrc`, `infra/payments/tor/torrc.dev`. Testy entrypointu: **[PROP]** `infra/payments/wallet/test_entrypoint.sh`, z tymi samymi przypadkami co `tests/test_monero_nodes.py` (04 §8 pkt 4).
- **Weryfikacja:** `bash -n` i `shellcheck -x` dla skryptów; `aie dockerfile audit infra/payments/wallet/Dockerfile infra/payments/tor/Dockerfile --fail-on high`; build lokalny tylko po G-DL.
- **Gotowe gdy:** audyty są czyste, testy entrypointu zielone, obrazy budują się i działają jako non-root (10002 i 10004).
- **Właściciel:** `docker-engineer`. **Recenzent:** `docker-security-engineer` (bramka).
- **Zależy od:** 3.0. **Równolegle z:** 3.1, 3.2, 3.3.

#### 3.5 Overlay compose, wrapper, overlay dev i bramki CI, **L** (dwa PR)
- **3.5a, `docker-engineer`:**
  - overlay w miejscu wybranym w 3.0: usługi `tor`, `monero-wallet-rpc`, `moneropay` (SQLite, D-9, przypięty digestem), `worker-payments` (`flask jobs worker --queue payments`, sieci internal + payments + `tor_worker`, **bez egress**) oraz `monerod` w profilu `own-node`;
  - sieci z 04 §2.1, wszystkie `internal: true` poza `tor_egress`;
  - Docker secrets (D-15);
  - osobne `FLASK_SECRET_KEY` dla `worker-payments` i dla `bot` (D-21);
  - brak `env_file` dla `bot` i `worker-payments`;
  - `scripts/compose_payments.sh` (odmawia `down -v`);
  - overlay dev (`payments-devpub` tylko na 127.0.0.1);
  - `.env.payments.example`;
  - `scripts/run_local.sh`: tryb `payments` (`flask jobs worker --queue payments`).
  - Usługa `bot` dochodzi dopiero w 6B.6.
- **3.5b, `devops-engineer`:**
  - `scripts/check_payments_compose.py` z asercjami z 04 §8 pkt 2;
  - rozszerzenie `infra/deploy/ci-compose-config.sh` o atrapy `configs:` i `secrets:`;
  - `.github/workflows/ci.yml`;
  - wpisy nowych plików w `ai-engineering/aie/tools/config_audit.py` (`COMPOSE`, `DOCKERFILES`);
  - szkic reguł `XMR_EGRESS` w `infra/host/nftables.conf.example`. Wdrożenie na hoście należy do właściciela.
- **Weryfikacja:** `bash scripts/compose_payments.sh --dry-run config --quiet` (lub odpowiednik v2) z atrapami; `python3 scripts/check_payments_compose.py`; `bash infra/deploy/ci-compose-config.sh`; `aie compose audit <overlay>`; `aie config audit --fail-on high`; `shellcheck -x scripts/compose_payments.sh`.
- **Gotowe gdy:**
  - asercje polityki są zielone, w tym przypadki negatywne, np. `worker-payments` dopisany do `egress` musi oblać;
  - `bot`, `web`, `shop`, `worker` i `scheduler` nie są w żadnej sieci płatności (K-2);
  - zatwierdzili `docker-security-engineer` i `network-architect`.
- **Recenzenci:** `docker-security-engineer` (bramka), `network-architect`, `code-reviewer` (dla `run_local.sh`).
- **Zależy od:** 3.0, 3.4.

#### 3.6 Uruchomienie na stagenecie (właściciel), **M**, bramka **G-NET2** (ruch stagenet przez Tor, D-10)
- **Cel:**
  - zamknąć listę VERIFY z 04 §10 (opcje MoneroPay `-h`, digest, flagi wallet-rpc, V-3, V-5, V-6);
  - utworzyć portfel view-only offline (04 §5.3);
  - sprawdzić bramkę view-only pozytywnie i negatywnie;
  - pierwsza faktura stagenet tworzy subaddress przez `worker-payments`;
  - **sprawdzić, czy MoneroPay łączy kilka wyjść jednej tx na ten sam subaddress.** Jeśli nie łączy, klucz `uq_payment_tx_provider_hash_address` potrzebuje indeksu wyjścia, czyli nowej migracji `0015` przez `safe-schema-change` (zadanie warunkowe 3.7).
- **Pliki:** wynik w overlayu (komentarze VERIFY zamienione na fakty), w `infra/payments/monero-nodes.example.json` i w notatce w 04 §10.
- **Gotowe gdy:** spełnione kryterium fazy 3 z mastera §17 (faktura stagenet tworzy subaddress) i `docker-security-engineer` zatwierdził.
- **Właściciel:** właściciel z `devops-engineer` (przygotowuje polecenia). **Recenzenci:** `docker-security-engineer`, `security-reviewer`.

---

### Fazy 4–5: zamówienia, faktury, sonda węzłów, świadek, `check_invoice`, `reconcile`

#### 4.1 `orders.place` i pomocnicze, **M/L**
- **Cel:** zamówienie, rezerwacja i faktura `created` w jednym commicie (01 §3.5).
  - Idempotencja po `(channel, external_ref)`: konflikt zwraca istniejące zamówienie (K-4).
  - Limity w bazie: `bot_customers FOR UPDATE`, globalny limit otwartych faktur, procent rezerwacji na produkt.
  - `intake_paused` daje `LimitExceeded('intake_paused')`. Kody `LimitExceeded` rozróżniają limit klienta od limitu globalnego.
  - Kurs z `current_rate`.
  - Do tego `find_by_ref`, `release_reservation` i **[PROP]** `notify_customer(order, event, deferred)` (tylko `channel='telegram'`).
- **Pliki:** `app/services/orders.py`.
- **Testy najpierw:** `tests/test_orders.py`: `test_place_reserves_item_and_creates_created_invoice`, `test_place_refusals` (parametryzowany, w tym `intake_paused`), `test_place_last_item_single_commit_and_deferred_alert`, `test_place_concurrent_last_item` (dwa wątki), `test_public_ref_format_and_token_hash_only`, `test_place_idempotent_on_external_ref` (K-4), `test_cancel_releases_reservation`.
- **Weryfikacja:** `PYTEST tests/test_orders.py tests/test_payments_static.py`.
- **Gotowe gdy:** testy zielone, a przy ostatnim egzemplarzu pada dokładnie jeden commit.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `postgres-reviewer` (blokady, advisory lock), `security-reviewer` (limity DoS), `code-reviewer`.
- **Zależy od:** 1.5, 2.2.

#### 4.2 `open_invoice`, `cancel_invoice` i joby kolejki `payments`, **M**
- **Cel:** funkcje z 01 §3.4 oraz handlery `payments.open_invoice` (`queue="payments"`, `max_attempts=3`, klucz `payments.open_invoice:{order_id}`) i `payments.cancel_invoice` (klucz `payments.cancel:{invoice_id}`).
  - Po wyczerpaniu prób: faktura `failed`, zamówienie `cancelled`, zwolnienie rezerwacji, `notify_customer(invoice_failed)` (02 §11).
  - Sukces: `notify_customer(invoice_ready)`.
  - Anulowanie z transakcją kończy się `cancel_refused`.
  - Wszystko, co woła MoneroPay, jest wyłącznie na kolejce `payments` (K-2).
- **Pliki:** `app/services/payments/orchestrator.py`, `app/jobs/handlers.py`.
- **Testy najpierw:** w `tests/test_payments_orchestrator.py`: `test_open_invoice_sets_pending_and_address`, `test_open_invoice_idempotent` (zero wywołań HTTP za drugim razem), `test_open_invoice_provider_error_then_retry`, `test_open_invoice_exhausted_cancels_and_releases`, `test_open_invoice_sets_expires_at_height_from_fresh_observation`, `test_cancel_invoice_only_without_tx`, `test_payments_handlers_on_payments_queue` (asercja `HANDLERS[...].queue == "payments"`).
- **Weryfikacja:** `PYTEST tests/test_payments_orchestrator.py tests/test_jobs.py`.
- **Gotowe gdy:** testy zielone.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer`, `code-reviewer`.
- **Zależy od:** 4.1, 2.3 (lub 3.1).

#### 4.3 Sonda węzłów `payments.node_probe`, **M**
- **Cel:**
  - czysta funkcja `node_health.assess`: mediana z co najmniej 2 węzłów, lag w dwóch kolejnych sondach, histereza, `forked`, `no_witness` po 15 min;
  - handler `payments.node_probe` (`queue="payments"`, `timeout=90`, `max_attempts=1`) zapisuje `monero_node_observations` i `app_settings['payments.node_state']`;
  - audyt i alert przy zmianie `config_hash` (D-16, ręczny failover);
  - budżet zapytań w Redis (80% daje alert, 100% pomija węzeł);
  - `SYSTEM_JOBS` dostaje `payments.node_probe` co 60 s przy `PAYMENTS_ENABLED`;
  - `maintenance.prune` czyści obserwacje starsze niż 14 dni.
- **Pliki:** **nowy [PROP]** `app/services/payments/chain/node_health.py`, `app/jobs/handlers.py`, `app/jobs/scheduler.py`.
- **Testy najpierw:**
  - `tests/test_node_health.py`: `test_median_resists_absurd_height`, `test_lag_two_probes_pauses`, `test_resume_after_three_healthy`, `test_forked_requires_admin_resume`, `test_no_witness_15min_pauses`;
  - `tests/test_node_probe.py`: `test_probe_writes_observations_and_state` (z `fake_monerod`), `test_config_hash_change_audited`, `test_budget_exhausted_skips_node`, `test_prune_observations_14_days`.
- **Weryfikacja:** `PYTEST tests/test_node_health.py tests/test_node_probe.py tests/test_jobs.py`.
- **Gotowe gdy:** testy zielone, a brak sondy oznacza pauzę przyjmowania (fail-closed).
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer`, `code-reviewer`.
- **Zależy od:** 3.3. Po 4.2 ze względu na `handlers.py`.

#### 4.4 Świadek `payments.witness_check`, **L**
- **Cel:**
  - `witness.judge` według tabeli 03 §4.4;
  - agregacja: dowolny `conflict` daje `manual_review` i pauzę z przyczyną `witness_conflict`; wszyscy `inconclusive` dają `witness_pending`;
  - **[PROP]** `chain/witness_store.py` z `latest_evidence`;
  - handler `payments.witness_check` (`queue="payments"`, `timeout=180`, `max_attempts=3`, **bez** `FOR UPDATE`) zapisuje `payment_witness_checks`, ustawia kolumny `witness_*` tylko raz, a potem tworzy job `payments.check_invoice`.
- **Pliki:** **nowe [PROP]** `app/services/payments/chain/witness.py` i `chain/witness_store.py`; `app/jobs/handlers.py`.
- **Testy najpierw:**
  - `tests/test_witness_judge.py`: każdy wiersz 03 §4.4;
  - `tests/test_witness_check.py`: scenariusze `fake_monerod` z 03 §8.2 (`agreeing`, `lagging`, `hiding`, `restricted_refuses`, `double_spend`, `in_pool`, `slow`, `oversized`, „A conflict + B agree”) oraz `test_witness_check_takes_no_row_locks` i `test_check_invoice_never_calls_monero_rpc`.
- **Weryfikacja:** `PYTEST tests/test_witness_judge.py tests/test_witness_check.py`.
- **Gotowe gdy:** testy zielone, a wynik spike'u 0.7 jest uwzględniony (metody M1 i M2).
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer` (bramka: D-13), `code-reviewer`.
- **Zależy od:** 4.3, 0.7.

#### 4.5 `refresh_invoice`, `_apply`, `payments.check_invoice` i `apply_invoice_outcome`, **L**
- **Cel:** przepływ z 01 §3.4:
  - blokady w kolejności `orders` FOR UPDATE, potem faktura FOR UPDATE (K-1);
  - `get_invoice` dopiero po blokadzie, potem `evaluate`;
  - upsert tx (monotoniczny), CAS-y, zdarzenia, księga (`ON CONFLICT idem_key`);
  - `orders.apply_invoice_outcome`: przy `paid` job `order.fulfill:{id}:{n}`;
  - job świadka w oknie czasowym;
  - zdarzenia klienta `progress`, `partial`, `paid`, `underpaid`, `overpaid`, `late_payment` i `manual_review` przez `notify_customer`;
  - handler `payments.check_invoice` (`queue="payments"`, klucz `payments.check_invoice:{inv}:{ts//15}`).
- **Pliki:** `app/services/payments/orchestrator.py`, `app/services/orders.py`, `app/jobs/handlers.py`.
- **Testy najpierw:**
  - w `tests/test_payments_orchestrator.py`: `test_refresh_nowait_busy_when_locked`, `test_refresh_confirms_and_enqueues_fulfill_once`, `test_refresh_same_state_twice_is_noop`, `test_parallel_refresh_two_threads`, `test_contract_error_reviews_and_alerts`, `test_provider_unavailable_keeps_status`, `test_refresh_enqueues_witness_check_once_per_window`;
  - w `tests/test_payments_static.py`: `test_payment_code_has_no_bare_commit_outside_allowlist`.
- **Weryfikacja:** `PYTEST tests/test_payments_orchestrator.py tests/test_orders.py tests/test_payments_static.py`; pełne `tests/`.
- **Gotowe gdy:** testy zielone, a dwa wątki dają jeden `settle` i jeden job fulfillmentu.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `postgres-reviewer` (bramka: blokady), `security-reviewer`, `code-reviewer`.
- **Zależy od:** 4.2, 4.4, 6.2.

#### 4.6 `expire_due`, `reconcile` i joby systemowe, **M**
- **Cel:**
  - wygaszanie tylko z `created` i `pending` bez tx; **wstrzymane**, dopóki węzeł nie jest zdrowy przez `expiry_requires_healthy` (03 §5.4);
  - `created` po terminie przechodzi w `failed`;
  - `reconcile`: batch 50, `ORDER BY last_checked_at NULLS FIRST`, statusy otwarte oraz faktury w oknie `watch_until`;
  - zdarzenia `expired`, `slow_confirmations` i `progress:…:1` (wstrzymane wygaszanie);
  - `SYSTEM_JOBS` dostaje `payments.reconcile` co 30 s przy `PAYMENTS_ENABLED`;
  - licznik kolejnych błędów dostawcy z alertem po N próbach.
- **Pliki:** `app/services/payments/orchestrator.py`, `app/jobs/handlers.py`, `app/jobs/scheduler.py`.
- **Testy najpierw:** `test_expire_only_created_pending_without_tx`, `test_expiry_held_while_node_unhealthy`, `test_expiry_cancels_order_and_releases`, `test_reconcile_orders_by_last_checked_and_batches`, `test_payments_disabled_still_watches_open_invoices` (04 §7.3, poziom 1 rollbacku).
- **Weryfikacja:** `PYTEST tests/test_payments_orchestrator.py tests/test_jobs.py`.
- **Gotowe gdy:** testy zielone.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer`, `code-reviewer`.
- **Zależy od:** 4.5.

#### 4.7 E2E stagenet: wpłata wykryta i potwierdzona, **M**, bramka **G-NET2**
- **Cel:** kryterium faz 4–5 z mastera i 03 §8.4:
  - pełna wpłata, częściowa z dopłatą, nadpłata, wygaśnięcie, wpłata spóźniona;
  - restart MoneroPay;
  - świadek `agree`, potem świadek wyłączony (`witness_pending`), potem ręczne przełączenie węzła głównego według runbooka.
- Zamówienie zakładamy przez `flask shell` z `orders.place(..., channel="api", external_ref="e2e-…", actor_label="e2e")`. Nie piszemy na to nowej trasy. Opcjonalna komenda CLI byłaby **[PROP]** spoza specyfikacji.
- **Pliki:** brak zmian w kodzie. Protokół przebiegu w notatce właściciela.
- **Gotowe gdy:** każdy scenariusz kończy się zgodnie z tabelami przejść i w każdym `suspense_credit ≥ 0`.
- **Właściciel:** właściciel z `qa-engineer` (scenariusz i asercje SQL tylko do odczytu). **Recenzent:** `security-reviewer`.
- **Zależy od:** 3.6, 4.6, 6.3.

---

### Faza 6: fulfillment, rezerwacje, sweeper (6.1 i 6.2 wchodzą przed 4.5)

#### 6.1 Refaktor `delivery._build_link` i linki świadome zamówień, **M**
- **Cel:** zmiany z 01 §4.2–4.3:
  - `_build_link(product, *, deferred, stock_item_id, order_id, reissue_from_link_id, ttl_h, …)` bez commitów;
  - `create_link` = `_build_link` + commit + `push_deferred`, z tą samą sygnaturą;
  - przeniesienie rezerwacji CAS-em (`reservation_lost`);
  - `_release_item` pomija linki z zamówień, a `revoke` i `expire_due` ustawiają flagi `delivery_revoked` / `delivery_expired` przez SQL w `delivery.py`, bez importu `orders`.
- **Pliki:** `app/services/delivery.py`. Gałąź `file` przenosimy 1:1, a `file_delivery.py` zostaje nietknięty.
- **Testy najpierw:** w `tests/test_delivery.py` i `tests/test_notifications.py`: `test_build_link_does_not_commit`, `test_create_link_single_commit_then_push`, `test_create_link_last_item_queue_down_returns_link` (świadoma poprawka zachowania, 01 §4.2), `test_build_link_rejects_item_of_other_order`, `test_expire_due_keeps_order_item_reserved`, `test_revoke_order_link_keeps_item`. Istniejące testy z 01 §6.10 zostają bez zmian.
- **Weryfikacja:** `PYTEST tests/test_delivery.py tests/test_notifications.py tests/test_api_tokens.py tests/test_shop.py tests/test_telegram.py tests/test_warehouse.py tests/test_file_delivery.py`; mypy czyste po 0.8.
- **Gotowe gdy:** wszystkie wywołania z 01 §4.5 działają bez zmian.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `code-reviewer` (bramka: zgodność wstecz), `postgres-reviewer`.
- **Zależy od:** 0.8, 1.1, 2.2. **Równolegle z:** 4.1 (inne pliki).

#### 6.2 `orders.fulfill` i handler `order.fulfill`, **M**
- **Cel:**
  - ścieżka sukcesu z dokładnie jednym commitem (01 §4.6);
  - `SAVEPOINT` dla `_build_link`;
  - `product_inactive`, `out_of_stock` i `reservation_lost` dają `manual_review`, alert `critical`, commit i `PermanentJobError`;
  - `notify_customer(fulfilled | fulfill_delayed)`;
  - `reissue_link`;
  - handler `order.fulfill` na kolejce domyślnej (`max_attempts=5`).
- **Pliki:** `app/services/orders.py`, `app/jobs/handlers.py`.
- **Testy najpierw:** w `tests/test_orders.py`: **`test_fulfill_commits_exactly_once`** (listener `after_commit` i rejestrator `push`), `test_fulfill_creates_link_and_moves_reservation`, `test_fulfill_idempotent_when_link_exists`, `test_fulfill_inactive_product_manual_review_permanent`, `test_fulfill_reservation_lost_manual_review`, `test_fulfill_without_reservation_takes_available`, `test_fulfill_never_stores_token_in_jobs`, `test_fulfill_job_failure_alert_is_critical`, `test_reissue_link_same_item`.
- **Weryfikacja:** `PYTEST tests/test_orders.py tests/test_delivery.py`.
- **Gotowe gdy:** spełnione kryterium fazy 6 z mastera (jeden commit, duplikaty nie dublują dostawy).
- **Właściciel:** `backend-engineer`. **Recenzenci:** `postgres-reviewer` (bramka), `security-reviewer` (token), `code-reviewer`.
- **Zależy od:** 4.1, 6.1.

#### 6.3 Sweeper outboxu (K-5), **M**
- **Cel:** `sweep_fulfillment` według 01 D-16, rozszerzony na `payments.open_invoice`, `payments.cancel_invoice` i `bot.notify` (02 R-12).
  - Rozróżnia job w backoffie od nieudanego pusha.
  - Nowa próba dostaje klucz `…:{n}`.
  - Po 5 próbach: `manual_review` i alert `critical`.
  - Wpięty w `reconcile`.
- **Pliki:** `app/services/payments/orchestrator.py`.
- **Testy najpierw:** `test_sweeper_repushes_never_started_job`, `test_sweeper_skips_job_in_backoff`, `test_sweeper_new_attempt_after_failed`, `test_sweeper_push_failure_not_counted`, `test_sweeper_gives_up_after_five`, `test_sweeper_covers_open_cancel_and_bot_notify`, `test_sweeper_treats_pruned_job_as_missing`.
- **Weryfikacja:** `PYTEST tests/test_payments_orchestrator.py tests/test_jobs.py`.
- **Gotowe gdy:** testy zielone.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `postgres-reviewer`, `code-reviewer`.
- **Zależy od:** 4.6.

---

### Faza 6B: bot sprzedażowy (`HUB_ROLE=bot`)

#### 6B.0 Rola procesu, CLI i `t_for` (P-7), **S/M**
- **Pliki:**
  - `app/config.py`: `HUB_ROLES += "bot"`, walidacja `PUBLIC_BASE_URL` i `APP_ENCRYPTION_KEY` według 02 §1.1;
  - `app/modules/__init__.py`: gałąź `bot` bez blueprintów;
  - `app/__init__.py`: grupa CLI `bot` z komendami `run` (na razie szkielet `Runner`) i `status`;
  - `app/common/i18n.py`: `t_for(lang, key, **kw)`, a `t()` deleguje do niej;
  - `scripts/run_local.sh`: tryb `bot`.
- **Testy najpierw:** `tests/test_bot_config.py` (lista z 02 §10.2); dopisek w `tests/test_i18n_and_migrations.py`: `test_t_for_without_request_context`.
- **Weryfikacja:** `PYTEST tests/test_bot_config.py tests/test_i18n_and_migrations.py tests/test_pages.py`.
- **Gotowe gdy:** `register_all` dla roli `bot` rejestruje tylko `static`, a `flask bot status` nie wypisuje tokenu.
- **Właściciel:** `backend-engineer`. **Recenzent:** `code-reviewer`.

#### 6B.1 Transport Telegrama i koder QR PNG (D-6), **M**
- **Pliki:**
  - `app/services/outbound.py`: `telegram_call` z timeoutem jako krotką, `files=`, `allow_redirects=False`, `error_code`/`retry_after` w `data` i walidacją formatu tokenu oraz metody;
  - **nowe** `app/bot/__init__.py`, `app/bot/telegram.py` (`BotApi`, `classify`) i `app/bot/qr.py` (`qr_png` na `zlib`/`struct`, bez nowej zależności);
  - **nowy** `tests/bot_fakes.py` (`FakeTelegram`).
- **Testy najpierw:** `tests/test_bot_outbound.py` i `tests/test_bot_qr.py` (02 §10.2); istniejący `tests/test_secrets.py` ma nadal przechodzić.
- **Weryfikacja:** `PYTEST tests/test_bot_outbound.py tests/test_bot_qr.py tests/test_secrets.py tests/test_telegram.py`.
- **Gotowe gdy:** dotychczasowi wywołujący `telegram_call` działają bez zmian.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer`, `code-reviewer`.
- **Zależy od:** 6B.0, 3.3 (`outbound.py`).

#### 6B.2 Runner: lock, fencing, pętla, heartbeat, **L**
- **Pliki:**
  - **nowy** `app/bot/runner.py`: lock w Redis z WATCH/MULTI, fencing na `bot_runner_state`, `_process` (co najmniej raz z idempotencją), sygnały, backoff;
  - `app/jobs/handlers.py`: `bot.watchdog` oraz retencja `bot_updates` 7 dni w `maintenance.prune`;
  - `app/jobs/scheduler.py`: `bot.watchdog` co 120 s.
  - Alternatywa R-4, czyli sesyjny advisory lock w Postgresie, zostaje opisana w PR jako opcja dla recenzenta. Domyślnie idziemy według 02.
- **Testy najpierw:** `tests/test_bot_runner.py` z pełną listą z 02 §10.2.
- **Weryfikacja:** `PYTEST tests/test_bot_runner.py tests/test_jobs.py`.
- **Gotowe gdy:** stary runner po `fence+1` nie zapisuje offsetu, a powtórzony update nie dubluje skutków.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer` (bramka: S-12), `postgres-reviewer` (fencing), `code-reviewer`.
- **Zależy od:** 6B.1.

#### 6B.3a Klucze i18n bota, **M**
- **Cel:** około 112 kluczy `bot.*` z 02 §5.3, w obu językach, wyłącznie w podzbiorze HTML Telegrama (`<b> <i> <code> <a>`). Dochodzi `bot.order.payments_paused`.
- **Pliki:** `app/i18n/pl.json`, `app/i18n/en.json`.
- **Właściciel:** `frontend-engineer`. **Recenzent:** `code-reviewer`. Równolegle z 6B.3b (inne pliki).

#### 6B.3b Router i widoki, **L**
- **Cel:** gramatyka `callback_data` `v1:<akcja>:<arg>`, tylko czaty prywatne, IDOR przez `find_by_ref`, ekrany z 02 §4.3, zakup `buy` → `cfm` przez `orders.place` z `external_ref=tg:{uid}:{msg_id}` i job `payments.open_invoice`, mapowanie wyjątków na ekrany, limity Redis (zwykłe `ratelimit.hit`, stałe okno po 0.6).
- **Pliki:** **nowe** `app/bot/router.py` i `app/bot/views.py`.
- **Testy najpierw:** `tests/test_bot_router.py`, `tests/test_bot_views.py` i `tests/test_bot_limits.py`. Z tego ostatniego wypada test parametru `fixed=` (zastąpiony przez `tests/test_ratelimit.py` z 0.6).
- **Weryfikacja:** `PYTEST tests/test_bot_router.py tests/test_bot_views.py tests/test_bot_limits.py tests/test_i18n_and_migrations.py`.
- **Gotowe gdy:** testy zielone, a bot nie wywołuje dostawcy (atrapa `requests` wykryłaby takie wywołanie).
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer` (bramka: IDOR, S-6), `code-reviewer`.
- **Zależy od:** 6B.2, 4.2.

#### 6B.4 Job `bot.notify` i `orders.bot_view`, **M/L**
- **Cel:**
  - **nowy** `app/bot/notify.py` z planem zdarzeń z 02 §6.4 i funkcją czystą `invoice_status_line`;
  - advisory lock per zamówienie;
  - token `/d/` odszyfrowywany dopiero przy wysyłce (`protect_content`, bez podglądu linku);
  - handler `bot.notify` na kolejce **domyślnej**;
  - `orders.bot_view`.
  - Od tego zadania hooki `notify_customer` z faz 4–6 zaczynają tworzyć joby.
- **Pliki:** `app/bot/notify.py`, `app/services/orders.py`, `app/jobs/handlers.py`.
- **Testy najpierw:** `tests/test_bot_notify.py` (02 §10.2), w tym brak tokenu w `jobs`, `audit_events` i `caplog` po pełnym przebiegu 8.1.
- **Weryfikacja:** `PYTEST tests/test_bot_notify.py tests/test_orders.py tests/test_payments_orchestrator.py`.
- **Gotowe gdy:** testy zielone.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer` (bramka: S-5), `code-reviewer`.
- **Zależy od:** 6B.3b.

#### 6B.5 Adres zwrotu w rozmowie, **M**
- **Cel:**
  - kroki `rfa`/`rfy` ze stanem w Redis (TTL 600 s, adres zaszyfrowany Fernetem);
  - `orders.store_refund_address` przyjmuje adres także przy środkach w `suspense` (K-3, R-15) i odmawia z kodem `refund_locked`, gdy istnieje już wniosek zwrotu;
  - adres równy adresowi faktury jest odrzucany.
- **Pliki:** `app/bot/router.py`, `app/services/orders.py`.
- **Testy najpierw:** `tests/test_bot_refund_flow.py` (02 §10.2).
- **Weryfikacja:** `PYTEST tests/test_bot_refund_flow.py tests/test_monero_address.py`.
- **Gotowe gdy:** testy zielone, a adres nie występuje w logach, `jobs` ani audycie.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer`, `code-reviewer`.
- **Zależy od:** 6B.4, 2.4.

#### 6B.6 Usługa `bot` w overlayu i E2E przez testowego bota, **M**, bramki **G-BOT** i **G-NET2**
- **Cel:**
  - usługa `bot` w overlayu z 3.5: sieci `internal` i `egress`, bez `payments`; minimalne zmienne; własne `FLASK_SECRET_KEY`; heartbeat;
  - E2E: zakup przez testowego bota na stagenecie, ręcznie i poza pytestem. Czytelność QR po rekompresji JPEG sprawdzamy telefonem.
- **Pliki:** overlay z 3.5, `scripts/check_payments_compose.py` (asercja dla `bot`).
- **Gotowe gdy:** spełnione kryterium 6B z mastera, a `docker-security-engineer` zatwierdził.
- **Właściciel:** `docker-engineer` (overlay), właściciel (E2E). **Recenzenci:** `docker-security-engineer`, `qa-engineer`.

---

### Faza 8: panel admina

#### 8.1 Trasy panelu tylko do odczytu, **M**
- **Cel:** blueprint `payments` (`require("payments.view")`) z widokami:
  - przegląd: statusy z 24 h i 7 dni, zdrowie dostawcy i węzłów, kolejka manual review, heartbeat bota;
  - lista i szczegół zamówienia: oś czasu z `payment_events`, księga, transakcje, status linku bez tokenu;
  - faktury i transakcje;
  - tabela węzłów bez URL;
  - raport zdolności XMRBazaar (pusty do fazy 10).
  - Serializery są allow-listami.
- **Pliki:** **nowy** `app/modules/payments.py`; rejestracja w `app/modules/__init__.py` (tylko rola panel).
- **Testy najpierw:** `tests/test_payments_panel.py`: `test_views_require_payments_view`, `test_no_tokens_addresses_in_html`, `test_viewer_sees_no_mutation_forms`.
- **Weryfikacja:** `PYTEST tests/test_payments_panel.py tests/test_pages.py`.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer`, `code-reviewer`.

#### 8.2 Szablony panelu, **M**
- **Pliki:** **nowe** `app/templates/payments/*.html`; nawigacja w `app/templates/base.html`; klucze `payments.*` i `orders.*` w `app/i18n/{pl,en}.json`; tokeny z `.docs/design-system.md`.
- **Gotowe gdy:** strony renderują się w obu językach.
- **Właściciel:** `frontend-engineer`. **Recenzent:** `code-reviewer`. Równolegle z 8.1, z kontraktem kontekstu szablonów uzgodnionym w PR 8.1.

#### 8.3 Akcje operatora (`payments.manage`, `bot.manage`), **M**
- **Cel:**
  - anulowanie faktury bez wpłat;
  - ponowienie fulfillmentu;
  - „wydaj ponownie” (`reissue_link`);
  - ustawienia bota z 02 §9: `bot.enabled`, `sales_enabled`, teksty powitania i kontakt, z escapowaniem.
  - Każda akcja ma CSRF, same-origin i audyt.
- **Pliki:** `app/modules/payments.py`, szablony z 8.2, i18n.
- **Testy najpierw:** `test_operator_actions_csrf_and_audit`, `test_reissue_link_shows_token_once`, `test_bot_settings_escape`.
- **Właściciel:** `backend-engineer` (trasy), `frontend-engineer` (formularze), pracujący sekwencyjnie na wspólnych plikach. **Recenzenci:** `security-reviewer`, `code-reviewer`.

#### 8.4 Akcje admina ze step-up MFA, **M**
- **Cel:**
  - `settle_manually`: tylko pełna kwota (D-18, K-8); przy niedopłacie `second_person_required`, a w MVP odrzucenie i zwrot; przyczyna `witness_unavailable` jako wyjście awaryjne D-13;
  - `reject_review`;
  - `policy.update` i `confirm_rate`;
  - „wznów przyjmowanie” po `forked` lub `witness_conflict`;
  - `bot.integration_id`.
  - Kolejność w widoku: walidacja formularza, `verify_step_up`, akcja.
- **Pliki:** `app/modules/payments.py`, `app/services/payments/orchestrator.py` (`settle_manually`, `reject_review`), `app/services/payments/policy.py`.
- **Testy najpierw:** `tests/test_step_up.py::test_step_up_routes_complete` (introspekcja), `tests/test_step_up.py::test_operator_cannot_change_policy_or_approve`, `test_settle_manually_full_amount_after_reprobe`, `test_settle_manually_short_amount_needs_second_person`, `test_reject_review_moves_suspense_to_liability`, `test_resume_intake_requires_admin_step_up`.
- **Weryfikacja:** `PYTEST tests/test_step_up.py tests/test_payments_orchestrator.py tests/test_payments_panel.py`.
- **Gotowe gdy:** zatwierdzili `security-reviewer` i `code-reviewer` (kryterium fazy 8).
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer` (bramka), `code-reviewer`.

#### 8.5 Strona dostawców i test połączenia, **S**
- **Cel:** URL MoneroPay tylko do odczytu. Test połączenia to job na kolejce `payments`; `web` nie ma trasy do MoneroPay.
- **Testy:** `test_provider_test_runs_on_payments_queue`.
- **Właściciel:** `backend-engineer`. **Recenzent:** `security-reviewer`.

---

### Faza 11: zwroty (dwie osoby, step-up)

#### 11.1 Usługa zwrotów, **M**
- **Cel:** dokończyć `app/services/payments/refunds.py` według 01 §3.6, z D-19:
  - `free_liability`;
  - `request` pod `FOR UPDATE` zamówienia; pełny zwrot opłaconego zamówienia dostaje `refund_due`;
  - `approve`: inny admin, spoza `created_by_chain` wnioskującego, po step-up, z alertem;
  - `reject` i `cancel`;
  - `mark_sent`: `tx_hash`, dziennik `refund_sent`, zdarzenie klienta `refund_sent`;
  - `reveal_destination` z audytem.
- **Testy najpierw:** `tests/test_refunds.py` (01 §6.8): `test_request_capped_by_free_liability`, `test_parallel_requests_cannot_exceed`, `test_full_refund_of_paid_order_books_refund_due`, `test_approve_by_requester_forbidden`, `test_approve_by_user_created_by_requester_forbidden`, `test_approve_alerts_other_admins`, `test_mark_sent_books_and_validates_tx_hash`, `test_destination_never_in_audit_logs_or_jobs`, `test_operator_address_requires_note`.
- **Weryfikacja:** `PYTEST tests/test_refunds.py tests/test_payments_ledger.py`.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer` (bramka), `postgres-reviewer`.

#### 11.2 Strony zwrotów w panelu, **M**
- **Cel:** wniosek (operator), zatwierdzenie, wysyłka i ujawnienie adresu (admin ze step-up). Adres operatora jest wyraźnie oznaczony.
- **Pliki:** `app/modules/payments.py`, `app/templates/payments/refunds*.html`, i18n.
- **Testy:** `test_refund_routes_step_up_and_permissions`.
- **Gotowe gdy:** testy autoryzacji zielone (kryterium fazy 11 z mastera).
- **Właściciel:** `backend-engineer`, potem `frontend-engineer` sekwencyjnie. **Recenzent:** `security-reviewer`.
- **Uwaga:** zasada dwóch osób blokuje instalację z jednym adminem (01 §8). Właściciel to akceptuje albo robi zwroty poza systemem (bramka **G-2ADM**).

---

### Faza 7: checkout web (dopiero po P-2, P-3 i rozstrzygnięciu P-5)

#### 7.0 Maskowanie `/o/<token>` i adresów (P-3), **M**
- **7.0a, `waf-rules-engineer`:**
  - `waf/lua/waf/event.lua` (`path_only` z `TOKEN_ROUTES` dla `d` i `o`);
  - `waf/conf/nginx.conf` (`map $uri $waf_log_path`);
  - `waf/lua/waf/payload_cache.lua` (`redact`: `/o/` oraz ciągi alfanumeryczne ≥ 90 znaków);
  - `ai-engineering/aie/common.py` (wzorzec `/o/`) i `ai-engineering/aie/tools/waf_cli.py` (`FIXTURE_LINK` `/[do]/fixture-…`; wyjątek dla adresów z markerem);
  - `panels/waf_panel/eventschema.py` (obrona w głąb).
- **7.0b, `backend-engineer`:** `gunicorn.conf.py`, gdzie `_DELIVERY_TOKEN` obejmuje też `/o/`.
- **Testy najpierw:** `waf/tests/test_event.lua::T.event_path_masks_order_token` (z wariantami kodowania), `waf/tests/test_payload_cache.lua::T.payload_excerpt_masks_order_token_and_refund_address`, test redakcji w `panels/` (**[Z]** wskazać plik testów w `panels/waf_panel/tests`), test gunicorna `tests/test_security.py::test_access_log_masks_order_token` **[PROP]**.
- **Weryfikacja:** `aie test lua`; `aie nginx lint` i `openresty -t` w etapie testowym obrazu; `aie check`; `aie test all`; `python -m pytest -o addopts="" -q panels/tests` (jak w CI).
- **Gotowe gdy:** testy zielone, a w żadnym zdarzeniu ani logu nie ma tokenu `/o/`.
- **Recenzenci:** `waf-qa-engineer` i `security-reviewer`.

#### 7.1 Rejestr aplikacji (D-19), **S**, bramka **G-WAF1** (zmiana osłabiająca, podpisany snapshot)
- **Pliki:** `waf/apps/apps.json` i `waf/apps/apps.example.json`. W aplikacji `hub` dochodzi `/checkout/` i `/o/` do `public_paths` i `never_deceive` oraz `/internal` do `deny_paths`; podbijamy `version`.
- **[Z]** Od `41f6dcc` pliki różnią się formatem i zakresem: przykład jest wielowierszowy i ma więcej aplikacji. Zmieniamy tylko wpis `hub` w obu i nie ujednolicamy reszty bez decyzji właściciela.
- **Testy najpierw:** nowy `waf/tests/test_registry_shipped.lua`: `T.shipped_registry_proxies_xmr_checkout_paths`, `T.shipped_registry_never_deceives_order_pages`, `T.shipped_registry_still_denies_admin_and_unknown`.
- **Weryfikacja:** `aie test lua`; `aie waf score-test` w trzech trybach.
- **Właściciel:** `waf-rules-engineer`. **Recenzent:** `waf-qa-engineer`. Zgodę wydaje właściciel.
- **Zależy od:** 7.0 (D-19: razem z maskowaniem).

#### 7.2 Test H-1/P-5 (`Referrer-Policy`), **M**, bramka **G-V2TEST** (uruchomienie stosu `v2test`)
- **Cel:** testy I-3 i I-6 z 06 §6.3 po HTTPS z `WTF_CSRF_SSL_STRICT=True`, na istniejącym `/d/*`, niezależnie od płatności. Jeśli hipoteza H-1 się potwierdzi, poprawiamy `waf/conf/public.conf` (`proxy_hide_header Referrer-Policy`, `same-origin`, powtórzony `X-Content-Type-Options`).
- **Pliki:** `infra/test/run.sh` (od `67bdccc` zacommitowany; edycje uzgadniamy z właścicielem stosu testowego), `waf/conf/public.conf`.
- **Właściciel:** `waf-qa-engineer` (test), `waf-rules-engineer` (poprawka). **Recenzent:** `security-reviewer`.

#### 7.3 Trasy checkoutu w backendzie, **M**
- **Cel:** w procesie `shop`:
  - `POST /checkout/<int:product_id>`: CSRF, same-origin, limit na IP; potem `orders.place(channel="web")` i job `payments.open_invoice`; odpowiedź `303` na `/o/<token>`;
  - `GET /o/<token>` (nieznany token daje **404**);
  - `POST /o/<token>/refund-address` z polem **`address`** (kontrakt z 05 §2.4);
  - `POST /o/<token>/cancel`;
  - nagłówki `Cache-Control: no-store` i `Referrer-Policy: same-origin`;
  - formularze tylko `application/x-www-form-urlencoded`.
- **Pliki:** `app/modules/shop.py`, `app/services/shop.py`, `app/services/orders.py` (wyszukiwanie po hashu tokenu).
- **Testy najpierw:** w `tests/test_shop.py` (lub nowym `tests/test_checkout.py`): `test_checkout_creates_order_and_redirects`, `test_order_page_unknown_token_404`, `test_order_page_no_store_and_referrer`, `test_refund_address_field_name_is_address`, `test_checkout_rate_limited_per_ip`, `test_checkout_paused_intake_message`.
- **Właściciel:** `backend-engineer`. **Recenzenci:** `security-reviewer` (bramka), `code-reviewer`.

#### 7.4 Szablony checkoutu, **M**
- **Pliki:** `app/templates/shop/` (przycisk „Zapłać XMR”, strona `/o/` z kwotą, adresem, kodem QR w **SVG** przez istniejące `qrcode` i `<meta refresh>` co 15 s bez JS); i18n.
- **Właściciel:** `frontend-engineer`. **Recenzent:** `code-reviewer`.

#### 7.5 Reguły WAF-2601…2610 jako experimental, **M**
- **Pliki:** `waf/rules/core.json` (dopisane na końcu, `stage: experimental`), `waf/fixtures/benign.json` i `waf/fixtures/attacks.json` (05 §7, 06 §5), nowy `waf/tests/test_xmr_values.lua`.
- **Weryfikacja:** `aie waf rules-validate waf/rules/core.json --fail-on medium`; `aie waf score-test` dla `monitor`, `challenge` i `enforce`; `aie waf fp-report`; `aie waf fixtures validate --file …`; `aie test lua`.
- **Gotowe gdy:** wszystko zielone. Promocja do `validated` to osobna bramka **G-WAF2** po kryteriach z 06 §7 i 05 §8 (soak co najmniej 7 dni). Aplikacja `hub` zostaje w trybie `monitor` (P-6).
- **Właściciel:** `waf-rules-engineer`. **Recenzent:** `waf-qa-engineer`.
- **Zależy od:** 7.0, 7.1.

#### 7.6 Integracja I-1…I-11 i zakup przez `/checkout` na stagenecie, **M**, bramki **G-V2TEST** i **G-NET2**
- **Właściciel:** `waf-qa-engineer` z właścicielem. **Recenzenci:** `security-reviewer`, `qa-engineer`.
- **Gotowe gdy:** spełnione kryterium fazy 7 z mastera, a I-11 nie znajduje tokenów ani adresów w logach i zdarzeniach.

---

### Faza 10: XMRBazaar (tylko ręcznie)

#### 10.1 Wyłączony konektor i raport zdolności, **S**
- **Pliki:** **nowe** `app/services/marketplace/__init__.py` i `app/services/marketplace/xmrbazaar.py` (`MarketplaceConnector`; `capabilities()` zwraca `unavailable`; zero wywołań HTTP).
- **Testy:** `tests/test_marketplace.py::test_zero_calls_to_xmrbazaar` (monkeypatch `requests.Session.request` rzuca przy każdym wywołaniu) i `test_capabilities_unavailable`.
- **Właściciel:** `backend-engineer`. **Recenzent:** `security-reviewer`.

#### 10.2 Ręczne zamówienie XMRBazaar w trybie `direct`, **M**
- **Cel:** operator wpisuje `external_ref` i produkt. Potem `orders.place(channel="xmrbazaar")` i nasza faktura. Link przekazuje operator.
- **Pliki:** `app/modules/payments.py`, szablon, i18n.
- **Testy:** `test_manual_xmrbazaar_order_direct`, `test_xmrbazaar_data_cannot_change_price_or_status`.
- **[Z] Luka w specyfikacji:** stany escrow z mastera §6.3 nie mają kolumny w `0014` (`orders.status` CHECK ich nie zawiera). Tryb `escrow` wymaga osobnego projektu i migracji `0015`. **Poza tym zadaniem.**
- **Właściciel:** `backend-engineer`, potem `frontend-engineer`. **Recenzent:** `security-reviewer`.

---

### Faza 12: przegląd bezpieczeństwa, runbooki, mainnet

- **12.1 Pełny przegląd bezpieczeństwa (M).** `security-reviewer` przechodzi przez OWASP i model zagrożeń z mastera §14 oraz ponownie sprawdza dokumenty 03 i 04. `docker-security-engineer` audytuje kontenery. `postgres-reviewer` sprawdza blokady i księgę. Wynik: lista ustaleń i ich poprawek.
- **12.2 Osobne role Postgresa dla `bot` i `worker-payments` (D-21, przed mainnetem) (M).** `GRANT` tylko na potrzebne tabele. Wykonuje `devops-engineer` z recenzją `postgres-reviewer`. **[Z]** Mechanizm (SQL init, a nie Alembic) wymaga projektu.
- **12.3 Backup (M).** `scripts/backup_payments.sh` i `scripts/restore_test_payments.sh` (nowe, 04 §6.2–6.3); wpis `infra/payments/monero-nodes.json` w `BACKUP_PATHS` (`infra/backup/backup.env.example`). Właściciel: `devops-engineer`, recenzja `docker-security-engineer`. `scripts/backup.sh` zostaje nietknięty.
- **12.4 Runbooki (M).** Wdrożenie, rollback poziomów 1–4, ręczny failover węzła (D-16), odtworzenie z licznikiem subaddressów, rotacja sekretów. Trafiają do `.docs/instructions.md` (zachowanie) i do runbooka infrastruktury. Właściciel: `devops-engineer`.
- **12.5 Zamknięcie V-1…V-6 i decyzja D-14 (S).** Jeśli V-1 lub V-4 wypadło negatywnie, przed mainnetem dochodzi świadek-portfel (03 §4.9). To osobny plan.
- **12.6 Etapy C, D i E z 04 §7.1.**
  - C: soak na serwerze na stagenecie, co najmniej 7 dni; host według D-22, Tor zgodny z regulaminem VPS (D-10), reguły nftables.
  - D: pilotaż mainnet na nowym portfelu view-only z portfela offline, nowych wolumenach `…_mainnet`, z niskim `max_open_invoices`.
  - E: otwarcie katalogu.
  - Bramka **G-MAIN** należy do właściciela.

---

## 5. Bramki właściciela

| Bramka | Kiedy | Czego wymaga |
|---|---|---|
| G-NET1 | 0.7 | zgoda na zapytania do publicznych węzłów stagenet przez Tor i na lekturę kodu Monero w sieci |
| G-INFRA0 | 3.0 | wybór stosu dla overlayu (v2 albo legacy v1) i potwierdzenie D-22 |
| G-DL | 3.4 | pobranie archiwum Monero, kluczy GPG, obrazów bazowych i digestu MoneroPay |
| G-NET2 | 3.6, 4.7, 6B.6, 7.6 | ruch stagenet przez Tor, monety z faucetu (obsługuje właściciel) |
| G-BOT | 6B.6 | osobny token testowego bota, nigdy produkcyjny |
| G-2ADM | 11.2 | akceptacja zasady dwóch adminów przy zwrotach |
| G-WAF1 | 7.1 | zmiana `apps.json`, którą panel klasyfikuje jako osłabienie; podpisany snapshot |
| G-V2TEST | 7.2, 7.6 | uruchomienie stosu testowego `v2test` |
| G-WAF2 | po 7.5 | promocja reguł do `validated` (tryb `hub` zostaje `monitor`) |
| G-MAIN | 12.6 | mainnet (etapy D i E) |
| Commity | każde zadanie | tylko na prośbę właściciela |
| Zależność | 3.3 | `PySocks` w `requirements.txt` (D-11 zaakceptowane; wpis do akceptacji w PR) |

---

## 6. Lista „MVP gotowe” (MVP = fazy 1–6 + 6B według mastera §17)

Treści briefu nie ma w repozytorium. Kryteria poniżej odwzorowują jego wymagania tak, jak streszczają je master §0, §15 i §17, więc mapowanie jest pośrednie. **[Z]** Właściciel powinien porównać je z oryginałem briefu.

| # | Kryterium | Dowód |
|---|---|---|
| 1 | Katalog w bocie pokazuje tylko `bot_visible`, aktywne, wycenione i sprzedawalne produkty; bez `telegram_account` (D-3) i bez `file` (K-10) | `tests/test_bot_router.py`, `tests/test_payments_policy.py::test_sellable_rules` |
| 2 | Faktura XMR ma kwotę zamrożoną w piconero (`BIGINT`, zaokrąglenie w górę), zawsze nowy subaddress, kurs nie starszy niż 15 min z widełkami | `test_quote_atomic_*`, 3.6 (subaddress), `test_current_rate_missing_stale_held` |
| 3 | Śledzenie płatności przez polling co 30 s, 10 potwierdzeń (D-8), `unlock_time` i `double_spend` dają manual review | macierz `test_payments_verification.py`, E2E 4.7 |
| 4 | **Brak automatycznej dostawy na dowodzie jednego węzła** (D-13, D-2') | `test_no_evidence_stays_confirming_and_requests_witness`, `test_no_policy_setting_allows_single_node_delivery`, E2E 4.7 (świadek wyłączony daje `witness_pending`) |
| 5 | Automatyczna dostawa jednorazowego linku po `confirmed` jednym commitem; duplikaty nie dublują dostawy | `test_fulfill_commits_exactly_once`, `test_parallel_refresh_two_threads`, E2E 6B.6 |
| 6 | Zgubiony push joba wraca przez sweeper; po 5 próbach manual review i alert | testy 6.3 |
| 7 | Niedopłata, nadpłata i spóźnienie mają określone stany; w MVP rozliczenie tylko pełnej kwoty (D-18) | 4.7, `test_settle_manually_short_amount_needs_second_person` (od 8.4) |
| 8 | Księga z podwójnym zapisem, append-only, zbilansowana na poziomie bazy | `tests/test_payments_schema.py` (triggery), `test_invariants_across_scenarios` |
| 9 | Serwer nigdy nie ma klucza wydającego (D-1); bramka view-only; zwroty tylko ręcznie | 3.6 (bramka pozytywna i negatywna), brak `POST /transfer` w kodzie (grep w 12.1) |
| 10 | Izolacja sieci: tylko `worker-payments` widzi MoneroPay i Tor; bot, `web` i `shop` nie (K-2) | `scripts/check_payments_compose.py` w CI |
| 11 | Token `/d/`, adresy zwrotów i sekrety węzłów nie trafiają do jobów, logów ani audytu | `test_fulfill_never_stores_token_in_jobs`, `tests/test_bot_notify.py`, `tests/test_monero_rpc.py` |
| 12 | Bot: tylko czaty prywatne, IDOR zablokowany, jedna instancja (fencing), idempotencja kliknięć | `tests/test_bot_router.py`, `tests/test_bot_runner.py` |
| 13 | Pauza przyjmowania jest fail-closed przy niezdrowym węźle; wygaszanie wstrzymane | `test_node_health_missing_or_stale_is_paused`, `test_expiry_held_while_node_unhealthy` |
| 14 | Bramki jakości: `ruff`, `mypy app` (czyste po 0.8), pełne `tests/` na bazie jednorazowej, `aie check`, `aie config audit --fail-on high` | log z ostatniego PR MVP |
| 15 | Panel, zwroty, checkout web i XMRBazaar są **poza MVP** (fazy 8, 11, 7, 10) | panel jest jednak wymagany przed etapem C na serwerze, bo manual review pojawia się już w MVP (master §17) |

---

## 7. Ryzyka i rollback per faza

| Faza | Główne ryzyko | Rollback |
|---|---|---|
| 0.7 | V-1 albo V-4 negatywne | przeplanowanie 4.4 i ewentualnie świadek-portfel; kodu nie trzeba cofać |
| 1 | błąd PL/pgSQL triggerów albo blokada `stock_items` przy migracji | przed wdrożeniem `bash scripts/backup.sh`; downgrade `0014 → 0013` działa tylko na pustych tabelach; `lock_timeout` 5 s daje szybką porażkę zamiast kolejki |
| 1.2, 6.1 | regresja `create_link` | testy wywołań z 01 §4.5; revert PR, bo zmiana nie dotyka schematu |
| 2 | step-up blokuje adminów (limiter) | limit 5 na 900 s, fail-closed; `flask users reset-mfa` istnieje |
| 3 | opcje MoneroPay, Monero i Tor niezgodne ze szkicem (R-I7); kolizja podsieci (R-I8); restart-loop portfela | lista VERIFY w 3.6 przed `up`; `docker network inspect`; `restart: on-failure:5`; zdjęcie overlayu (04 §7.3, poziom 4) bez `-v` |
| 4–5 | fałszywe `expired` przy złym węźle; przeciążenie Tora | wstrzymanie wygaszania; `PAYMENTS_ENABLED=false` (poziom 1) przy dalszej obserwacji otwartych faktur |
| 6 | podwójna dostawa | `delivery_link_id UNIQUE`, CAS, jeden commit; zatrzymanie workera i cofnięcie obrazu (poziom 3) |
| 6B | ban bota, wyciek tokenu, pętla bez locka | `bot.sales_enabled=false`, `compose … stop bot` (poziom 2); watchdog |
| 8, 11 | ominięcie step-upu | test introspekcyjny tras; revert trasy |
| 7 | wyciek `/o/` w zdarzeniach WAF; 400 na POST (H-1); FP reguł | reguły `experimental` w `monitor`; cofnięcie podpisanego snapshotu `apps.json`; trasy `/checkout` wyłączone flagą płatności |
| 10 | przypadkowe wywołanie HTTP | test zera wywołań |
| 12 | mainnet z niezamkniętym V-1 | bramka G-MAIN wymaga zamknięcia V-1…V-6 |

---

## 8. Niewiadome i luki w specyfikacjach (do rozstrzygnięcia w zadaniach)

1. **Overlay a `include`.** Czy `docker compose -f docker-compose.yml -f <overlay>` poprawnie scala się z `include` (3.0)?
2. **Łączenie wyjść przez MoneroPay** (3.6). Od wyniku zależy ewentualna migracja `0015`.
3. **Własność tabel w teście** potrzebna do `DISABLE TRIGGER USER` (1.1). Na bazie jednorazowej jest spełniona; na dev DB nie sprawdzono.
4. **Miejsce walidacji `nodes.load()` przy starcie `worker-payments`** (3.2).
5. **Stany escrow XMRBazaar** nie mają schematu (10.2).
6. **Wektory adresów Monero:** źródło do ustalenia (2.4).
7. **`uv.lock` a `requirements.txt`** przy dodaniu `PySocks` (3.3).
8. **`CLAUDE.md` ma nieaktualne polecenie bazy dev** (§1). Poprawka należy do właściciela.
9. **Pliki [PROP]** (`chain/types.py`, `chain/nodes.py`, `chain/daemon.py`, `chain/witness.py`, `chain/witness_store.py`, `chain/node_health.py`, `keccak.py`, `provider_request`, `notify_customer`, `system_jobs`) to propozycje nazw. Kontrakty pochodzą ze specyfikacji 01, 02 i 03.

---

### Kluczowe pliki dla implementacji
- /home/charli3vintage77/Dokumenty/programming-projects/5sim-api/app/models.py
- /home/charli3vintage77/Dokumenty/programming-projects/5sim-api/migrations/versions/0014_payments.py (nowy; wzorzec: /home/charli3vintage77/Dokumenty/programming-projects/5sim-api/migrations/versions/0013_file_product.py)
- /home/charli3vintage77/Dokumenty/programming-projects/5sim-api/app/services/delivery.py
- /home/charli3vintage77/Dokumenty/programming-projects/5sim-api/app/jobs/handlers.py
- /home/charli3vintage77/Dokumenty/programming-projects/5sim-api/app/services/outbound.py
- /home/charli3vintage77/Dokumenty/programming-projects/5sim-api/tests/conftest.py
- /home/charli3vintage77/Dokumenty/programming-projects/5sim-api/docs/superpowers/specs/2026-12-12-xmr-payment-gateway-design.md (§21)
---

## 9. Co zrewidować, gdy system urośnie (system-design)

| Sygnał | Co zmienić | Dlaczego dziś nie |
|---|---|---|
| Wolumen > kilkudziesięciu faktur/dzień albo częste `witness_pending` | własny `monerod` (profil `own-node`) jako węzeł główny; publiczne węzły tylko jako świadkowie | dysk ~100 GB i synchronizacja; decyzja właściciela 2026-12-13 |
| V-1 negatywne albo świadek-demon zawodny | świadek-portfel (drugi view-only wallet-rpc) | dodatkowy kontener i synchronizacja portfela |
| Polling 30 s za wolny dla UX | callback MoneroPay jako „budzik” bez treści, w osobnym blueprincie roli panel | nowa powierzchnia HTTP; przy 10 potwierdzeniach polling nic nie kosztuje |
| Wiele produktów w jednym zamówieniu | `quantity > 1` / pozycje zamówienia | MVP: jedno zamówienie = jeden egzemplarz |
| Bot rośnie (FSM, wiele języków, kanały) | ponowna ocena aiogram 3 albo osobnego serwisu | async w synchronicznej aplikacji |
| `worker-payments` i `bot` z pełnym kontem DB | osobne role Postgresa (D-21, przed mainnetem) | najpierw działający przepływ na stagenecie |
| Więcej niż jeden host płatności | failover węzła automatyczny, kolejka `payments` z wieloma workerami (blokady już są per wiersz) | MVP: failover ręczny |
| XMRBazaar opublikuje API | implementacja konektora za istniejącym interfejsem, tylko oficjalne endpointy | API nie istnieje |

---

## 10. Poprawki po spike V-1 i przeglądzie bezpieczeństwa (2026-12-13, mają pierwszeństwo przed treścią zadań)

Źródła: `docs/superpowers/specs/xmr/07-spike-v1-v4.md` i przegląd `security-reviewer`. Sesja główna potwierdziła C1, C2 i C7 w kodzie Monero v0.18.5.5:
- **C1:** `wallet2.cpp:3063` przekazuje txid z `b.tx_hashes[idx]`, a hash sam liczy tylko dla coinbase (`:3054`).
- **C2:** `cryptonote_format_utils.cpp:243-253` nie liczy hasha transakcji.
- **C7:** `net/parse.cpp:159-199` przyjmuje tylko literał IP, `.onion` i `.i2p`. Schemat `socks5://` jest obsługiwany (`:284`).

**Wniosek:** świadek-demon (M1/M2) dowodzi tylko, że blok i txid istnieją. Nie dowodzi kwoty ani odbiorcy. Złośliwy węzeł główny może podać prawdziwy blok z podmienioną treścią transakcji (atak A1).

| Zadanie | Zmiana |
|---|---|
| 1.1 | `0014`: `payment_witness_checks.method` dopuszcza też `wallet_transfer` i `tx_proof`. Kolumna `assurance` (`inclusion`/`amount`, domyślnie `inclusion`). Allow-lista `txs` dostaje opcjonalne `witness_amount_atomic` i `subaddr_index`. Przekazane agentowi w trakcie zadania. |
| 1.5 | `TxWitness`/`WitnessEvidence` dostają `assurance`, `witness_amount_atomic` i `subaddr_index`. Reguła: przy `MONERO_NETWORK=mainnet` rozliczenie wymaga `assurance=="amount"`. Liczona kwota to `min(primary, witness)`, a każda różnica kwoty, subadresu lub wysokości daje `conflict` (nie `inconclusive`). Testy: `test_inclusion_only_evidence_never_settles_on_mainnet`, `test_amount_mismatch_is_conflict`, `test_counted_amount_is_min_of_primary_and_witness`. Na stagenecie `inclusion` wystarcza (MVP bez zmian). |
| 3.2 | `nodes.load`/walidacja startu odmawia `network=mainnet` z włączonymi płatnościami, gdy brak świadka poziomu `amount` (`wallet` albo `tx_proof`), chyba że węzeł główny ma `operator: self`. Test: `test_mainnet_requires_amount_witness`. Prefiks vanity `.onion` daje tylko ostrzeżenie (Z7). |
| 3.4 / 3.5 | `--proxy` portfela przyjmuje tylko literał IP. Kontener `tor` dostaje stały `ipv4_address` w `tor_wallet`, a entrypoint odmawia startu, gdy wartość nie jest IP. Preferowany zapis to `socks5://` (izolacja obwodu). |
| 4.4 | `agree` z M1/M2 znaczy „blok i txid istnieją”. UI i i18n nie mówią „wpłata potwierdzona” (Z5). |
| nowe 4.4b (przed 12.5) | Świadek z kwotą. Opcja A: drugi view-only wallet-rpc na węźle innego operatora. Opcja B: V-7 (`get_tx_proof` na głównym + `check_tx_proof` u świadka przez sidecar w sieci `wallet`). Najpierw spike V-7 na stagenecie (bramka G-NET2). |
| 12.x runbook | Konflikt świadka: (1) faktura do `manual_review`, pauza przyjmowania; (2) przełączenie na węzeł innego operatora; (3) `rescan_blockchain` dopiero przy uczciwym węźle; (4) uzgodnienie stanu MoneroPay; (5) w aplikacji tylko zdarzenie korygujące, nic nie kasujemy (Z4). |
| 12.5 | Warunek mainnetu: 4.4b zrobione, a strażnik z 3.2 jest aktywny. |

Otwarte (do sprawdzenia przy 4.4b): hipoteza C5b, czyli czy podrobiona transakcja v1 z jawną kwotą przejdzie przez refresh na wysokościach po RingCT. Przy przeglądzie kodu nie znaleziono odrzucenia wersji względem wysokości (wynik niepewny).

### 10.1 Fakty z zadania 3.4 (obrazy, 2026-12-13)

Ta sekcja nadpisuje szkice 03 i 04:
- **Wersje:**
  - baza `debian:trixie-slim` przypięta digestem (zamiast bookworm);
  - Monero `v0.18.5.5`, archiwum weryfikowane w buildzie offline (GPG `81AC591F…2A0BDF92` i SHA-256 z podpisanej części);
  - Tor `0.4.9.18` z deb.torproject.org, klucz `A3C4F0F9…886DDD89`.
- **Proxy portfela:** `--proxy` dostaje zawsze `socks5://<IPv4>:<port>`. `WALLET_TOR_PROXY` może być IP albo nazwą rozwiązywaną przez `getent`. Gdy nazwy nie da się rozwiązać, start kończy się kodem 78.
- **Bramka view-only:** przechodzi tylko przy błędzie RPC `-29` (watch-only) albo przy kluczu wydatków złożonym z samych zer. Każda inna odpowiedź kończy się kodem 70. Dodano `no-initial-sync=1`.
- **Tor:** dodano `SafeSocks 1`, więc klient z zadania 3.3 musi zawsze używać `socks5h` (nazwa rozwiązywana po stronie proxy).
- **Pliki:** brak osobnego `wallet-health.sh`, bo ten sam skrypt jest instalowany pod nazwą `wallet-health`. `binaryfate.asc` leży w kontekście builda.
- **Obrazy lokalne:** `local/xmr-wallet-rpc:v0.18.5.5`, `local/xmr-tor:0.4.9.18`, `local/xmr-monerod:v0.18.5.5`.
- **Do 3.5:**
  - `restart: on-failure:5` dla portfela (Q-9);
  - wolumen `tor_data` z właścicielem 10004 i prawami `0700`;
  - oba Dockerfile w `DOCKERFILES` w `config_audit.py`;
  - `aie dockerfile audit` daje fałszywy alarm `unpinned-base` dla nazw etapów (do poprawki w `aie`).

### 10.2 Przegląd `network-architect` dodatku §13 (overlay v2), 2026-12-13

Werdykt dla wszystkich punktów: approve-with-changes. Topologia jest poprawna, w tym potrzeba sieci `data-hub-pay` i `egress-bot`. Sprawdzono na żywo, że `web:5000` jest osiągalny z `data-hub`.

**Blokujące do C4/C5:**
- **B1.** Na serwerze nie ma sekretów do interpolacji. Bot i `worker-payments` dostają `env_file` z osobnym, minimalnym plikiem na rolę (`${XMR_<ROLE>_ENV_FILE:?}`), zamiast `${POSTGRES_PASSWORD:?}` w overlayu.
- **B2.** Bramka zdrowia wdrożenia (`deploy.sh`) nie może zależeć od Tora. Usługi płatności mają osobną listę i osobny timeout. Klucz `PAYMENTS_PROFILES` w `deploy.conf` jest przekazywany jako `--profile`, żeby `worker-payments` i bot dostawały nowy `HUB_TAG`.

**Zmiany C4 (overlay):**
- `data-hub-pay` definiujemy w bazowym `infra/compose.yml`, a db i redis dopisujemy tam, nie w overlayu. Inaczej naprzemienne `up` odtwarzałoby Postgresa i Redisa całej platformy. Pierwsze dodanie sieci to jednorazowe odtworzenie db i redis: **zgoda właściciela i backup**. Przed tym `--dry-run up`.
- Bot dostaje jawne `command: ["flask","bot","run"]`, inaczej uruchomiłby gunicorn na `0.0.0.0:5000`.
- `ip_range` (np. `.128/25`) w sieciach ze stałymi adresami.
- `enable_icc: "false"` we wszystkich sieciach z egressem (także `monero_p2p`).
- Usunąć `payments-devpub` i trzeci `SocksPort` z `torrc.dev`. Host i tak dosięga kontenerów w sieciach `internal` po IP.
- RPC świadka-portfela bindowany tylko w `wallet_witness`.

**Zmiany C5:**
- `RESERVED_SLOTS = {1,3,4,5}` w `panels/infra_admin/onboarding.py`.
- Test nakładania podsieci obejmuje pliki płatności.
- `views_apps.py` odmawia slotu z rezerwy.
- Asercje:
  - każda sieć płatności poza `{tor_egress, egress-bot, monero_p2p, node_egress}` ma `internal: true`, a sieci z egressem mają ICC wyłączone;
  - IPv6 jest wyłączone;
  - `SocksPort` z `torrc` jest równy `ipv4_address` Tora;
  - poza db i redis nikt w `data-hub-pay` nie uruchamia CMD obrazu.
- Wrapper:
  - ścieżki absolutne;
  - `unset` dla `COMPOSE_*` (w tym `COMPOSE_REMOVE_ORPHANS` i `COMPOSE_PROFILES`) oraz kluczy platformy z powłoki.

**Poprawki w 04 §13:**
- §13.3 pkt 6 i §13.10: dopisać kolumnę „host”. Sieci `internal` mają adres bramy `.1` na hoście, a na laptopie słuchają tam usługi hosta.
- §13.5: zawsze `socks5://`.
- §13.7: bez `devpub`.

**Aplikacja (nowe zadanie 2.0, w toku):** `_run` w `app/jobs/core.py` odmawia joba, którego handler ma `queue` inne niż kolejka workera (fail closed, `wrong_queue`). Bez tego job `payments.*` wstawiony na kolejkę domyślną wykonałby ogólny `worker`, który ma clearnet.

**Do decyzji właściciela:**
- reguły nft: `br-hub-bot` obowiązkowo z tylko tcp/443 bez LAN, hosta i link-local, oraz `input` dla mostów płatności (albo `gateway_mode_ipv4: isolated`, do sprawdzenia na Dockerze 29);
- V-A3 (sloty 3–5 w bazie onboardingu);
- zgoda na jednorazowe odtworzenie db i redis;
- osobne role DB i użytkownicy ACL Redisa dla bota i `worker-payments` przed mainnetem (D-21);
- czy bot potrzebuje `APP_ENCRYPTION_KEY`.

### 10.3 Przegląd `docker-security-engineer` zadania 3.4, 2026-12-13

Werdykt: approve-with-changes, bez blokad.

**Zlecone do 3.4:**
- **R1.** Dwufazowy start portfela. Faza 1: `offline=1`, bind `127.0.0.1`, sama bramka. Faza 2: właściwy config i ponowna bramka. Dziś RPC i auto-refresh startują przed bramką.
- **R2.** Adres sklepu nie może trafiać do logów kontenera.
- **L1.** Bramka przyjmuje tylko błąd `-29`.
- **L2.** Bez bitów setuid i setgid w obrazach.
- **L3.** Klucz repo Tora w repo i przypięty SHA-256 pliku `.deb`.
- **L4.** Osobny uid dla `monerod`.

**Do 3.5 (asercje w `check_payments_compose.py`) dla `monero-wallet-rpc`:**
- brak `entrypoint` i `command`;
- `WALLET_TOR_PROXY` jest literałem IPv4 równym `ipv4_address` Tora;
- `read_only`, `cap_drop: [ALL]`, `no-new-privileges`;
- tmpfs `/tmp` co najmniej 64m;
- `restart: on-failure:5`;
- `stop_grace_period` co najmniej 60s;
- brak `ports`;
- limity zasobów.

Dla Tora: wolumen `tor_data` (10004, `0700`).

Do CI: test `--real` przy zmianie `MONERO_VERSION` (L6) i skan CVE (Trivy, decyzja właściciela).

**Do decyzji (`security-architect` / właściciel):**
- **I3:** `SocksPort` workera nie ogranicza celów. Przejęty `worker-payments` ma anonimowy kanał do internetu. Opcja: tylko świadkowie `.onion` i `OnionTrafficOnly` także na `.36`. W spike'u 2 z 5 węzłów stagenet były clearnet (TLS i HTTP przez exit).
- **I4:** bramka dowodzi, że RPC nie może wydawać, a nie że klucza nie ma na dysku. Portfel tworzymy wyłącznie przez `--generate-from-view-key` (runbook 04 §5.3).
