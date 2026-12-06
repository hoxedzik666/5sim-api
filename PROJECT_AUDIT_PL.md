# 5sim-api — przegląd architektury i rekomendacje

Data analizy: 6 grudnia 2026 r.
Źródło: przesłane archiwum `5sim-api.tar.gz`.

## 1. Co to jest

Aplikacja jest małym panelem webowym opartym na Flask/Jinja. Nie jest to projekt React, Next.js ani Django.

- Backend: Python, Flask 3.x, `app.py`, `config.py`.
- Frontend: Jinja, JavaScript i CSS w `templates/` oraz `static/`.
- Dane i kolejki: PostgreSQL 16, Redis 7.
- Integracje: Telethon i biblioteka `fivesim`.
- Praca asynchroniczna: wątki uruchamiane przez aplikację i komunikacja z przeglądarką przez SSE.
- Uruchomienie: Docker Compose lub lokalny skrypt.

## 2. Najważniejsze obserwacje techniczne

1. `app.py` ma około 1 800 linii i łączy routing, logikę domenową, integracje i obsługę zadań. To główny kandydat do stopniowego rozdzielenia na blueprinty/serwisy, ale nie do jednorazowego przepisywania.
2. Nie znaleziono zestawu automatycznych testów ani konfiguracji Pytest, Ruff i kontroli typów.
3. Dokumentacja i kod różnią się w definicji `order_id`: opis podaje `VARCHAR(50)`, a kod tworzy `BIGINT`. Schemat w kodzie jest źródłem prawdy do czasu migracji dokumentacji.
4. Nie znaleziono `.dockerignore`. Dockerfile używa `COPY . .`, dlatego cały nieodfiltrowany kontekst budowania może trafić do obrazu.
5. W `docker-compose.yml` porty PostgreSQL i Redis są publikowane na hoście. Redis nie ma skonfigurowanego uwierzytelniania; domyślne hasło PostgreSQL w konfiguracji jest słabe (`password`). Nie należy wystawiać tych usług do niezaufanej sieci.
6. Stan zadań jest utrzymywany w procesie i wątkach aplikacji. To ogranicza skalowanie na wiele workerów/procesów; ewentualna kolejka rozproszona wymaga osobnego projektu architektury.
7. Odpowiedzi API zawierają pola związane z danymi uwierzytelniającymi kont. Wymaga to przeglądu minimalizacji danych, kontroli dostępu, szyfrowania, retencji i logowania.
8. Nie znaleziono mechanizmu CSRF w analizowanych plikach. Należy to zweryfikować i zaprojektować ochronę przed zmianami stanu wywoływanymi z obcej strony.
9. Istnieje po 9 definicji agentów dla Claude Code i Codex oraz kilka skilli UI. Nie ma potrzeby tworzyć dużej liczby zduplikowanych agentów.

## 3. Ostrożność przy danych

Archiwum zawiera `.env`, katalog `sessions/` i zrzut bazy SQL. Ich zawartości nie odczytywano. Nie umieszczaj tych plików w promptach, publicznych repozytoriach, logach ani artefaktach builda. Jeżeli archiwum zawierało prawdziwe sekrety, zmień je i unieważnij narażone sesje.

Minimalna zawartość `.dockerignore` do ręcznego dopasowania:

```dockerignore
.env
.env.*
!.env.example
sessions/
appdb_dump_*.sql
*.sql
.venv/
venv/
__pycache__/
.pytest_cache/
.mypy_cache/
.ruff_cache/
.coverage
htmlcov/
.git/
*.log
*.session
*.session-journal
```

## 4. Podział odpowiedzialności

| Obszar | Claude Code | Codex |
|---|---|---|
| UX, architektura informacji, design tokens | Właściciel | Konsultuje ograniczenia techniczne |
| Figma i projekt ekranów | Właściciel | Odczyt projektu i wdrożeniowe uwagi |
| `templates/`, `static/`, `static/i18n.js` | Właściciel UI | Nie edytuje |
| `app.py`, `config.py`, backend Python | Nie edytuje | Właściciel backendu |
| Schemat DB i migracje | Nie edytuje | Właściciel |
| Testy backendu, lint, typy, dependency audit | Przegląda wyniki UI | Właściciel |
| API contract | Zgłasza potrzeby i konsumuje zatwierdzony kontrakt | Definiuje i utrzymuje kontrakt |
| Integracja | Nie zmienia backendu równolegle | Nie zmienia frontendowych plików równolegle |

**Zasada:** dwóch agentów nigdy nie edytuje tego samego pliku w tym samym czasie. Istniejące role `frontend-engineer` i `backend-engineer` należy wykorzystać zamiast tworzyć ich kopie.

## 5. Rekomendowany zestaw narzędzi

### Projektowanie i frontend

- Superpowers: brainstorming → design doc → plan → TDD → review → verification. Włącz osobno w Claude Code i Codex.
- `frontend-design` z `anthropics/skills`: kierunek wizualny, typografia, layout, unikanie generycznych ekranów.
- `ui-ux-pro-max` i `design-system`: użyj już obecnych w projekcie po sprawdzeniu ich pochodzenia i aktualności.
- `web-design-guidelines`: istniejący skill Vercel do audytu interfejsu; sprawdź zgodność z `skills-lock.json`.
- Figma MCP: źródło prawdy dla makiet, zmiennych i komponentów. Warto połączyć z Claude Code i Codex CLI.
- Playwright CLI + skill: iteracyjne testowanie panelu w przeglądarce i screenshot review.

### Backend

- Pytest + pytest-cov: testy jednostkowe i integracyjne.
- Ruff: lint i formatowanie.
- mypy: stopniowe sprawdzanie typów (nie włączać restrykcyjnego trybu na cały legacy kod od pierwszego dnia).
- pip-audit: skan zależności Python pod kątem znanych podatności.
- Bandit: dodatkowa statyczna kontrola typowych błędów bezpieczeństwa w Pythonie.
- Gitleaks: skan repozytorium i historii pod kątem przypadkowo dodanych sekretów.

Nie dodawaj jednocześnie kilku narzędzi do tego samego zadania. Na start wystarczy Pytest, Ruff, mypy i pip-audit. Bandit/Gitleaks dołóż do kontroli bezpieczeństwa.

## 6. Szybka kolejność wdrożenia

1. Zabezpiecz kopię roboczą i usuń z paczek buildowych `.env`, sesje oraz dumpy danych.
2. Zweryfikuj i obróć sekrety, jeśli archiwum zawierało aktywne wartości.
3. Dodaj `.dockerignore` i ogranicz ekspozycję portów Postgresa/Redisa do localhost lub sieci prywatnej.
4. Zainstaluj narzędzia developerskie w środowisku projektu; najpierw uruchom je bez automatycznych napraw, żeby poznać stan bazowy.
5. Utwórz `tests/` i pokryj testami konfigurację, walidację, autoryzację, błędy API, zadania i migracje. Zewnętrzne integracje zastępuj mockami.
6. Dopiero potem wydzielaj moduły z `app.py`, małymi krokami i z testem regresji dla każdego zachowania.
7. Claude projektuje i wdraża UI po zatwierdzeniu API contractu. Codex wdraża backend i udostępnia kontrakt.

## 7. Ograniczenia zakresu

Ze względu na funkcje opisane w kodzie i dokumentacji, agenci nie mogą rozwijać pozyskiwania kont, automatyzacji logowania do cudzych kont, pozyskiwania/przekazywania kodów OTP lub danych 2FA, eksportu aktywnych sesji ani handlu dostępem do kont. Dopuszczalny zakres to audyt, ograniczenie ekspozycji danych, zabezpieczanie kont należących do użytkownika, retencja/usuwanie danych, kontrola dostępu i bezpieczne funkcje administracyjne.

## 8. Ważna uwaga o archiwum

Analiza obejmowała strukturę, instrukcje, kod aplikacji i konfiguracje. Nie otwierano `.env`, `sessions/`, zawartości dumpa SQL ani plików środowiska wirtualnego. Nie wykonywano instalacji, uruchamiania aplikacji, połączeń z usługami zewnętrznymi ani zmian w oryginalnym projekcie.
