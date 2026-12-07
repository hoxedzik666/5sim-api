# Program produkcyjny — Delivery Hub (grudzień 2026)

**Data:** 6 grudnia 2026 r.
**Podstawa:** kod `app/` w stanie commita `f1f18e1`, `5sim-api-plan-rozwoju-i-audyt.md` (etapy A–D wdrożone),
`.docs/stage-E-F-execution-plan.md` (etap E **nie** wykonany), `.docs/xmrbazaar-integration-assessment.md`.
**Stan wyjściowy (zmierzony 2026-12-06):** `ruff` czysty, `mypy app` czysty, `pytest` 235 testów zielonych,
stack w Dockerze działa na `127.0.0.1:5000`.

Ten plik opisuje 11 celów właściciela przełożonych na 9 etapów wykonawczych. Zastępuje
`.docs/stage-E-F-execution-plan.md` w części dotyczącej etapu E (uzasadnienie: §1.1).

**Stan wykonania (2026-12-07):** etapy **1–9 wdrożone** w kodzie (niezacommitowane do decyzji
właściciela); `ruff` i `mypy app` czyste, `pytest` zielony. Odstępstwa od tekstu planu:
- etap 4/7: migracja to `0011_client_hub` (numery 0008–0010 zajęły wcześniejsze etapy) i dodaje też
  `products.shop_description` (krótki opis w katalogu);
- etap 5: `price.refresh` dołączony do zadań systemowych (ukrytych domyślnie na liście);
- etap 7: przegląd bezpieczeństwa wskazał publiczne pokazywanie kont Telegram w katalogu; właściciel
  zdecydował 2026-12-07, że konta mogą być w katalogu jak inne produkty (ryzyko jak w ADR-011);
- etap 8: bez flagi `setup.required` — konto, które zostaje, zachowuje uwierzytelnianie (przegląd
  bezpieczeństwa) i musi zmienić hasło; fraza potwierdzenia to nazwa bazy danych; zapis
  `platform.last_reset` w ustawieniach; po backupie blokada tabel i ponowne sprawdzenie (ADR-013);
- etap 9: ADR-012 i ADR-013 dopisane, `.env.example` uzupełniony, przeglądy `security-reviewer` i
  `code-reviewer` wykonane, ich ustalenia poprawione.

---

## 0. Decyzje właściciela (zatwierdzone 2026-12-06)

| # | Pytanie | Decyzja |
|---|---|---|
| R1 | Ekspozycja Client Hub | **Drugi proces, inny port.** Jedna baza kodu, `HUB_ROLE=panel\|shop`; nowa usługa w compose |
| R2 | Zakres resetu platformy | **Pełny reset, zostaje jedno konto** — konto wykonujące reset, z wyczyszczonym MFA i wymuszonym kreatorem |
| R3 | Martwy kod wersji 1 | **Usunąć teraz, z backupem** |
| R4 | Powiadomienia | **Kanał Telegram + feed w panelu** |

Założenia przyjęte bez pytania (do korekty, jeśli błędne):

- **Cena produktu w USD** przelicza się na **XMR** (bo płatności są w Monero), kurs z CoinGecko,
  cache w `app_settings` ze znacznikiem czasu. Panel i sklep pokazują „kurs z &lt;data&gt;”, nigdy
  ceny XMR bez daty kursu.
  **Sprawdzone 2026-12-06:** `GET https://api.coingecko.com/api/v3/simple/price?ids=monero&vs_currencies=usd&include_last_updated_at=true`
  zwraca HTTP 200 i `{"monero":{"usd":…,"last_updated_at":…}}` **bez żadnego klucza API**, więc
  integracja `coingecko` nie ma pola na sekret. Odświeżanie co godzinę to 24 wywołania na dobę,
  czyli daleko poniżej limitów publicznego API.
- **Limit 3 integracji na dostawcę** liczy się per `provider`, globalnie (nie per projekt) — bo
  integracje są globalne na poziomie konta (cel 3).

---

## 1. Etap 1 — Sprzątanie wersji 1 (destrukcyjny)

### 1.1 Odstępstwo od pierwotnego etapu E — i dlaczego

`stage-E-F-execution-plan.md` zakładał DROP 9 tabel, w tym `projects`, `alerts`
i `notification_channels`. Po przejrzeniu kodu to byłby błąd: cele 3 i 5 tego programu wymagają
dokładnie tych trzech tabel.

| Tabela | Pierwotnie | Teraz | Uzasadnienie |
|---|---|---|---|
| `projects` | DROP | **ZOSTAJE** | Cel 3 wymaga powiązania integracji z projektem i domyślnego projektu `5sim-api`. Kolumna `integrations.project_id` zostaje |
| `alerts` | DROP | **ZOSTAJE** | To gotowy magazyn feedu powiadomień (severity, status, opened_at, acknowledged_by). Helpery `open_alert` / `resolve_alerts` (`handlers.py:48,61`) działają |
| `notification_channels` | DROP | **ZOSTAJE** | Kształt (kind, target, integration_id, min_severity, enabled) to dokładnie kanał powiadomień. Handler `alert.notify` (`handlers.py:207`) już wysyła na Telegram i e-mail z filtrem severity i kluczem idempotencji |
| `resources`, `runbooks`, `monitors`, `monitor_checks`, `usage_records`, `budgets` | DROP | **DROP** | Bez odbiorcy w nowym zakresie |

Czyli: **6 tabel DROP, 3 zachowane i przeznaczone do ponownego użycia.** Mniej ryzyka niż pierwotny
plan i mniej kodu do napisania w etapach 2–3.

### 1.2 Migracja `0007_drop_v1_modules.py`

Kolejność child → parent (FK):

1. `monitor_checks` → `monitors`
2. `monitors` (FK: integrations KEEP, projects KEEP, users)
3. `usage_records` (FK: integrations KEEP, projects KEEP, users)
4. `runbooks` (FK: projects KEEP, resources, users)
5. `budgets` (brak FK)
6. `resources` (FK: projects KEEP, users)

`projects` i `integrations.project_id` **nie są ruszane** — to upraszcza migrację i `downgrade()`.
`downgrade()` odtwarza 6 tabel wraz z indeksami `ix_resources_project_kind`,
`ix_monitor_checks_monitor_time`, `ix_usage_time`.

**Przed migracją:** `bash scripts/backup.sh` (reguła z `AGENTS.md`), procedura ze skilla
`safe-schema-change`. Sprawdzić skryptem, czy `app_settings` nie trzyma kluczy monitoringu/budżetów
(`retention.monitor_checks_days` — usunąć klucz, tabeli nie ruszać).

### 1.3 Kod do usunięcia

| Plik | Akcja |
|---|---|
| `app/modules/catalog.py` (156 l.) | usunąć cały (projects CRUD, resources, runbooks) — projekty wracają w etapie 2 jako zawężony ekran w Ustawieniach |
| `app/modules/finance.py` (192 l.) | usunąć cały |
| `app/modules/operations.py` | przyciąć: zostają jobs + schedules; precz monitors, alerts-CRUD (feed powiadomień dostaje nowy ekran w etapie 3), channels-CRUD (wraca w etapie 3) |
| `app/modules/__init__.py` | usunąć `catalog`, `finance` z `register_all()` |
| `app/models.py` | usunąć 6 klas: `Resource`, `Monitor`, `MonitorCheck`, `UsageRecord`, `Budget`, `Runbook`; `__all__` |
| `app/jobs/handlers.py` | usunąć `_record_call_usage`, `budget_spend`, `_budget_critical_since`, `_escalate_budget_alert`, handlery `monitor.check`, `budget.evaluate`, `bot.sync`; z `integration.test` i `integration.send_test` wyciąć wywołania `_record_call_usage` |
| `app/jobs/scheduler.py` | `SYSTEM_JOBS`: precz `budget.evaluate`; usunąć blok enqueue `monitor.check` i zapytanie o `monitors` |
| `app/common/ui_helpers.py` | `DETAIL_ENDPOINTS`: precz `resource`, `monitor`; `cell()`: precz gałąź `budget` |
| `app/modules/options.py` | precz `RESOURCE_KINDS`, `MONITOR_KINDS`, `BUDGET_SCOPES`, `resources()` |
| `app/common/auth.py` | precz `resources.write`, `monitors.write`, `usage.write`, `budgets.write`, `runbooks.write`, `bots.write`; `TOTP_ISSUER` → `"Delivery Hub"` |
| szablony | precz `catalog/` (3), `finance/` (2), `operations/monitor_detail.html`, `integrations/bots.html` |
| i18n | pary PL+EN z prefiksami `resources. monitors. usage. budgets. runbooks. costs. bots. monitorkind. scope.` i `nav.*` dla nich (~70 kluczy ×2) |
| testy | przypadki projects/resources/monitors/usage/budgets/runbooks w `test_crud.py`, `test_jobs.py`, `test_pages.py`, `test_security.py`, `test_review_fixes.py` |

`alerts.manage` i `channels.write` **zostają** (etap 3 ich używa).

**Gotowe gdy:** `ruff`, `mypy`, `pytest` zielone; brak `url_for` do usuniętych endpointów;
`flask db upgrade` i `downgrade` przechodzą na kopii.

---

## 2. Etap 2 — Integracje w Ustawieniach (cele 2, 3, 4)

### 2.1 Stan obecny

`/settings/integrations` już istnieje (`integrations.py:327`) i agreguje połączenia, akcje
produktów, klucze środowiskowe i diagnostykę. Brakuje: katalogu dostawców z instrukcją, limitu,
domyślnego projektu i sensownej nawigacji (dziś integracje to **osobna** zakładka w pasku, obok
Ustawień — `ui_helpers.py:90`).

### 2.2 Katalog dostawców — `app/services/providers.py` (nowy)

Jedno miejsce z metadanymi dostawcy; UI nic nie wymyśla. Dla każdego: `id`, ikona (Bootstrap
Icons, już w repo), klucz i18n opisu, lista wymaganych pól, klucz i18n instrukcji „skąd wziąć
dane”, przykład konfiguracji, czy wspiera test połączenia i test wysyłki.

Dostawcy **z działającą implementacją** (żadnych makiet — reguła właściciela):

| Dostawca | Do czego służy | Wymagane dane | Test |
|---|---|---|---|
| `telegram_bot` | wiadomość od bota: akcja po sprzedaży, kanał powiadomień | token bota z @BotFather, opcjonalnie domyślny `chat_id` | `getMe` + wysyłka testowa |
| `generic_rest` | podpisany webhook HMAC-SHA256 po wydaniu towaru | URL, sekret podpisu, opcjonalnie ścieżka | `test.ping` z podpisem |
| `fivesim` | źródło magazynu kont Telegram (generator) | klucz API 5SIM | odczyt salda |
| `coingecko` | kurs XMR/USD do przeliczania cen | nic (API publiczne) | odczyt kursu |

`fivesim` i `coingecko` to nowi dostawcy. 5SIM dziś żyje jako zmienna środowiskowa
`FIVESIM_API_KEY` (`config.py:97`) — przeniesienie go do `integrations` daje właścicielowi
rotację klucza z panelu, test połączenia i wpis w audycie. **Zgodność wstecz:** jeśli integracji
`fivesim` nie ma, `app/services/fivesim.py` dalej czyta zmienną środowiskową.

### 2.3 Limit 3 na dostawcę — wymuszany w czterech miejscach

1. **Baza:** częściowy indeks nie wystarczy (limit to liczność, nie unikalność) → walidacja
   aplikacyjna + test.
2. **CRUD:** `_before_save` (`integrations.py:58`) — przy `is_new` policzyć istniejące o tym
   `provider`; ≥3 → `ApiError("provider_limit", …, 409)`.
3. **API:** ta sama ścieżka (`register(ui, api, …)` dzieli `before_save`), więc `POST
   /api/v1/integrations` dostaje 409 bez dodatkowego kodu.
4. **UI:** kafel dostawcy pokazuje `2/3`, a przy 3/3 przycisk „Dodaj” jest nieaktywny z wyjaśnieniem.

**Migracja istniejących nadmiarów:** nic nie kasować automatycznie. Komenda CLI
`flask integrations report-limits` wypisuje dostawców powyżej limitu z liczbą i identyfikatorami,
a ekran pokazuje ostrzeżenie „masz N konfiguracji, limit to 3 — wyłącz nadmiarowe”. Edycja i
usuwanie istniejących działa dalej; blokowane jest tylko **tworzenie nowych**.

### 2.4 Projekty

- Migracja `0008`: wiersz `projects` o `slug='5sim-api'` (idempotentnie, `ON CONFLICT DO NOTHING`),
  plus `integrations.project_id` ustawiany na ten projekt tam, gdzie jest `NULL`.
- Ekran projektów: minimalny, w Ustawieniach (nazwa, slug, status) — nie wraca `catalog.py`.
- Formularz integracji: `project_id` z domyślnie wybranym `5sim-api`.

### 2.5 Nawigacja i UX podłączania

Integracje schodzą z pierwszego poziomu paska do grupy **Ustawienia**:

```
Ustawienia → Ogólne · Integracje · Powiadomienia · Projekty · Użytkownicy · Aktywność · Strefa ryzyka
```

Przepływ dodawania (krok po kroku, zgodnie z celem „Przykładowy UX”):

1. Siatka kafli dostawców: ikona, nazwa, jedno zdanie „do czego to jest”, licznik `n/3`, status
   ostatniego testu.
2. Wybór dostawcy → formularz z **pomocą kontekstową przy każdym polu** („skąd wziąć token”),
   blokiem „Przykład” i polem projektu.
3. Zapis → ekran szczegółu z przyciskami **Testuj połączenie** i **Wyślij testową wiadomość**,
   statusem i datą ostatniej weryfikacji.
4. Sekcja „Użyte w”: akcje produktów i kanały powiadomień korzystające z tej integracji.

**Gotowe gdy:** właściciel dodaje bota Telegram od zera, czytając wyłącznie panel; czwarta próba
dla tego samego dostawcy jest odrzucana w UI i w API (409).

---

## 3. Etap 3 — Powiadomienia (cel 5)

### 3.1 Co już jest

`alerts` (feed) + `notification_channels` (kanały) + handler `alert.notify` z filtrem severity
i kluczem idempotencji `notify:{alert_id}:{severity}`. Brakuje: **źródeł zdarzeń z Delivery Hub**,
UI kanałów, dzwonka i instrukcji podpięcia bota do kanału.

### 3.2 Zdarzenia (nowe wywołania `open_alert` / `notify_later`)

| Zdarzenie | Źródło | Severity |
|---|---|---|
| `delivery.delivered` | `services/delivery.py` po wydaniu | info |
| `stock.empty` | `delivery.reserve` gdy pula pusta; `stock.purge` | warning |
| `action.failed` | `delivery.action` po wyczerpaniu prób | critical |
| `job.failed` | `jobs/core.py` dla zadań systemowych | warning |
| `integration.test_failed` | `integration.test` gdy `ok=False` | warning |

Reguły: `info` domyślnie **tylko** do feedu; na Telegram idą `warning` i wyżej (per kanał,
`min_severity`). Zdarzenie `stock.empty` rozwiązuje się samo (`resolve_alerts`) po uzupełnieniu
magazynu — dlatego feed trzyma `status`, a nie samą listę.

### 3.3 UI

- **Dzwonek w pasku** z licznikiem nieprzeczytanych (`open_alerts` już jest w `ui_helpers.py:253`),
  rozwijany panel z 10 najnowszymi i linkiem „Zobacz wszystkie”.
- **Ustawienia → Powiadomienia**: lista kanałów (rodzaj, cel, integracja, min. severity, włączony),
  formularz, **wysyłka testowa**, oraz instrukcja krok po kroku: utwórz bota → dodaj go do kanału →
  nadaj prawa administratora → wklej `@nazwa_kanalu` lub numeryczne `chat_id`.
- **Strona Powiadomienia**: lista z filtrem severity/status, „Potwierdź” i „Rozwiąż”.

### 3.4 Bezpieczeństwo

Treść powiadomienia nigdy nie zawiera sekretu: tytuł i komunikat budowane z metadanych (nazwa
produktu, id linku, typ zadania). Tokeny i `payload_enc` nie trafiają do `alerts.message` —
test tego pilnuje.

---

## 4. Etap 4 — Dashboard i ceny (cel 6 + cena w USD)

### 4.1 Dashboard

**Usunąć:** sekcję „Ostatnia aktywność” (`dashboard/overview.html:122–139`) i kontekst `activity`
(`dashboard.py:39`). Audyt zostaje pod Ustawienia → Aktywność.

**Usunąć też** martwe liczniki z `overview_data()`: `projects`, `resources`, `monitors`,
`monitors_down`, `alerts_open`, `spend_month`.

**Nowe statystyki — każda z rzeczywistego zapytania:**

| Kafel | Zapytanie |
|---|---|
| Odebrane konta | `delivery_links` status `delivered` ∧ produkt `telegram_account` (dziś / 7 dni / łącznie) |
| Wystawione itemy | `stock_items` status `delivered` |
| Aktywne produkty | `products` `is_active` |
| Magazyn dostępny | `stock_items` status `available`, per produkt (zostaje — to serce panelu) |
| Zadania wykonane / nieudane | `jobs` 24 h, `succeeded` / `failed` |
| Status integracji | `integrations` `last_test_ok` (ok / błąd / nietestowane) |

**Wizualnie:** zostaje obecna paleta i komponent `.stat-card`. Hierarchia: „Wymaga uwagi” →
kafle liczbowe → magazyn per produkt → ostatnie linki + błędy akcji. **Bez biblioteki wykresów** —
strict CSP i w `app/static/vendor/` nie ma Chart.js; trend 7-dniowy rysuje istniejący komponent
`.bar` w CSS, z tabelą jako alternatywą dla czytników ekranu. Liczby w `font-variant-numeric:
tabular-nums` (reguła `number-tabular`).

### 4.2 Cena w USD → XMR

- Migracja `0008`: `products.price_usd NUMERIC(12,2) NULL`, `products.offer_url VARCHAR(500) DEFAULT ''`,
  `products.shop_visible BOOLEAN DEFAULT false`.
- Formularz produktu: pole **Cena (USD)**.
- Handler `price.refresh` (nowy): przez `outbound` pobiera `simple/price?ids=monero&vs_currencies=usd`
  z CoinGecko, zapisuje `{rate, fetched_at}` w `app_settings['price.xmr_usd']`. W `SYSTEM_JOBS`
  co 3600 s. Brak kursu lub kurs starszy niż 24 h → UI pokazuje samą cenę USD i notkę „kurs
  niedostępny”, nigdy liczby wziętej z powietrza.
- Helper `fmt_xmr(price_usd)` w `ui_helpers.py`.

---

## 5. Etap 5 — Zadania po ludzku (cele 8, 9)

### 5.1 Lista `/jobs/`

- Kolumna „Co to zrobiło”: jedno zdanie z `params` zamiast samego typu technicznego
  (np. „Wydanie: Konto Telegram PL · link #412” zamiast `delivery.action`).
- Zadania systemowe (`maintenance.prune`, `links.expire`, `stock.purge`) domyślnie **ukryte**,
  z przełącznikiem „Pokaż zadania systemowe”.
- Filtry: zostaje status, typy pogrupowane na „Sprzedaż / Telegram / Integracje / System”.
- Formularz „Uruchom zadanie” schodzi pod rozwinięcie „Zaawansowane”.

### 5.2 Szczegół `/jobs/<id>`

Dziś to dwa bloki `<pre class="json">` (`operations/job_detail.html:32,63`). Nowy układ:

1. **Nagłówek:** co to było, status, czas trwania, „Ponów” / „Anuluj”.
2. **Podsumowanie:** zdania zbudowane z `result` przez **rejestr formaterów** —
   `app/services/job_summary.py`, funkcja per typ zadania, zwraca listę par
   `(klucz i18n, wartość)`. Nieznany typ → sensowny fallback (klucze `result` jako etykiety).
3. **Błąd:** komunikat + co zrobić (klucz i18n per rodzina błędów: `missing_secret`,
   `blocked_destination`, `chat_id_required`, `integration_not_found`).
4. **Dane techniczne:** `params` i `result` jako JSON w `<details>`, domyślnie zwinięte.

Formater **nie** dostaje sekretów — `result` handlerów ich nie zawiera (reguła z ADR-009),
a `logs.redact` zostaje jako druga linia obrony.

---

## 6. Etap 6 — Kreator pierwszego uruchomienia (cel 10)

### 6.1 Brama

Nowy blueprint `app/modules/setup.py` pod `/setup`, aktywny **tylko** gdy
`app_settings['setup.required']` jest prawdą **albo** tabela `users` jest pusta. W przeciwnym razie
każda trasa `/setup/*` zwraca 404 (fail-closed). Gdy kreator jest wymagany, `before_request`
przekierowuje panel na `/setup` (poza `/healthz`, `/readyz`, `/static`, `/d/*`).

Dziś pierwszego admina tworzy migracja `0002` z `PANEL_PASSWORD` (`0002_legacy_data.py:54`).
Po etapie 6: migracja robi to **tylko** gdy `PANEL_PASSWORD` jest ustawione; w przeciwnym razie
ustawia `setup.required=true` i konto zakłada kreator.

### 6.2 Kroki

| Krok | Treść |
|---|---|
| 1. Powitanie | czym jest platforma, lista kroków, status instalacji (baza, Redis, worker, klucz szyfrowania, `PUBLIC_BASE_URL`), przycisk „Rozpocznij” |
| 2. Administrator | e-mail (architektura loguje e-mailem), nazwa wyświetlana, hasło + powtórzenie. Walidacja przez istniejące `password_problem` (min. 12 znaków), hash przez `generate_password_hash`, brak haseł domyślnych, rola `admin` |
| 3. Uwierzytelnianie | natychmiastowe włączenie TOTP: QR + kod zapasowy, potwierdzenie kodem. Panel bez MFA nie wpuszcza, więc to część kreatora, nie opcja |
| 4. Bezpieczeństwo i konfiguracja | wygenerowane `FLASK_SECRET_KEY` i `APP_ENCRYPTION_KEY` (`secrets.token_urlsafe` / `crypto.generate_key()`) **do skopiowania do `.env`**, status Redis, `PUBLIC_BASE_URL`, adres Client Hub |
| 5. Gotowe | podsumowanie, link do panelu, trzy następne kroki (dodaj produkt, podepnij bota, utwórz link) |

### 6.3 Sekrety w kreatorze — twarde reguły

- Wygenerowane klucze pokazywane **raz**, na ekranie kroku 4, i nie zapisywane do bazy ani do
  pliku przez aplikację (proces nie ma prawa pisać `.env` — obraz chodzi bez roota).
- Nie trafiają do JS, logów (`logs.redact`), audytu ani ponownie do panelu.
- Zdarzenia audytu: `setup.started`, `setup.admin_created`, `setup.completed` — bez wartości kluczy.
- **Redis — sprawdzone w konfiguracji, nie założone:** produkcyjny `docker-compose.yml:100`
  **wymaga** `REDIS_PASSWORD` (`redis-server --requirepass`, kontener nie wstanie bez niej),
  a override `docker-compose.dev.yml` uruchamia Redis **bez hasła**. `_redis_url()`
  (`config.py:40`) obsługuje oba przypadki: dokleja `:hasło@` tylko gdy zmienna jest ustawiona.
  Kreator **nie pyta o hasło Redis i niczego nie zakłada** — wykonuje `PING` na połączeniu
  zbudowanym z aktualnej konfiguracji i pokazuje wynik, a przy błędzie podpowiada, który tryb
  (prod z hasłem / dev bez) jest w użyciu.
- Krok 4 jest **informacyjny**: wymaga ręcznej edycji `.env` i restartu. Kreator mówi to wyraźnie
  i pokazuje, które zmienne są już ustawione, a które nie.

---

## 7. Etap 7 — Client Hub (cel 7)

### 7.1 Podział procesów (decyzja R1)

Nowa zmienna `HUB_ROLE` w `config.py`, domyślnie `panel`:

| `HUB_ROLE` | Zarejestrowane blueprinty |
|---|---|
| `panel` | `auth`, `health`, `public` (`/d/*`), `ui`, `api` — jak dziś |
| `shop` | `health`, `public` (`/d/*`), `shop` — **bez** `ui`, `api`, `auth` |

W procesie `shop` panel nie istnieje jako trasa, więc nie da się do niego trafić ani przez błąd
proxy, ani przez zgadnięcie URL. Nowa usługa `shop` w `docker-compose.yml` na `127.0.0.1:5001`,
ta sama baza i Redis, ten sam obraz. Produkcyjnie: reverse proxy mapuje domenę sklepu na 5001,
a panel zostaje za VPN/allowlistą (`PUBLIC_BASE_URL` wskazuje domenę sklepu — dzięki temu linki
`/d/<token>` wydawane przez panel już dziś pokazują adres publiczny).

Konsekwencja do odnotowania: `/d/*` działa w obu procesach (kupujący wchodzi przez sklep), a panel
zachowuje je do testów.

### 7.2 Treść

- **Brak rejestracji, brak logowania** — zero formularzy kont (cel 12.1). Płatność anonimowa XMR.
- **Katalog:** produkty z `shop_visible=true`: nazwa, opis dla kupującego, cena USD + równowartość
  XMR z datą kursu, dostępność (`available > 0` → „Dostępne”, inaczej „Chwilowo brak”; bez
  pokazywania dokładnych stanów magazynowych), przycisk do oferty.
- **XMRBazaar:** przycisk prowadzi do `products.offer_url`. Gdy pusty — **żadnego linku i żadnego
  wymyślonego adresu**; sklep pokazuje „Zapytaj o dostępność” z linkiem do kontaktu, a panel
  oznacza produkt jako „brak linku do oferty”. Zgodnie z `.docs/xmrbazaar-integration-assessment.md`
  §3: XMRBazaar nie ma API, escrow jest po ich stronie — nie budujemy własnego i nie wołamy ich
  serwisu.
- **Kontakt:** sekcja z `app_settings` (zarządzana z panelu): social media, komunikatory,
  **publiczny** klucz PGP do pobrania (`.asc`) i do skopiowania wraz z odciskiem palca.
  Klucz prywatny nie istnieje w aplikacji.

### 7.3 Wygląd

Te same `tokens.css` i `app.css`, własny `shop/_layout.html` wyrastający z `public/_layout.html`:
nagłówek z nazwą i dwiema pozycjami (Produkty, Kontakt), siatka kart produktów, stopka. Bez
paska nawigacji panelu, bez liczników, bez tabel danych — hierarchia sklepu, nie panelu.
`noindex` zostaje. PL/EN jak w panelu.

---

## 8. Etap 8 — Reset platformy (cel 11, decyzja R2)

**Ekran:** Ustawienia → Strefa ryzyka, widoczny tylko dla `settings.manage`.

**Warunki wykonania (wszystkie):** hasło, kod TOTP, wpisana fraza potwierdzająca (nazwa instalacji),
zaznaczone „rozumiem, że to nieodwracalne”.

**Przebieg:** backup (`backup.create`, synchronicznie — bez backupu reset się nie zaczyna) →
w jednej transakcji: `product_actions`, `delivery_links`, `stock_items`, `products`, `jobs`,
`schedules`, `notification_channels`, `alerts`, `integrations` + ich `secret_refs`, `app_settings`
(poza znacznikiem resetu), `users` **poza wykonującym** → wykonującemu: `mfa_secret_enc=NULL`,
`must_change_password=True`, `session_version += 1` → `app_settings['setup.required']=true` →
audyt `platform.reset` → wylogowanie.

**Czego reset nie robi i dlaczego:** nie czyści `audit_events` — tabela ma trigger append-only
(`0001_initial_schema.py:316`), a zdejmowanie go dla wygody resetu zniszczyłoby jedyny
niezaprzeczalny ślad w systemie. `roles` zostają (to słownik, nie dane). Pliki w `backups/`
i `sessions/` zostają na dysku — ekran mówi o tym wprost.

---

## 9. Etap 9 — Dopieszczenie UI, dokumentacja, przeglądy (cel 1)

- Przegląd `web-design-guidelines` i sekcji §1–§3 `ui-ux-pro-max`: kontrast w obu motywach, focus
  ring, 24×24 px cele wskaźnika, podsumowanie błędów formularza z linkami do pól, stany pusty /
  ładowania / błędu na nowych ekranach.
- `.docs/instructions.md`: integracje w ustawieniach, powiadomienia, kreator, Client Hub, reset.
- `.docs/architecture/ADR.md`: ADR-012 (podział procesów panel/shop), ADR-013 (reset platformy).
- `.env.example`: dopisać `HUB_ROLE`, `SHOP_PORT` oraz **brakujące dziś** zmienne, które `config.py`
  już czyta: `PUBLIC_BASE_URL`, `DELIVERY_IP_MAX_REQUESTS`, `DELIVERY_TOKEN_MAX_REQUESTS`,
  `LOGIN_IP_MAX_ATTEMPTS`, `BACKUP_DIR`, `RQ_QUEUE`, `DATABASE_URL`, `REDIS_URL`
  (rozjazd zmierzony 2026-12-06).
- Przeglądy: `security-reviewer` po etapach 2, 6, 7, 8; `postgres-reviewer` przed migracjami
  0007 i 0008; `code-reviewer` i skill `verify-before-reporting` na końcu każdego etapu.

---

## 10. Kolejność, ryzyka, podział prac

```
1 Sprzątanie ──► 2 Integracje ──► 3 Powiadomienia ──┐
                      │                             ├──► 9 UI + docs
                      └──► 4 Dashboard + ceny ──────┤
                           5 Zadania ───────────────┤
                           6 Kreator ───────────────┤
                           7 Client Hub ────────────┤
                           8 Reset ─────────────────┘
```

Etapy 4–8 są niezależne po etapie 2; etap 7 potrzebuje `price_usd`, `offer_url` i `shop_visible`
z migracji `0008` (etap 4). Dwa agenty nie edytują tego samego pliku: w każdym etapie
`backend-engineer` (kod `app/` poza szablonami, migracje, testy) kończy przed
`frontend-engineer` (`app/templates`, `app/static`, `app/i18n`).

| Ryzyko | Mitygacja |
|---|---|
| Migracja 0007 jest nieodwracalna w praktyce (dane 6 tabel) | backup przed, `downgrade()` odtwarza schemat, test round-trip |
| Reset platformy uruchomiony przez pomyłkę | hasło + TOTP + fraza + backup wymuszony przed |
| Proces `shop` przypadkiem zarejestruje panel | test sprawdzający, że przy `HUB_ROLE=shop` `/`, `/api/v1/*` i `/login` zwracają 404 |
| CoinGecko niedostępny lub zmienia format | brak kursu → sama cena USD; kurs starszy niż 24 h oznaczony; timeout z `outbound` |
| Limit integracji obchodzony przez API | ta sama walidacja w `before_save` dla UI i API + test 409 |
| Klucze z kreatora zgubione przez właściciela | ekran mówi wprost: skopiuj teraz, nie pokażemy ponownie; utrata `APP_ENCRYPTION_KEY` = utrata magazynu |
