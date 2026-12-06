# 5sim-api — agent toolkit dla Claude Code i Codex

Ten pakiet zawiera dwa master prompty oraz dwie nowe, uzupełniające definicje agentów. Jest to **patch kit**, a nie automatyczna modyfikacja oryginalnego projektu. Nie nadpisuje istniejących dziewięciu agentów Claude i Codex.

## Co jest w pakiecie

- `PROJECT_AUDIT_PL.md` — wynik analizy archiwum i rekomendacje.
- `prompts/CLAUDE_MASTER_PROMPT.md` — rola Claude: UX/UI, Figma i frontend.
- `prompts/CODEX_MASTER_PROMPT.md` — rola Codex: Flask/backend, DB, bezpieczeństwo i QA.
- `patch/.claude/agents/ui-ux-director.md` — nowy read-only agent design.
- `patch/.codex/agents/test-engineer.toml` — nowy agent testów, ograniczony do `tests/`.

## Instalacja agentów w kopii repo

Najpierw wykonaj kopię katalogu projektu. Następnie z jego katalogu głównego skopiuj nowe pliki:

```bash
cp -n /ścieżka/do/pakietu/patch/.claude/agents/ui-ux-director.md .claude/agents/
cp -n /ścieżka/do/pakietu/patch/.codex/agents/test-engineer.toml .codex/agents/
```

Flaga `-n` nie nadpisze istniejącego pliku. Zachowaj istniejące pliki `AGENTS.md`, `CLAUDE.md`, `CODEX_MASTER_PROMPT.md` i `.codex/config.toml`; scalaj zmiany ręcznie.

W Codex, w `~/.codex/config.toml` lub konfiguracji projektu, włącz multi-agent tylko jeśli nie jest już włączony:

```toml
[features]
multi_agent = true
```

Projekt ma już ustawione `[agents] enabled = true` i limit 4 równoległych wątków. Nie dodawaj drugi raz istniejącej sekcji `[agents]`.

## Skille — szybka instalacja

Wersja CLI `skills` wymaga Node.js 22.20 lub nowszego. Uruchom w katalogu repo:

```bash
npx skills add anthropics/skills --skill frontend-design -a claude-code -a codex
```

Projekt zawiera już `ui-ux-pro-max`, `design-system` i `web-design-guidelines`. Przed reinstalacją sprawdź listę, lockfile i źródła:

```bash
npx skills list
npx skills check
```

Nie instaluj ponownie całego katalogu skilli bez audytu. `skills-lock.json` w analizowanej paczce rejestruje tylko część obecnych folderów skilli — sprawdź pochodzenie i zsynchronizuj stan kontrolowanie.

## Superpowers — osobno dla każdego harnessu

Superpowers jest dostępny w tej rozmowie, ale Claude Code i Codex muszą mieć własną instalację pluginu:

**Claude Code:**

```text
/plugin install superpowers@claude-plugins-official
```

**Codex CLI:** wpisz `/plugins`, wyszukaj `superpowers` i wybierz `Install Plugin`.

Instalacje są niezależne. Używaj procesu: brainstorming → design doc/akceptacja → plan → worktree → TDD → code review → verification. Nie rozpoczynaj implementacji dużej zmiany przed zaakceptowaniem projektu.

## Figma MCP

Po podłączeniu konta Figma można udostępniać agentom rzeczywiste pliki projektu. Oficjalny zdalny serwer:

```text
https://mcp.figma.com/mcp
```

Claude Code:

```bash
claude mcp add --transport http figma https://mcp.figma.com/mcp
```

Codex CLI:

```bash
codex mcp add figma --url https://mcp.figma.com/mcp
```

Po dodaniu przejdź proces logowania/zgody Figma. Serwer remote nie wymaga aplikacji desktopowej; w CLI Codexa konfigurację skilli Figma trzeba dodać oddzielnie.

## Playwright CLI + skill

```bash
npm install -g @playwright/cli@latest
playwright-cli install --skills
playwright-cli install --skills=agents
```

Pierwsza komenda skill instaluje w układzie `.claude/skills`, druga w `.agents/skills`. Używaj CLI do smoke testów, screenshots, sprawdzania responsywności i iteracji UI. Do powtarzalnych testów CI dodaj później formalny suite Playwright Test lub pytest-playwright — nie myl go z samym CLI.

## Backend — startowy zestaw

W aktywnym środowisku wirtualnym projektu:

```bash
python -m pip install -U pytest pytest-cov ruff mypy pip-audit bandit
ruff check .
ruff format --check .
pytest -q
pip-audit -r requirements.txt
```

Pierwsze uruchomienie Pytest może wykazać brak testów — nie oznacza to przejścia testów. Najpierw utwórz `tests/`, następnie dodawaj testy małymi porcjami. `mypy` włączaj stopniowo na nowych modułach lub wskazanych pakietach, nie wymuszaj od razu trybu strict dla całego legacy kodu.

## Przykładowy przebieg dla nowej zmiany

1. Claude przygotowuje UX spec, makietę i listę potrzebnych pól/API.
2. Codex projektuje i zatwierdza kontrakt API oraz plan migracji.
3. Codex implementuje backend w TDD i uruchamia testy.
4. Claude wdraża zatwierdzony UI w `templates/` / `static/` i wykonuje Playwright screenshot review.
5. Każde środowisko wykonuje niezależny review i raportuje nieweryfikowane obszary.

Nie uruchamiaj obu agentów z prawem zapisu do tego samego pliku równocześnie.
