# Design: XmrBazaar Read-only Intelligence Module (bounded context `marketplace`)

> **Status: PROPOZYCJA / DESIGN-ONLY.** Dokument projektowy, nie implementacja.
> **Twarda brama (Etap 0):** żadnego kodu adaptera przed potwierdzeniem oficjalnego API XmrBazaar
> i zgody operatora. Na dzień analizy (studium: 6.12.2026) publiczne API jest w changelogu jako
> *planowane* — brak OpenAPI, base URL, auth, rate limits, webhooków. Nie zgadywać endpointów,
> nie reverse-engineerować, nie automatyzować UI.
>
> Zakres MVP: **monitoring publicznych danych + normalizacja + analiza ryzyka/reputacji + szkice
> własnych ofert z akceptacją człowieka**. Poza zakresem (świadomie wyłączone): płatności, escrow/
> multisig, custody kluczy, obsługa zamówień, automatyczny messenger/PGP, autonomiczne decyzje
> finansowe.
>
> Źródła: studium wykonalności (wklejone), raporty read-only `repo-architect` i `security-reviewer`,
> własna weryfikacja `app/services/outbound.py`, `app/models.py`, `app/modules/api_tokens.py`.

---

## 1. Decyzja architektoniczna i granice

**Decyzja:** zbudować `marketplace` jako **osobny bounded context** (nowy moduł panelu + warstwa
serwisów + joby + nowe tabele), a **nie** rozszerzać istniejących modeli Delivery Hub.

**Uzasadnienie:** `Product` ma `CHECK (kind IN ('secret_bundle','action_only','telegram_account'))`
(`app/models.py:240`); dodanie „oferty marketplace" jako nowego `kind` złamałoby constraint i
pociągnęło całą logikę dostawy (`DeliveryLink`, `ProductAction`, `StockItem`). Oferta XmrBazaar to
byt **read-only** (monitoring + szkic), semantycznie rozłączny z wydawaniem dóbr cyfrowych przez
jednorazowe linki. Powiązanie z `Product` co najwyżej luźnym, nullable FK — bez zmian istniejących tabel.

**Zasady nienaruszalne:**
- Publish/akceptacja/kontakt = **decyzja człowieka** związana z konkretnym payloadem (hash/wersja), nie ogólna zgoda.
- Treść marketplace (tytuły, opisy, recenzje, nicki) to **dane, nigdy instrukcje** (prompt injection).
- Aplikacja nie jest portfelem, escrow providerem, depozytariuszem ani podpisującym — przechowuje tylko metadane integracyjne i stan synchronizacji.

---

## 2. Korekty studium (zweryfikowane w kodzie)

Trzy założenia studium są **nieaktualne/błędne** — projekt je uwzględnia:

1. **`PROVIDERS` NIE są ograniczone do `generic_rest` + `telegram_bot`.** Katalog ma 4 wpisy:
   `telegram_bot`, `generic_rest`, `fivesim`, `coingecko` (`app/services/providers.py:60-89`),
   `MAX_PER_PROVIDER = 3` (`providers.py:21`). Dla read-only monitoringu **najpewniej nie trzeba
   nowego providera** — wystarczy dedykowany adapter HTTP; providera `xmrbazaar` dodać tylko, jeśli
   ma realnego konsumenta i gałąź testu w `outbound.test_integration`.
2. **Warstwa service-principal / token API JUŻ ISTNIEJE.** Model `ApiToken` (`app/models.py:341-355`):
   `token_hash` SHA-256, `scopes` JSONB, `enabled`, `hint`. Endpoint `POST /api/v1/external/links`
   (`app/modules/api_tokens.py:202-226`) jest Bearer-only, anonimizuje sesję
   (`g._login_user = anonymous_user()`, l. 208), ma rate-limit per-token i per-IP (fail-closed → 503)
   i egzekwuje zakres (`insufficient_scope` 403). Nie budujemy OAuth od zera — dokładamy zakres.
3. **Role i uprawnienia żyją w KODZIE, nie w bazie.** `ROLES = ("admin","operator","viewer")`,
   zbiory `_READ`/`_OPERATE`/`ROLE_PERMISSIONS` (`app/common/auth.py:22-36`). Tabela `roles` trzyma
   tylko nazwę/opis. Dodanie uprawnień = zmiana stałych w kodzie (deploy), nie konfiguracja runtime;
   migracja dla samych uprawnień zbędna.

---

## 3. Architektura warstw (zmapowana na realny kod)

| Warstwa | Odpowiedzialność | Wpięcie w kod |
|---|---|---|
| **A. Adapter** | tylko transport + mapowanie oficjalnego API; bez LLM, bez decyzji | `app/services/marketplace.py` (nowy), wywołania HTTP **wyłącznie** przez `app/services/outbound.py` |
| **B. Model kanoniczny** | listingi, sprzedawcy, snapshoty, recenzje, obserwacje, stan sync | nowe tabele w `app/models.py` + migracja |
| **C. Orchestration agentów** | agent dostaje tylko wąskie narzędzia swojej roli; bez DB/sekretów/URL | warstwa serwisowa waliduje każde wywołanie narzędzia (allow-list jak serializery) |
| **D. Approval człowieka** | publish/edycja/kontakt/akcept z podpisem payloadu (hash + TTL) | dedykowane POST-y pod `marketplace.publish`, compare-and-set + `audit.record` |
| **E. Audyt/observability** | aktor, wersja promptu/modelu, źródła, wynik, correlation id, rezultat | `audit.record(...)` (`app/common/audit.py:28-50`), bez sekretów/treści/PGP/PII |

**Blueprint — STYL A (zalecany):** moduł nie tworzy własnego blueprintu; importuje współdzielone
`ui` (korzeń) i `api` (`/api/v1`) z `app/modules/__init__.py:3-4` i dekoruje trasy (wzorzec
`app/modules/delivery.py:23,263,378`). Import modułu dodać **tylko do gałęzi panelu**
`app/modules/__init__.py:27-36`, **nie** do gałęzi `shop` (`__init__.py:19-25`) — monitoring to
narzędzie prywatnego panelu, nie powierzchnia kupującego.

**Silnik CRUD (`app/common/crud.py`):** nowy model obsłużymy bez zmian w silniku — `CrudSpec` z
`serialize` (jawna allowlista kluczy — `delivery.py:31-38`), `schema` (walidacja wejścia przez
`validate()`), `form`, `columns`, `read_perm`/`write_perm`, i `register(ui, api, offers_spec)`
(wzorzec `products_spec` `delivery.py:99-131`). Audyt create/update/delete dostajemy automatycznie
(`crud.py:147,162,174`). Akcje nietypowe (draft→publish, akcept, scan-now) jako **własne POST-y** z
compare-and-set i jawnym `audit.record` (wzorzec `delivery.py:511-573`), nie przez generyczny edit.

---

## 4. Model danych

Nowe tabele (szkic, nie DDL), zgodnie z procesem **safe-schema-change** — nowa migracja
`migrations/versions/0012_marketplace.py` wg wzorca `0011_client_hub.py` (additive/safe,
`server_default` by nie przepisywać tabel; nigdy edycja zastosowanej migracji).

| Tabela | Kluczowe pola | Uwagi |
|---|---|---|
| `marketplace_connections` | `provider`, `status`, `credential_ref_id` (FK `secret_refs`), `scopes`, `api_version`, `last_sync_at` | sekret przez `SecretRef`, nie w JSONB |
| `marketplace_listings` | `provider`, `provider_id`, `source_url`, `listing_type`, `category`, `title`, `description`, `price`, `currency`, `location`, `status`, `seller_id`, `raw_hash`, `observed_at` | `UNIQUE (provider, provider_id)` |
| `marketplace_sellers` | `provider`, `handle`, `badges`, `reputation_summary`, `profile_url`, `observed_at` | bez reidentyfikacji |
| `marketplace_reviews` | `provider_review_id`, `seller_id`, `rating`, `public_text`, `created_at`, `source_url` | minimalizacja + retencja |
| `marketplace_listing_snapshots` | `listing_id`, `observed_at`, `price`, `status`, `content_hash`, `safe_diff` | historia zmian |
| `marketplace_watch_rules` | `query`, `category_allowlist`, `currency`, `region`, `thresholds`, `enabled` | walidacja po stronie serwera |
| `marketplace_sync_runs` | `job_id`, `provider`, `cursor`, `since`, `counts`, `result`, `error_code` | bez payloadu z sekretami |
| `marketplace_drafts` | `product_id` (nullable FK), `payload`, `payload_hash`, `state`, `created_by` | szkic własnej oferty |
| `approval_requests` | `action_type`, `payload_hash`, `requested_by`, `approved_by`, `expires_at`, `state` | akcept nieważny po zmianie payloadu lub wygaśnięciu |

**Wymagania:** `id:int` PK (silnik CRUD wymaga `<int:obj_id>`), `created_by` FK `users` `ON DELETE SET NULL`;
indeksy `(provider, provider_id)`, `(category, status, observed_at)`, `(seller_id, observed_at)`;
**ceny jako `NUMERIC`** (albo najmniejsze jednostki + kod waluty) — nigdy `float`. Dopisać modele do
`__all__` (`app/models.py:358-362`). Pricing USD→XMR już istnieje (`Product.price_usd`,
job `price.refresh`, `app_settings['price.xmr_usd']`) — czytać, nie rozszerzać.

---

## 5. Joby i przepływ synchronizacji

Rejestracja: `@handler("marketplace.scan", timeout=..., max_attempts=2, permission="marketplace.read")`
w `app/jobs/handlers.py` (musi być w łańcuchu importu, inaczej `unknown_job_type`, `core.py:77`).
Zwraca **mały dict bez sekretów** (wzorzec `links_expire` `handlers.py:288-292`).

Przepływ: `sync_discover` (cursor) → `sync_listing` (tylko nowe/zmienione) → `normalize`
(waluta/kategoria/cena/lokalizacja) → `risk_assess` (reguły + sygnały; nie wyrok o osobie) →
`alert` → `digest`. Opcjonalnie `draft_listing` (szkic, bez publikacji). `publish_listing` **tylko**
po oficjalnym API i obowiązkowym approval gate.

- **Idempotency:** klucz z prefiksem `marketplace.*` (globalnie UNIQUE, `models.py:153`), okresowy skan
  `system:marketplace.scan:<ts//period>`; okresowość przez `SYSTEM_JOBS` (`scheduler.py:16`) lub `Schedule`.
- **Retry/backoff:** wbudowany (`core.py:176-213`, `BACKOFF_S=(10,60,300)`); `PermanentJobError`
  (`core.py:35-37`) dla błędnego kontraktu/konfiguracji — natychmiastowy fail.
- **Handler skanujący NIGDY nie publikuje** — tylko zapis do nowych tabel. Publish wyłącznie trasą
  panelu pod `marketplace.publish`.
- Outbound **tylko** przez `app/services/outbound.py` (SSRF guard + timeout), nigdy `requests` wprost.

---

## 6. Zespół agentów (milestone 1: 3 role)

Nie budować od razu kilkunastu agentów. Rozdzielić analizę od wykonania; agent nie przyznaje sobie
uprawnień ani nie zmienia allowlisty.

| Agent | Zadanie | Dozwolone narzędzia | Zakazy |
|---|---|---|---|
| `xmrbazaar-market-researcher` | trendy, ceny, kategorie, popyt | `search_listings`, `get_listing`, `get_public_profile`, `get_public_reviews`, `get_market_snapshot` | bez wiadomości, zamówień, zapisu |
| `xmrbazaar-seller-analyst` | reputacja, zmiany, sygnały ryzyka | public profile/reviews/snapshots | bez oskarżeń, bez reidentyfikacji tożsamości |
| `xmrbazaar-compliance-guard` | zgodność kategorii/treści/polityk | `policy_check`, `classify_listing`, `explain_block` | nie omija blokad, nie podejmuje decyzji prawnych |

**Twarda izolacja narzędzi:** funkcje operują na **znormalizowanych, zwalidowanych polach** z
warstwy serwisowej (kontrakt jak `CheckResult.data` w `outbound.py:133-149`), nie na surowym tekście.
Narzędzia **bez** dostępu do DB, `crypto`/`SecretRef`, dowolnego URL i `outbound`. Argumenty wywołań
walidowane w warstwie serwisowej (allow-list), nie w promptcie. `compliance-guard` stosuje twarde
blokady niezależnie od rekomendacji pozostałych.

---

## 7. Polityka kategorii (bezpiecznik pierwszej klasy)

Studium zauważa, że strona prezentowała też oferty weryfikacji kont, nominee directors, raportów o
osobach — **„publiczne" ≠ „bezpieczne do automatycznego przetwarzania/promocji"**.

- **Allowlista** dozwolonych kategorii/legalnych usług, określona przez właściciela aplikacji.
- **Denylista / manual review** dla: obchodzenia KYC, fałszywej weryfikacji, handlu dostępem do kont,
  danych kradzionych, doxxingu, nielegalnych towarów, malware, oszustw, usług naruszających prywatność.
- Analiza LLM jest **uzupełnieniem reguł deterministycznych, nie ich zamiennikiem**.
- Każda decyzja `allow/review/block` ma **kod reguły, uzasadnienie i ślad audytu**.

---

## 8. Wymagania bezpieczeństwa (defensywne)

Zweryfikowane wobec kodu (`security-reviewer` + własna lektura). Pogłębiony audyt kodowy adaptera
**przerwany przez zabezpieczenia Claude (`[cyber]`)** — do wykonania jako ludzki security review lub
po dołączeniu do Cyber Verification Program.

**Krytyczne**
1. **Twarda allowlista jednego publicznego originu** — zakaz URL-i sterowanych przez agenta/LLM.
   `outbound._check_destination` sprawdza tylko klasy IP (`outbound.py:67-83`), nie host/ścieżkę/metodę.
2. **Odrzucać loopback i sieci prywatne** w adapterze — `_check_destination` ich **nie** blokuje
   (LAN dopuszczony celowo, `outbound.py:68-69,82`); baza/Redis są osiągalne. Dla marketplace: tylko publiczny host.
3. **DNS-rebinding/TOCTOU** (hipoteza do testu) — DNS rozwiązywany przy walidacji, a potem ponownie
   przy połączeniu (`outbound.py:74` vs `93`); przypiąć zweryfikowany IP do połączenia.
4. **Izolacja narzędzi agenta** (patrz §6) — treść = dane, nie instrukcje.
5. **Token API tylko jako `SecretRef.ciphertext`** (Fernet, `crypto.py:38-43`), odczyt wyłącznie w
   warstwie HTTP; nigdy do promptu LLM, `Job.result`/`error`, flash ani logów.

**Wysokie**
6. Zakaz redirectów cross-origin dla adaptera (obecnie `_get` podąża, tylko odcina nagłówki, `outbound.py:90-100`).
7. **Twardy limit rozmiaru odpowiedzi** — brak capa; `resp.json()` na całym body mimo `stream=True`
   (`outbound.py:124,141`) → ryzyko DoS pamięciowego z niezaufanego źródła.
8. Wychodzący rate-limit per-origin + circuit-breaker (mechanizm `app/common/ratelimit.py`, fail-closed).
9. Redakcja: `audit._scrub` filtruje po **nazwie klucza**, nie po treści (`audit.py:10-25`) — adapter
   sam nie może przekazywać treści ofert/PGP/PII do `details`/`result`/`error`/odpowiedzi API.

**Średnie**
10. Zakresowy token `marketplace.read` wg wzorca `ApiToken`/`token_auth_only` (`api_tokens.py:204-226`,
    `security.py:19-24`) — bez współdzielenia cookie operatora. Dla read-only panelu endpoint maszynowy
    nie jest konieczny (trasy `ui`/`api` dziedziczą CSRF + same-origin).
11. Walidacja schematu/MIME odpowiedzi przed normalizacją (allow-list pól), zanim dane trafią do agenta.
12. Jawne, krótkie timeouty wychodzące (`OUTBOUND_TIMEOUT_SEC=10`, `config.py:109`); rozważyć krótszy dla pollingu.

---

## 9. UX panelu (mapowanie na istniejące szablony i tokeny)

Nowa grupa nawigacji **Marketplace → XmrBazaar**: pozycja w `NAV` (`app/common/ui_helpers.py:24-46`,
format `(endpoint, label-key, permission, prefixes)`), ikona w `NAV_ICONS` (`ui_helpers.py:50-65`),
widoczność przez `can("marketplace.read")`. Komponenty i kolory z `app/static/css/tokens.css` +
`app.css` (bez nowego systemu designu).

Ekrany MVP (szablony w `app/templates/marketplace/`; generyczne `crud/list.html`, `crud/form.html`
działają od razu, detail/akcje z własnym `detail_template`):

1. **Overview** — ostatnia synchronizacja, liczba nowych/zmienionych ofert, błędy API, alerty, status połączenia.
2. **Listings** — filtry: kategoria, waluta, cena, lokalizacja, typ, data, status; link źródłowy w zewn. karcie.
3. **Listing detail** — snapshot, historia ceny/statusu, sprzedawca, publiczne recenzje, ryzyko, źródła + poziom pewności.
4. **Watchlists** — zapisane zapytania i alerty progowe.
5. **Agent runs** — zadania, wersja promptu/modelu, źródła, koszty, status, uzasadnienie.
6. **Drafts & Approvals** — szkice i zmiany oczekujące na akceptację (podgląd dokładnego payloadu + hash).
7. **Connection settings** — stan API, zakresy, data rotacji tokena; sekret maskowany (`hint`).

W wersji 1 **bez** UI do zakupów, płatności, multisig, bond/refund i automatycznego messengera.
W UI rozróżniać wizualnie: „dane publiczne ze źródła" / „wniosek agenta" / „niezweryfikowana hipoteza".

---

## 10. Roadmapa z bramami

- **Etap 0 — Discovery + zgoda operatora (bez kodu).** Uzyskać od XmrBazaar: dostępność API/beta,
  OpenAPI/schema, auth flow, scopes, rate limits, webhooki, warunki użycia, retencję, zgodę na
  automatyczne odczyty/cache. **Gate:** brak implementacji adaptera bez kontraktu i zgody.
- **Etap 1 — Read-only adapter.** `marketplace_connections` + `SecretRef`; read-only endpoints,
  paginacja/cursor, walidacja schematu, rate-limit; sync publicznych listingów/sprzedawców; dedup +
  snapshoty; testy na mockach. **Gate:** stabilne odczyty, zgodność kontraktu, brak danych wrażliwych w logach.
- **Etap 2 — Monitoring + analityka.** Watchlists, alerty, zmiany cen/statusów; 3 agenci; raporty z
  explainability i źródłami; dashboard + audyt. **Gate:** review false positive/negative, testy prompt
  injection, zatwierdzona polityka kategorii.
- **Etap 3 — Drafting.** Generator szkiców własnych ofert; walidacja kategorii/opisu/ceny; UI akceptacji
  z podglądem payloadu; eksport do ręcznego wklejenia. **Gate:** człowiek zatwierdza treść i publikację poza aplikacją.
- **Etap 4 — Ograniczony zapis (opcjonalny).** Tylko po oficjalnym API zapisującym i wyraźnej zgodzie:
  zakres `marketplace.publish`, approval z haszowanym payloadem + krótki TTL, limity dzienne, idempotency, audyt; tylko własne listingi.
- **Etap 5 — Zamówienia (osobny projekt).** Tylko oficjalne endpointy, wąska synchronizacja statusu,
  bez płatności; każda zmiana statusu wymaga approval. Bez custody/multisig/bond/sporów.

---

## 11. Checklist implementacyjny (po przejściu Etapu 0)

1. Modele `MarketplaceOffer` (+ `MarketplaceDraft`/pozostałe) w `app/models.py` + `__all__`; **nie** rozszerzać `Product`/`DeliveryLink`.
2. Migracja `migrations/versions/0012_marketplace.py` wg `0011_client_hub.py` (additive, `server_default`).
3. `app/modules/marketplace.py` w STYLU A (`register(ui, api, offers_spec)` + własne POST-y draft/publish/scan-now); import w `app/modules/__init__.py:27-36`.
4. `CrudSpec` z `serialize`/`schema`/`form`/`columns`, `read_perm="marketplace.read"`, `write_perm="marketplace.draft"`.
5. RBAC: `marketplace.read`/`.draft` → operator, `.publish` → admin, w `app/common/auth.py:24-36`.
6. Audyt: automatyczny przez CRUD; jawny `audit.record("marketplace.*", ...)` przed commit dla publish/akcept/scan.
7. `@handler("marketplace.scan", permission="marketplace.read")` w `app/jobs/handlers.py`; `SYSTEM_JOBS`/`Schedule`; outbound tylko przez `outbound.py`.
8. `app/services/marketplace.py` (logika domenowa, wzorzec `app/services/delivery.py`).
9. Nawigacja (`ui_helpers.py:24-46` + `NAV_ICONS`), i18n w `app/i18n/pl.json` **i** `en.json`.
10. Szablony `app/templates/marketplace/`.
11. Kontrole bezpieczeństwa z §8 (zwłaszcza krytyczne 1–5) + ludzki security review adaptera.

---

## 12. Otwarte pytania do operatora XmrBazaar

1. Czy JSON API jest dostępne (beta/production)? 2. OpenAPI/Swagger/dokumentacja endpointów?
3. Auth (token/OAuth/podpis), scopes, rotacja? 4. Endpointy listing/search/profile/reviews/order?
5. Webhooki (new listing/order/status change)? 6. Limity, cache, retencja, warunki automatyzacji i użycia danych?
7. Czy wolno automatycznie tworzyć/edytować własne listingi i pod jakimi ograniczeniami?
8. Sandbox/testnet i konta testowe bez środków?

---

## 13. Werdykt

XmrBazaar może być wartościowym **źródłem danych** i kanałem, a Delivery Hub ma dobrą bazę
infrastrukturalną (Flask factory, CRUD engine, RBAC/MFA, audyt append-only, joby RQ z idempotencją,
Fernet/`SecretRef`, warstwa tokenów `ApiToken`). Największa i najbezpieczniejsza wartość AI jest
najpierw w **researchu, wykrywaniu zmian, analizie kategorii/sprzedawców, alertach i szkicach**.

**Pierwszy milestone:** *XmrBazaar Read-only Intelligence Module* — adapter oficjalnego API,
synchronizacja listingów, katalog kanoniczny, watchlists, alerty i trzej agenci (researcher,
seller-analyst, compliance-guard). **Bez write access.** Nie zaczynać od zakupów, zamówień, PGP,
escrow ani płatności — najpierw oficjalne API i jego kontrakt.
