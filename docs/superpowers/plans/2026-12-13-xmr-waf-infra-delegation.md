# Plan delegacji: WAF i infrastruktura dla bramki XMR

> Uzupełnienie `2026-12-13-xmr-payment-gateway.md` (fazy 3 i 7). Plan przygotował `waf-project-manager`
> 2026-12-13 w trybie tylko do odczytu. Delegacją zarządza sesja główna. Agent nie edytuje plików
> spoza swojego zakresu bez jawnego rozszerzenia (X-6).

## Ustalenia z repozytorium

| # | Ustalenie |
|---|---|
| X-1 | Bramka `aie config audit --fail-on high` jest czerwona (exit 2). Powód: `docker-compose.yml` zawiera od `67bdccc` tylko `include`. Z tej samej przyczyny padają 2 ewaluacje. Naprawia to T-0. |
| X-2 | Szkic 04 jest pisany pod stos v1. Głównym stosem jest v2 (projekt `platform`), więc overlay to `infra/compose.payments.yml` (04 §1.7, decyzja 3.0). |
| X-3 | `apps.json` i `apps.example.json` mają różną treść (`hub-admin.hosts`). Rejestry działające na produkcji leżą poza repo i należą do właściciela. |
| X-4 | H-1 (`Referrer-Policy: no-referrer` łamie CSRF) potwierdzono na płaszczyźnie mgmt. Na publicznej to nadal hipoteza do testu I-3. |
| X-5 | P-1 (limiter) jest zrobione w `67bdccc`. |
| X-6 | Zakresy agentów nie obejmują `waf/conf/public.conf`, `waf/apps/`, `ai-engineering/aie/`, `panels/`, `gunicorn.conf.py`, `infra/**`. Sesja główna rozszerza je przy delegowaniu. |
| X-7 | Najwyższa reguła to WAF-2501, ruleset `2026.12.12-8`. Żadna reguła nie używa dziś `regex`. |

## Zadania

**Faza 0:** T-0 (`devops-engineer`) przywraca zielone `aie config audit` i ewaluacje. Lista `COMPOSE` dostaje prawdziwe pliki, a plik zawierający tylko `include` daje notatkę zamiast błędu.

**Ścieżka A.** Twarda kolejność: najpierw maskowanie, dopiero potem otwarcie ścieżek.

| ID | Agent | Pliki | Zależy od |
|---|---|---|---|
| A1 | lua-engineer | `waf/lua/waf/event.lua`, `payload_cache.lua` + testy | — |
| A2 | openresty-engineer | `waf/conf/nginx.conf` (`map` logu dla `/o/`) | — |
| A3 | devops-engineer | `ai-engineering/aie/common.py`, `tools/waf_cli.py` (redaktor, `FIXTURE_LINK`) | T-0 |
| A4 | backend-engineer | `gunicorn.conf.py` (`_DELIVERY_TOKEN` dla `/o/`) + test | — |
| A5 | devops-engineer | `panels/waf_panel/eventschema.py` (obrona w głąb) | A3 |
| A6 | waf-qa-engineer | `waf/tests/test_registry_shipped.lua`, `test_xmr_values.lua` (czerwone do A7) | — |
| A7 | reverse-proxy-engineer | `waf/apps/apps.json` + `.example`: tylko `hub`, czyli `/checkout/` i `/o/` w public i never_deceive oraz `/internal` w deny | **A1–A5**, A6 |
| A8a/b | waf-qa / reverse-proxy | I-3 w `infra/test/run.sh` (G2), potem `public.conf` z `proxy_hide_header Referrer-Policy` | A8a |
| A9 | waf-architect | `waf/README.md` (P-6: hub zostaje w `monitor`) | — |

**Ścieżka B.** Reguły WAF-2601…2610 jako `experimental`/monitor.

- B1a: runner fixture'ów OpenResty (`waf/docker/run_fixtures.lua` + etap `test`).
- B1b: `attacks.openresty.json`.
- B2a: reguły bez regex (2601–2605, 2607, 2609, 2610) + fixture'y.
- B2b: reguły z regex (2606, 2608).
- B3: regresje.
- B4: przegląd `infra-security-reviewer` (ReDoS, szerokość igieł, brak tokenu i adresu w zdarzeniach).
- B5: testy I-1…I-11. Czekają na trasy z fazy 7.

**Ścieżka C.** Infrastruktura płatności.

- C0: addendum do 04 pod v2. Trzeba ustalić nazwy sieci, podsieci i scalanie `include` z `-f`.
- C1/C2: obrazy wallet i tor. **W toku jako zadanie 3.4.**
- C3: MoneroPay przypięty digestem.
- C4: `infra/compose.payments.yml`. `worker-payments` i `bot` dostają profil do czasu, aż powstanie kod.
- C5: `scripts/compose_payments.sh`, backup, `check_payments_compose.py`, CI, `config_audit.py`. Kolejno po T-0 i A3, bo dotykają tego samego pliku.
- C6: przegląd `docker-security-engineer` i `network-architect`.
- C7: uruchomienie na stagenecie (G5, G6).
- C8: alerty kontenerów płatności.

## Fale

1. T-0 ‖ A1 ‖ A2 ‖ A4 (**uruchomione 2026-12-13**; równolegle trwa 3.4 = C1+C2)
2. A3 → A5 ‖ B1a ‖ C0 ‖ A6
3. A7 → A8b ‖ B1b ‖ C3
4. B2a → B2b ‖ C4 ‖ A9
5. B3 ‖ C5 → B4 ‖ C6

## Bramki właściciela

| ID | Czego dotyczy |
|---|---|
| G1 | Wdrożenie rejestru z A7 na produkcji |
| G2 | Uruchomienie `v2test` |
| G3 | Wdrożenie obrazu bramki |
| G4 | Pobrania przy budowie obrazów (udzielona dla 3.4) |
| G5 | Sekrety i portfel view-only (tylko właściciel) |
| G6 | Ruch Tor/stagenet stosu z laptopa |
| G7 | Promocja reguł i zmiany trybu |
| G8 | Commity |
| G9 | Porzucenie overlayu v1 |
