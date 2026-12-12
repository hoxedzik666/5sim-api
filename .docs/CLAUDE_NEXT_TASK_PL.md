# Zadanie dla Claude Code: kreator sklepu i onboarding platformy

## Cel

Dokończyć pierwszą instalację Delivery Hub tak, aby właściciel po przygotowaniu hosta mógł
skonfigurować przez przeglądarkę Hub, sklep, panel Infra i panel WAF. Następnie dodać kreator
publicznej strony sklepu, którego publikacja trafia przez istniejący WAF.

To jest kontynuacja etapowa. Infra v2 w repo jest opisana jako **proponowana i niewdrożona**;
`infra/install-local.sh` jest tylko środowiskiem testowym. Nie przedstawiaj żadnej części jako
wdrożonej produkcyjnie.

Krok 1 ma w worktree draft `./install.sh` i `infra/installer/`; traktuj je jako propozycję, nie jako
gotowe lub wdrożone rozwiązanie. Właściciel w tej sesji wybrał D11: przygotowanie hosta i pełny test,
a produkcyjny start wyłącznie przez ręcznie zatwierdzony workflow GitHub Actions. Aktualny draft
zapisuje produkcyjny deploy jako `pending-d11`, nie buduje produkcyjnych obrazów ani nie uruchamia
produkcyjnego Compose; testuje infrastrukturę w unikalnym projekcie `v2test-*`. Lab pozostaje
osobnym trybem lokalnym. Zachowaj te bramki przy dalszych zmianach i sprawdzaj również ścieżki
`--only`/`--from`.

Właściciel jawnie wymaga React dla sitebuildera. Izolowany edytor React jest już w worktree i buduje
się do `app/static/js/site-builder/app.js`; nie usuwaj go ani nie przenoś na CDN. Zachowaj Bootstrap 5
i lokalne assety, nie mieszaj jQuery z DOM zarządzanym przez React. Pozostałe wcześniejsze decyzje
zmieniaj tylko wtedy, gdy repozytorium albo test ujawni konkretny problem.

Nie deklaruj wdrożenia produkcyjnego. Zmiany są niezatwierdzonym worktree; VPS, apt, pełny
`infra/test/run.sh all` na Dockerze i workflow Deploy nie były uruchamiane w tej sesji.

## Najpierw przeczytaj

- `AGENTS.md`, `CLAUDE.md`, `.docs/architecture/SYSTEM_DESIGN.md` i `.docs/architecture/ADR.md`.
- `.docs/architecture/INFRA_V2.md` i `.docs/architecture/INFRA_V2_CONTRACTS.md`.
- `ai-engineering/canonical/policies/agent-security-policy.md`.
- `.claude/agents/backend-engineer.md` i `.claude/agents/frontend-engineer.md`.
- `.claude/skills/ui-ux-pro-max/SKILL.md` oraz odpowiednie skille backendu, bezpieczeństwa,
  integracji i wdrożeń.

Używaj agentów Claude z `.claude/agents/` do rozdzielnych, konkretnych zadań. Nie dawaj dwóm
agentom prawa zapisu do tych samych plików. Nie edytuj wygenerowanych agentów ani skillów;
zmiany ich definicji wymagają edycji źródeł `ai-engineering/canonical/` i synchronizacji `aie`.
Backend powierzaj zgodnie z `@.claude/agents/backend-engineer.md`. Używaj `$django-backend`
wyłącznie jako ogólnych wskazówek, zachowując Flask; zastosuj `$ui-ux-pro-max` do przepływu i
edytora. `$waf-new-rule` uruchamiaj tylko wtedy, gdy rzeczywiście zmieniasz regułę detekcji WAF.

## Obowiązujące ograniczenia techniczne

- Hub to Flask, SQLAlchemy, Alembic i server-rendered Jinja. Skill `django-backend` mówi wprost,
  żeby używać faktycznego frameworka projektu; **nie migruj Hubu do Django**.
- Obecny frontend Hubu ma Bootstrap 5, lokalne assety, jQuery używane w ograniczonym zakresie,
  vanilla JS, tokeny CSS, PL/EN i serwerowe formularze. Panele `panels/` używają osobnego Jinja/CSS.
  Sitebuilder ma użyć Bootstrap 5, jQuery, JavaScript/AJAX i React zgodnie z żądaniem właściciela;
  ogranicz React do izolowanego edytora, nie mieszaj jQuery z Reactowym DOM i nie przepisuj całego
  Hubu. Najpierw sprawdź istniejące CSP, assety i pipeline, potem dodaj tylko brakującą obsługę buildu.
- Istniejący `/setup/` tworzy pierwszego administratora Hubu, sprawdza konfigurację i prowadzi do
  MFA. Nie konfiguruje całej platformy. Panele WAF i Infra mają własne mechanizmy pierwszego
  właściciela; zaprojektuj wspólny postęp bez osłabiania ich granic uwierzytelnienia.
- Obecny sklep to katalog i kontakt. Ustawienia `shop.title`, `shop.intro`, `shop.contact_links`,
  `shop.pgp_public_key` oraz pola produktu `shop_visible`, `shop_description`, `offer_url` są już
  źródłem danych. Rozszerzaj je świadomie, nie twórz równoległego zestawu ustawień.
- W produkcyjnej topologii publiczny sklep idzie przez `waf-gateway`; `hub-admin`, `infra-admin`
  i `waf-panel` idą przez `mgmt-gateway` z mTLS i WAF management plane. Snapshot konfiguracji WAF
  jest podpisany. Reguły startują w `monitor`.
- Utrzymaj kontrakt D11: obrazy produkcyjne buduje i publikuje release workflow, a host wdraża
  zweryfikowany manifest digestów przez `infra/deploy/deploy.sh`. Nie buduj produkcyjnych obrazów
  z ruchomego taga i nie omijaj zatwierdzenia wdrożenia.
- Część konfiguracji musi pozostać po stronie właściciela/terminala: domena i DNS, token tunelu,
  klucze SSH/WireGuard, GHCR, certyfikaty mTLS/PKI, sekrety Compose i klucz podpisu WAF. Nie
  przenoś tych sekretów do przeglądarki, logów ani bazy panelu. Dane marki, treści i produktów
  mogą być konfigurowane w Hubie.
- `infra/compose.yml` oczekuje `infra/gateway/apps.json`; przykładowy rejestr jest w
  `waf/apps/apps.example.json`, a test lokalny generuje kopię w katalogu tymczasowym. Ustal
  bezpieczny, powtarzalny sposób przygotowania instancyjnego rejestru przed uruchomieniem.

## Kolejność prac

1. **Kontrakt i UX:** opisz stany instalacji, zależności, wymagane wejścia właściciela, powrót do
   niedokończonego kroku i warunki gotowości. Zachowaj dostępny stepper, widoczne etykiety,
   komunikaty przy polach, obsługę klawiatury i PL/EN. Zatwierdź kontrakty API przed równoległą
   implementacją.
2. **Kreator sklepu w Hubie:** edycja danych publicznych, produktów i linków ofert; podgląd
   desktop/mobile zgodny z rzeczywistym szablonem sklepu; draft/publikacja z walidacją i możliwością
   wycofania zmian. Treść użytkownika ma być tekstem/ustrukturyzowanym schematem z allowlistą,
   nigdy dowolnym HTML/JS. Zachowaj CSP, CSRF, RBAC, walidację URL, audyt i istniejące API.
3. **Onboarding paneli i WAF:** przeprowadź właściciela przez status Hub, Infra, WAF, certyfikatu,
   tunelu i sklepu. Przeglądarka pokazuje stan i bezpieczne następne kroki; nie wykonuje dowolnych
   poleceń hosta ani nie dostaje Docker socketu/sekretów. Integracja aplikacji nie oznacza zmiany
   reguł detekcji.
4. **Weryfikacja:** testy backendu i paneli, walidacja schematu/rejestru WAF, pełny lokalny test
   `infra/test/run.sh all`, review bezpieczeństwa oraz kontrola UI na 375/768/1024/1440 px,
   klawiaturą i z `prefers-reduced-motion`. Nie uruchamiaj wdrożenia na VPS.

## Skille i reguły WAF

- Obowiązkowo użyj `ui-ux-pro-max` dla przepływu i edytora. Trzymaj się istniejącego design systemu
  zamiast kopiować obcą paletę bez oceny. Wyszukiwanie design-system dla sklepu zwróciło wzorzec
  landing page, nie edytora; nie zapisuj tej rekomendacji jako systemu produktu. Oprzyj edytor na
  istniejących tokenach i zweryfikuj osobnym zapytaniem projektowym po obejrzeniu rzeczywistych
  ekranów Hubu.
- Stosuj wskazówki `django-backend` tylko tam, gdzie są ogólne; jego frameworkowa zasada wymaga
  zachowania Flask.
- `waf-new-rule` uruchamiaj **tylko jeśli faktycznie zmieniasz regułę detekcji**. Wtedy użyj całej
  procedury: analiza wzorca, reguła `experimental`, ataki i benign fixtures, validator, score-test,
  fp-report i review. Nie promuj reguły bez decyzji właściciela po monitor soak.

## Kryteria odbioru

- Właściciel widzi w Hubie, które kroki są gotowe, zablokowane lub wymagają działania poza WWW;
  może bezpiecznie wznowić przerwany onboarding.
- Treści kreatora zapisują się w walidowanym modelu, są widoczne w sklepie wyłącznie po publikacji,
  a odczyt/publiczny render nie odsłania sekretów Hubu.
- Każda mutacja wymaga istniejącego permission/RBAC, CSRF i audytu; nie ma nieautoryzowanego
  dostępu z paneli do usług hosta.
- Katalog publiczny przechodzi przez `waf-gateway`; trzy panele administracyjne są zarejestrowane
  jako aplikacje management i osiągalne wyłącznie przez wymagany gateway/mTLS. WAF pozostaje w
  `monitor`, chyba że właściciel jawnie zdecyduje inaczej.
- PL i EN mają komplet kluczy. Testy i przeglądy raportują wyniki faktycznie uzyskane, a stan
  produkcyjny nie jest deklarowany bez wdrożenia i smoke testu.

## Walidacja wykonana w tej sesji

- `bash infra/installer/tests/run.sh`: 165 passed, 0 failed (including D11, isolated lab volumes,
  missing custom production volumes, and symlink guards).
- `POSTGRES_HOST=localhost .venv/bin/python -m pytest -q tests/`: exit 0.
- `luajit waf/tests/run.lua`: 281 passed, 0 failed, 0 skipped.
- `.venv/bin/ruff check .`, `.venv/bin/mypy app` i ShellCheck na poziomie `warning`: exit 0.
- `pnpm --dir frontend/sitebuilder run build`: exit 0.
- `bash infra/deploy/ci-compose-config.sh`: konfiguracje Compose i przykładowy manifest poprawne.
- Nie wykonano przeglądu wizualnego w przeglądarce ani pełnego testu kontenerowego.

