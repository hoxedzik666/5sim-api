# Prep notes: XmrBazaar module (MKT-010, MKT-012)

> Artefakty przygotowawcze (design-only, przed bramą Etap 0). Ugruntowane w `app/common/validation.py`
> i §4/§6 projektu `marketplace-xmrbazaar-design.md`. Nie są kodem produkcyjnym.

---

# MKT-010 — Walidatory `F` dostępne pod `CrudSpec.schema`

Źródło: `app/common/validation.py`. `schema: dict[str, F]`; `validate(data, schema, partial=False)`
zwraca oczyszczone wartości **tylko dla znanych kluczy** (reszta ignorowana) i rzuca
`ApiError("validation_error", 422, fields={...})`. `partial=True` dla PATCH pomija brakujące pola.

## Dataclass `F` (`validation.py:20-30`)
`kind="str"`, `required=False`, `max_len=200`, `min_len=0`, `choices=None`, `min_value=None`,
`max_value=None`, `default=None`, `check=None` (callable `(value) -> str|None`; niepusty string = błąd,
uruchamiany po `_clean`, gdy `value is not None`).

## Dostępne `kind` (`_clean`, `validation.py:33-115`)

| kind | Zwraca | Reguły / uwagi |
|---|---|---|
| `str` | `str` (strip) | `max_len` (dom. 200), `min_len`, `choices` (whitelist wartości) |
| `text` | `str` | jak `str`, semantycznie długi tekst; **nadal** `max_len` (ustawić wyższy) |
| `bool` | `bool` | `1/true/on/yes` → True; w `validate` brak klucza → False (non-partial) / pomiń (partial) (`validation.py:126-129`) |
| `tags` | `list[str]` | lista lub CSV → posortowane unikalne lowercase; regex `^[a-z0-9][a-z0-9_.-]{0,39}$`; max 20 |
| `slug` | `str` | `^[a-z0-9][a-z0-9-]{1,79}$` |
| `email` | `str` (lower) | `^[^@\s]{1,64}@[^@\s]{1,190}$` |
| `header` | `str` | `^[A-Za-z0-9-]{1,80}$` |
| `url` | `str` | tylko `http/https`, wymagany netloc, ≤500 zn., **odrzuca credentials w URL** |
| `path` | `str` | zaczyna się od `/`, ≤300 zn., zakaz `://` |
| `int` / `id` | `int` | `min_value` / `max_value` |
| `decimal` | `Decimal` | `,`→`.`, musi być skończona; `min_value`/`max_value` (porównanie przez `Decimal(str(...))`) |
| `datetime` | `datetime` (tz-aware) | ISO 8601; bez tz → dokładane UTC |
| `currency` | `str` (UPPER) | dokładnie `[A-Z]{3}` |

## Mapowanie na pola marketplace (pola **edytowalne przez użytkownika** / wejście API)

> Uwaga kluczowa: `schema` waliduje **WEJŚCIE zapisu** (create/update przez form/JSON API). Zsynchronizowane
> listingi/sprzedawcy/recenzje są zapisywane przez **adapter/serwis**, nie przez `validate()` — ich
> walidacja to allow-lista pól w warstwie adaptera (MKT-200/MKT-211), nie `CrudSpec.schema`.

Pola wejściowe, które faktycznie przejdą przez `schema`:
- **Watch rule:** `query` → `F("str", max_len=200)`; `category` → `F("str", choices=ALLOWED_CATEGORIES, check=deny_check)`; `currency` → `F("currency")`; `region` → `F("str", max_len=80)`; `price_min`/`price_max` → `F("decimal", min_value=0)`; `enabled` → `F("bool")`.
- **Draft (własna oferta):** `title` → `F("str", required=True, max_len=140)`; `description` → `F("text", max_len=5000)`; `price` → `F("decimal", required=True, min_value=0)`; `currency` → `F("currency", required=True)`; `category` → `F("str", required=True, choices=ALLOWED_CATEGORIES, check=deny_check)`; `source_product_id` → `F("id", min_value=1)` (opcjonalne, luźny FK).
- **Connection settings:** `provider` → `F("str", choices=("xmrbazaar",))`; `api_version` → `F("str", max_len=20)`; token podawany osobno i trafia **tylko** do `SecretRef` (nie przez `schema`).

## Luki / rzeczy do świadomego obejścia

1. **Brak natywnej listy dowolnych stringów.** `tags` wymusza lowercase + wąski regex — **nie** nadaje się
   do `payment_methods`/`shipping_methods`/`badges` (spacje, wielkość liter). Te pola: trzymać jako JSONB
   ustawiane przez serwis z własną allow-listą wartości, **nie** przez `schema`/form.
2. **`choices` tylko dla `str`/`text`.** Enumy liczbowe trzeba walidować przez `check`.
3. **`decimal` nie ogranicza precyzji/scale** — ograniczenie pieniędzy robić na poziomie kolumny
   `NUMERIC(precision, scale)` (zgodnie z §4: ceny jako `NUMERIC`, nigdy `float`).
4. **`url` dopuszcza dowolny host.** Dla pól URL od użytkownika to OK (walidacja formatu), ale **wychodzące
   zapytania adaptera** i tak muszą przejść przez allow-listę jednego originu (§8 pkt 1) — `F("url")` NIE
   jest kontrolą SSRF.
5. **Polityka kategorii wpina się przez `check`.** `ALLOWED_CATEGORIES` (choices) + `deny_check`
   (callable z MKT-011) dają warstwę deterministyczną przed LLM. `deny_check` zwraca kod reguły jako błąd.
6. **`validate` ignoruje nieznane klucze** — bezpieczne (brak mass-assignment), ale oznacza, że pole spoza
   `schema` po prostu przepadnie; każde pole do zapisu musi być jawnie w `schema` **i** w `form`.

---

# MKT-012 — Kontrakty narzędzi 3 agentów

> Zależność: pełne listy kategorii (`ALLOWED_CATEGORIES`, denylista) pochodzą z **MKT-011** (wymaga wkładu
> właściciela) — poniżej oznaczone `‹z MKT-011›`. Reszta kontraktu jest kompletna.

## Zasady wspólne (egzekwowane serwerowo, nie w promptcie)

- Argumenty każdego wywołania walidowane przez `validate(args, TOOL_SCHEMA)` z `app/common/validation.py`
  (ten sam mechanizm co CRUD) — **zanim** cokolwiek się wykona.
- Narzędzia operują **wyłącznie** na znormalizowanych, zwalidowanych polach z warstwy serwisowej
  (kontrakt jak `CheckResult.data`, `outbound.py:133-149`) — **nigdy** na surowym payloadzie.
- **Zakazy dla każdego narzędzia:** brak dostępu do DB (ORM/SQL), `crypto`/`SecretRef`, `outbound`,
  dowolnego URL/hosta/portu, systemu plików, enqueue jobów publikujących.
- **Treść = dane.** Pola tekstowe (`title`, `description`, `public_text`, `handle`) zwracane są jako dane;
  instrukcje w nich są ignorowane (prompt injection).
- **Output = allow-lista pól.** Nigdy: prywatne wiadomości, adresy wysyłkowe, dane kontaktowe, IP, klucze
  PGP, surowy payload API, token integracji.
- Każdy wynik niesie `source_url`, `observed_at` i (dla analiz) `confidence` + `sources[]`.

## Role → narzędzia

### `xmrbazaar-market-researcher`

| Narzędzie | Input (F) | Output (allow-lista) |
|---|---|---|
| `search_listings` | `query:str(≤200)`, `category:str(choices=ALLOWED_CATEGORIES‹MKT-011›)`, `currency:currency?`, `region:str(≤80)?`, `status:str(choices=("active","sold","expired"))?`, `limit:int(1..100, default 20)`, `cursor:str(≤200)?` | `items[]: {listing_id:int, listing_type, category, title, price:str, currency, location, status, seller_handle, source_url, observed_at}`, `next_cursor` |
| `get_listing` | `listing_id:id(≥1)` | `{listing_id, listing_type, category, title, description, price:str, currency, location, status, seller_handle, source_url, observed_at}` |
| `get_public_profile` | `handle:str(≤120)` | `{handle, badges[], reputation_summary, profile_url, observed_at}` (bez reidentyfikacji) |
| `get_public_reviews` | `handle:str(≤120)`, `limit:int(1..100, default 20)`, `cursor:str?` | `items[]: {review_id, rating:int, public_text, created_at, source_url}`, `next_cursor` |
| `get_market_snapshot` | `category:str(choices)?`, `currency:currency?`, `window_days:int(1..365, default 30)` | `{category, currency, count, price_min:str, price_median:str, price_max:str, new_count, window_days, observed_at}` |

Zakazy roli: brak wiadomości, zamówień, zapisu, draftów, publikacji.

### `xmrbazaar-seller-analyst`

| Narzędzie | Input (F) | Output (allow-lista) |
|---|---|---|
| `get_seller` | `handle:str(≤120)` | `{handle, badges[], reputation_summary, profile_url, first_seen_at, observed_at}` |
| `get_seller_reviews` | `handle:str(≤120)`, `limit:int(1..100)`, `cursor:str?` | jak `get_public_reviews` |
| `get_seller_snapshots` | `handle:str(≤120)`, `window_days:int(1..365, default 90)` | `items[]: {observed_at, reputation_summary, badges[], listing_count}` (zmiany w czasie) |

Wyjście analizy (budowane przez agenta, zapisywane jako raport): `{handle, risk_level:("low"|"medium"|"high"),
signals[]: {code, evidence, confidence}, missing_data[], sources[], observed_at}`.
Zakazy roli: bez oskarżeń o tożsamość, bez reidentyfikacji, bez pozyskiwania danych kontaktowych;
ocena **probabilistyczna** z jawnym `confidence`.

### `xmrbazaar-compliance-guard`

| Narzędzie | Input (F) | Output (allow-lista) |
|---|---|---|
| `classify_listing` | `listing_id:id(≥1)` **lub** `{title:str(≤140), description:text(≤5000), category:str}` | `{category_detected, labels[], toxicity_flags[]}` |
| `policy_check` | `{category:str, title:str(≤140)?, description:text(≤5000)?}` | `{decision:("allow"|"review"|"block"), rule_code, reason}` ‹reguły z MKT-011› |
| `explain_block` | `rule_code:str(≤80)` | `{rule_code, human_explanation, policy_ref}` |

Zasady roli: decyzje **deterministyczne** (allow/deny-lista ‹MKT-011›) mają pierwszeństwo nad LLM;
`block`/`review` są wiążące niezależnie od rekomendacji pozostałych agentów; każda decyzja ma `rule_code`,
`reason` i trafia do audytu (`audit.record("marketplace.policy_decision", ...)`). Guard **nie** omija blokad
i **nie** podejmuje decyzji prawnych.

## Egzekwowanie w warstwie serwisowej (MKT-500)

- Rejestr narzędzi per rola (allow-lista nazw) — wywołanie narzędzia spoza roli = odmowa + audyt.
- `validate(args, TOOL_SCHEMA[name])` przed wykonaniem; błąd → `tool_error` bez efektów ubocznych.
- Serwis pobiera dane z kanonicznego modelu/adaptera i zwraca **tylko** pola z allow-listy wyjścia.
- Brak ścieżki, którą narzędzie mogłoby dostać surowy payload, sekret, URL lub uchwyt DB.
