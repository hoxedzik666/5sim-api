# Plan rozwoju aplikacji 5sim-api / Transaction Panel

**Data analizy:** 6 grudnia 2026 r.  
**Podstawa:** ponowny przegląd archiwum `5sim-api.tar.gz`; pliki źródłowe, dokumentacja projektu, konfiguracja Docker, szablony Jinja i skrypty instalacyjne.  
**Zakres:** plan docelowego produktu, wygaszenie generatora, rozbudowa panelu, modernizacja architektury i audyt bezpieczeństwa.

---

## 1. Kierunek produktu

### Docelowa wizja

Przekształcić obecną aplikację z wąskiego panelu transakcyjnego powiązanego z 5SIM i sesjami Telegram w **prywatny Operations & Integrations Hub** — panel do zarządzania własnymi usługami, integracjami API, zasobami, zadaniami automatycznymi, monitoringiem i kosztami.

Generator numerów/kont ma być **trwale wyłączony w wersji docelowej**. Nie wystarczy ukryć zakładki w interfejsie. Należy wyłączyć i usunąć backendowe endpointy, zadania w tle, integrację 5SIM, logikę rejestracji oraz zależności, które istnieją wyłącznie dla tego procesu.

Telegram nie powinien być jedyną funkcją ani podstawą całego modelu danych. Może pozostać jednym z modułów integracyjnych, ale w docelowym, bezpiecznym zakresie: zarządzanie własnymi botami i ich oficjalnymi integracjami. Panel nie powinien obsługiwać pozyskiwania kont, przechwytywania kodów logowania, importowania/eksportowania prywatnych sesji ani przekazywania aktywnych sesji innym osobom.

### Proponowane moduły produktu

| Moduł | Cel | Priorytet |
|---|---|---:|
| **Overview / Dashboard** | Stan usług, integracji, zadań, alertów, kosztów i ostatnich zdarzeń | P0 |
| **Integrations** | Rejestr podłączonych usług i API, test połączenia, status, limity, rotacja kluczy | P0 |
| **Projects & Resources** | Rejestr własnych projektów, usług, botów, środowisk i zasobów; właściciel, tagi, status, notatki | P0 |
| **Activity & Audit** | Historia działań użytkowników i automatyzacji, filtrowanie, eksport i ślad zmian | P0 |
| **Jobs & Automations** | Zadania asynchroniczne, harmonogramy, retry, historia wykonań, anulowanie | P1 |
| **Monitoring & Alerts** | Health-checki, dostępność API i usług, błędy, alerty e-mail/Telegram Bot | P1 |
| **Usage & Costs** | Zużycie API, koszty, budżety, limity i raporty per projekt/integracja | P1 |
| **Telegram Bots** | Status własnych botów, webhooki, podstawowe metryki i konfiguracja Bot API | P2 |
| **Users & Access** | Użytkownicy panelu, role, uprawnienia, MFA i aktywne sesje panelu | P1 |
| **Settings & Backups** | Konfiguracja, retencja danych, kopie zapasowe, eksport i odtwarzanie | P1 |
| **Notes & Runbooks** | Dokumentacja usług, instrukcje reagowania na awarie, linki i notatki operacyjne | P2 |

P0 oznacza zakres konieczny do uruchomienia pierwszej sensownej wersji nowego panelu. P1 i P2 należy wdrażać po ustabilizowaniu podstaw.

---

## 2. Stan obecny — ustalenia z archiwum

### Fakty o obecnej aplikacji

- Backend: jedna aplikacja Flask w `app.py` (około 1 800 linii), konfiguracja w `config.py`.
- Frontend: Jinja/HTML w `templates/`, tłumaczenia PL/EN w `static/i18n.js`.
- Dane: PostgreSQL 16; obecny schemat aplikacyjny koncentruje się na jednej tabeli `tgacc`.
- Redis 7: obecnie wykorzystywany m.in. do blokady prób logowania.
- Operacje asynchroniczne: własne wątki, obiekty `Job` w pamięci procesu, kolejki `queue.Queue` i SSE.
- Integracje: 5SIM (`fivesim`) i Telethon.
- Docker Compose: `web`, `redis`, `db`.
- UI zawiera strony logowania, dashboard generatora, bazę kont, stronę transferu i stronę błędu transferu.
- Repozytorium zawiera już kilka rozbudowanych skilli projektowych w `.agents/skills/`, w tym `ui-ux-pro-max`, `design-system`, `web-design-guidelines`, `ui-styling` i `brand`.
- W archiwum znajdują się testy narzędzi/skilli w ich własnych katalogach, ale nie znalazłem osobnego zestawu testów dla logiki aplikacji Flask, jej tras, autoryzacji i warstwy danych.
- `skills-lock.json` zawiera wpis dla `web-design-guidelines`; nie jest to pełny lockfile wszystkich katalogów skilli obecnych w archiwum.

### Główne ograniczenia konstrukcyjne

1. `app.py` łączy routing, autoryzację, SQL, integracje zewnętrzne, logikę domenową i zadania w tle.
2. Inicjalizacja/modyfikacja schematu odbywa się w `init_db()` poprzez `CREATE TABLE` i `ALTER TABLE` podczas startu aplikacji, zamiast przez wersjonowane migracje.
3. Zadania i ich postęp znajdują się w pamięci procesu. Po restarcie są tracone, a wiele workerów aplikacji nie współdzieli tego stanu.
4. Model użytkowników i ról nie występuje w obecnej wersji; panel używa wspólnego hasła.
5. Dane kont, metadane 2FA, dane API i sekrety sesji są silnie powiązane z tabelą `tgacc`.
6. Dokumentacja `.docs/instructions.md` dokładnie opisuje generator 5SIM i proces transferu kont — po zmianie produktu musi zostać przepisana, a nie tylko uzupełniona.
7. Dockerfile uruchamia `python app.py`; nie ma produkcyjnego serwera WSGI w konfiguracji obrazu.
8. Nie znaleziono `.dockerignore`; `docker-compose.yml` montuje cały katalog projektu jako `/app` i publikuje porty aplikacji, Redis i PostgreSQL.

### Rekomendacja technologiczna

Nie robić teraz migracji na React, Next.js ani Django. Najszybszą i najmniej ryzykowną drogą jest **modularny monolit Flask + Jinja**, z wydzielonymi modułami domenowymi, wersjonowanym API, testami, osobnym workerem i czytelną warstwą usług. Nowy frontend SPA można rozważyć dopiero wtedy, kiedy zakres i kontrakty API będą ustabilizowane.

---

## 3. Audyt bezpieczeństwa i ryzyka

Poniższe punkty wynikają z widocznego kodu i struktury archiwum. Nie odczytywałem zawartości `.env`, dumpa bazy ani plików sesji. Nie potwierdzam, czy znajdujące się w nich dane są nadal aktywne.

### Krytyczne — P0, przed dalszym rozwojem

| Ustalenie | Dowód w projekcie | Zalecenie |
|---|---|---|
| Archiwum zawiera `.env`, dump SQL i ścieżki katalogu `sessions/` | Lista plików archiwum | Traktować paczkę jako potencjalne ujawnienie sekretów. Ocenić, które dane były aktywne; obrócić narażone klucze/hasła i unieważnić odpowiednie sesje. Nie kopiować tych artefaktów do repozytorium, issue ani logów. |
| Publiczny transfer zawiera ścieżki do kodów logowania i aktywnych sesji | `app.py`: `/sell`, `/api/sell/push-code`, `/api/sell/get-session`; `templates/sell.html` | Wyłączyć i usunąć ten mechanizm. Nie przenosić go do nowej architektury. |
| Strona transferu renderuje dane 2FA i pokazuje kod odebrany z Telegrama | `templates/sell.html`, m.in. pola `two_fa_code`, `two_fa_email` i event `code_received` | Usunąć prezentację/obsługę tych danych. Nie przechowywać haseł 2FA ani kodów logowania w panelu. |
| Klucz dostępu do strony transferu jest przesyłany w query string | `app.py`: `/sell?code=...&sk=...`, `accounts_page()` przekazuje `SELL_SECRET_KEY` | Usunąć cały publiczny flow. Sekrety w URL mogą trafić do historii przeglądarki, logów proxy i nagłówków referer. |
| Endpoint listy kont zwraca pola wrażliwe | `app.py`: `api_accounts()` pobiera i zwraca `two_fa_code`, `two_fa_email`, `buyer_api_id`, `buyer_api_hash` | Nowy API ma zwracać wyłącznie jawnie dozwolone metadane. Sekrety nigdy nie mogą być zwracane w listach/serializatorach. |

### Wysokie — P1

| Ustalenie | Dowód w projekcie | Zalecenie |
|---|---|---|
| Część publicznego API SSE nie wymaga sesji panelu | `app.py`: `/api/sell/stream/<job_id>` | Usunąć wraz z modułem transferu. Wszystkie pozostałe strumienie zdarzeń wiązać z uwierzytelnionym użytkownikiem i konkretnym zadaniem. |
| API przyjmuje operacje zmieniające stan przy użyciu sesji cookie, bez widocznej ochrony CSRF | Trasy POST/DELETE m.in. `api_input`, `api_account_delete`, `api_set_status`; brak konfiguracji CSRF w sprawdzonych plikach | Wdrożyć CSRF dla formularzy i żądań mutujących, kontrolę Origin/Referer jako warstwę dodatkową oraz testy regresji. |
| Logowanie działa na wspólnym haśle panelu | `app.py`: `login()`, `require_auth()` | Wprowadzić konta użytkowników, hashowanie haseł, role i MFA. Usunąć współdzielone hasło jako jedyny mechanizm dostępu. |
| Rate limiting logowania jest fail-open przy niedostępności Redis | `app.py`: `_is_rate_limited()` zwraca `False` po wyjątku | Dla operacji bezpieczeństwa przejść na bezpieczne zachowanie przy awarii rate limitera i zapewnić dodatkowy limit na reverse proxy. |
| Sekrety sesji Telegram są przechowywane w bazie i plikach JSON | `app.py`: `session_string`, `_save_session()`, `_load_session_string()` | Wycofać przechowywanie StringSession. Dla dozwolonych integracji stosować oficjalne mechanizmy OAuth/API i szyfrowany magazyn sekretów. |
| Brak wykazanej ochrony cookie HTTPS i pełnej polityki nagłówków | `app.py`: ustawienia Flask i `_set_security_headers()` | Ustawić `Secure`, `HttpOnly`, `SameSite`, HSTS w środowisku TLS, CSP, `Permissions-Policy` i przemyślany `Referrer-Policy`. |

### Średnie — P2

| Ustalenie | Dowód w projekcie | Zalecenie |
|---|---|---|
| Docker publikuje PostgreSQL i Redis na portach hosta | `docker-compose.yml`: `5432:5432`, `6379:6379` | W nowym deploymencie nie publikować ich na interfejsie publicznym; zostawić wyłącznie w prywatnej sieci kontenerów lub bind na localhost do lokalnego developmentu. |
| Obraz nie deklaruje użytkownika nieuprzywilejowanego | `Dockerfile` | Dodać użytkownika aplikacyjnego, prawa do katalogów i uruchomienie bez roota. |
| Brak `.dockerignore` i montowany jest cały projekt | Brak pliku `.dockerignore`; wolumen `.:/app:cached` | Dodać `.dockerignore`; rozdzielić development i production compose. Nie kopiować `.env`, `sessions/`, dumpów, `.venv`, `.git`, cache i backupów do obrazu. |
| Flask startuje przez wbudowany serwer | `Dockerfile` i `app.py` | Użyć Gunicorn lub innego produkcyjnego serwera WSGI; wyłączyć debug. |
| Diagnostyka może ujawniać szczegóły wyjątków infrastruktury | `_postgres_status()`, `_redis_status()`, wybrane endpointy przekazują `str(exc)` | Publiczny health-check zwracać jako minimalny status. Szczegóły tylko w chronionych logach operacyjnych. |
| Zadania asynchroniczne są nietrwałe i ograniczone do procesu | `Job`, `_jobs`, `threading.Thread`, `queue.Queue` | Przenieść zadania do osobnego workera i zapisywać ich stan w PostgreSQL/Redis. |
| Brak wersjonowanych migracji i osobnych testów aplikacyjnych | `init_db()`; brak `tests/` dla tras i usług aplikacji | Dodać Alembic/Flask-Migrate, Pytest, testy API, integracyjne i security. |

### Priorytetowa checklista audytu

- [ ] Sprawdzić, czy klucze API, hasła i tokeny z dołączonego `.env` były kiedykolwiek aktywne; obrócić je, jeśli istnieje ryzyko ujawnienia.
- [ ] Sprawdzić dostęp do archiwum i kopii zapasowych; ograniczyć retencję i dostęp.
- [ ] Unieważnić sesje/poświadczenia, których poufność mogła zostać naruszona — wyłącznie w ramach kont i usług, do których właściciel ma uprawnienia.
- [ ] Usunąć publiczne endpointy transferu i wyłączyć obsługę kodów 2FA/OTP.
- [ ] Zablokować dostęp sieciowy do Redis i PostgreSQL spoza prywatnej sieci.
- [ ] Dodać `.dockerignore` oraz oddzielne pliki compose dla development i production.
- [ ] Wprowadzić konta, role, MFA, CSRF, bezpieczne cookie i audyt działań.
- [ ] Uruchomić skan sekretów i podatności na kopii roboczej repozytorium.
- [ ] Zweryfikować kopie zapasowe i odtwarzanie na środowisku testowym.

---

## 4. Docelowy zakres Telegram

Telegram ma być integracją, a nie osią całej aplikacji.

### Zakres, który można zachować

- rejestr własnych botów i ich środowisk;
- konfiguracja tokenu bota przechowywana w szyfrowanym magazynie sekretów;
- test połączenia z oficjalnym Telegram Bot API;
- status webhooka/pollingu i data ostatniego zdarzenia;
- metryki, błędy API, limity i powiadomienia;
- dokumentacja, właściciel i tagi danego bota.

### Zakres do wygaszenia

- automatyczne kupowanie numerów i rejestracja kont;
- przechwytywanie kodów SMS, kodów logowania i haseł 2FA;
- ręczne logowanie kont przez panel;
- import/eksport plików StringSession;
- publiczne linki transferowe i udostępnianie sesji;
- mechanizmy czyszczenia historii/dialogów jako część procesu transferu;
- przechowywanie danych `buyer_api_*`, `two_fa_*`, `session_string` i plików sesji.

Jeżeli potrzebny jest wykaz własnych kont lub zasobów Telegram, może pozostać wyłącznie rejestr metadanych — nazwa/identyfikator, właściciel, typ, status, środowisko, notatki i link do oficjalnej konfiguracji. Nie przechowuje on sekretów logowania ani nie umożliwia przejęcia konta.

---

## 5. Docelowa architektura

### Kierunek: modularny monolit

Zachować Flask, Jinja i PostgreSQL. Rozdzielić odpowiedzialności zanim powstanie dużo nowych funkcji.

Proponowany układ:

```text
app/
  __init__.py             # create_app(), rejestracja blueprintów
  config.py               # walidowana konfiguracja środowiska
  extensions.py           # db, redis, limiter, csrf, login manager
  common/
    auth/                  # logowanie, MFA, role i uprawnienia
    security/              # CSRF, headers, redakcja sekretów
    errors/                # obsługa wyjątków i wspólne odpowiedzi API
    audit/                 # niezmienny dziennik zdarzeń
  modules/
    dashboard/
    integrations/          # API providers i encrypted secret references
    resources/             # projekty, usługi, boty, zasoby
    jobs/                  # kolejka, status, retry i historia
    monitoring/             # health-checki i alerty
    usage/                  # limity, koszty i raporty
    telegram_bots/          # wyłącznie oficjalne bot API
    admin/                  # użytkownicy, role, ustawienia
  services/                 # logika biznesowa niezwiązana z HTTP
  repositories/             # dostęp do danych
  templates/
  static/
  workers/                  # zadania wykonywane poza procesem HTTP
migrations/                 # Alembic/Flask-Migrate
 tests/
  unit/
  integration/
  api/
  security/
```

### Przetwarzanie zadań

Obecny własny `Job` i wątki należy zastąpić kolejką z osobnym workerem. Ponieważ Redis już występuje w projekcie, na początek wystarczy proste rozwiązanie oparte na RQ albo Celery — wybrać jedno po krótkim spike'u. Stan zadania, właściciel, czas, wynik i status błędu powinny być trwale zapisane. SSE może pozostać jako kanał prezentacji postępu, ale nie może być magazynem ani mechanizmem autoryzacji.

### Warstwa danych

Przejść z jednej tabeli domenowej do jawnego modelu:

- `users`, `roles`, `user_role` — użytkownicy i uprawnienia;
- `integrations` — definicje połączeń z usługami;
- `secret_refs` — identyfikatory sekretów i metadane, bez plaintextu;
- `projects` — projekty i środowiska;
- `resources` — rejestr usług, botów i zasobów;
- `jobs` — zadania, status, właściciel, retry i znaczniki czasu;
- `audit_events` — append-only historia działań;
- `notifications` — alerty i ich status;
- `usage_records` — wykorzystanie API i koszty;
- `app_settings` — ustawienia niebędące sekretami.

Wszystkie zmiany schematu przez migracje. Każda tabela powinna mieć jasne klucze obce, indeksy, `created_at`, a tam gdzie potrzebne także `updated_at` i `created_by`.

---

## 6. Roadmapa wdrożenia

### Etap 0 — Bezpieczeństwo i zatrzymanie ryzyk

**Cel:** zabezpieczyć dane i zatrzymać procesy, których nie będzie w docelowym produkcie.

Zakres:
1. Zamrozić rozwój funkcji generatora i transferu.
2. Wykonać chronioną kopię danych potrzebnych do migracji, bez przenoszenia sekretów do zwykłych backupów.
3. Ocenić ekspozycję `.env`, dumpa SQL i `sessions/`; obrócić potencjalnie ujawnione poświadczenia.
4. Wyłączyć publiczne ścieżki transferu i pobierania sesji.
5. Zablokować dostęp z sieci do portów PostgreSQL/Redis.
6. Dodać `.dockerignore`; naprawić `.gitignore` (w archiwum znajduje się samotny wpis `!`, który należy zweryfikować i usunąć, jeśli jest przypadkowy).
7. Udokumentować retencję danych i właściciela każdej kategorii danych.

**Kryteria zakończenia:** brak publicznych endpointów transferu, brak sekretów w API listującym, brak sekretów w obrazach Docker i logach; potwierdzona rotacja/rewizja narażonych kluczy; przegląd portów i dostępu do danych.

### Etap 1 — Decommission generatora

**Cel:** usunąć generator na poziomie UI, API i infrastruktury.

Zakres:
- usunąć dashboard generatora i nawigację `Generator`;
- usunąć `/api/run`, `/api/prices`, `/api/available-countries`, `/api/balance` i `/products`, jeśli są używane wyłącznie przez 5SIM;
- usunąć `_flow`, `_run_job_thread`, polling 5SIM i logikę rejestracji;
- usunąć importy i zależności `fivesim`, konfigurację 5SIM oraz klucze, które nie będą już potrzebne;
- usunąć strony i endpointy transferu (`/sell`, `/api/sell/*`) oraz logikę pobierania/udostępniania sesji;
- wycofać ręczne logowanie/import sesji, jeżeli nie mają legalnego i bezpiecznego zastosowania w docelowym panelu;
- przygotować migrację/retencję starych rekordów i usunięcie sekretów po zatwierdzeniu zakresu danych do zachowania;
- przepisać `.docs/instructions.md`, `CLAUDE.md` i `CODEX_MASTER_PROMPT.md`.

W okresie przejściowym stary endpoint może zwracać `410 Gone`, aby stare klienty nie uruchamiały procesu. W wersji docelowej kod i routing generatora mają zostać usunięte, a nie pozostawione jako ukryta funkcja.

**Kryteria zakończenia:** brak UI generatora, brak tras generatora, brak zależności 5SIM, brak procesów rejestracji w workerze i brak sekretów generatora w konfiguracji.

### Etap 2 — Stabilny fundament techniczny

**Cel:** przygotować kod do rozwoju wielu modułów.

Zakres:
- przejście na `create_app()` i Blueprints;
- rozdzielenie auth, konfiguracji, usług, repozytoriów i integracji;
- Alembic/Flask-Migrate;
- Pytest + Flask test client + testowa baza danych;
- Ruff, mypy stopniowo, pip-audit, Bandit i Gitleaks w CI;
- Gunicorn, non-root Docker, healthchecki, wewnętrzna sieć kontenerów;
- rozdzielenie compose development/production;
- kolejka RQ lub Celery i worker;
- logi strukturalne z request ID, job ID i redakcją danych wrażliwych.

**Kryteria zakończenia:** aplikacja startuje w trybie produkcyjnym bez Flask dev server; migracje dają się odtworzyć od pustej bazy; testy jednostkowe i API są powtarzalne; worker działa niezależnie od procesu HTTP.

### Etap 3 — Rdzeń nowego panelu

**Cel:** zbudować pierwszą wartość produktu niezwiązaną z sesjami Telegram.

Zakres:
1. Overview: status usług, ostatnie działania, błędy, zadania i alerty.
2. Integrations: rejestr providerów, opis, endpoint, status, test połączenia i referencja do sekretu.
3. Projects & Resources: własne projekty, serwisy, boty, środowiska, właściciel, tagi i notatki.
4. Activity & Audit: historia logowań, zmian, uruchomień zadań i operacji administracyjnych.
5. Users & Access: konta, role i MFA.

**Kryteria zakończenia:** użytkownik może dodać integrację bez ujawniania klucza po zapisaniu; może rejestrować projekty i zasoby; każda istotna zmiana jest audytowana; role ograniczają dostęp zgodnie z polityką.

### Etap 4 — Automatyzacje, monitoring i finanse

**Cel:** przekształcić panel z katalogu ustawień w centrum operacyjne.

Zakres:
- tworzenie zadań cyklicznych i jednorazowych;
- retry z backoffem, idempotency key, anulowanie i timeout;
- widok historii i postępu zadań;
- monitorowanie API i usług na podstawie health-checków;
- alerty o awariach i przekroczeniach limitów;
- rejestrowanie zużycia API i kosztów;
- limity budżetowe per integracja/projekt;
- eksport raportów CSV/JSON.

**Kryteria zakończenia:** zadanie przetrwa restart procesu web; każdy job ma właściciela i ślad audytowy; awaria integracji generuje alert; koszty i limity można filtrować per projekt.

### Etap 5 — Moduły dodatkowe i dopracowanie produktu

**Cel:** dodać wybrane funkcje bez zamieniania panelu w niekontrolowany zbiór zakładek.

Możliwe rozszerzenia:
- Telegram Bots — wyłącznie boty i oficjalny Bot API;
- biblioteka dokumentacji, notatek i runbooków;
- system powiadomień;
- zaawansowane raporty i eksport;
- dashboardy per projekt i środowisko;
- dodatkowe integracje REST/webhook;
- import/eksport konfiguracji bez sekretów.

Każdy moduł powinien mieć osobny zakres, właściciela, wymagania bezpieczeństwa, API, testy i kryteria akceptacji.

---

## 7. Audyt funkcjonalny i testy akceptacyjne

### Obowiązkowe grupy testów

- **Auth:** niezalogowany użytkownik, wygasła sesja, MFA, blokada prób, uprawnienia roli.
- **CSRF:** każda mutacja odrzucona bez poprawnego tokenu.
- **API:** walidacja danych, format odpowiedzi, kody błędów, limity i autoryzacja zasobów.
- **Secrets:** API nigdy nie zwraca sekretów; logi nie zawierają tokenów, haseł, kodów ani payloadów wrażliwych.
- **Jobs:** restart web/worker, retry, timeout, anulowanie, duplikaty i idempotencja.
- **Database:** migracja od pustej bazy, migracja istniejących metadanych, rollback i indeksy.
- **Docker:** obrazy bez `.env`, dumpów, sesji i `.venv`; uruchomienie bez roota; DB/Redis niedostępne publicznie.
- **UI:** desktop/mobile, klawiatura, focus, kontrast, puste stany, loading, błędy i tłumaczenia PL/EN.
- **Backup:** odtworzenie na odizolowanym środowisku testowym i sprawdzenie integralności.

### Minimalne narzędzia jakościowe

- Pytest + pytest-cov — testy aplikacji;
- Ruff — lint i formatowanie;
- mypy — stopniowa kontrola typów;
- pip-audit — podatności zależności;
- Bandit — statyczny przegląd bezpieczeństwa Pythona;
- Gitleaks — wykrywanie sekretów;
- Playwright — scenariusze przeglądarkowe;
- CI — obowiązkowe sprawdzenia przy każdym PR.

Testy skilli obecne w `.agents/skills/` nie zastępują testów produktu. Muszą istnieć osobne testy pod `tests/`.

---

## 8. Podział prac Claude Code / Codex

### Claude Code — Lead Product Designer / Frontend Engineer

**Właścicielstwo:** `templates/`, `static/`, design tokens, komponenty UI, UX, dostępność, Figma i testy Playwright UI.

Zadania:
- przygotować architekturę informacji i nową nawigację;
- przygotować system design tokens dla panelu;
- zaprojektować Overview, Integrations, Resources, Activity i Jobs;
- utrzymać spójne PL/EN;
- wdrażać UI zgodnie z uzgodnionym kontraktem API;
- wykonywać screenshot review i testy responsywności;
- nie modyfikować backendu, schematu DB ani sekretów.

### Codex — Principal Backend / Security / QA Engineer

**Właścicielstwo:** `app/`, `migrations/`, `tests/`, modele, repozytoria, usługi, worker, Docker, CI.

Zadania:
- usunąć generator i endpointy transferowe;
- zaprojektować model danych, migracje i API `/api/v1`;
- wdrożyć auth, RBAC, MFA, CSRF, magazyn sekretów i audit log;
- przenieść zadania do workera;
- wdrożyć testy Pytest, kontrole jakości i bezpieczeństwa;
- utrzymywać kontrakt API dla Claude;
- nie modyfikować szablonów i stylów bez uzgodnienia.

### Wspólne reguły

- Najpierw audyt i projekt, potem implementacja.
- Każdy większy moduł ma krótki design doc i plan implementacji.
- Dwa agenty nie edytują jednocześnie tego samego pliku.
- Zmiana kontraktu API wymaga aktualizacji dokumentacji i testów.
- Produkcyjny kod funkcjonalny powstaje w cyklu test-first, tam gdzie jest to praktyczne.
- Nie wolno deklarować „gotowe” bez świeżego wyniku testów i inspekcji diffu.
- Wszystkie prace wykonywać na kopii/gałęzi roboczej; nie uruchamiać destrukcyjnych komend ani zmian danych produkcyjnych bez zgody.

---

## 9. Pierwszy sprint — rekomendowany zakres

Nie zaczynać od pełnego redesignu. Pierwszy sprint powinien zamknąć ryzyko i przygotować szkielet pod nowy produkt.

1. **Codex:** mapa endpointów, identyfikacja i odcięcie ścieżek generatora/transferu; testy potwierdzające, że nie da się ich uruchomić.
2. **Codex:** audyt sekretów i danych, polityka retencji, `.dockerignore`, bezpieczne porty i środowisko produkcyjne.
3. **Codex:** testy aplikacji i szkielet `create_app()` / Blueprints / migracje.
4. **Codex:** nowy model `users`, `roles`, `integrations`, `projects`, `resources`, `audit_events`.
5. **Claude:** nowa nawigacja i makiety Overview, Integrations, Resources, Activity.
6. **Claude + Codex:** zatwierdzenie API kontraktu dla pierwszych czterech ekranów.
7. **Claude:** wdrożenie UI po ustabilizowaniu endpointów.

**Definition of Done sprintu:** generator nie ma czynnych tras ani przycisków; ryzykowne publiczne transfery są wyłączone; podstawowe zabezpieczenia i testy działają; nowy panel ma zatwierdzony model informacji oraz kontrakt dla pierwszych modułów.

---

## 10. Decyzje do zatwierdzenia przed pełną implementacją

1. Czy nowy panel ma pozostać narzędziem jednoosobowym, czy od razu przewidzieć kilku użytkowników i role? Rekomendacja: od razu przygotować RBAC, nawet jeśli początkowo będzie jeden administrator.
2. Które integracje mają być pierwsze poza Telegramem? Rekomendacja: najpierw rejestr integracji i generyczny REST connector, potem konkretni providerzy.
3. Czy historyczne dane `tgacc` są potrzebne jako bezpieczny, pozbawiony sekretów rejestr? Rekomendacja: zachować tylko uzasadnione metadane, a sekrety i dane logowania usunąć po uzgodnionej procedurze.
4. Czy projekt ma być dostępny wyłącznie lokalnie/VPN, czy przez publiczną domenę? Rekomendacja: domyślnie prywatny dostęp przez VPN/reverse proxy TLS.

---

## Podsumowanie decyzji architektonicznych

- **Produkt końcowy:** prywatny Operations & Integrations Hub, a nie generator kont.
- **Generator:** wygaszony na poziomie UI, API, workerów, zależności i konfiguracji.
- **Telegram:** opcjonalna integracja botów używająca oficjalnego API; bez transferowania prywatnych sesji i kodów logowania.
- **Backend:** zachować Flask, wydzielić moduły i usługi; bez kosztownej migracji frameworka na starcie.
- **Dane:** migracje Alembic, oddzielne tabele domenowe, minimalizacja i szyfrowanie sekretów.
- **Zadania:** trwały worker z kolejką; nie wątki w procesie HTTP.
- **Bezpieczeństwo:** P0 przed nowymi funkcjami; RBAC/MFA/CSRF, bezpieczne cookies, audit log, redakcja sekretów, prywatna sieć Docker.
- **Jakość:** Pytest, Ruff, mypy, pip-audit, Bandit, Gitleaks, Playwright i CI.
- **Role agentów:** Claude odpowiada za UI/UX, Codex za backend, bezpieczeństwo i QA.
