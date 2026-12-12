# Backlog: XmrBazaar Read-only Intelligence Module

> Rozbicie projektu `.docs/architecture/marketplace-xmrbazaar-design.md` na zadania.
> **Plan pracy, nie kod.** Zadania **E1+** są zablokowane bramą **Etap 0** (oficjalne API XmrBazaar
> + zgoda operatora). Zadania **E0** i część **E-PREP** można robić od razu — nie dotykają zewnętrznego API.
>
> Właściciele: `backend-engineer` (app/ Python, migracje, testy), `frontend-engineer`
> (templates/static/i18n), `postgres-reviewer` / `security-reviewer` / `code-reviewer` / `qa-engineer`
> (read-only, przed „done"). Reguła: nigdy dwa agenty implementacyjne na tym samym pliku równolegle.
>
> Status: ☐ do zrobienia · 🔒 zablokowane bramą · ✅ gotowe.
> Globalne DoD każdego zadania z kodem: `ruff check .` + `mypy app` + odpowiednie `pytest` przechodzą,
> klucze i18n w `pl.json` **i** `en.json`, mutacje mają CSRF+same-origin i `audit.record`, brak
> sekretów/treści w logach/`Job.result`, skill `verify-before-reporting` przed zgłoszeniem.

---

## Epik E0 — Discovery i brama (bez kodu) 🔓 można teraz

| ID | Zadanie | Właściciel | Zależy | Kryteria akceptacji |
|---|---|---|---|---|
| MKT-001 | Kontakt z operatorem XmrBazaar; pytania §12 projektu | człowiek (owner) | — | Pisemna odpowiedź: dostępność API, warunki automatyzacji/retencji |
| MKT-002 | Pozyskać OpenAPI/schema, base URL, auth flow, scopes, rate limits, webhooki | człowiek (owner) | MKT-001 | Kontrakt API w repo (`.docs/` lub `contracts/`), zweryfikowany |
| MKT-003 | Decyzja GO/NO-GO + zatwierdzenie tego designu i polityki kategorii | człowiek (owner) | MKT-002 | Zapis decyzji; **brama otwarta** dla E1+ |

**GATE Etap 0:** dopóki MKT-003 nie jest ✅, żadne zadanie piszące adapter/zapytania do API nie startuje.

---

## Epik E-PREP — Fundament niezależny od API 🔓 można teraz (równolegle do E0)

| ID | Zadanie | Właściciel | Zależy | Kryteria akceptacji |
|---|---|---|---|---|
| ✅ MKT-010 | Doprecyzować typy walidatorów `F` z `app/common/validation.py` pod `schema` CrudSpec | backend-engineer | — | **Gotowe** → `marketplace-xmrbazaar-prep-notes.md` (MKT-010) |
| MKT-011 | Projekt allow/deny-listy kategorii jako **reguły deterministyczne** (dane, nie kod LLM) | backend-engineer + człowiek | — | Plik reguł (kategoria→allow/review/block + kod reguły); review właściciela |
| ✅ MKT-012 | Specyfikacja kontraktów narzędzi 3 agentów (wejście/wyjście, zakazy) jako schematy | backend-engineer | (MKT-011 dla list kategorii) | **Gotowe** → `marketplace-xmrbazaar-prep-notes.md` (MKT-012); miejsca `‹z MKT-011›` do uzupełnienia |

---

## Epik E1 — Model danych + szkielet modułu 🔒 (po MKT-003)

| ID | Zadanie | Właściciel | Zależy | Kryteria akceptacji |
|---|---|---|---|---|
| MKT-100 | Modele SQLAlchemy: `MarketplaceConnection`, `MarketplaceListing`, `MarketplaceSeller`, `MarketplaceReview`, `MarketplaceListingSnapshot`, `MarketplaceWatchRule`, `MarketplaceSyncRun` w `app/models.py` + `__all__` | backend-engineer | MKT-003 | `id:int` PK, `created_by` FK SET NULL, ceny `NUMERIC`, indeksy wg §4; **nie** ruszać `Product`/`DeliveryLink` |
| MKT-101 | Migracja `migrations/versions/0012_marketplace.py` wg wzorca `0011_client_hub.py` | backend-engineer | MKT-100 | Additive/safe, `server_default`; `flask db upgrade` + `downgrade` czyste; skill `safe-schema-change` |
| MKT-102 | Review schematu i migracji | postgres-reviewer | MKT-101 | Constraints/indeksy/`NUMERIC`/append-only OK; brak przepisania tabel |
| MKT-103 | RBAC: `marketplace.read`/`.draft`→operator, `.publish`→admin w `app/common/auth.py:24-36` | backend-engineer | MKT-003 | `permissions_for` zwraca nowe uprawnienia; test RBAC |
| MKT-104 | Klucze i18n `nav.marketplace`, `nav.group.marketplace`, `marketplace.*`, `flash.*` w obu plikach | frontend-engineer | MKT-003 | Parzystość kluczy pl/en; brak brakujących `t()` |

---

## Epik E2 — Adapter read-only + bezpieczeństwo transportu 🔒

| ID | Zadanie | Właściciel | Zależy | Kryteria akceptacji |
|---|---|---|---|---|
| MKT-200 | `app/services/marketplace.py`: adapter oficjalnego API (read-only), mapowanie na model kanoniczny | backend-engineer | MKT-100, MKT-002 | Paginacja/cursor; walidacja schematu/MIME (allow-list pól); zero logiki LLM |
| MKT-201 | **Twarda allowlista jednego publicznego originu** + odrzucanie loopback/private/link-local; pinning IP (anty DNS-rebinding) | backend-engineer | MKT-200 | §8 pkt 1–3; URL nie pochodzi od agenta; cross-origin redirect = błąd |
| MKT-202 | Limit rozmiaru odpowiedzi + krótkie timeouty + wychodzący rate-limit per-origin (fail-closed) | backend-engineer | MKT-200 | §8 pkt 6–8; brak `resp.json()` na niezabezpieczonym body |
| MKT-203 | `MarketplaceConnection` + `SecretRef` (token API tylko Fernet; odczyt wyłącznie w warstwie HTTP) | backend-engineer | MKT-100 | Token nigdy w promptcie/`Job.result`/logach; serializacja `{set,hint,version}` |
| MKT-204 | Zakresowy token `marketplace.read` wg wzorca `ApiToken`/`token_auth_only` (jeśli endpoint maszynowy) | backend-engineer | MKT-103, MKT-203 | Bez współdzielenia cookie operatora; `insufficient_scope` 403 |
| MKT-205 | Testy adaptera na mockach: paginacja, 429/5xx/timeout/retry, nieznane pola, allowlista, SSRF/redirect/rebinding | qa-engineer → backend-engineer | MKT-201, MKT-202 | Kontrakt odporny; brak danych wrażliwych w logach |
| MKT-206 | Ludzki security review adaptera (deep-dive, bo agentowy `[cyber]` przerwany) | security-reviewer / człowiek | MKT-201..205 | Brak otwartych krytycznych/wysokich |

---

## Epik E3 — Synchronizacja (joby) 🔒

| ID | Zadanie | Właściciel | Zależy | Kryteria akceptacji |
|---|---|---|---|---|
| MKT-300 | `@handler("marketplace.scan", permission="marketplace.read")` w `app/jobs/handlers.py` (tylko zapis, NIE publikuje) | backend-engineer | MKT-200 | Zwraca mały dict bez sekretów; outbound tylko przez `outbound.py` |
| MKT-301 | Pipeline: discover→listing→normalize→risk_assess→alert→digest; dedup + snapshoty | backend-engineer | MKT-300 | Idempotency `marketplace.*`; `PermanentJobError` na zły kontrakt |
| MKT-302 | Okresowość: `SYSTEM_JOBS` (`scheduler.py:16`) lub `Schedule`; klucz `system:marketplace.scan:<ts//period>` | backend-engineer | MKT-301 | Scheduler tick enqueue'uje; brak duplikatów (advisory lock) |
| MKT-303 | Testy jobów: idempotencja, retry/backoff, brak auto-publikacji, redakcja `Job.result` | qa-engineer → backend-engineer | MKT-301 | Skill `job-debug` jako referencja; deterministyczne |

---

## Epik E4 — Panel (UI) 🔒

| ID | Zadanie | Właściciel | Zależy | Kryteria akceptacji |
|---|---|---|---|---|
| MKT-400 | `app/modules/marketplace.py` STYL A: `register(ui, api, offers_spec)` + import w `app/modules/__init__.py:27-36` (tylko gałąź panelu) | backend-engineer | MKT-100, MKT-103 | Nie w gałęzi `shop`; trasy CRUD działają |
| MKT-401 | `CrudSpec`: `serialize` (allowlista), `schema`, `form`, `columns`, `read_perm`/`write_perm` | backend-engineer | MKT-400, MKT-010 | Wzorzec `products_spec`; serializer bez treści wrażliwych |
| MKT-402 | Nawigacja: `NAV` + `NAV_ICONS` (`ui_helpers.py:24-65`), widoczność `can("marketplace.read")` | frontend-engineer | MKT-104, MKT-400 | Pozycja pokazuje się tylko z uprawnieniem |
| MKT-403 | Ekrany: Overview, Listings, Listing detail, Watchlists, Agent runs (szablony `app/templates/marketplace/`, tokeny `tokens.css`) | frontend-engineer | MKT-401, MKT-402 | Rozróżnienie „dane źródła/wniosek agenta/hipoteza"; stany loading/empty/error |
| MKT-404 | Watchlists + reguły alertów (model `MarketplaceWatchRule` + UI) | backend-engineer + frontend-engineer | MKT-100, MKT-403 | Walidacja reguł po stronie serwera |

---

## Epik E5 — Agenci (3 role) 🔒

| ID | Zadanie | Właściciel | Zależy | Kryteria akceptacji |
|---|---|---|---|---|
| MKT-500 | Warstwa orchestration: narzędzia operują na znormalizowanych polach; walidacja wywołań w serwisie | backend-engineer | MKT-012, MKT-301 | Brak dostępu do DB/`crypto`/URL/`outbound` z poziomu narzędzia |
| MKT-501 | `xmrbazaar-market-researcher` (read-only tools) | backend-engineer | MKT-500 | Zakazy z §6 wymuszone serwerowo |
| MKT-502 | `xmrbazaar-seller-analyst` (raport ryzyka z poziomem pewności) | backend-engineer | MKT-500 | Bez reidentyfikacji; źródła + timestamp |
| MKT-503 | `xmrbazaar-compliance-guard` (twarde blokady kategorii, niezależne od reszty) | backend-engineer | MKT-500, MKT-011 | Reguły deterministyczne > LLM; kod reguły + audyt |
| MKT-504 | Testy prompt injection: treść listingu nie zmienia instrukcji; agent nie wywoła nieprzydzielonego narzędzia | qa-engineer | MKT-501..503 | Scenariusze injection odrzucone; brak eskalacji uprawnień |

---

## Epik E6 — Drafting + Approvals 🔒 (Etap 3)

| ID | Zadanie | Właściciel | Zależy | Kryteria akceptacji |
|---|---|---|---|---|
| MKT-600 | Modele `MarketplaceDraft` + `ApprovalRequest` + migracja | backend-engineer | MKT-102 | `payload_hash`, `expires_at`, `state`; safe-schema-change |
| MKT-601 | `marketplace.draft_listing` (job/serwis): szkic bez publikacji | backend-engineer | MKT-300, MKT-600 | Zero auto-publikacji |
| MKT-602 | Trasy approval (compare-and-set + `audit.record`) pod `marketplace.publish` (admin) | backend-engineer | MKT-103, MKT-600 | Approval nieważny po zmianie payloadu/wygaśnięciu |
| MKT-603 | UI Drafts & Approvals (podgląd dokładnego payloadu + hash) + eksport do ręcznego wklejenia | frontend-engineer | MKT-403, MKT-602 | Człowiek zatwierdza treść; publikacja poza aplikacją |

---

## Epik E7 — Hardening, review, DoD MVP 🔒

| ID | Zadanie | Właściciel | Zależy | Kryteria akceptacji |
|---|---|---|---|---|
| MKT-700 | Redakcja audytu/logów end-to-end (tylko identyfikatory + kody; brak treści/PGP/PII) | backend-engineer | E2–E5 | `audit._scrub` + adapter sam nie przekazuje treści |
| MKT-701 | Finalny code review całości | code-reviewer | E1–E6 | Brak otwartych krytycznych/wysokich; drift docs sprawdzony |
| MKT-702 | Instrukcja wyłączenia konektora + rotacji tokena (`.docs/instructions.md`) | backend-engineer | E2 | Procedura działa i jest udokumentowana |
| MKT-703 | DoD MVP: read-only konektor, udokumentowane scopes/limity/retencja, dashboard, 3 agenci, testy w CI | owner | E1–E5, E7 | Wszystkie bramy spełnione |

---

## Ścieżka krytyczna i równoległość

```
E0 (MKT-001→002→003)  ──GATE──▶  E1 ──▶ E2 ──▶ E3 ──▶ E5
                                   └──▶ E4 (po E1) ──▶ E6 ──▶ E7
E-PREP (010,011,012) biegnie równolegle do E0 (bez API).
```

- **Teraz (bez bramy):** MKT-001..003 (owner), MKT-010..012 (backend-engineer).
- **Zrównoleglić po E1:** gałąź adapter/joby (E2→E3→E5) i gałąź UI (E4) — różne pliki, różni agenci.
- **Nie równolegle:** zadania dotykające `app/models.py` (MKT-100, MKT-600) i `app/modules/__init__.py` (MKT-400) — jeden pisarz naraz.
