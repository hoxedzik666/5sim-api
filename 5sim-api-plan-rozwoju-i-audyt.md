# Plan rozwoju 5sim-api — Delivery Hub (wersja 2)

**Data:** 6 grudnia 2026 r.
**Zastępuje:** wersję 1 tego pliku (kopia: `.backup-20261206-plan/5sim-api-plan-rozwoju-i-audyt.md`).
**Podstawa:** kod w `app/` (fundament z wersji 1, już wdrożony), poprzednia wersja panelu w commicie
`ffcbc64` (`app.py`, `templates/sell.html`), `.docs/architecture/`.

---

## 0. Co się zmienia względem wersji 1

| Wersja 1 | Wersja 2 |
|---|---|
| Ogólny „Operations & Integrations Hub" (projekty, zasoby, monitoring, koszty, budżety, runbooki) | **Delivery Hub**: panel do automatycznego wydawania towaru po linku wygenerowanym przez aplikację |
| Generator 5SIM, logowanie Telegram i strona sprzedaży usunięte (ADR-001) | Wracają, jak w poprzedniej wersji, przeniesione do nowej architektury |
| Brak sprzedaży plików | Nowy typ produktu: **klucz PGP + hasło** do odszyfrowania plików sprzedawanej aplikacji |
| Brak akcji przy sprzedaży | Nowy typ: **akcja automatyczna** po odebraniu linku (webhook, wiadomość botem) |

**Zostaje z wersji 1** (działa i ma testy): `create_app()` i blueprinty, Alembic, użytkownicy + role +
TOTP, CSRF, nagłówki bezpieczeństwa, szyfrowanie Fernet (`APP_ENCRYPTION_KEY`), `audit_events`,
kolejka RQ + tabela `jobs`, gunicorn, obraz bez roota, compose dev/prod, CI.

**Wypada z zakresu:** Projects & Resources, Monitoring & Alerts, Usage & Costs, Budgets, Runbooks,
synchronizacja botów. Najpierw znikają z nawigacji, kod i tabele są usuwane w etapie E (decyzja D3).

---

## 1. Produkt

Jeden mechanizm linków, trzy typy produktów. Produkt może mieć dowolną liczbę akcji wykonywanych
po wydaniu (np. wydaj klucz PGP i powiadom serwer licencji).

| Typ produktu | Co dostaje kupujący po wejściu w link | Skąd towar |
|---|---|---|
| `telegram_account` | Numer telefonu, kod logowania przekazany na żywo, hasło 2FA (jeśli jest). Po zalogowaniu kupującego panel wylogowuje swoją sesję i oznacza konto jako sprzedane | Generator 5SIM, ręczne logowanie, import sesji (jak w poprzedniej wersji) |
| `secret_bundle` (np. PGP) | Klucz PGP do pobrania (`.asc`), hasło do klucza, opcjonalnie link do zaszyfrowanych plików i instrukcja | Sprzedawca wgrywa pakiety: **pula** (każdy kupujący dostaje inny pakiet) albo **wspólny** (ten sam pakiet dla wszystkich kupujących danej wersji) |
| `action_only` | Tekst potwierdzenia i ewentualny wynik akcji (np. numer licencji zwrócony przez webhook) | Brak magazynu: towarem jest wykonanie akcji |

**Akcje** (`product_actions`), uruchamiane w workerze po wydaniu:

- `webhook`: `POST` JSON (produkt, id dostawy, notatka linku, czas) na adres sprzedawcy, podpisany
  HMAC-SHA256. Odpowiedź może zwrócić tekst do pokazania kupującemu (np. klucz licencji).
- `telegram_message`: wiadomość od własnego bota sprzedawcy (Bot API) na wskazany czat, np.
  „Sprzedano: produkt X, link Y".
- Kolejne typy dochodzą jako handler w `app/jobs/handlers.py`, bez zmian w modelu.

---

## 2. Przepływ linku

```
Sprzedawca (panel)                         Panel                               Kupujący
  │ Utwórz link: produkt, ważność,           │                                    │
  │ limit wyświetleń, notatka ─────────────► │ rezerwuje sztukę z magazynu        │
  │ ◄──────── https://host/d/<token> ────────│ (FOR UPDATE SKIP LOCKED)           │
  │ wysyła link kupującemu ─────────────────────────────────────────────────────► │
  │                                          │ ◄── GET /d/<token>                 │
  │                                          │     strona: nazwa produktu,        │
  │                                          │     przycisk „Odbierz" (nic        │
  │                                          │     tajnego, nic nie jest wydane)  │
  │                                          │ ◄── POST /d/<token>/claim          │
  │                                          │     status claimed (atomowo)       │
  │                                          │     wydanie wg typu produktu ────► │ dane / kod / wynik
  │                                          │     akcje → kolejka RQ             │
  │ widzi status: claimed → delivered        │     audyt każdego kroku            │
```

Statusy linku: `active → claimed → delivered`, a także `failed`, `expired`, `revoked`.

**Dlaczego wydanie dopiero po POST:** Telegram, Discord, WhatsApp i e-mail pobierają podgląd linku
zwykłym GET. W poprzedniej wersji samo otwarcie strony startowało proces. Tu GET niczego nie zużywa.

**Ponowne wejście:** w oknie ważności kupujący może jeszcze `max_views` razy zobaczyć wydane dane
(np. jeśli zamknął kartę). Potem strona pokazuje tylko „odebrano <data>".

### Wydanie konta Telegram (port `_sell_push_code_flow` z `ffcbc64`)

1. Claim tworzy job `tg_handoff` w osobnej kolejce `telegram` (timeout 15 min, osobny worker, żeby
   długie oczekiwanie nie blokowało innych zadań).
2. Job łączy się zapisaną sesją (odszyfrowaną w pamięci) i nasłuchuje wiadomości od `777000`.
3. Strona kupującego pokazuje numer i hasło 2FA, odpytuje `GET /d/<token>/status` co 2 s.
4. Kupujący wpisuje numer w aplikacji Telegram; kod z `777000` pojawia się na stronie.
5. Job sprawdza `GetAuthorizations` co 6 s; po nowym logowaniu usuwa dialog `777000`, wylogowuje
   sesję panelu, kasuje zaszyfrowaną sesję, ustawia sztukę `delivered`, link `delivered`.
6. Timeout bez logowania: link wraca do stanu „można spróbować ponownie" (limit prób, domyślnie 3),
   sztuka zostaje zarezerwowana dla tego linku.

Polling zamiast SSE: tak zdecydowano w wersji 1 (`SYSTEM_DESIGN.md` §6 i §9), bo SSE blokuje
workery gunicorna.

### Wydanie pakietu PGP

Strona pokazuje hasło (ukryte, przycisk „pokaż/kopiuj"), przycisk „Pobierz klucz (.asc)", link do
plików i instrukcję odszyfrowania z opisu produktu (np. `gpg --import klucz.asc` i
`gpg --decrypt plik.gpg`). Pobranie klucza wymaga sesji claim (podpisane cookie ograniczone do
`/d/<token>`), nie samego tokenu.

---

## 3. Bezpieczeństwo linków

Wnioski z audytu wersji 1 zostają, zmienia się tylko to, że sprzedaż jest w zakresie.

| Ryzyko z poprzedniej wersji | Rozwiązanie w wersji 2 |
|---|---|
| Wspólny `SELL_SECRET_KEY` w query string (`/sell?code=..&sk=..`): jeden wyciek otwiera każde konto | Osobny token na link: 32 bajty z `secrets.token_urlsafe`, w ścieżce `/d/<token>`, w bazie tylko SHA-256. `SELL_SECRET_KEY` nie wraca |
| Sesje Telegram jawnie w bazie i w `sessions/*.json` | Sesje, hasła 2FA, klucze PGP i hasła tylko w `stock_items.payload_enc` (Fernet). Bez plików w `sessions/` |
| `/api/accounts` zwracał pola 2FA i `buyer_api_*` | Listy i API panelu zwracają tylko metadane. Sprzedawca może podejrzeć sekret pojedynczej sztuki (admin, z wpisem w audycie) |
| Publiczny SSE: `job_id` jako jedyne zabezpieczenie | Status pod `/d/<token>/status`, wymaga cookie claim tego linku |
| Brak limitu prób na stronie sprzedaży | Rate limit per IP i per token (Redis, fail-closed), ważność, `max_views`, odwołanie linku |

Dodatkowo:

- Strony `/d/*`: `Cache-Control: no-store`, `Referrer-Policy: no-referrer`, `X-Robots-Tag: noindex`,
  CSP bez inline script, brak sesji panelu i linków do panelu.
- **Ekspozycja:** kupujący musi mieć dostęp do `/d/*` z internetu, a panel nie powinien być
  publiczny. Reverse proxy wystawia publicznie tylko `/d/` i `/static/`, resztę za VPN lub
  allowlistą IP. Sam CSRF tego nie zastąpi.
- Webhooki: adres sprawdzany przez istniejący `_check_destination` (`app/services/outbound.py:65`),
  nagłówki `X-Hub-Signature: sha256=...` i `X-Hub-Timestamp`, idempotency key = id dostawy, retry
  z backoffem z `app/jobs/core.py`. Sekret HMAC i token bota w `secret_refs`.
- Retencja: po wydaniu sekret zostaje zaszyfrowany przez N dni (reklamacje, domyślnie 14), potem
  job porządkowy go kasuje; metadane i audyt zostają.
- Audyt: utworzenie, otwarcie, claim, wydanie, pokazanie kodu, akcja OK/błąd, odwołanie, podgląd
  sekretu przez sprzedawcę.

---

## 4. Model danych

Nowe tabele (migracja `0003`, procedura z skilla `safe-schema-change`):

| Tabela | Kolumny | Uwagi |
|---|---|---|
| `products` | name, kind (`telegram_account`/`secret_bundle`/`action_only`), bundle_mode (`pool`/`shared`), buyer_title, buyer_instructions, default_ttl_h, default_max_views, is_active | |
| `stock_items` | product_id, label (np. `+48•••12`, `v1.2 #3`), status (`available`/`reserved`/`delivered`/`disabled`/`failed`), payload_enc, meta jsonb (kraj, źródło, koszt 5SIM), reserved_link_id, delivered_at, purge_after | `payload_enc` = Fernet(JSON); index (product_id, status) |
| `delivery_links` | product_id, stock_item_id (null dla `shared`/`action_only`), token_hash (unique), note, status, expires_at, max_views, views, attempts, claimed_at, delivered_at, result_enc, created_by | `result_enc` = tekst z akcji pokazywany kupującemu |
| `product_actions` | product_id, kind (`webhook`/`telegram_message`), integration_id, config jsonb, position, enabled | |

Reużyte: `integrations` (adres webhooka lub bot Telegram + `secret_ref`, test połączenia już
działa), `secret_refs`, `jobs`, `audit_events`, `users`.

Dane historyczne: migracja `0002` zostawiła stare konta jako `resources kind='telegram_account'`
bez sesji, a `sessions/` jest pusty. **Tych kont nie da się sprzedać.** Migracja `0003` przenosi
je do `stock_items` jako `disabled`. Odzyskanie sesji jest możliwe tylko z
`backups/pre_hub_20261206_085803.sql` i tylko jeśli są jeszcze ważne po stronie Telegrama
(decyzja D6; plik czytany skryptem, bez wypisywania zawartości).

---

## 5. Ekrany

**Panel (za logowaniem, role z wersji 1):**

- **Dashboard:** magazyn per produkt (dostępne/zarezerwowane/wydane), ostatnie linki, wydania w
  toku, błędy akcji, saldo 5SIM.
- **Produkty:** CRUD, typ, instrukcja dla kupującego, domyślna ważność, lista akcji.
- **Magazyn:** sztuki bez sekretów, filtr po produkcie i statusie, wyłącz/usuń, podgląd sekretu
  (admin). Dodawanie: Telegram (generator, ręczne logowanie, import sesji), pakiet PGP (wgraj `.asc`
  albo wklej, hasło, URL plików; import wielu pakietów z jednego pliku).
- **Generator** (z poprzedniej wersji): kraje, ceny, saldo, „Kup" → job; pytanie o hasło 2FA przez
  `POST /api/v1/jobs/<id>/input` (odpowiedź w Redis z TTL) zamiast `api_input` + SSE.
- **Linki:** utwórz (produkt, ważność, limit wyświetleń, notatka), kopiuj, odwołaj, przedłuż,
  status i historia.
- **Endpointy akcji** (obecne Integrations, zawężone): webhook (URL + sekret HMAC), bot Telegram,
  test połączenia.
- Zostają: Zadania, Aktywność (audit), Użytkownicy.

**Publiczne:** `/d/<token>` (strona startowa), `POST /d/<token>/claim`, `/d/<token>` po claim
(wynik), `GET /d/<token>/status` (JSON dla Telegrama), `GET /d/<token>/key.asc`. PL/EN jak w panelu
(`app/i18n/`).

---

## 6. Co zostaje, co wraca, co wypada

| Obszar | Decyzja |
|---|---|
| `app/__init__.py`, `config.py`, `extensions.py`, `common/*`, `jobs/core.py`, worker, `health.py`, `admin.py`, `auth_routes.py` | Zostają bez zmian |
| `integrations.py` | Zostaje, zawężony do `generic_rest` (webhook) i `telegram_bot` |
| `operations.py` (jobs, schedules) | Jobs zostają; scheduler zostaje do zadań porządkowych (wygaszanie linków, czyszczenie sekretów); UI harmonogramów do decyzji D3 |
| `catalog.py` (projects, resources), `finance.py` (usage, budgets), monitory, alerty, runbooki | Z nawigacji w etapie B, kod i tabele usunięte w etapie E |
| Generator, ręczne logowanie, import sesji, czyszczenie czatów, wydanie konta (`ffcbc64:app.py`) | Wracają jako `app/services/telegram.py`, `app/services/fivesim.py` i handlery jobów |
| Zależności | Wracają `telethon`, `fivesim` (wersje z `ffcbc64:requirements.txt`, sprawdzone `pip-audit`) |
| Konfiguracja | Wracają `API_KEY` (5SIM), `TELETHON_API_ID`, `TELETHON_API_HASH` w `.env.example`. `SELL_SECRET_KEY` nie wraca. Nowe: `PUBLIC_BASE_URL` (adres w linkach) |
| ADR-001 | Zastąpiony przez ADR-009 „Delivery Hub". Aktualizacja `SYSTEM_DESIGN.md`, `.docs/instructions.md`, `CLAUDE.md`, `AGENTS.md`, opisów agentów |

---

## 7. Roadmapa

### Etap A — Dokumentacja i decyzje (krótki)

ADR-009, aktualizacja `SYSTEM_DESIGN.md` i opisu produktu w `CLAUDE.md`/`AGENTS.md`, zatwierdzenie
decyzji D1–D6.
**Gotowe gdy:** dokumenty opisują Delivery Hub, a nie Operations Hub.

### Etap B — Produkty, magazyn i linki na pakietach PGP

Najprostsza ścieżka end-to-end, bez Telegrama.

- Migracja `0003` (`products`, `stock_items`, `delivery_links`, `product_actions`).
- Serwis `app/services/delivery.py`: tworzenie linku z rezerwacją, claim (atomowy), wydanie,
  odwołanie, wygaszanie.
- Ekrany: Produkty, Magazyn (pakiety PGP), Linki; strona publiczna `/d/<token>`.
- Nawigacja bez modułów z wersji 1, które wypadają.

**Testy:** token przechowywany tylko jako hash; GET nie zużywa linku; dwa równoległe claimy dają
jedno wydanie; wygasły i odwołany link nie wydaje; `max_views`; pula się wyczerpuje (link nie
powstaje, gdy brak towaru); tryb `shared`; nagłówki `no-store`/`no-referrer`; sekret nie pojawia
się w listach, API, logach ani audycie; rate limit.
**Gotowe gdy:** sprzedawca dodaje pakiet PGP, tworzy link, kupujący pobiera klucz i hasło, a
drugi kupujący z tym samym linkiem po limicie dostaje tylko „odebrano".

### Etap C — Akcje automatyczne

- `product_actions`, handlery `webhook` i `telegram_message`, wynik akcji pokazywany kupującemu.
- Typ `action_only`.

**Testy (mock `requests`):** podpis HMAC weryfikowalny po stronie odbiorcy, retry po 5xx bez
podwójnego wydania, blokada adresów link-local, błąd akcji nie cofa wydania, ale jest widoczny na
dashboardzie i w audycie.
**Gotowe gdy:** sprzedaż pakietu wywołuje webhook i wiadomość bota, a ich wynik widać w panelu.

### Etap D — Konta Telegram

- Port z `ffcbc64:app.py`: `_run_job_thread` (generator), `_run_manual_login_thread`,
  `_run_import_session_thread`, `_run_delete_chats_thread`, `_sell_push_code_flow`,
  `_cleanup_sold_account` → handlery w kolejce `telegram`, sesje szyfrowane w `stock_items`.
- Wejście 2FA przez `jobs/<id>/input`; zwrot zamówienia 5SIM przy błędzie (jak dotąd).
- Strona kupującego z pollingiem statusu; osobny serwis `worker-telegram` w compose.

**Testy:** Telethon i 5SIM zastąpione atrapami (kod z `777000` → `code_shown`, nowa autoryzacja →
`delivered`, timeout → ponowna próba, limit prób), sesja nigdy niezapisana jawnie.
Na końcu test ręczny właściciela na jednym prawdziwym koncie.
**Gotowe gdy:** konto kupione generatorem trafia do magazynu, a kupujący z linku loguje się i konto
zmienia status na sprzedane.

### Etap E — Sprzątanie

Kopia bazy (`scripts/backup.sh`), migracja usuwająca nieużywane tabele z wersji 1, usunięcie
modułów, szablonów, kluczy i18n i testów. Aktualizacja `.docs/instructions.md`.
**Gotowe gdy:** `ruff`, `mypy`, `pytest` przechodzą, a w kodzie nie ma martwych modułów.

### Etap F (opcjonalny) — Automatyczne tworzenie linków

`POST /api/v1/links` z tokenem API (np. sklep lub bot po płatności tworzy link i wysyła go
kupującemu). Tokeny API per integracja, z zakresem „tylko tworzenie linków".
**Status: wykonany 2026-12-07** jako `POST /api/v1/external/links` (opis w
`.docs/stage-E-F-execution-plan.md` §2.5).

---

## 8. Ryzyka

- **Blokady kont Telegram:** Telegram blokuje część kont z numerów wirtualnych i kont przekazanych
  dalej, bo jego regulamin tego nie dopuszcza. Panel tego nie wyeliminuje; potrzebna jest zasada
  reklamacji (np. wymiana w ciągu 24 h, w czym pomoże retencja sekretów).
- **`APP_ENCRYPTION_KEY`:** jego utrata oznacza utratę całego magazynu. Kopia klucza poza serwerem,
  osobno od kopii bazy.
- **Tryb `shared` dla PGP:** jeden wyciek ujawnia klucz wszystkim. Zalecany klucz per wersja
  aplikacji albo pula.
- **Długie joby Telegram:** 15 min na wydanie; osobna kolejka i worker, limit równoległych wydań.
- **Publiczny `/d/*`:** jedyny publiczny element; wymaga reverse proxy z TLS i rate limitem także
  na poziomie proxy.
- **Stare konta:** bez sesji (patrz §4); bez decyzji D6 nie wracają do sprzedaży.

---

## 9. Decyzje do zatwierdzenia

| # | Pytanie | Rekomendacja |
|---|---|---|
| D1 | Czy generator 5SIM, ręczne logowanie i import sesji wracają w całości? | Tak, jak w poprzedniej wersji, jako źródła magazynu |
| D2 | PGP: panel tylko wydaje wgrane klucze, czy też generuje parę kluczy i szyfruje pliki per kupujący? | Najpierw wydawanie wgranych kluczy. Generowanie później (wymaga `gpg` w obrazie i biblioteki do sprawdzenia) |
| D3 | Moduły z wersji 1, które wypadają: usunąć czy zostawić ukryte? | Ukryć w etapie B, usunąć w etapie E |
| D4 | Linki tylko ręcznie w panelu czy też przez API ze sklepu/bota? | Ręcznie w etapach B–D, API w etapie F |
| D5 | Domyślna ważność i limity | PGP: 72 h, 3 wyświetlenia. Telegram: 72 h, 3 próby logowania |
| D6 | Czy próbować odzyskać stare konta z `backups/pre_hub_20261206_085803.sql`? | Tak, jeśli były w sprzedaży; skrypt sprawdzi ważność sesji bez wypisywania danych |

---

## 10. Podział prac

Zgodnie z `CLAUDE.md`: `backend-engineer` (`app/` poza szablonami, migracje, testy),
`frontend-engineer` (`app/templates`, `app/static`, `app/i18n`). Kolejność w każdym etapie:
backend z testami → zatwierdzenie tras → UI. `security-reviewer` przed zakończeniem etapów B i D,
`code-reviewer` na końcu każdego etapu. Dwa agenty nie edytują tego samego pliku.
Każdy etap kończy się skillem `verify-before-reporting`.
