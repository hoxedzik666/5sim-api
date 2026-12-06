# Plan wykonawczy — Etap E (Sprzątanie) i Etap F (API linków)

**Data:** 6 grudnia 2026 r.
**Status:** Etap E wdrożony (migracja 0007). Etap F wdrożony 2026-12-07 (migracja 0009), przegląd security i code-review wykonany; szczegóły w §2.5.
**Podstawa:** `5sim-api-plan-rozwoju-i-audyt.md` §6–§7, kod `app/` w stanie z 2026-12-06.
**Zasada:** żadnej pracy w `app/` nie zaczynać, dopóki sesja D nie zacommituje swoich zmian
(`models.py`, `jobs/core.py`, `jobs/handlers.py`, `modules/{delivery,options,public}.py`,
`services/delivery.py`, `i18n/*`, `config.py`, `app/__init__.py`). Te pliki są wspólne z E.

---

## 0. Bramki koordynacyjne (przeczytać najpierw)

E i F dzielą pliki z Etapem D. Wdrażać dopiero gdy:

1. `git status` nie pokazuje niezacommitowanych zmian sesji D (albo D jest na osobnej gałęzi/commicie).
2. Migracja D (`0005_telegram_account.py`) jest w historii — kolejne migracje numerujemy **0006** (E), **0007** (F).
   Uwaga: w repo brakuje `0004` (0003 → 0005); to spuścizna sesji D, nie tworzyć 0004 wstecz.
3. `handlers.py` i `scheduler.py` po stronie D są ustabilizowane — E je mocno przycina (patrz §1.4).

Etap E jest **destrukcyjny** (DROP 9 tabel). Przed migracją: `bash scripts/backup.sh`
i **wyraźna zgoda właściciela** (reguła z `AGENTS.md`/`CLAUDE.md`). Skill: `safe-schema-change`.

---

## 1. ETAP E — Sprzątanie modułów Operations Hub (v1)

Cel wg planu §7-E: usunąć moduły, tabele, szablony, klucze i18n i testy obszarów, które wypadły
z zakresu (projects, resources, runbooks, monitors, alerts, channels, usage, budgets, bots).
**Zostają:** users/role/TOTP, integrations, jobs, schedules (scheduler do zadań porządkowych),
secret_refs, audit_events, app_settings oraz cały Delivery Hub (products, stock_items,
delivery_links, product_actions).

### 1.1 Tabele do DROP (migracja 0006) i kolejność

9 tabel. Kolejność child → parent ze względu na FK:

| # | Tabela | FK wychodzące | Uwaga |
|---|---|---|---|
| 1 | `monitor_checks` | → monitors (CASCADE) | |
| 2 | `alerts` | → users | `source_id` to luźny BigInteger (bez FK) |
| 3 | `notification_channels` | → integrations (KEEP), users | |
| 4 | `monitors` | → integrations (KEEP), projects, users | |
| 5 | `usage_records` | → integrations (KEEP), projects, users | |
| 6 | `runbooks` | → projects, resources, users | |
| 7 | `budgets` | — | |
| 8 | `resources` | → projects, users | |
| 9 | **kolumna** `integrations.project_id` | → projects | **tabela zostaje; spada tylko kolumna + jej FK** |
| 10 | `projects` | → users | ostatnia |

**Pułapka #1:** `integrations` jest tabelą zostającą, ale ma `project_id → projects`
(`models.py:142`). Nie da się zrzucić `projects` bez wcześniejszego `op.drop_column("integrations",
"project_id")`. W modelu usunąć pole `project_id` i relację `project` (`models.py:142,154`).

**Pułapka #2:** indeksy (`ix_resources_project_kind`, `ix_monitor_checks_monitor_time`,
`ix_usage_time`, `ix_alerts_status`) znikają razem z tabelami — nie trzeba osobnego `drop_index`,
ale `downgrade()` musi je odtworzyć (patrz §1.6).

**Pułapka #3:** `app_settings` może przechowywać wiersze konfiguracji monitoringu/budżetów —
sprawdzić skryptem i ewentualnie usunąć klucze, ale samej tabeli NIE ruszać.

### 1.2 Moduły (`app/modules/`)

| Plik | Akcja | Zawartość |
|---|---|---|
| `catalog.py` (156 l.) | **USUŃ cały** | projects, resources, runbooks |
| `finance.py` (192 l.) | **USUŃ cały** | usage, budgets, costs, usage_export, usage_summary_api |
| `operations.py` (435 l.) | **PRZYTNIJ** | zostaw jobs (`:22–160`) + schedules (`:163–233`); usuń monitors (`:235–311`), alerts (`:313–382`), channels (`:384–432`) |
| `__init__.py` | edytuj import | usuń `catalog, finance` z listy importów `register_all()` (`modules/__init__.py:8–17`) |

Po usunięciu sprawdzić, że żaden szablon / `url_for` nie wskazuje na usunięte endpointy
(np. `ui.projects_detail`, `ui.monitors_detail`, `ui.costs`, `ui.usage_export`).

### 1.3 Modele (`app/models.py`)

Usunąć 9 klas: `Project` (:100), `Resource` (:113), `Monitor` (:204), `MonitorCheck` (:224),
`Alert` (:236), `NotificationChannel` (:251), `UsageRecord` (:262), `Budget` (:281), `Runbook` (:294).
Dodatkowo z `Integration` usunąć `project_id` i relację `project` (:142, :154).

### 1.4 Joby i scheduler — **największy obszar sprzątania**

`app/jobs/handlers.py` (edytowany przez D — czekać):
- Usuń helpery: `_record_call_usage` (:41), `open_alert` (:48), `resolve_alerts` (:61),
  `notify_later` (:71), oraz handler `monitor.check` (:130) i handler `alert.notify`.
- `bot.sync` (:97) — boty poza zakresem; usuń (potwierdzić, że UI botów już nie istnieje po §1.2).
- `integration.test` (:78) woła `_record_call_usage` — po usunięciu usage wyciąć te wywołania
  (:91, :124–125), zostawić sam test połączenia.
- `budget_spend` — używany przez `ui_helpers.cell(kind="budget")` (`ui_helpers.py:138`); usuń funkcję
  i gałąź `budget` w `cell()`.

`app/jobs/scheduler.py`:
- `SYSTEM_JOBS` (:16): usuń `("budget.evaluate", 3600)`; zostaw `maintenance.prune`, `links.expire`,
  `stock.purge`.
- Usuń blok enqueue `monitor.check` (:55–63) i zapytanie o `monitors`.

### 1.5 Szablony, i18n, RBAC, branding

- **Szablony:** usuń katalogi `app/templates/catalog/` (3 pliki), `app/templates/finance/`
  (`budget_detail.html`, `costs.html`) oraz z `app/templates/operations/` pliki `monitor_detail.html`
  i `alerts.html` (zostaw `jobs.html`, `job_detail.html`).
- **Nawigacja:** `ui_helpers.py:16–34` — grupa `nav.group.operations` zostaje (jobs+schedules);
  usuń z `DETAIL_ENDPOINTS` (:41) wpisy `project/resource/monitor`; z `_nav_counts` (:167–182)
  usuń `open_alerts` (odwołuje się do `Alert`); przejrzyj zbiory `_SUCCESS/_WARNING/...` pod kątem
  martwych statusów (opcjonalnie).
- **i18n:** ~97 linii w `pl.json` (i tyle samo w `en.json`) z prefiksami `projects./resources./
  monitors./alerts./channels./usage./budgets./runbooks./costs./bots.` oraz klucze `nav.*`
  (`nav.projects/resources/monitors/alerts/channels/usage/budgets/runbooks/costs/bots`). Usuwać
  parami PL+EN; test `test_i18n_and_migrations.py` pilnuje równości kluczy.
- **RBAC** (`app/common/auth.py:25–34`): usuń uprawnienia `projects.write`, `resources.write`,
  `monitors.write`, `alerts.manage`, `usage.write`, `budgets.write`, `runbooks.write`, `bots.write`,
  `channels.write`. Zostaw `integrations.*`, `jobs.*`, `schedules.write`, `products.write`,
  `stock.write`, `stock.reveal`, `links.write`.
- **Branding:** `auth.py:21` `TOTP_ISSUER = "Operations Hub"` → `"Delivery Hub"`.
  **Uwaga:** zmiana issuera zmienia etykietę w aplikacji TOTP, ale **nie unieważnia** istniejących
  seedów — bezpieczne. Wspomnieć w `.docs/instructions.md`.

### 1.6 Testy

Pliki dotykające usuwanych obszarów: `test_crud.py`, `test_jobs.py`, `test_pages.py`,
`test_security.py`, `test_auth.py`, `test_review_fixes.py`. Usunąć przypadki dla projects/resources/
monitors/alerts/usage/budgets/runbooks/channels; **nie** usuwać przypadków integrations/jobs/
schedules/delivery. Dodać test migracji 0006: upgrade kasuje 9 tabel i kolumnę `integrations.
project_id`, `downgrade` je odtwarza (round-trip w `test_i18n_and_migrations.py`).

### 1.7 Dokumentacja

`.docs/instructions.md` — usunąć opisy Operations Hub; `.docs/architecture/ADR.md` — dopisać notkę,
że ADR-001/moduły v1 są usunięte (ADR-009 je zastąpił). Odnotować zmianę `TOTP_ISSUER`.

### Gotowe gdy (E)
`ruff check .`, `mypy app`, `pytest` przechodzą; brak martwych modułów i `url_for` do usuniętych
tras; `flask db upgrade` i `downgrade` działają na kopii; w kodzie nie ma `Project/Resource/Monitor/
Alert/NotificationChannel/UsageRecord/Budget/Runbook`.

---

## 2. ETAP F (opcjonalny) — API tworzenia linków

Cel wg planu §7-F i D4: `POST /api/v1/links` z tokenem API per integracja, zakres „tylko tworzenie
linków" — żeby sklep lub bot po płatności sam utworzył link i wysłał go kupującemu.

### 2.1 Model (migracja 0007)

Nowa tabela `api_tokens`:

| Kolumna | Typ | Uwaga |
|---|---|---|
| id | PK | |
| name | String(120) | etykieta |
| integration_id | FK integrations (SET NULL) | „per integracja" wg planu |
| token_hash | String(64), unique | SHA-256; **surowy token pokazany raz przy tworzeniu** |
| scopes | ARRAY(String) / JSONB | na start `["links.create"]` |
| last_used_at | DateTime(tz) | |
| enabled | Boolean | |
| created_by | FK users (SET NULL) | |

Wzorzec jak `delivery_links.token_hash`: generacja `secrets.token_urlsafe(32)`, w bazie tylko hash
(`delivery.hash_token` już istnieje, `services/delivery.py:37`).

### 2.2 Uwierzytelnianie i trasa

- Nowy, osobny plik `app/modules/api_links.py` (**bez kolizji z `delivery.py`/`public.py`**),
  rejestrowany na blueprincie `api` (`modules/__init__.py`).
- Auth nagłówkiem `Authorization: Bearer <token>` (nie sesja+CSRF — to ruch maszyna↔maszyna).
  Dekorator `require_api_token("links.create")`: hash nagłówka → szukaj `api_tokens` po `token_hash`,
  sprawdź `enabled` i scope, ustaw `last_used_at`. Fail-closed.
- `POST /api/v1/links` body: `{product, ttl_h?, max_views?, note?}` → waliduj produkt (aktywny,
  dostępny magazyn dla `pool`), wywołaj **istniejący** `delivery.create_link(product, ...)`
  (`services/delivery.py:157`) i zwróć `{url, expires_at}` (publiczny URL z `delivery.public_url`).
- **Nie** zwracać `token_hash` ani sekretów. Redakcja logów już maskuje `Authorization`/`bearer`
  (`app/common/logs.py:9–12`) — zweryfikować, że działa dla tej trasy.

### 2.3 Bezpieczeństwo (obowiązkowe dla F)

- Rate limit per token i per IP (Redis, fail-closed) — jak dla `/d/*` (plan §3).
- Audyt: `api_token.used`, `link.created` z `actor_label` = nazwa tokenu/integracji.
- Zakres tokenu ściśle `links.create` — żadnego odczytu magazynu/sekretów przez to API.
- CSP/same-origin nie dotyczy (brak przeglądarki), ale trasa musi być pod tą samą ochroną proxy/VPN
  co reszta panelu **albo** świadomie wystawiona z twardym rate limitem (decyzja właściciela).
- Panel: ekran „Tokeny API" (CRUD, pokaż token raz, wyłącz/usuń) — zadanie `frontend-engineer`
  po zatwierdzeniu trasy.

### 2.4 Testy
Token tylko jako hash; zły/wyłączony/bez-scope token → 401/403; poprawny token tworzy link przez
`create_link`; wyczerpana pula → błąd bez utworzenia linku; rate limit; token nie trafia do logów
ani audytu w postaci jawnej.

### 2.5 Jak wdrożono (2026-12-07)
- Trasa maszynowa to `POST /api/v1/external/links`, a nie `POST /api/v1/links`. Ta druga już
  istnieje z sesją i CSRF. Osobny widok pozwala zachować dla niej CSRF, a proxy może wystawić
  wyłącznie `/api/v1/external/`.
- Tabela `api_tokens` (migracja 0009). Panel to `/settings/api-tokens`, dostępny tylko dla admina
  (`api_tokens.manage`). Token `dhk_…` jest pokazywany raz; w bazie zostaje SHA-256 i maska.
- Limity: per IP liczone są tylko nieudane uwierzytelnienia (`API_TOKEN_IP_MAX_FAILURES`), a per token
  wszystkie żądania (`API_TOKEN_MAX_REQUESTS`). Przy niedostępnym Redisie trasa odmawia (503).
- Nagłówek `Idempotency-Key` sprawia, że ponowienie zwraca ten sam link (TTL 24 h, klucz w Redisie
  per token). Link i `last_used_at` zapisują się w jednym commicie.
- Audyt: `api_token.used` wypadł, bo `link.created` z `actor_label=api_token:<id>` niesie tę samą
  informację.
- Integracja przy tokenie jest tylko etykietą. Ograniczenie tokenu do wybranych produktów to
  propozycja z przeglądu security, czeka na decyzję właściciela.

### Gotowe gdy (F)
Integracja z tokenem `links.create` tworzy link `POST /api/v1/links`, dostaje publiczny URL,
a token bez scope dostaje 403; `ruff`/`mypy`/`pytest` przechodzą.

---

## 3. Kolejność i podział prac

1. **Czekać** na commit Etapu D.
2. **Etap E** (destrukcyjny): backup + zgoda → `backend-engineer` (migracja 0006, modele, moduły,
   joby, scheduler, RBAC, testy) → `frontend-engineer` (szablony + i18n) → `security-reviewer`
   (plan §10 wymaga go po B i D; po E warto też) → `code-reviewer` → skill `verify-before-reporting`.
3. **Etap F** (addytywny, opcjonalny, po E): `backend-engineer` (model 0007 + `api_links.py` + auth)
   → zatwierdzenie trasy → `frontend-engineer` (ekran Tokeny API) → `security-reviewer`
   (dotyka auth/outbound/tokenów) → `code-reviewer` → `verify-before-reporting`.

Dwa agenty nie edytują tego samego pliku. E i F **nie** biegną równolegle (oba ruszają `models.py`,
`modules/__init__.py`, `i18n/*`).
