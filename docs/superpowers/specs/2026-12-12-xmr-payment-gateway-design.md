# XMR Payment Gateway + Telegram Merchant Bot — projekt (design)

> **Status: PROJEKT DO AKCEPTACJI — rewizja 3 (2026-12-13).** Rewizja 2 (po przeglądzie
> `security-reviewer` i `postgres-reviewer`, §20) + konsolidacja szkiców obszarowych
> `docs/superpowers/specs/xmr/01…06` i decyzja właściciela „na razie bez własnego węzła” (**§21 ma
> pierwszeństwo przed §0–§20 tam, gdzie się różnią**). **Bez kodu.** Żaden pakiet nie został
> zainstalowany, żaden plik aplikacji nie został zmieniony. Implementacja startuje dopiero po akceptacji
> właściciela i po zatwierdzeniu planu `docs/superpowers/plans/2026-12-12-xmr-payment-gateway.md`.
>
> Wtyczka Superpowers **nie jest zainstalowana** (`~/.claude/plugins/installed_plugins.json`) — jej
> workflow (discovery → brainstorming → design → niezależny review → bramka → plan) prowadzony ręcznie.
> Ścieżka `docs/superpowers/` zgodnie z briefem; po akceptacji decyzje trafią jako ADR-020 do
> `.docs/architecture/ADR.md`.

---

## 0. Streszczenie

Delivery Hub już umie **wydawać** towar (jednorazowy link `/d/<token>`, magazyn, akcje po dostawie),
**wyceniać** go w XMR (`Product.price_usd` + kurs CoinGecko z `price.refresh`) i **pokazywać** katalog
(proces `HUB_ROLE=shop`). Brakuje jednego ogniwa: **„płatność potwierdzona → wydaj link"** — dziś robi
to człowiek (panel) albo skrypt (`POST /api/v1/external/links`).

Projekt dodaje to ogniwo jako moduł `payments` w istniejącym monolicie oraz **trzeci proces tej samej
aplikacji — `HUB_ROLE=bot`** — merchant bota Telegram: katalog → faktura XMR → śledzenie płatności →
automatyczna dostawa jednorazowego linku.

Kluczowe decyzje (uzasadnienia w §3):

1. **MoneroPay + `monero-wallet-rpc` z portfelem *view-only*** — serwer nigdy nie ma klucza wydającego;
   zwroty ręczne z osobnego portfela właściciela (§10).
2. **Tylko polling w MVP, bez callbacków.** Callbacki MoneroPay są niepodpisane i bez retry; przy 10
   potwierdzeniach (~20 min) polling co 30 s nic nie kosztuje, a `web` nie musi być w sieci płatności.
3. **Tabela `jobs` jako transactional outbox** + sweeper odzyskujący zgubione pushe.
4. **Kwoty w piconero (`BIGINT`)**, nigdy `float`; kurs i kwota zamrożone na fakturze.
5. **Dziennik księgowy podwójnego zapisu** z nagłówkami i kluczem idempotencji, append-only.
6. **Bot: long polling `getUpdates`**, tylko czaty prywatne, bez publicznego webhooka, bez nowej
   biblioteki — przez istniejące `outbound.telegram_call`.
7. **XMRBazaar: API nie istnieje** (changelog 2026-05-15: *„not launched yet"*) → konektor jako
   wyłączony interfejs + ręczny import zamówienia; zamówienia „direct" mogą płacić na naszą fakturę.
8. **XMR Checkout — poza MVP** (wymaga oddania prywatnego klucza view stronie trzeciej lub self-hostingu).

---

## 1. Discovery — stan faktyczny (zweryfikowany w kodzie 2026-12-12)

### 1.1 Co istnieje i będzie użyte ponownie

| Potrzeba | Istniejący element | Plik |
|---|---|---|
| Wydanie towaru | `create_link(product, ...)` — rezerwuje stock (`pool`), audytuje, **commituje** | `app/services/delivery.py:324` |
| Maszynowe wydanie linku | `POST /api/v1/external/links` (Bearer `ApiToken`, `Idempotency-Key`) | `app/modules/api_tokens.py:202` |
| Cena | `Product.price_usd NUMERIC(12,2)`; kurs w `app_settings['price.xmr_usd']` | `app/models.py:253`, `app/jobs/handlers.py:309` |
| Joby z idempotencją | `create_job` bez commita, `UNIQUE jobs.idempotency_key`, backoff, `PermanentJobError` | `app/jobs/core.py:73` |
| Okresowe joby | `SYSTEM_JOBS` + advisory lock, tick co 30 s | `app/jobs/scheduler.py:16` |
| Sekrety | `SecretRef` + Fernet | `app/models.py:92`, `app/common/crypto.py` |
| Dostawcy | `Integration` + katalog `PROVIDERS`, test połączenia | `app/services/providers.py`, `outbound.test_integration` |
| Wyjście HTTP | `outbound.py` (SSRF guard: LAN dozwolony celowo), `telegram_call` | `app/services/outbound.py` |
| Bot Telegram (wyjście) | integracja `telegram_bot`, akcja `telegram_message` | `app/jobs/handlers.py:227` |
| RBAC / MFA | role w kodzie; `totp_match_step` + `mark_step` (anty-replay TOTP) | `app/common/auth.py:22,120,141` |
| Audyt / alerty | `audit.record`, `audit_events` append-only; `notify.emit` | `app/common/audit.py`, `app/services/notify.py` |
| Izolacja procesów | `HUB_ROLES = ("panel","shop")`, `Config.validate()` | `app/config.py:48,126` |

### 1.2 Czego nie ma (więc nie ma czego duplikować)

Modeli zamówienia, faktury, transakcji, salda, ledgera, zwrotu; kont kupujących (kupujący = posiadacz
tokenu, ADR-009 — bez zmian); procesu odbierającego wiadomości z Telegrama; jakiegokolwiek wywołania
xmrbazaar.com (ADR-012); mechanizmu „świeżego MFA” (step-up) dla wrażliwych akcji; odzyskiwania jobów,
których `push` do RQ się nie udał.

### 1.3 Ograniczenia istniejącego kodu, które projekt musi obejść

1. **`create_link` nie nadaje się do transakcji fulfillmentu**: commituje sam (`delivery.py:356`), a gdy
   zabiera ostatni egzemplarz, `notify.stock_empty → emit → notify_later` robi **drugi commit**
   (`notify.py:74`). Wybiera też tylko `status='available'` (`delivery.py:336`), więc nie wyda egzemplarza
   zarezerwowanego dla zamówienia. → Wydzielenie `_build_link(product, *, stock_item_id=None, deferred: list)`
   bez commitów; `create_link` = `_build_link` + commit + wysyłka odroczonych powiadomień (zachowanie bez zmian).
2. **`push()` przy błędzie** ustawia `failed` bez compare-and-set i rzuca `ApiError` (`core.py:97-113`);
   job utworzony, ale niewypchnięty (awaria między COMMIT a push), zostaje `queued` na zawsze. → sweeper §7.3.
3. **Kurs**: `price.refresh` co 3600 s, kurs uznawany za ważny 24 h, akceptowany każdy > 0
   (`handlers.py:335`). → przy włączonych płatnościach odświeżanie co 300 s, faktura odmawia przy kursie
   starszym niż 900 s lub odbiegającym > 20% od poprzedniego.
4. **Integracje `auth_type=none` można przepiąć na inny `base_url` bez sekretu** (`integrations.py:87-95`),
   a `integrations.write` ma operator. Dla dostawcy płatności to oznaczałoby możliwość podstawienia
   fałszywego MoneroPay. → URL MoneroPay **wyłącznie z env** (`MONEROPAY_URL`), nieedytowalny w panelu.
5. **`public_url()` potrzebuje kontekstu żądania**, gdy brak `PUBLIC_BASE_URL` (`delivery.py:320`) —
   w jobie/bocie by się wywaliło. → `PUBLIC_BASE_URL` wymagany przy włączonych płatnościach (`validate()`).
6. **Linki wygasają i zwalniają egzemplarz** (`expire_due`, `delivery.py:586`) — dla opłaconego zamówienia
   oznaczałoby to utratę towaru. → §7.4.
7. **Niezacommitowana praca w drzewie** (`Product.kind`+`'file'`, `DeliveryLink.file_enc`,
   `app/services/file_delivery.py`) **nie ma migracji**; `flask db heads` = `0012`. → ona dostaje `0013`,
   płatności `0014` (`down_revision='0013'`).
8. **Istniejące, niezależne od projektu** (do osobnej decyzji, §19): sieć compose `internal` nie ma
   `internal: true`; RQ używa domyślnego serializera (pickle) — zapis do Redis ≈ wykonanie kodu w workerze,
   który zna `APP_ENCRYPTION_KEY`.

### 1.4 Fakty zewnętrzne (zweryfikowane 2026-12-12)

**MoneroPay** v2.8.1 (2025-11-24, GPL-3.0) — `moneropay.eu/api/*`, `github.com/moneropay/moneropay`:
`POST /receive {amount, description?, callback_url?}` → nowy **subaddress**; `GET /receive/:address?min=&max=`
→ `amount.expected`, `amount.covered.{total,unlocked}`, `complete`, `transactions[]` (`amount, confirmations,
double_spend_seen, fee, height, timestamp, tx_hash, unlock_time, locked`); `GET /health`; `POST /transfer`
(nie używamy). Kwoty w **piconero (int)**. Callbacki niepodpisane, bez retry; dokumentacja zaleca polling.
API bez uwierzytelnienia („run inside local network”). Obsługuje portfel **view-only**. Wymaga
`monero-wallet-rpc` + PostgreSQL **lub SQLite**. Brak expiry faktur. `DELETE /receive` nieudokumentowany —
nie używamy. Strona opcji jest częściowo nieaktualna względem CHANGELOG 2.7.0 (weryfikacja `-h` w fazie 3).

**XMR Checkout** (`xmrcheckout.com/docs`, `/faq`): non-custodial, ale wymaga **prywatnego klucza view** na
ich serwerze (lub self-host, open source); webhook z nagłówkiem `X-Webhook-Secret` (bez HMAC), tylko na
publiczny HTTPS; `confirmation_target` 0–10, po celu przestaje sprawdzać (reorg niewykrywany); kurs fiat
niezamrożony; brak zwrotów.

**XMRBazaar** (`/changelog/`, `/faq/`): 2026-05-15 *„Started development of XmrBazaar API … (not launched
yet)”*; zapowiedzi: eksport zamówień CSV, „TX detection via view key”. **Brak publicznego API.**
Non-custodial; direct payment albo multisig 2-of-3 w przeglądarce.

---

## 2. Mapa zależności

```
 bot (HUB_ROLE=bot) ── app/bot/{runner,router,views}.py ──getUpdates/send──► api.telegram.org
        │
        ▼
 app/services/orders.py ──► app/services/payments/{orchestrator,verification,ledger,refunds,policy}.py
        │                                  │
        │                                  ▼  HTTP, sieć `payments` (internal)
        │                   payments/providers/{base,registry,moneropay}.py ──► MoneroPay
        │                                                     │ sieć `wallet` (internal)
        │                                                     ▼
        │                                         monero-wallet-rpc (view-only) ──► monerod
        ▼
 jobs: payments.reconcile · payments.check_invoice · order.fulfill · bot.notify
        │
        ▼
 delivery._build_link (nowe, bez commitów) ── create_link (bez zmiany zachowania)
```

| Plik / obszar | Zmiana | Rodzaj |
|---|---|---|
| `app/models.py` | +`Order`, `PaymentInvoice`, `PaymentTransaction`, `PaymentEvent`, `LedgerJournal`, `LedgerEntry`, `PaymentRefund`, `BotCustomer`, `BotUpdate`; `StockItem.reserved_order_id`; `Product.bot_visible` | additive |
| `migrations/versions/0014_payments.py` | tabele, indeksy, triggery append-only i bilansu | additive |
| `app/services/delivery.py` | `_build_link` (bez commitów, jawny `stock_item_id`, odroczone powiadomienia); `_release_item` świadome zamówień; `delete_product` → 409 przy zamówieniach | refaktor kompatybilny |
| `app/services/notify.py` | wariant odroczony (zbiera, wysyła po commicie) | additive |
| `app/services/providers.py`, `outbound.py` | `moneropay` w katalogu; klient dostawcy: bez przekierowań, limit 256 KiB | additive |
| `app/services/orders.py`, `app/services/payments/*`, `app/bot/*` | nowe | nowe |
| `app/jobs/handlers.py`, `scheduler.py` | nowe handlery; `SYSTEM_JOBS` +`payments.reconcile` (30 s); `price.refresh` 300 s przy płatnościach | additive |
| `app/config.py` | `HUB_ROLES += "bot"`; `MONEROPAY_URL`, `PAYMENTS_ENABLED`; walidacja `PUBLIC_BASE_URL` | additive |
| `app/common/auth.py` | nowe uprawnienia; **step-up MFA** (`require_fresh_totp`) | additive |
| `app/modules/payments.py` + `app/templates/payments/` | panel | nowe |
| `app/modules/shop.py` + `app/templates/shop/` | checkout web (faza 7) | additive |
| `app/i18n/{pl,en}.json` | `payments.*`, `orders.*`, `bot.*` | additive |
| `docker-compose.payments.yml` | `moneropay`, `monero-wallet-rpc`, `monerod`, `bot`; sieci | nowe |

---

## 3. Brainstorming — warianty i rekomendacje

### 3.1 Silnik płatności

| Wariant | Za | Przeciw | Decyzja |
|---|---|---|---|
| **A. MoneroPay + wallet-rpc view-only** | subaddress na fakturę, piconero, `/health`, partial payments, self-hosted | niepodpisane callbacki (nie używamy), brak expiry (robimy sami) | **Rekomendowany** |
| B. Bezpośrednio `monero-wallet-rpc` | jeden komponent mniej | piszemy sami śledzenie subaddressów i stan | później, przez ten sam interfejs |
| C. XMR Checkout (SaaS) | zero infrastruktury | klucz view u strony trzeciej, kurs niezamrożony, reorg | poza MVP (D-7) |
| D. BTCPay + plugin Monero | dojrzały | ciężki, dubluje panel/RBAC | odrzucony |

### 3.2 Baza MoneroPay

| Wariant | Ocena |
|---|---|
| **SQLite w wolumenie MoneroPay** | **Rekomendowany na MVP**: MoneroPay nie musi widzieć serwera Postgres aplikacji, zero nowych usług; stan MoneroPay jest odtwarzalny (prawda o płatnościach i tak jest w naszej bazie i w łańcuchu) |
| Osobny mały Postgres w sieci `payments` | gdy wolumen urośnie; więcej utrzymania |
| Baza `moneropay` na Postgresie aplikacji | odrzucone: MoneroPay musiałby dołączyć do sieci `internal` (widzi Postgres, Redis i `web`) |

### 3.3 Węzeł Monero

**Własny `monerod` (pruned, ~100 GB SSD) na produkcji** — `monero-wallet-rpc` nie waliduje w pełni łańcucha,
więc zdalny węzeł mógłby ukrywać lub opóźniać transakcje. Zdalny węzeł tylko na **stagenet** (D-2).

### 3.4 Merchant bot — transport

| Wariant | Decyzja |
|---|---|
| **Long polling `getUpdates`, cienki klient na `outbound.telegram_call`** | **Rekomendowany**: brak publicznej powierzchni (panel za WireGuard, ADR-017), brak nowej zależności, synchroniczny jak reszta |
| Webhook Telegrama w procesie `shop` | odrzucony na MVP (nowy publiczny POST) |
| aiogram 3 / python-telegram-bot | odrzucony: async w synchronicznej aplikacji, nowa zależność; do ponownej oceny, jeśli bot urośnie |

### 3.5 Wykrywanie płatności

**Polling co 30 s** przez `payments.reconcile` (MoneroPay sam pyta portfel co 5 s). Callbacki — opcja na
później, tylko jako „budzik” bez treści, w osobnym blueprincie roli `panel` (warunki w §20, S-7).

### 3.6 Outbox, rezerwacja, nadpłata

- Outbox = tabela `jobs` (wzorzec istnieje) + sweeper — nie osobna tabela.
- **Rezerwacja egzemplarza przy wystawieniu faktury** (`stock_items.reserved_order_id`) — klient nie płaci
  za coś, czego nie ma. Dla `shared`/`action_only` brak puli → brak rezerwacji.
- Nadpłata **nie** tworzy salda klienta (system sald nie istnieje) — to zobowiązanie `refund_liability`.

---

## 4. Moduł `payments`

### 4.1 Komponenty briefu → pliki

| Komponent | Implementacja |
|---|---|
| Payment Orchestrator | `payments/orchestrator.py` — `open_invoice(order)`, `refresh_invoice(invoice_id)` |
| Provider Interface + Registry | `payments/providers/base.py` (Protocol), `registry.py` |
| Monero Payment Adapter | `payments/providers/moneropay.py` |
| Verification Service | `payments/verification.py` — czysta funkcja `evaluate()` |
| Confirmation Monitor / Reconciliation | joby `payments.reconcile`, `payments.check_invoice` |
| Order Fulfillment | `orders.fulfill(order_id)` + job `order.fulfill` |
| Refund Service | `payments/refunds.py` |
| Payment Ledger | `payments/ledger.py` |
| XMRBazaar Connector | `app/services/marketplace/xmrbazaar.py` — interfejs, `capabilities()` → `unavailable` |
| Admin API / Checkout | `app/modules/payments.py`, `app/modules/shop.py`, `app/bot/*` |
| Webhook Receiver | **poza MVP** (§3.5) |

### 4.2 Interfejs dostawcy

```python
class PaymentProvider(Protocol):
    id: str
    def create_invoice(self, *, amount_atomic: int, reference: str) -> ProviderInvoice: ...
    def get_invoice(self, external_id: str) -> ProviderInvoiceState: ...   # JEDYNE źródło prawdy
    def check_health(self) -> ProviderHealth: ...
```

- Klient HTTP dostawcy: URL z env, **bez przekierowań**, odpowiedź ≤ 256 KiB czytana strumieniowo,
  timeout 10 s, `Content-Type: application/json` wymagany. `ProviderInvoiceState` normalizowany przez
  allow-listę pól: kwoty `int ≥ 0`, `tx_hash` = 64 hex, `confirmations`/`height`/`unlock_time` `int ≥ 0`,
  `locked`/`double_spend_seen` `bool`; cokolwiek innego → `ProviderContractError` → `manual_review` + alert.
- `get_payment_status`, `list_transactions`, `reconcile_invoice` z briefu wynikają z `get_invoice` (stan
  zawiera transakcje) i logiki orkiestratora.
- Faktura **na stałe** zapisuje `provider` i `integration_id` (trigger blokuje ich UPDATE). Brak fallbacku:
  awaria przy `create_invoice` → komunikat „spróbuj za chwilę”, zamówienie bez faktury, retry idempotentny.
- Healthcheck „portfel naprawdę view-only”: skrypt w kontenerze wallet (`query_key spend_key` musi zwrócić
  błąd/zera) przy starcie; wynik w `/health` MoneroPay → panel. Niezgodność = płatności wyłączone + alert krytyczny.

### 4.3 Precyzja i kursy

- `1 XMR = 10^12 piconero`; `BIGINT`. `amount_atomic = ceil(price_usd × 10^12 / rate_usd)` liczone w
  `decimal.localcontext(prec=40)`, `ROUND_CEILING` do liczby całkowitej. Wyświetlanie: `Decimal(atomic) / 10**12`, 12 miejsc.
- Faktura zapisuje `price_usd`, `rate_usd NUMERIC(18,8)`, `rate_fetched_at`.
- Kurs: odmowa faktury, gdy starszy niż `payments.max_rate_age_s` (900) albo różni się od poprzedniego o
  więcej niż `payments.max_rate_jump_pct` (20) — wtedy alert i ręczne potwierdzenie kursu przez admina.
- Test statyczny: zakaz `float(` i literałów zmiennoprzecinkowych w `app/services/payments/**`.

---

## 5. Model danych

`id BIGINT PK`, `created_at/updated_at timestamptz`. FK do `users` — **RESTRICT** w tabelach append-only
(albo wyjątek na `actor_id` dokładnie jak w triggerze `audit_events`, `0001_initial_schema.py:314-326`).

### `orders`
| Kolumna | Uwagi |
|---|---|
| `public_ref varchar(16) UNIQUE` | np. `HB-7KQ2M9`; pokazywany klientowi, nie daje dostępu |
| `access_token_hash char(64) UNIQUE NULL` | web: `/o/<token>` |
| `channel` CHECK `('telegram','web','api','xmrbazaar')` | |
| `bot_customer_id` FK NULL, `product_id` FK **RESTRICT** | |
| `quantity int CHECK (quantity = 1)` | MVP |
| `price_usd NUMERIC(12,2) CHECK (> 0)` | snapshot |
| `status` CHECK (§6.2) | |
| `delivery_link_id` FK **RESTRICT** NULL UNIQUE | |
| `fulfill_job_id` FK `jobs` NULL, `fulfill_attempts int` | outbox §7.3 |
| `external_ref varchar(100)` NULL, `UNIQUE(channel, external_ref)` | |
| `paid_at`, `fulfilled_at`, `cancelled_at`, `version int` | |

Indeksy: `(status, updated_at)`, `(bot_customer_id, created_at)`, `(product_id)`.
`delete_product` sprawdza zamówienia wcześniej i zwraca **409** (nie IntegrityError/500).

### `payment_invoices`
| Kolumna | Uwagi |
|---|---|
| `order_id` FK RESTRICT | **`UNIQUE(order_id) WHERE status <> 'failed'`** — jedno zamówienie = jedna faktura (po wygaśnięciu bez wpłaty zamówienie jest anulowane; nowa próba = nowe zamówienie) |
| `provider`, `integration_id` | niezmienne (trigger) |
| `external_id`, `address` | `UNIQUE(provider, external_id)` |
| `amount_expected_atomic BIGINT CHECK (> 0)` | |
| `amount_received_atomic`, `amount_confirmed_atomic BIGINT CHECK (≥ 0)` | |
| `price_usd`, `rate_usd CHECK (> 0)`, `rate_fetched_at` | |
| `confirmations_required int CHECK (≥ 1)` | |
| `expires_at`, `expires_at_height BIGINT NULL`, `watch_until` | expiry czasem i wysokością bloku |
| `status` (§6.1), `flags text[]` (`overpaid`, `late`) | |
| `last_checked_at`, `last_provider_error` (kod) | |

Indeksy: `(status, last_checked_at)`, `(status, expires_at)`, `(status, watch_until)`.

### `payment_transactions`
`invoice_id` FK, `provider`, `tx_hash char(64)`, `address`, `amount_atomic CHECK (> 0)`, `confirmations`,
`height`, `block_timestamp`, `unlock_time BIGINT`, `locked bool`, `double_spend_seen bool`,
`first_seen_at`, `last_seen_at`. **`UNIQUE(provider, tx_hash, address)`**, indeks `(invoice_id)`.
Ta sama `tx_hash` na adresach dwóch faktur jest **normalna** (jedna transakcja może opłacić dwa zamówienia).
Do sprawdzenia w fazie 3: czy MoneroPay łączy kilka wyjść tej samej transakcji na ten sam subaddress
w jeden wpis — jeśli nie, klucz rozszerzamy o indeks wyjścia.

### `payment_events` (append-only)
`invoice_id`, `order_id`, `kind`, `from_status`, `to_status`, `data jsonb` (allow-lista, bez surowych
odpowiedzi), `actor_label`. Indeks `(invoice_id, created_at)`. Trigger: brak UPDATE/DELETE/TRUNCATE.

### Ledger — `ledger_journals` + `ledger_entries` (append-only, podwójny zapis)

`ledger_journals`: `id uuid PK`, `kind`, `invoice_id`, `order_id`, `tx_hash NULL`,
**`idem_key text UNIQUE NOT NULL`** (`receipt:{inv}:{tx}`, `settle:{inv}`, `overpay:{inv}`,
`refund_due:{refund}`, `refund_sent:{refund}`, `manual:{inv}:{n}`), `created_by`, `memo`.

`ledger_entries`: `journal_id` FK, `account` CHECK, `amount_atomic BIGINT CHECK (<> 0)` (ze znakiem:
`+` = debet, `−` = kredyt). Indeks `(journal_id)`.

Wymuszenia w bazie:
- **Deferrable constraint trigger** przy COMMIT: `SUM(amount_atomic) = 0` dla każdego dziennika, który
  ma wpisy; wpisy mogą być dodane **tylko** do dziennika utworzonego w bieżącej transakcji
  (`xmin` nagłówka = bieżąca transakcja) — nie da się dopisać zbilansowanej pary do starego dziennika.
- Append-only: brak UPDATE/DELETE, `BEFORE TRUNCATE` blokuje.
- Idempotencja: ponowne przetworzenie tej samej tx trafia na `UNIQUE idem_key` → `ON CONFLICT DO NOTHING`.

Konta: `customer_receipts` (aktywa: środki otrzymane), `suspense` (nierozliczone), `revenue`,
`refund_liability`, `write_off`.

| Zdarzenie | Dziennik (Dt + / Ct −) |
|---|---|
| Wpłata potwierdzona (tx) | `customer_receipts +x` / `suspense −x` |
| Rozliczenie faktury | `suspense +min(received, expected)` / `revenue −min(…)` |
| Odpis tolerancji niedopłaty (jeśli tolerancja > 0) | `write_off +d` / `revenue −d` … wraz z rozliczeniem do pełnej ceny |
| Nadwyżka / wpłata spóźniona / niedopłata do zwrotu / manual review | `suspense +y` / `refund_liability −y` |
| Pełny zwrot opłaconego zamówienia | `revenue +p` / `refund_liability −p` |
| Zwrot wysłany | `refund_liability +z` / `customer_receipts −z` |
| Ręczne rozliczenie (admin, §12) | `suspense +r` / `revenue −r` z `kind=manual_settlement` |

Niezmienniki testowane: saldo `suspense` per faktura ≥ 0 po każdej operacji; `refund_liability` per
zamówienie ≥ suma wniosków `approved`+`sent`.

### `payment_refunds`
`order_id`, `invoice_id`, `amount_atomic CHECK (> 0)`, `destination_address_enc` (Fernet),
`destination_source` CHECK (`customer_bot`, `customer_web`, `operator`), `reason`, `status` CHECK
(`requested`, `approved`, `rejected`, `sent`, `cancelled`), `requested_by`, `approved_by`
(CHECK `approved_by IS NULL OR approved_by <> requested_by`), `tx_hash`, `sent_at`.

### `bot_customers`, `bot_updates`
`bot_customers`: `telegram_user_id BIGINT UNIQUE`, `language`, `blocked`, `last_seen_at` — bez username,
imienia, telefonu. Dla czatu prywatnego `chat_id == user_id`, więc nie trzymamy go osobno.
`bot_updates`: `update_id BIGINT PK`, `received_at` — deduplikacja aktualizacji (retencja 7 dni).

### Zmiany istniejących tabel
- `stock_items.reserved_order_id BIGINT NULL FK orders RESTRICT` + indeks; jedyne źródło prawdy rezerwacji
  zamówienia (zamówienie nie trzyma osobnego `stock_item_id`). CHECK
  `NOT (reserved_link_id IS NOT NULL AND reserved_order_id IS NOT NULL)` dodany jako `NOT VALID`, potem
  `VALIDATE CONSTRAINT`, z `lock_timeout` (dziś: 3 `available` bez wskaźników, 5 `delivered` z `reserved_link_id` —
  przejdzie walidację).
- `products.bot_visible boolean NOT NULL DEFAULT false`.

### Migracja
`0014_payments` po `0013` (praca w toku nad `file`). Kolejność: kolumny/ograniczenia `stock_items` i
`products` → `orders` → reszta tabel → funkcje i triggery. **Downgrade odmawia**, gdy `orders` lub
`ledger_entries` nie są puste; przed jakimkolwiek downgrade `scripts/backup.sh`.

### Dostawcy
Bez tabeli `payment_providers`: `Integration(provider='moneropay')` dla testu połączenia i panelu, ale
`base_url` pochodzi z env i nie jest edytowalny. Aktywny dostawca i polityki w `app_settings` — zmiana
tylko admin + step-up MFA + audyt + alert.

---

## 6. Maszyny stanów

Każde przejście: `UPDATE … WHERE id=:id AND status=:from` (CAS) **w transakcji, która wcześniej zrobiła
`SELECT … FOR UPDATE` na fakturze/zamówieniu**, + wpis w `payment_events`. Tabela `TRANSITIONS` w kodzie;
test odrzuca każde przejście spoza niej.

### 6.1 Faktura

| Z | Do | Warunek |
|---|---|---|
| `created` | `pending` | dostawca zwrócił adres |
| `created` | `failed` | błąd dostawcy przy tworzeniu |
| `pending` | `detected` | jest tx (0+ konf.) |
| `pending` | `expired` | `now > expires_at` **i** brak jakiejkolwiek tx |
| `pending` | `cancelled` | klient/admin, brak tx |
| `detected` | `partially_paid` | suma < expected |
| `partially_paid` | `detected` | dopłata do pełnej kwoty |
| `partially_paid` | `underpaid` | minął termin (wg wysokości bloku) i suma < expected |
| `detected` | `confirming` | suma ≥ expected, potwierdzenia < wymaganych |
| `confirming` | `confirmed` | §7.1 spełnione |
| `expired`, `cancelled` | `manual_review` | spóźniona wpłata w oknie `watch_until` |
| dowolny nieterminalny | `manual_review` | double-spend, regresja, `unlock_time>0`, błąd kontraktu |
| `underpaid`, `manual_review` | `confirmed` | ręczne rozliczenie admina (§12) |

`detected`/`confirming` **nie wygasają** — wpłata wysłana przed terminem dostaje czas na potwierdzenia.
O „spóźnieniu” decyduje wysokość/czas bloku transakcji (`expires_at_height`), nie moment, w którym nasz
polling ją zobaczył. Nadpłata = flaga `overpaid` + dziennik `refund_liability`; stan zwrotów żyje tylko
w `payment_refunds` (faktura nie zmienia stanu przy zwrocie).

### 6.2 Zamówienie

| Z | Do | Warunek |
|---|---|---|
| `awaiting_payment` | `paid` | faktura `confirmed` |
| `awaiting_payment` | `cancelled` | faktura `expired`/`cancelled` **bez żadnej tx** (sprawdzane pod blokadą) |
| `awaiting_payment`, `cancelled` | `manual_review` | faktura `underpaid`/`manual_review` |
| `manual_review` | `paid` | ręczne rozliczenie admina |
| `manual_review` | `cancelled` | odrzucenie (+ dziennik zwrotu całości) |
| `paid` | `fulfilled` | job `order.fulfill` (w jednej transakcji z utworzeniem linku) |
| `paid` | `manual_review` | `PermanentJobError` (np. `product_inactive`) albo wyczerpane próby |

`processing` z briefu pominięty — link i `fulfilled` powstają w jednej transakcji, więc ten stan nigdy nie
byłby widoczny. `draft` niepotrzebny (zamówienie powstaje przy potwierdzeniu).

### 6.3 Escrow XMRBazaar (ręczny)
`escrow_created → escrow_funded → escrow_pending_release → escrow_released`; `escrow_refunded`,
`escrow_disputed`, `escrow_cancelled`. Do `paid` tylko decyzją admina po `escrow_released`.

---

## 7. Weryfikacja i fulfillment

### 7.1 `verification.evaluate(invoice, state, policy) → Decision` (czysta funkcja)

1. `state.address == invoice.address`; inaczej `manual_review(mismatch)`.
2. Dedup tx po `(tx_hash, address)`. Każda tx z `double_spend_seen` → `manual_review` (twarde).
3. Każda tx z `unlock_time > 0` → `manual_review` (zablokowane środki), **niezależnie od polityki**.
4. Kwota potwierdzona = suma tx z `confirmations ≥ required` **i** `locked == false`. Pole `complete`
   dostawcy jest ignorowane — liczymy sami względem `amount_expected_atomic`.
5. Monotoniczność względem zapisanych tx: spadek konfirmacji/kwoty albo zniknięcie tx → `manual_review(regression)` + alert.
6. Spóźnienie: `height` tx > `expires_at_height` (gdy dostępne) albo `block_timestamp > expires_at`.
7. Wynik: nowy status, operacje ledgera (z `idem_key`), efekt dla zamówienia, alerty, egzemplarz do zwolnienia.

### 7.2 Polityka (`app_settings`, zmiana: admin + step-up MFA)

| Ustawienie | Domyślnie |
|---|---|
| `payments.confirmations_required` | **10** (min. 1; 0-conf nigdy nie wyzwala fulfillmentu) |
| `payments.fast_confirmations` | wyłączone (D-8) |
| `payments.invoice_ttl_min` | 30 |
| `payments.late_watch_days` | 7 |
| `payments.underpay_tolerance_atomic` | 0 |
| `payments.max_rate_age_s` / `max_rate_jump_pct` | 900 / 20 |
| `payments.late_payment_policy` | `manual_review` (D-5) |
| `payments.max_open_invoices` (globalnie) | 50 |
| `payments.max_reserved_pct_per_product` | 50% dostępnych (min. 1) |

### 7.3 Przetwarzanie faktury i fulfillment (outbox)

```
payments.check_invoice(invoice_id)   [także wołane w pętli przez reconcile]
  TX: SELECT invoice FOR UPDATE
      state = provider.get_invoice(...)      ← pobierane PO założeniu blokady
      decision = evaluate(invoice, state, policy)
      upsert payment_transactions; CAS statusów; payment_events; ledger (ON CONFLICT idem_key DO NOTHING)
      jeśli zamówienie → paid:  create_job("order.fulfill", {"order_id"},
                                   idempotency_key=f"order.fulfill:{order_id}:{fulfill_attempts}")
                                orders.fulfill_job_id = job.id
      powiadomienia: create_job("bot.notify", {"order_id", "event"}, key=f"bot.notify:{order}:{event}")
  COMMIT → push(nowe joby)

order.fulfill(order_id)   (max_attempts=5)
  TX: SELECT order FOR UPDATE; jeśli delivery_link_id IS NOT NULL → return (idempotentne)
      link = delivery._build_link(product, stock_item_id=<egzemplarz z reserved_order_id>, deferred=d)
          └ przeniesienie rezerwacji CAS-em:
            UPDATE stock_items SET reserved_link_id=:l, reserved_order_id=NULL
            WHERE id=:i AND reserved_order_id=:o AND status='reserved'   -- rowcount == 1, inaczej błąd
      order paid→fulfilled (CAS), delivery_link_id=link.id; audit; create_job("bot.notify", …"fulfilled")
  COMMIT → wysyłka odroczonych powiadomień (d) → push(bot.notify)
  product_inactive / brak egzemplarza → PermanentJobError → order manual_review + alert

payments.reconcile (co 30 s, SYSTEM_JOBS)
  - check_invoice dla faktur otwartych i w oknie watch_until (batch 50, ORDER BY last_checked_at)
  - wygaszanie: CAS tylko z created/pending, bez tx → expired; zamówienie → cancelled; zwolnienie rezerwacji
  - outbox: zamówienia `paid` z jobem `queued` starszym niż 5 min → ponowny push TEGO SAMEGO joba
    (CAS queued→running w run_job chroni przed podwójnym wykonaniem); job `failed` →
    fulfill_attempts += 1 i nowy job z kluczem `…:{n}`; po 5 próbach → manual_review + alert
  - zdrowie dostawcy i węzła → alert po N kolejnych błędach
```

Test z listenerem `after_commit`: `order.fulfill` wykonuje **dokładnie jeden** commit.

### 7.4 Link dostawy dla zamówienia

- TTL linków z zamówień: `payments.order_link_ttl_h` (domyślnie 720 h = 30 dni).
- Wygaśnięcie nieodebranego linku z zamówienia **nie zwalnia egzemplarza** (`_release_item` pomija linki
  z zamówień); zamówienie dostaje flagę `delivery_expired`, a operator może wydać nowy link na ten sam
  egzemplarz (akcja „wydaj ponownie”, audytowana).
- Token linku nigdy nie trafia do `jobs.params`/`result`/`error`: `bot.notify` dostaje `order_id` i
  odszyfrowuje `token_enc` dopiero w chwili wysyłki.

---

## 8. Merchant bot Telegram (`HUB_ROLE=bot`)

### 8.1 Przepływ klienta

```
/start   → powitanie (pl/en wg language_code) + [Katalog] [Moje zamówienia] [Pomoc]
Katalog  → produkty bot_visible ∧ active ∧ cena ustawiona (inline keyboard, paginacja)
Produkt  → nazwa, opis, cena USD + ≈XMR z datą kursu, dostępność (tak/nie) → [Kup za XMR]
Kup      → podsumowanie (cena zamrożona na 30 min) → [Potwierdź] [Anuluj]
Potwierdź→ zamówienie + rezerwacja + faktura → wiadomość: dokładna kwota XMR i adres (monospace,
           łatwe do skopiowania), URI monero:, kod QR (PNG), czas ważności, numer zamówienia,
           [Odśwież status] [Anuluj]
Status   → bot edytuje wiadomość faktury: „wykryto wpłatę, 3/10 potwierdzeń” → „potwierdzono”
Dostawa  → nowa wiadomość z jednorazowym linkiem /d/… (bez podglądu linku) + „otwiera się tylko raz”
Problemy → gotowe komunikaty: niedopłata (dopłać do terminu), nadpłata (podaj adres zwrotu),
           wygaśnięcie, opóźnione potwierdzenia; zawsze numer zamówienia do supportu
Zwrot    → bot prosi klienta o adres zwrotu (walidacja adresu Monero) → wniosek w panelu
/orders  → 10 ostatnich zamówień tego użytkownika
```

Bot nigdy nie pokazuje sukcesu przed decyzją backendu — każdy status pochodzi z bazy.

### 8.2 Architektura i bezpieczeństwo bota

- `app/bot/runner.py`: `getUpdates(timeout=25, offset, allowed_updates=["message","callback_query"])`
  przez `outbound.telegram_call` (wariant z dłuższym timeoutem). **Jedna instancja**: lock w Redis z TTL
  60 s, odnawiany co 20 s, z fencing tokenem (licznik w DB zapisywany przy każdym przetworzonym update;
  stary poller po utracie locka nie zapisze). Offset także w DB, nie tylko w Redis.
- **Deduplikacja**: `INSERT INTO bot_updates(update_id) ON CONFLICT DO NOTHING` przed obsługą;
  `answerCallbackQuery` jest idempotentne po stronie Telegrama.
- **Tylko czaty prywatne**: `chat.type == 'private'`, inaczej bot odpowiada „napisz do mnie prywatnie” i
  nic nie robi. Każdy `callback_query`: `from.id == bot_customer.telegram_user_id` właściciela zamówienia.
- `callback_data` = `v1:<akcja>:<public_ref>` (≤ 64 B, regex), nigdy sekwencyjne id.
- Komunikaty asynchroniczne (status, dostawa) wysyła job `bot.notify` (retry, obsługa `429 retry_after`),
  nie pętla pollingu. Linki wysyłane z `link_preview_options.is_disabled = true`.
- Limity: per użytkownik — 3 otwarte faktury, 10 zamówień/h, 30 akcji/min; globalnie
  `payments.max_open_invoices`; per produkt `max_reserved_pct_per_product`. Redis, fail-closed.
- Tekst od użytkownika: tylko porównanie z komendami i walidacja adresu zwrotu; nigdy w logach w całości,
  nigdy do LLM; wyjście `parse_mode=HTML` z `html.escape`.
- Token bota z integracji `telegram_bot` (SecretRef). Kontener bota dostaje **minimalny `env_file`**
  (baza, Redis, `APP_ENCRYPTION_KEY`, `PUBLIC_BASE_URL`, `MONEROPAY_URL`) — bez kluczy 5SIM, SMTP itd.
- QR jako PNG wymaga nowej zależności **`pypng`** (D-6); `qrcode` w projekcie generuje tylko SVG.

### 8.3 Panel bota
Integracja bota, włącz/wyłącz, teksty powitania pl/en, produkty `bot_visible`, heartbeat procesu,
ostatnie błędy.

---

## 9. Checkout web (proces `shop`, faza 7)

- Na karcie produktu przycisk **„Zapłać XMR”** obok oferty XMRBazaar. `POST /checkout/<product_id>`
  (CSRF, same-origin, limit per IP + limity globalne §7.2) → `303` na `/o/<order_token>`.
- `/o/<token>`: kwota, adres, QR (SVG), ważność, status; `<meta refresh>` co 15 s + przycisk (bez JS);
  po `fulfilled` przycisk do `/d/…`; formularz adresu zwrotu, gdy jest `refund_liability`.
  `Cache-Control: no-store`, **`Referrer-Policy: same-origin`** (jak `/d/*`; `no-referrer` psuje `Origin` w POST).
- Ścieżki `/checkout`, `/o/*` dodane do reguł WAF/proxy (monitor mode na start).

---

## 10. Zwroty

- Zwrot Monero = **nowa transakcja wychodząca**; serwer ma portfel view-only → **nie może** jej wysłać.
- Adres zwrotu podaje **klient** (bot / `/o/`), walidowany (sieć, długość, checksum base58); wpis
  operatora (`destination_source='operator'`) wymaga notatki i jest wyraźnie oznaczony w panelu.
- `refunds.request` (operator) → kwota ≤ wolne `refund_liability` zamówienia, liczone pod
  `SELECT … FOR UPDATE` na zamówieniu (równoległe wnioski nie przekroczą zobowiązania).
- `refunds.approve` — **admin inny niż wnioskujący**, który **nie został założony przez wnioskującego**
  (`users.created_by`), ze **step-up MFA** (ponowny kod TOTP w formularzu, `totp_match_step` + `mark_step`,
  ważny tylko dla tej akcji). Każde zatwierdzenie → alert do pozostałych adminów.
- Admin wysyła środki **ręcznie** z osobnego portfela (offline/hardware), wpisuje `tx_hash` → `sent` + ledger.
- Brak automatycznych wypłat, brak `POST /transfer`; agent AI nie zatwierdza ani nie wysyła.

---

## 11. XMRBazaar — konektor i raport zdolności

| Zdolność | Stan 2026-12-12 | W projekcie |
|---|---|---|
| Publiczne API | **brak** („not launched yet”) | interfejs `MarketplaceConnector`, status `disabled`, zero wywołań HTTP |
| Webhooki | brak | — |
| Eksport zamówień CSV | zapowiedź | import po publikacji formatu (zablokowane) |
| Escrow 2-of-3 | istnieje, w przeglądarce | tylko ręczne stany §6.3 |

**Ręczny workflow (dostępny w MVP):** operator wpisuje zamówienie XMRBazaar (`external_ref`, produkt,
tryb). `direct` → nasza faktura MoneroPay, operator przekazuje adres/kwotę w messengerze XMRBazaar,
dalej automatycznie; link `/d/` przekazuje operator. `escrow` → stany ręczne, fulfillment po decyzji admina.
Bez scrapowania, logowania automatem i nieudokumentowanych endpointów. Wpisane dane nie zmieniają cen,
sald ani statusów płatności.

---

## 12. Panel admina

Grupa **Płatności** (`payments.view`): **Przegląd** (statusy 24 h/7 d, wolumen, czas potwierdzeń,
zdrowie MoneroPay/portfela/węzła, kolejka manual review), **Zamówienia** (oś czasu z `payment_events`,
ledger, transakcje, link), **Faktury / Transakcje**, **Manual review**, **Zwroty**, **Dostawcy**
(stan, test połączenia; URL tylko do odczytu), **Bot**, **XMRBazaar** (raport zdolności, ręczne zamówienia).

**Manual review → „Rozlicz”**: tylko admin ze step-up MFA. Przed akcją system ponownie pobiera stan od
dostawcy; jeśli potwierdzona kwota < oczekiwanej, wymagana druga osoba (jak przy zwrotach). Dziennik
`manual_settlement`; komentarz obowiązkowy.

| Uprawnienie | Rola |
|---|---|
| `payments.view` | viewer+ |
| `payments.manage` (anuluj fakturę bez wpłat, ponów fulfillment, wydaj link ponownie), `refunds.request`, `bot.manage` | operator+ |
| `payments.settle`, `refunds.approve`, `payments.configure` (polityki, aktywny dostawca, kurs ręczny) | admin + step-up MFA |

Każda mutacja: CSRF, same-origin, `audit.record`.

---

## 13. Infrastruktura Docker

Overlay `docker-compose.payments.yml` — bez niego stos działa jak dziś.

| Usługa | Obraz | Sieci | Porty hosta | Uwagi |
|---|---|---|---|---|
| `moneropay` | `registry.gitlab.com/moneropay/moneropay:v2.8.1` przypięty **digestem** | `payments`, `wallet` | brak | **SQLite** w wolumenie `moneropay_data` (D-9); non-root; healthcheck `/health` |
| `monero-wallet-rpc` | obraz budowany przez nas z oficjalnego release Monero (weryfikacja podpisu/hash) | `wallet`, `monero` | brak | portfel **view-only** w wolumenie `wallet_data`; `--rpc-login` z hasłem z Docker secret |
| `monerod` | jw. | `monero` (RPC), `monero_p2p` (egress) | 18080 opcjonalnie | `--prune-blockchain`, `--restricted-rpc`, RPC tylko w `monero` |
| `bot` | obraz aplikacji, `HUB_ROLE=bot` | `internal`, `payments` | brak | minimalny `env_file`; egress do `api.telegram.org` |
| `worker`, `scheduler` | bez zmian | + `payments` | bez zmian | |
| `web`, `shop` | bez zmian | **bez** `payments` | bez zmian | panel czyta stan z bazy; test połączenia dostawcy idzie przez job w workerze |

- `payments`, `wallet`, `monero` jako `internal: true`; tylko `monero_p2p` ma egress.
- `cap_drop: [ALL]`, `no-new-privileges`, `read_only` gdzie się da, limity CPU/RAM/pids.
- Sekrety: hasło RPC portfela jako Docker secret; `.env.payments` w `.gitignore`; nic z tego w `.env` aplikacji.
- Egress bota/workera „tylko Telegram” nie jest dziś niczym wymuszony — ryzyko zapisane (R-11) albo proxy
  egress w ramach infra v2.
- Backup: seed **pełnego** portfela tylko offline u właściciela; serwer: `wallet_data` + `moneropay_data`
  (odtwarzalne z view key + restore height). Runbook odtworzenia w fazie 12.
- Dev/test: **stagenet**, zdalny węzeł stagenet dopuszczalny, nigdy prawdziwe środki.

---

## 14. Model zagrożeń

| Zagrożenie | Kontrola |
|---|---|
| Sfałszowany stan płatności | jedyne źródło prawdy = `GET /receive` z MoneroPay pod URL z env; brak callbacków w MVP |
| Podmiana dostawcy/URL/polityk przez insidera | URL z env; polityki i aktywny dostawca tylko admin + step-up MFA + alert |
| Replay / duplikaty | idempotencja jobów, `UNIQUE(provider,tx_hash,address)`, `idem_key` dziennika, CAS + `FOR UPDATE`, `bot_updates` |
| Zła faktura ↔ adres | adres z naszej DB porównany z odpowiedzią |
| Niedopłata / nadpłata / spóźnienie | §6.1, §7.2, ledger, manual review; spóźnienie wg wysokości bloku |
| Double-spend / reorg | `double_spend_seen` → manual review; 10 konf.; kontrola monotoniczności |
| Zablokowane środki | `unlock_time > 0` → manual review zawsze |
| Złośliwy węzeł | własny `monerod` na produkcji |
| Kompromitacja MoneroPay/wallet-rpc | view-only (brak klucza wydającego), sprawdzane przy starcie; sieci internal; brak portów; brak dostępu do bazy aplikacji |
| Wyciek klucza view | ujawnia wpływy, nie środki; szyfrowany backup |
| Nieautoryzowany zwrot lub rozliczenie | dwie osoby, zatwierdzający nie założony przez wnioskującego, step-up MFA, alert, ręczna wysyłka |
| Race w fulfillmencie | `FOR UPDATE`, CAS, `delivery_link_id UNIQUE`, jeden commit |
| Wyciek tokenu `/d/` | brak w `jobs.params/result`; tylko czat prywatny; bez podglądu linku |
| IDOR w bocie | `from.id` = właściciel, `public_ref` w `callback_data` |
| Enumeracja `/o/` | token 32 B, hash w DB |
| Manipulacja ceną | cena z DB; kurs z widełkami |
| DoS rezerwacji | limity per użytkownik, per produkt, globalne; TTL 30 min |
| SSRF | URL dostawcy z env; brak przekierowań; limit rozmiaru |
| Redis | limity fail-closed, offset bota także w DB; **RQ na pickle** — zapis do Redis może dać wykonanie kodu w workerze (istniejące, R-12) |
| Dane XMRBazaar | dane, nie instrukcje; brak wpływu na ceny/statusy |
| Ban bota przez Telegram | `telegram_account` domyślnie poza katalogiem bota (D-3) |

Logi: nigdy klucze, hasła RPC, tokeny `/d/` i `/o/`, adresy zwrotów; adresy subaddressów i `tx_hash`
skracane (`8…8`).

---

## 15. Testy

TDD per faza; pytest na bazie `_test`, `RQ_SYNC`.

- **Jednostkowe:** konwersja USD→piconero (granice zaokrągleń, property-based), `evaluate()` (macierz:
  dokładna, częściowa, nadpłata, wiele tx, spóźniona wg wysokości, double-spend, `unlock_time`, regresja,
  zły adres, błąd kontraktu), tabele przejść, ledger (każdy dziennik = 0; trigger odrzuca niezbalansowany
  COMMIT i dopisanie do starego dziennika; idempotencja `idem_key`), router bota (czat grupowy, cudzy
  `from.id`, zły `callback_data`), walidacja adresu Monero, parser MoneroPay (pola nadmiarowe, ujemne,
  za duże ciało, przekierowanie), statyczny zakaz `float`.
- **Integracyjne:** fake MoneroPay wg kontraktu z dokumentacji; awaria dostawcy; fulfillment z rezerwacją
  i dokładnie jednym commitem; równoległe `check_invoice` (dwa wątki); sweeper (job `queued` bez pusha,
  job `failed`); wygasanie linku z zamówienia nie zwalnia egzemplarza; `delete_product` → 409.
- **Bezpieczeństwa:** duplikat tx/update, zła kwota/adres, przeterminowana faktura, rozliczenie i zwrot
  bez drugiej osoby / bez step-up MFA, operator próbujący zmienić politykę, brak tokenu w `jobs`.
- **E2E (stagenet):** pełna płatność, częściowa + dopłata, nadpłata + zwrot, wygaśnięcie, spóźniona,
  opóźnione potwierdzenia, restart MoneroPay, zakup przez bota testowego.

---

## 16. Obserwowalność

Logi strukturalne (`logs.redact`) z `order_ref`/`invoice_id`. Metryki (do `infra/monitoring`, gdy dostępny;
inaczej panel): faktury wg stanu, czas wykrycia/potwierdzenia, błędy dostawcy, backlog reconcile,
fulfillment failures, zwroty oczekujące, wysokość bloku węzła, heartbeat bota.
Alerty: dostawca niezdrowy > 5 min; węzeł bez nowego bloku > 20 min; portfel nie view-only; zamówienie
`paid` niedostarczone > 10 min; double-spend; regresja; skok kursu; manual review > 0 przez 1 h;
zatwierdzenie zwrotu/rozliczenia.

---

## 17. Fazy

| Faza | Zakres | Gotowe gdy |
|---|---|---|
| 0 | Discovery, projekt, przegląd, akceptacja, plan | właściciel akceptuje D-1…D-9 |
| 0.5 | Migracja `0013` dla pracy w toku (`file`) — **przez właściciela tej zmiany** | `flask db heads` = `0013` |
| 1 | Modele, `0014`, ledger z triggerami, tabele przejść, `evaluate()` | testy jednostkowe zielone; `postgres-reviewer` OK |
| 2 | Interfejs dostawcy, klient bez przekierowań, fake MoneroPay, step-up MFA | testy zielone |
| 3 | Adapter MoneroPay + overlay Docker (stagenet) | faktura stagenet tworzy subaddress; `docker-security-engineer` OK |
| 4–5 | `check_invoice`, `reconcile`, expiry, okno spóźnień | e2e stagenet: wpłata wykryta i potwierdzona |
| 6 | Fulfillment: `_build_link`, rezerwacje, outbox, sweeper, link z zamówienia | duplikaty nie dublują dostawy; jeden commit |
| **6B** | **Merchant bot** | zakup end-to-end przez bota testowego na stagenet |
| 8 | Panel (przegląd, zamówienia, manual review, dostawcy, bot) | `code-reviewer` + `security-reviewer` OK |
| 11 | Zwroty (dwie osoby, step-up) | testy autoryzacji zielone |
| 7 | Checkout web w `shop` | zakup przez `/checkout` na stagenet |
| 10 | XMRBazaar: interfejs `disabled`, raport, ręczne zamówienia | test: zero wywołań xmrbazaar.com |
| 9 | XMR Checkout (opcjonalny) | tylko po D-7 |
| 12 | Przegląd bezpieczeństwa, runbooki, checklisty, mainnet | właściciel zatwierdza mainnet |

**MVP = 1–6 + 6B.** Kolejność zmieniona względem briefu: panel i zwroty przed checkoutem web i konektorami,
bo nadpłaty i manual review pojawią się już w MVP.

### Agenci
Bez tworzenia 9 nowych ról (wymagałoby edycji `ai-engineering/canonical/` + `aie sync`). Mapowanie:
backend/monero/xmrbazaar → `backend-engineer` (sekwencyjnie); checkout → `frontend-engineer`;
baza → `postgres-reviewer`; bezpieczeństwo płatności → `security-reviewer`; Docker → `docker-engineer`
+ `docker-security-engineer` + `network-architect`; QA → `qa-engineer`; architektura → sesja główna.
Agenci nie dostają sekretów portfela i nie zatwierdzają zwrotów.

---

## 18. Decyzje do akceptacji

| ID | Pytanie | Rekomendacja |
|---|---|---|
| **D-1** | MoneroPay + wallet-rpc **view-only**, zwroty ręczne z osobnego portfela | **Tak** |
| **D-2** | ~~Węzeł produkcyjny: własny `monerod` pruned~~ — **zastąpione w §21.3** (właściciel 2026-12-13: na razie bez węzła) | zdalne węzły przez Tor + reguła dwóch węzłów |
| **D-3** | Czy bot sprzedaje `telegram_account` (ryzyko banu przez Telegram) | **Nie** domyślnie |
| **D-4** | Osobna widoczność w bocie (`bot_visible`) | **Tak** |
| **D-5** | Spóźniona pełna wpłata | `manual_review` |
| **D-6** | ~~Nowa zależność `pypng`~~ — **niepotrzebna** (02: koder PNG na `zlib`/`struct`) | bez nowej zależności |
| **D-7** | XMR Checkout | **Poza MVP** |
| **D-8** | Potwierdzenia | **10** dla wszystkich na start |
| **D-9** | Baza MoneroPay | **SQLite** w wolumenie (izolacja od bazy aplikacji) |

---

## 19. Ryzyka

| ID | Ryzyko | Mitigacja |
|---|---|---|
| R-1 | Wykrycie płatności zależy od pollingu (30 s) | akceptowalne przy 10 konf.; callback-budzik możliwy później |
| R-2 | MoneroPay bez expiry, `DELETE` nieudokumentowany | expiry po naszej stronie; obserwacja w oknie spóźnień |
| R-3 | Dokumentacja MoneroPay częściowo nieaktualna | weryfikacja `-h` i kontraktu na przypiętej wersji (faza 3) |
| R-4 | Kurs w oknie 30 min | kurs ≤ 15 min, widełki; ryzyko kursowe po stronie sprzedawcy |
| R-5 | ToS Telegrama vs. sprzedawane towary | D-3, widoczność per produkt |
| R-6 | Jeden proces bota | lock + fencing, restart policy, heartbeat + alert |
| R-7 | Dysk i synchronizacja `monerod` | pruned, monitoring, rozruch przed mainnetem |
| R-8 | API XMRBazaar może się pojawić z innym kontraktem | tylko interfejs; implementacja po publikacji |
| R-9 | Praca w toku (`file`) bez migracji | faza 0.5 przed fazą 1 |
| R-10 | `gh` niezalogowany — nie sprawdzono issues/PR | `gh auth login` przed fazą 1 |
| R-11 | Egress kontenerów niewymuszony | proxy egress (infra v2) lub świadoma akceptacja |
| R-12 | **Istniejące:** RQ serializuje pickle; sieć `internal` bez `internal: true` | osobne zadanie hardeningu (serializer JSON dla RQ, `internal: true` + osobna sieć egress) — niezależne od płatności, ale ważniejsze, gdy w systemie są pieniądze |

---

## 20. Rejestr przeglądu (rewizja 1 → 2)

Przegląd niezależny: `postgres-reviewer` (P) i `security-reviewer` (S), tylko odczyt, 2026-12-12.
Ustalenia o commitach w `notify` i o integracjach `auth_type=none` sprawdzone dodatkowo w kodzie.

| # | Waga | Ustalenie | Rozwiązanie |
|---|---|---|---|
| P-1 | krytyczna | `UNIQUE(kind,invoice_id,tx_hash)` na wpisach łamie drugą nogę i nie działa przy NULL | nagłówki `ledger_journals` z `idem_key UNIQUE NOT NULL` (§5) |
| P-2/S-1 | krytyczna | `create_link` + `notify_later` commitują w środku fulfillmentu | `_build_link` bez commitów, powiadomienia odroczone, test jednego commita (§1.3, §7.3) |
| S-2 | wysoka | `create_link` nie wyda zarezerwowanego egzemplarza | jawny `stock_item_id`, przeniesienie rezerwacji CAS-em (§7.3) |
| S-3 | wysoka | operator mógł przepiąć URL dostawcy (`auth_type=none`) | URL z env, polityki admin + step-up (§1.3, §5) |
| S-4 | wysoka | `unlock_time` sprawdzany tylko przy 10 konf. | zawsze `unlock_time==0` i `!locked` (§7.1) |
| S-5 | wysoka | token `/d/` mógł trafić do `jobs.params`; `public_url` bez kontekstu | `order_id` w params, odszyfrowanie przy wysyłce, `PUBLIC_BASE_URL` wymagany (§7.4) |
| S-6 | wysoka | bot w grupach, sekwencyjne id | tylko czat prywatny, `from.id`, `public_ref` (§8.2) |
| P-3 | wysoka | `amount_expected = 0` dozwolone | `CHECK > 0`, `<> 0` w wpisach (§5) |
| P-4 | wysoka | błędne znaki zwrotu, brak zobowiązania dla niedopłaty/manual review | poprawiona tabela dzienników (§5) |
| P-5 | wysoka | `SET NULL` vs append-only, dopisywanie do starych dzienników, TRUNCATE | RESTRICT/wyjątek jak audit, trigger bieżącej transakcji, blokada TRUNCATE (§5) |
| P-6 | wysoka | brak indeksu `journal_id` | dodany |
| P-7 | wysoka | outbox: job `queued` bez pusha, `failed` z tym samym kluczem | sweeper: ponowny push / klucz z numerem próby, `fulfill_job_id` (§7.3) |
| P-8/S-8 | wysoka/średnia | równoległe przetwarzanie faktury | `FOR UPDATE`, stan pobierany po blokadzie (§7.3) |
| P-9 | wysoka | indeks częściowy pozwalał na drugą fakturę po wpłacie | `UNIQUE(order_id) WHERE status <> 'failed'` (§5) |
| S-7 | średnia | callback: same-origin 403, `web` w sieci płatności, `public_bp` w obu rolach | callbacki usunięte z MVP, `web` poza `payments` (§3.5, §13) |
| S-9 | średnia | expiry przy trwającym potwierdzaniu, spóźnienie wg czasu obserwacji | wygaszanie tylko z `created/pending`, spóźnienie wg bloku (§6.1) |
| S-10 | średnia | wygasły link opłaconego zamówienia zwalnia towar | długi TTL, brak zwolnienia, ponowne wydanie (§7.4) |
| S-11 | średnia | manual review przez operatora bez wpłaty | admin + step-up, ponowne sprawdzenie, druga osoba, `manual_settlement` (§12) |
| S-12 | średnia | replay update'ów bota, wygasający lock | `bot_updates`, fencing, offset w DB (§8.2) |
| S-13 | średnia | DoS rezerwacji wieloma kontami | limity per produkt i globalne (§7.2) |
| S-14 | średnia | brak step-up MFA w kodzie; admin zakłada drugie konto | step-up na `totp_match_step`+`mark_step`; zatwierdzający nie założony przez wnioskującego; adres od klienta; `FOR UPDATE` (§10) |
| S-15 | średnia | MoneroPay widziałby Postgres/Redis/`web`; bot dziedziczy cały `.env` | SQLite (D-9), sieci internal, minimalny `env_file` (§13) |
| P-10 | średnia | `stock_items`: walidacja, osierocone rezerwacje, dwa wskaźniki | `NOT VALID`+`VALIDATE`, RESTRICT, jedno źródło prawdy (§5) |
| P-11 | średnia | luki w maszynach stanów, `processing` niewidoczny | tabele przejść przepisane (§6) |
| P-12 | średnia | kolejność migracji, destrukcyjny downgrade | `0013` → `0014`, downgrade odmawia przy danych (§5) |
| P-13 | średnia | `delete_product` → 500 | 409 (§5) |
| P-14 | średnia | brakujące indeksy | dodane (§5) |
| S-16 | niska | przekierowania i brak limitu rozmiaru; kurs bez widełek | klient bez przekierowań, 256 KiB, widełki kursu (§4) |
| S-17 | niska | `no-referrer` psuje `Origin` | `same-origin` (§9) |
| S-18 | niska | nic nie sprawdza view-only | sprawdzenie przy starcie + alert (§4.2) |
| P-15 | niska | ta sama tx na dwóch fakturach to nie błąd | alert usunięty; weryfikacja łączenia wyjść w fazie 3 (§5) |
| P-16 | niska | globalny kontekst Decimal | `localcontext`, `ROUND_CEILING` (§4.3) |
| S-19 | uwaga | RQ pickle, sieć `internal` | R-12 — istniejące, osobne zadanie |

---

## 21. Rewizja 3 — konsolidacja szkiców obszarowych (2026-12-13)

### 21.1 Mapa dokumentów

Szczegóły żyją w szkicach; ten dokument rozstrzyga konflikty między nimi i trzyma decyzje.

| Plik | Autor | Zakres | Stan |
|---|---|---|---|
| `xmr/01-backend-data-model-and-services.md` | backend-engineer | modele, migracja `0014` (PL/pgSQL), API serwisów, refaktor `_build_link`, RBAC, step-up MFA, testy | kompletny; 27 rozbieżności (01 §7) |
| `xmr/02-merchant-bot.md` | backend-engineer | proces `bot`, transport, runner (lock + fencing), router, 112 kluczy i18n, `bot.notify`, testy z fake Telegram | kompletny; R-1…R-17 (02 §12) |
| `xmr/03-monero-node-access.md` | backend-engineer | dostęp bez własnego węzła, reguła dwóch węzłów (świadek), sonda węzłów | kompletny; V-1…V-6, D-10…D-16 |
| `xmr/04-infra-deployment.md` | devops-engineer | overlay compose, Tor, sieci, sekrety, Dockerfile portfela, stagenet, backup, runbook, rollback | kompletny (v2); Q-2…Q-12 |
| `xmr/05-waf-rules.md` | waf-rules-engineer | reguły WAF-2601…2610 (experimental), zmiany `apps.json`, maskowanie `/o/` | kompletny; sprawdzony na OpenResty 1.27 |
| `xmr/06-waf-test-plan.md` | waf-qa-engineer | pomiar FP istniejących reguł, fixture'y, plan integracyjny I-1…I-11, kryteria promocji | kompletny |

Nic z tego nie było uruchamiane jako kod aplikacji: brak migracji, testów pytest, ruff/mypy. Zmierzone
były tylko: reguły WAF offline i w OpenResty (05, 06), parsowanie YAML i `bash -n`/shellcheck szkiców (04).

### 21.2 Stan repozytorium, który unieważnia część rewizji 2

- Commit `1727b13` (właściciel, 2026-12-13 03:36) zawiera: migrację `0013_file_product` (faza 0.5 **zrobiona**;
  płatności = `0014`, `down_revision='0013'`), `app/jobs/rq_safety.py` (RQ z JSON i allow-listą zamiast pickle)
  oraz sieć `internal` z `internal: true` + nową sieć `egress`. **R-12 jest zamknięte.**
- `users.created_by` nie istnieje → reguła „zatwierdzający nie założony przez wnioskującego” sprawdzana przez
  łańcuch `audit_events` (`user.created`) (01 D-5).

### 21.3 Dostęp do sieci Monero bez własnego węzła (zastępuje D-2, §3.3, §13 w części węzła)

Na pytanie właściciela, czy „jest jakieś API do XMR”: **tak, RPC zdalnego węzła Monero.** Portfel
view-only skanuje bloki u nas, więc klucz view nie opuszcza serwera. **Odrzucone**: API explorerów
(`/api/outputs?…&viewkey=` — klucz view w query stringu u obcego) i XMR Checkout SaaS (klucz view u strony trzeciej).

- `monero-wallet-rpc` zawsze z `--untrusted-daemon`, węzeł główny `.onion` przez Tor, failover w MVP ręczny (runbook).
- **Reguła dwóch węzłów**: przed `confirmed` każda liczona tx jest potwierdzana na węźle-świadku innego
  operatora (`get_block` po wysokości; zapasowo `/get_transactions` tylko przez Tor). Wynik w append-only
  `payment_witness_checks`; `evaluate()` liczy tylko tx ze świeżym `agree`; `conflict` → `manual_review` + alert + pauza.
- **Brak świadka = brak automatycznej dostawy** (faktura zostaje `confirming` z flagą `witness_pending`; wyjście
  awaryjne: ręczne rozliczenie admina ze step-up MFA).
- Sonda `payments.node_probe` co 60 s (mediana wysokości, lag, stall, fork). Brak lub nieaktualny stan → pauza
  przyjmowania faktur **i** wstrzymanie wygaszania `pending` (fail-closed, 01 D-27).
- Własny `monerod` później = profil compose `own-node` + wpis w pliku węzłów.
- **Krytyczna niewiadoma V-1**: czy `wallet2` sam liczy hash tx z bloba od węzła. Jeśli nie, świadek-demon nie
  wystarcza i przed mainnetem potrzebny jest świadek-portfel (drugi view-only wallet-rpc) — 03 §8, D-14.

### 21.4 Rozstrzygnięcia konfliktów między szkicami

| # | Konflikt | Rozstrzygnięcie |
|---|---|---|
| K-1 | Kolejność blokad: master §7.3 „faktura FOR UPDATE” vs 01 D-10/D-23 | **Najpierw `orders`, potem `payment_invoices`** — jedna kolejność w całym projekcie |
| K-2 | Kto woła MoneroPay: master §13/01 §3.5 (bot synchronicznie) vs 02 R-2 / 04 | **Tylko joby na kolejce `payments`** (`worker-payments`, bez `egress`, wyjście tylko przez Tor). Bot, `web`, `shop`, ogólny `worker` i `scheduler` **nie** są w sieci `payments`. `bot.notify` i `price.refresh` na kolejce domyślnej |
| K-3 | Adres zwrotu: 01 `store_refund_address` tylko przy `refund_liability > 0` vs 02 R-15 | **Przyjmowany także przy środkach w `suspense`** (niedopłata, spóźniona wpłata, manual review) — 01 do poprawki |
| K-4 | Podwójne kliknięcie w bocie | `orders.place` idempotentne po kluczu kliknięcia / `external_ref` — zwraca istniejące zamówienie (wymaganie 02 §11 na 01) |
| K-5 | Zakres sweepera: master/01 tylko `order.fulfill` | Także `payments.open_invoice`, `payments.cancel_invoice`, `bot.notify`; rozróżnienie „job w backoffie” vs „nieudany push” (01 D-16, 02 R-12) |
| K-6 | Księga: `xmin` (master §5) | kolumna `txid` = `pg_current_xact_id()` (01 D-2; SAVEPOINT-y z `create_job` psują `xmin`) |
| K-7 | Niedopłata/manual review → `refund_liability` od razu (master §5) | Środki w `suspense` do decyzji admina (01 D-13) |
| K-8 | Rozliczenie niedopłaty przez dwie osoby (master §12) | **Poza MVP**: w MVP tylko rozliczenie pełnej kwoty; niedopłata → odrzucenie + zwrot (01 D-17) |
| K-9 | Spóźnienie wyłącznie wg bloku (master §6.1) | tx widziana w mempoolu przed terminem (+120 s) jest na czas (01 D-14) |
| K-10 | Typ `file` w bocie | Niesprzedawalny w bocie w MVP — wymaga klucza PGP kupującego (01 D-7) |
| K-11 | Reorg tx już zaksięgowanej (03 §4.8 → nowe sprawdzenie) | `manual_review(regression)` — księgi i dostawy nie da się cofnąć (01 D-24) |
| K-12 | Dodanie węzła „czystą konfiguracją” (03 §6.5) | Węzeł `.onion` bez loginu = edycja pliku; węzeł z loginem = edycja overlayu (statyczne Docker secrets) (04 §12) |

### 21.5 Wymagania wstępne odkryte przy projektowaniu (przed odpowiednimi fazami)

| ID | Problem (istniejący kod) | Dowód | Kiedy |
|---|---|---|---|
| P-1 | **`ratelimit.hit` odnawia `EXPIRE` przy każdym trafieniu** — okno nigdy się nie zamyka przy stałym ruchu; dotyczy już dziś tokenów API, limitu `shop` i logowania (np. 1 żądanie/30 s przy limicie 60/60 s → blokada po ~30 min) | `app/common/ratelimit.py:20-21` (sprawdzone) | **osobna poprawka przed fazą 6B** (`EXPIRE … NX` / tryb `fixed`) |
| P-2 | Bramka WAF zwraca deny-404 dla `/checkout/` i `/o/` we wszystkich trybach | `waf/apps/apps.json:4` (`public_paths`), 06 F-1 | przed fazą 7; zmiana osłabiająca → decyzja właściciela |
| P-3 | Token `/o/<token>` jawnie w zdarzeniach WAF, access logu, redaktorze `aie`, buforze payloadów (też adres zwrotu) | `waf/lua/waf/event.lua:34-62`, `waf/conf/nginx.conf:44-47`, 06 F-2/F-6 | **przed dodaniem jakiejkolwiek reguły `/o/` do `core.json`** |
| P-4 | Reguły SQLi/XSS/CMD/CRLF sprawdzają tylko query, nie treść POST | 06 F-4 | nowe reguły 05 sprawdzają body |
| P-5 | *Hipoteza* H-1: bramka dokleja `Referrer-Policy: no-referrer`, co z `WTF_CSRF_SSL_STRICT=True` może psuć POST-y także na istniejącym `/d/*` | `waf/conf/public.conf:26-27`, `app/config.py:79` | test I-3/I-6 przez HTTPS — **warto sprawdzić niezależnie od płatności** |
| P-6 | Tryb `enforce` zwraca 403 dla reputacji `confirmed` także na ścieżkach `never_deceive` | 05 §6 | huba nie przełączać w `enforce`, dopóki nie ma wyjątku |
| P-7 | `t()` wymaga kontekstu żądania | `app/common/i18n.py:19-23` | faza 6B (`t_for(lang, key)`) |
| P-8 | `platform_reset` i `delete_product` muszą odmawiać przy zamówieniach | 01 D-22, master P-13 | faza 1 |

### 21.6 Fazy — korekta

Faza 0.5 zrobiona (`0013`). Nowe przed fazą 1: **0.6** poprawka P-1 (osobny mały PR z testem) oraz
**spike V-1/V-4** (lektura kodu przypiętej wersji Monero + test `get_block`/`/get_transactions` na publicznych
węzłach stagenet przez Tor — wymaga zgody na ruch sieciowy). Fazy 2–3 obejmują Tor, `worker-payments`,
sondę i świadka (03, 04). Faza 7 (checkout web) dopiero po P-2, P-3 i rozstrzygnięciu P-5.

### 21.7 Decyzje do akceptacji — lista skonsolidowana

Bez zmian z §18: **D-1** (MoneroPay + view-only, zwroty ręczne), **D-3** (bez `telegram_account` w bocie),
**D-4** (`bot_visible`), **D-5** (spóźniona → manual review), **D-7** (XMR Checkout poza MVP), **D-8** (10
potwierdzeń), **D-9** (SQLite dla MoneroPay). D-2 i D-6 zmienione wyżej.

| ID | Pytanie | Rekomendacja | Źródło |
|---|---|---|---|
| **D-2'** | Zdalne węzły `.onion` przez Tor + reguła dwóch węzłów, własny węzeł później | **Tak** | 03 |
| **D-10** | Tor (tylko klient) na serwerze — czy pozwala na to regulamin VPS? | **Tak**, po sprawdzeniu regulaminu | 03, 04 |
| **D-11** | Nowa zależność `PySocks` (`requests[socks]`) dla świadka przez Tor | **Tak** | 03 |
| **D-12** | Budżet na płatny węzeł | Na start darmowy NOWNodes jako **świadek** (po V-2); płatny węzeł główny tylko jeśli publiczne zawiodą | 03 |
| **D-13** | Dostawa na dowodzie jednego węzła | **Nigdy automatycznie** | 03 |
| **D-15** | Dane logowania węzłów jako Docker secrets (nie `SecretRef`) | **Tak** | 03 |
| **D-16** | Failover węzła głównego | **Ręczny** w MVP | 03 |
| **D-17** | Walidacja checksumy adresu (Keccak-256, brak w stdlib) | Własna implementacja z wektorami testowymi Monero (alternatywa: `pycryptodome`) | 01 D-18, 02 R-13 |
| **D-18** | Rozliczenie niedopłaty w MVP | Tylko pełna kwota; niedopłata → zwrot | 01 D-17 |
| **D-19** | Zmiana `apps.json`: `/checkout/`, `/o/` w `public_paths` i `never_deceive`, `/internal` w `deny_paths` (panel klasyfikuje jako osłabienie) | **Tak**, razem z P-3 | 05 §2 |
| **D-20** | Źródło pakietu Tor | `deb.torproject.org` z przypiętym kluczem (szybsze poprawki) | 04 Q-10 |
| **D-21** | Osobne `FLASK_SECRET_KEY` i role Postgresa dla `bot` i `worker-payments` | Sekret: od razu; role DB: przed mainnetem | 04 Q-4/Q-5 |
| **D-22** | Host: VPS 4 GB z pełnym stosem v2 jest blisko limitu | Większy plan albo bez stosu v2 na tym hoście | 04 Q-6 |

Pozostałe pytania techniczne (04 Q-2, Q-9, Q-11, Q-12; 03 V-2…V-6) rozstrzygam w planie implementacji, chyba że
właściciel chce je przejąć.
