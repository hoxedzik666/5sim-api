# 02 — Merchant bot Telegram (`HUB_ROLE=bot`) — projekt szczegółowy

> **Status: PROJEKT, bez kodu (2026-12-13).** Rozwija §8 projektu nadrzędnego
> `docs/superpowers/specs/2026-12-12-xmr-payment-gateway-design.md` (rewizja 2; dalej „MS”), z uwzględnieniem
> §7.3–7.4 (fulfillment, link), §14 (zagrożenia) i §20 (rejestr przeglądu). Żaden plik aplikacji nie został
> zmieniony, nic nie zainstalowano. Odwołania `plik:linia` dotyczą **drzewa roboczego z 2026-12-13**
> (część plików ma niezacommitowane zmiany właściciela, np. `app/jobs/core.py`, `app/models.py`).
>
> Poza zakresem: dostęp do węzła Monero (decyzja właściciela 2026-12-13: na razie bez własnego `monerod`;
> projektuje to kto inny), adapter MoneroPay, ledger, maszyny stanów faktury/zamówienia (MS §5–7).
> Ten dokument definiuje **kontrakty**, których bot od nich potrzebuje (§11).

---

## 0. Streszczenie decyzji

1. Trzeci proces tej samej aplikacji: `HUB_ROLE=bot`, komenda `flask bot run`, bez blueprintów HTTP.
2. Transport: `getUpdates` (long poll 25 s) przez `outbound.telegram_call` z dwiema małymi zmianami:
   timeout jako krotka `(connect, read)` i opcjonalny upload multipart (`files=`); błędy zwracają
   `error_code` i `retry_after`.
3. Jedna instancja: lock w Redis (TTL 60 s, odnawiany co ≤ 20 s, WATCH/MULTI zamiast Lua) **plus** fencing
   token w Postgresie (`bot_runner_state.fence`) sprawdzany jako pierwsza instrukcja każdej transakcji.
   Offset w tej samej transakcji co efekty update'u → efekty w bazie dokładnie raz.
4. Bot **nie rozmawia z MoneroPay** — fakturę otwiera job `payments.open_invoice` w workerze (rozbieżność R-2
   z MS §13). Bot nie potrzebuje sieci `payments` ani `MONEROPAY_URL`.
5. Komunikaty asynchroniczne: job `bot.notify(order_id, event)`; renderuje zawsze **aktualny stan z bazy**,
   serializowany per zamówienie blokadą doradczą Postgresa. Edycje są ciche (Telegram nie powiadamia
   o edycji), więc zdarzenia wymagające uwagi klienta wysyłają **nową** wiadomość.
6. QR jako PNG **bez nowej zależności**: `qrcode.get_matrix()` + ~30 linii kodera PNG na `zlib`/`struct`
   (zamiast `pypng`, D-6). Fallback, gdy właściciel odrzuci oba: sam tekst + URI `monero:`.
7. Teksty przez nowy `i18n.t_for(lang, key, **kw)` (dzisiejsze `t()` wymaga kontekstu żądania).
8. Limity przez `ratelimit.hit` z nowym trybem `fixed=True` (dzisiejsze `hit` przesuwa okno przy każdym
   trafieniu — dla „10 zamówień/h” to blokada na stałe przy regularnym ruchu).

---

## 1. Okablowanie procesu

### 1.1 `app/config.py`

Stan dziś: `HUB_ROLES = ("panel", "shop")` (`app/config.py:48`), `HUB_ROLE` z env (`:88`), `PUBLIC_BASE_URL`
(`:91`), `validate()` sprawdza `SECRET_KEY`, debug i rolę (`:121-131`). `TestConfig.HUB_ROLE = "panel"` (`:136`).

Zmiany (addytywne):

```python
HUB_ROLES = ("panel", "shop", "bot")

class Config:
    # MS §2: definiowane przez moduł payments; tu tylko użycie
    PAYMENTS_ENABLED = _bool("PAYMENTS_ENABLED", False)

    def validate(self) -> None:
        ...  # istniejące kontrole bez zmian
        if self.PAYMENTS_ENABLED or self.HUB_ROLE == "bot":
            # worker (bot.notify) i bot budują linki bez kontekstu żądania (delivery.py:319-321)
            if not self.PUBLIC_BASE_URL:
                raise RuntimeError("PUBLIC_BASE_URL is required when payments or the bot are enabled")
            if self.APP_ENV == "production" and not self.PUBLIC_BASE_URL.startswith("https://"):
                raise RuntimeError("PUBLIC_BASE_URL must use https:// in production")
        if self.HUB_ROLE == "bot":
            if not self.APP_ENCRYPTION_KEY:
                raise RuntimeError("APP_ENCRYPTION_KEY is required for HUB_ROLE=bot (bot token is a SecretRef)")
            self.SESSION_COOKIE_NAME = "hub_bot_session"   # bot nie ma sesji; nazwa tylko dla porządku
```

Brak nowych zmiennych środowiskowych bota — parametry pętli są stałymi w `app/bot/runner.py` (§3.1).
`.docs/instructions.md`: opis `HUB_ROLE=bot`, wymóg `PUBLIC_BASE_URL` (https) i minimalnego `env_file` (§1.5).

### 1.2 `app/modules/__init__.py` — `register_all`

Dziś: import handlerów jobów dla obu ról (`app/modules/__init__.py:14-16`), gałąź `shop` z trzema
blueprintami (`:23-29`), reszta = panel. Dodać na początku, po imporcie handlerów:

```python
    if app.config.get("HUB_ROLE") == "bot":
        # Bez blueprintów: proces nie słucha HTTP. Handlery są potrzebne, bo bot tworzy joby
        # (`create_job` odrzuca nieznany typ, core.py:78-80).
        return
```

`site.register_jinja(app)` (`:21`) dla bota zbędne — gałąź `bot` stoi przed nim.

### 1.3 CLI `flask bot run`

Wzorzec: grupa `jobs` w `_register_cli` (`app/__init__.py:172-209`) — lazy importy wewnątrz komendy,
`from app.jobs import handlers  # noqa: F401` (`:180`, `:201`). Dodać grupę lustrzaną:

```python
    @app.cli.group("bot")
    def bot_cli():
        """Telegram merchant bot (HUB_ROLE=bot)."""

    @bot_cli.command("run")
    @click.option("--once", is_flag=True, help="One poll cycle, then exit (debugging, smoke tests).")
    def bot_run(once: bool):
        """Long-poll Telegram and serve the merchant bot. Exactly one instance processes updates."""
        if app.config["HUB_ROLE"] != "bot":
            raise click.ClickException("set HUB_ROLE=bot for this process")
        from app.bot.runner import Runner
        from app.jobs import handlers  # noqa: F401

        raise SystemExit(Runner(app).run(once=once))

    @bot_cli.command("status")
    def bot_status():
        """Print fence, offset age and heartbeat age. Never prints the token or chat data."""
```

`bot status` czyta `bot_runner_state` (§3.2) i `app_settings['bot.*']`; wypisuje tylko liczby i daty.

### 1.4 Uruchamianie

- `scripts/run_local.sh`: nowy tryb `bash scripts/run_local.sh bot` → `HUB_ROLE=bot exec "$PY" -m flask bot run`
  (wzorem trybu `shop`, `scripts/run_local.sh:19-21`); **nie** w trybie domyślnym `all` (wymaga tokenu).
- Compose (`docker-compose.payments.yml`, właściciel: infra): usługa `bot`, `command: ["flask","bot","run"]`,
  `healthcheck: disable: true` jak `worker`/`scheduler` (`docker-compose.yml:69-70,92-93`) — zdrowie mierzy
  heartbeat w bazie (§3.7), `stop_grace_period: 20s`.

### 1.5 Minimalne środowisko procesu bota

`POSTGRES_*`, `REDIS_*`, `APP_ENCRYPTION_KEY` (odszyfrowanie tokenu i adresów zwrotu), `PUBLIC_BASE_URL`,
`HUB_ROLE=bot`, **`FLASK_SECRET_KEY`** (wymagany przez `validate()`, `app/config.py:122-123`; bot nie używa
sesji ani CSRF, więc dostaje **własną losową wartość**, nie klucz panelu), `PAYMENTS_ENABLED`, sieć Monero
(§6.3). Bez `MONEROPAY_URL`, SMTP, 5SIM, `TELEGRAM_API_ID/HASH`. Uwaga: `APP_ENCRYPTION_KEY` otwiera też
payloady magazynu — ryzyko B-1 w §13.

---

## 2. Transport Telegram — `app/services/outbound.py`

### 2.1 Stan dziś

`telegram_call(token, method, payload=None, timeout=None) -> CheckResult` (`app/services/outbound.py:119-130`):
- `POST https://api.telegram.org/bot<token>/<method>` z `json=payload` (`:123`), sesja z `max_redirects=3`
  (`:51-55`) — **przekierowania są śledzone** (domyślne `allow_redirects=True` dla `post`);
- timeout jedna liczba, domyślnie `OUTBOUND_TIMEOUT_SEC=10` (`app/config.py:112`);
- wyjątki `requests`/`ValueError` → `CheckResult(False, None, None, <nazwa typu>)` przez `_scrub(..., token)`
  (`:125-126`, `:39-42`) — token nie wycieka (test `tests/test_secrets.py:90-103`);
- `ok=false` → `message = description` oczyszczony z tokenu (`:130`); **gubi `error_code` i
  `parameters.retry_after`**, więc wywołujący nie odróżni 429/403/409/400;
- brak `_check_destination` — host jest stałą `TELEGRAM_API` (`:21`), więc SSRF nie dotyczy; token trafia
  do ścieżki URL bez walidacji formatu;
- tylko JSON — brak uploadu pliku (`sendPhoto` z PNG wymaga multipart).

### 2.2 Minimalna zmiana (kompatybilna wstecz)

```python
TelegramTimeout = float | tuple[float, float]
_TG_TOKEN = re.compile(r"^\d{5,16}:[A-Za-z0-9_-]{30,64}$")
_TG_METHOD = re.compile(r"^[A-Za-z]{3,40}$")

def telegram_call(token: str, method: str, payload: dict[str, Any] | None = None,
                  timeout: TelegramTimeout | None = None, *,
                  files: dict[str, tuple[str, bytes, str]] | None = None) -> CheckResult:
    timeout = timeout or current_app.config["OUTBOUND_TIMEOUT_SEC"]
    if not _TG_TOKEN.match(token or "") or not _TG_METHOD.match(method):
        return CheckResult(False, None, None, "invalid_token_or_method")
    url = f"{TELEGRAM_API}/bot{token}/{method}"
    try:
        if files:
            # multipart: zagnieżdżone pola (reply_markup) Telegram przyjmuje jako JSON-string
            data = {k: (json.dumps(v) if isinstance(v, (dict, list)) else str(v)) for k, v in (payload or {}).items()}
            resp = _session().post(url, data=data, files=files, timeout=timeout, allow_redirects=False)
        else:
            resp = _session().post(url, json=payload or {}, timeout=timeout, allow_redirects=False)
        body = resp.json()
    except (requests.RequestException, ValueError) as exc:
        return CheckResult(False, None, None, _scrub(type(exc).__name__, token))
    ...
    if body.get("ok"):
        return CheckResult(True, resp.status_code, latency, "ok", data=body.get("result"))
    params = body.get("parameters") if isinstance(body.get("parameters"), dict) else {}
    return CheckResult(False, resp.status_code, latency, _scrub(str(body.get("description", "error")), token),
                       data={"error_code": _int_or_none(body.get("error_code")),
                             "retry_after": _int_or_none(params.get("retry_after"))})
```

- `allow_redirects=False`: Telegram nie przekierowuje; przekierowanie = anomalia, a URL zawiera token.
- `data` przy błędzie: dziś żaden wywołujący nie czyta `data` przy `ok=False` (sprawdzone: `handlers.py:43`,
  `outbound.py:161`) — zmiana bezpieczna.
- `getUpdates` woła z `timeout=(5, POLL_TIMEOUT_S + 10)` → `(5, 35)`.
- Sesja per wywołanie (`_session()`) oznacza nowy handshake TLS co ~25 s — akceptowalne; ewentualna
  optymalizacja (sesja trzymana przez runner) później, po pomiarze.
- Rozmiar odpowiedzi: `getUpdates` z `limit=50`; bez dodatkowego limitu bajtów (host zaufany, TLS).

### 2.3 Cienki klient bota — `app/bot/telegram.py`

```python
@dataclass(frozen=True)
class TgResult:
    kind: Literal["ok", "not_modified", "retry_after", "blocked", "not_found", "bad_request",
                  "unauthorized", "conflict", "webhook_active", "network", "server"]
    data: Any = None
    retry_after: int | None = None

class BotApi:
    def __init__(self, token: str) -> None: ...
    def get_updates(self, offset: int | None, timeout_s: int) -> TgResult        # limit=50, allowed_updates
    def send_message(self, chat_id: int, msg: Rendered) -> TgResult
    def edit_message_text(self, chat_id: int, message_id: int, msg: Rendered) -> TgResult
    def send_photo(self, chat_id: int, png: bytes, caption: str) -> TgResult     # files={"photo": ("qr.png", png, "image/png")}
    def delete_message(self, chat_id: int, message_id: int) -> TgResult
    def answer_callback(self, callback_id: str, text: str = "") -> TgResult       # text ≤ 200 znaków
    def get_me(self) -> TgResult
    def set_my_commands(self, lang: str) -> TgResult
```

Klasyfikacja (`classify(CheckResult) -> TgResult`):

| Warunek | `kind` | Reakcja |
|---|---|---|
| `ok` | `ok` | — |
| 400 + opis zawiera `message is not modified` | `not_modified` | traktować jak sukces |
| 400 + `message to edit not found` / `message can't be edited` / `message to delete not found` | `not_found` | edycja → wyślij nową wiadomość; delete → ignoruj |
| 400 inne | `bad_request` | błąd programisty: log (bez treści), bez retry |
| 401 | `unauthorized` | token odwołany: alert, przerwa 300 s |
| 403 | `blocked` | `bot_customers.blocked = true`, bez retry |
| 409 + `webhook is active` | `webhook_active` | alert, przerwa 300 s; **bez** automatycznego `deleteWebhook` |
| 409 inne (`terminated by other getUpdates request`) | `conflict` | inny poller z tym tokenem: backoff 10 s, alert po 3 kolejnych |
| 429 | `retry_after` | `retry_after` z `parameters` (domyślnie 5) |
| `status_code is None` (wyjątek transportu) | `network` | backoff wykładniczy |
| ≥ 500 | `server` | backoff wykładniczy |

Każda wysyłka używa `parse_mode="HTML"` i `link_preview_options={"is_disabled": true}` (Bot API ≥ 7.0;
nie stare `disable_web_page_preview`). Wiadomość z linkiem `/d/` dodatkowo `protect_content=true`
(brak przekazywania i zapisu w kliencie — utrudnia przypadkowe udostępnienie).

### 2.4 Kod QR jako PNG (D-6)

`qrcode` w projekcie generuje tylko SVG (`requirements.txt:14`, `app/common/auth.py:131-134`);
`qrcode.image.pure.PyPNGImage` wymaga `pypng` (sprawdzone w `.venv`: `pure.py` importuje `PngWriter`).
Telegram nie przyjmuje SVG jako zdjęcia.

| Wariant | Opis | Ocena |
|---|---|---|
| **A. Koder PNG na stdlib (rekomendowany)** | `qr = qrcode.QRCode(error_correction=M, box_size=1, border=4)`; `qr.get_matrix()` (`qrcode/main.py:515`) → bitmapa 8-bit grayscale (każdy moduł `box`×`box` px), filtr 0 na wiersz, `zlib.compress`, chunki `IHDR/IDAT/IEND` z `zlib.crc32`. ~30 linii w `app/bot/qr.py`, zero zależności. | D-6 przestaje być potrzebne |
| B. `pypng` | `qrcode.make(uri, image_factory=PyPNGImage)` | nowa zależność (D-6 jak w MS) |
| C. Fallback bez obrazu | faktura zawiera adres i kwotę w `<code>` (stuknięcie = kopiuj) oraz `monero:` URI w `<code>`; brak `sendPhoto` | zawsze dostępny; włączany automatycznie, gdy generowanie PNG rzuci wyjątek |

Szkic A:

```python
def qr_png(data: str, box: int = 8, border: int = 4) -> bytes:
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, box_size=1, border=border)
    qr.add_data(data); qr.make(fit=True)
    matrix = qr.get_matrix()                       # True = moduł ciemny, z ramką
    size = len(matrix) * box
    raw = bytearray()
    for row in matrix:
        line = b"".join((b"\x00" if dark else b"\xff") * box for dark in row)
        raw += (b"\x00" + line) * box              # bajt filtra 0 + piksele, powtórzone box razy
    def chunk(tag: bytes, body: bytes) -> bytes:
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 0, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9)) + chunk(b"IEND", b""))
```

Treść QR: `monero:<adres>?tx_amount=<kwota>` (schemat URI Monero; kwota jak w §5.4). ~57 modułów × 8 px ≈ 456 px,
kilka KB po kompresji; Telegram przekompresuje do JPEG — przy tym rozmiarze QR pozostaje czytelny
(weryfikacja ręczna telefonem w fazie 6B, bo test automatyczny nie zdekoduje QR bez nowej biblioteki).

---

## 3. Runner — `app/bot/runner.py`

### 3.1 Stałe

```python
POLL_TIMEOUT_S = 25            # getUpdates timeout (MS §8.2)
HTTP_TIMEOUT = (5, 35)         # connect, read
POLL_LIMIT = 50
LOCK_TTL_MS = 60_000
LOCK_RENEW_EVERY_S = 10        # sprawdzane przed pollem i między update'ami; max przerwa ≈ 35 s + 1 update < 60 s
BACKOFF_MAX_S = 60
SETTINGS_REFRESH_S = 60
ALLOWED_UPDATES = ["message", "callback_query"]
```

Klucze Redis z przestrzenią instalacji (jak kolejka RQ, `app/config.py:32-37`): `ns = config["RQ_QUEUE"]`,
np. `bot:{ns}:lock`, `bot:{ns}:conv:{uid}`. Bez tego dwie instalacje na jednym Redisie dzieliłyby lock i limity.

### 3.2 Stan w bazie — nowa tabela `bot_runner_state` (rozbieżność R-8)

| Kolumna | Typ | Uwagi |
|---|---|---|
| `id` | `smallint PK CHECK (id = 1)` | singleton, wiersz wstawiany przez migrację |
| `fence` | `bigint NOT NULL DEFAULT 0` | fencing token |
| `update_offset` | `bigint NULL` | następny `offset` dla `getUpdates` |
| `holder` | `varchar(64) NULL` | `hostname:pid:uuid4[:8]` — bez danych wrażliwych |
| `acquired_at`, `heartbeat_at` | `timestamptz NULL` | |
| `last_error` | `varchar(40) NOT NULL DEFAULT ''` | kod (`network`, `conflict`, `unauthorized`…), nigdy opis |

### 3.3 Lock + fencing

```
acquire():   SET bot:{ns}:lock <instance_id> NX PX 60000                 → False: czekaj 5–10 s (jitter)
             TX: UPDATE bot_runner_state SET fence = fence + 1, holder = :me, acquired_at = now()
                 WHERE id = 1 RETURNING fence, update_offset            → self.fence, self.offset
renew():     WATCH key; GET == me ? MULTI; PEXPIRE key 60000; EXEC : UNWATCH → False
release():   WATCH key; GET == me ? MULTI; DEL key; EXEC
```

WATCH/MULTI zamiast skryptu Lua — `fakeredis` w testach nie ma `lupa` (sprawdzone w `.venv`), a semantyka
compare-and-set jest ta sama. Błąd Redisa przy `renew` = utrata locka (fail-closed): runner przestaje
przetwarzać i wraca do `acquire()`.

**Fencing** (MS §8.2, S-12): każda transakcja runnera zaczyna się od

```sql
UPDATE bot_runner_state SET update_offset = :next, heartbeat_at = now() WHERE id = 1 AND fence = :my_fence
```

`rowcount == 0` → `LostFence`: rollback, porzucenie locka, powrót do `acquire()`. Ta instrukcja bierze blokadę
wiersza, więc nowy właściciel (który w `acquire()` robi `fence + 1`) czeka na koniec transakcji starego —
transakcje linearyzują się na tym wierszu; po inkrementacji stary poller nie zapisze już nic. Fencing chroni
**efekty w bazie**; wysyłek do Telegrama nie da się ogrodzić — w najgorszym razie użytkownik dostanie jedną
zdublowaną odpowiedź ekranową (bez skutków biznesowych).

### 3.4 Pętla

```python
def run(self, once=False) -> int:
    self._install_signals()                              # SIGTERM, SIGINT
    while not self.stop.is_set():
        cfg = self._settings()                           # bot.enabled, bot.integration_id; cache 60 s
        if not cfg.enabled or not cfg.token:
            self._release(); self._sleep(30); continue
        if not self.lock_held and not self._acquire():
            self._sleep(jitter(5, 10)); continue
        if not self._renew_if_due():
            self._lost(); continue
        res = self._poll(self.offset)                    # in_poll=True na czas wywołania
        if res.kind != "ok":
            self._on_poll_error(res); continue
        self.backoff.reset()
        for upd in sorted(_valid(res.data), key=lambda u: u["update_id"]):
            if self.stop.is_set() or not self._renew_if_due():
                break
            self._process(upd)                           # §3.5; przesuwa self.offset dopiero po COMMIT
        self._heartbeat()                                # TX z warunkiem fence (wykrywa utratę także w ciszy)
        if once: break
    self._release(); return 0
```

`offset=None` przy pierwszym starcie (Telegram oddaje oczekujące ≤ 24 h). `_valid` odrzuca element bez
całkowitego `update_id`; offset i tak przesuwa się za największy poprawny `update_id` z partii.

### 3.5 Przetwarzanie jednego update'u (dokładnie raz w bazie)

```python
def _process(self, upd):
    nxt = upd["update_id"] + 1
    try:
        with tx():                                        # jedna transakcja
            self._fence_update(nxt)                       # §3.3, pierwsza instrukcja
            fresh = db.session.execute(text(
                "INSERT INTO bot_updates (update_id, received_at) VALUES (:u, now()) "
                "ON CONFLICT DO NOTHING RETURNING update_id"), {"u": upd["update_id"]}).first()
            outcome = router.handle(upd) if fresh else Outcome.empty()   # bez commitów w środku
        # COMMIT
    except LostFence:
        self._lost(); return
    except (OperationalError, LimiterUnavailable):
        db.session.rollback(); self.backoff.sleep(); raise _RetryBatch   # offset nie ruszony
    except Exception:
        db.session.rollback()
        log.exception("bot update failed", extra={"update_id": upd["update_id"]})   # bez treści update'u
        with tx():                                        # trujący update: odnotuj i idź dalej
            self._fence_update(nxt); _insert_bot_update(upd["update_id"])
        outcome = Outcome.error_reply(upd)                # bot.error
    self.offset = nxt
    self._deliver(outcome)                                # wysyłki + hooki po commicie (§3.6)
```

- Router i serwisy wołane z routera **nie commitują** (wymóg dla `orders.*`, `refunds.*`, §11).
- `Outcome` = lista odpowiedzi (`Reply(method, chat_id, message_id?, Rendered)`), `answer_callback`, joby do
  `push()` i hooki (`refresh_invoice_message(order_id)`).
- Kolejność po commicie: `answer_callback` → odpowiedzi ekranowe → hooki → `push(job)` (push **po** edycji
  ekranu, żeby worker nie wyprzedził runnera — §6.4).
- Awaria między COMMIT a wysyłką: brak odpowiedzi na to kliknięcie (użytkownik klika ponownie); job
  `queued` bez pusha podnosi sweeper (§11, rozbieżność R-12).

### 3.6 Wysyłka odpowiedzi

- `retry_after ≤ 5 s` → jedno ponowienie po odczekaniu; większe → odpowiedź porzucona (log `bot.reply_dropped`);
  pętla nie śpi minutami z powodu jednego czatu.
- `blocked` → `UPDATE bot_customers SET blocked = true WHERE telegram_user_id = :u` (osobna mała TX).
- `not_found` przy edycji → `send_message` zamiast edycji.
- `network`/`server` → bez ponowień (odpowiedź ekranowa jest odtwarzalna kliknięciem).

### 3.7 Heartbeat, alerty, zamknięcie

- `_heartbeat()` po każdym pollu (także pustym): `UPDATE … SET heartbeat_at = now() WHERE fence = :f`.
- Nowy job systemowy **`bot.watchdog`** (`SYSTEM_JOBS`, `app/jobs/scheduler.py:16-17`, okres 120 s): gdy
  `bot.enabled` i `heartbeat_at < now() − 180 s` → `notify.open_alert("bot", None, …, "critical")`; świeży
  heartbeat → `resolve_alerts("bot", None)`. Alerty runnera (401, webhook, konflikt) — źródło `bot_runtime`.
- Retencja: `maintenance.prune` (`app/jobs/handlers.py:166`) dopisuje
  `DELETE FROM bot_updates WHERE received_at < now() - interval '7 days'` (Telegram trzyma update'y 24 h).
- **Sygnały:** handler ustawia `stop` (`threading.Event`); gdy `in_poll` — rzuca `_Interrupt`, co przerywa
  blokujący odczyt gniazda (PEP 475 nie wznawia wywołania, gdy handler rzuci wyjątek). Poza pollem tylko flaga:
  bieżący update kończy się normalnie (wyjątek w środku transakcji byłby gorszy). Przerwany poll jest
  bezpieczny — offset nie został potwierdzony, Telegram odda te same update'y następnemu pollerowi.
  Na koniec `release()` locka. 20 s `stop_grace_period` wystarcza.
- **Backoff** (`network`, `server`, błąd bazy): `min(60, 2**n) × U(0.8, 1.2)` s, reset po udanym pollu;
  sen przez `stop.wait(delay)` (przerywalny). `retry_after` z `getUpdates` → dokładnie tyle.
- Start: `getMe` (weryfikacja tokenu, zapis `bot_username` w `integration.attributes` jak w
  `handlers.py:43-46`), `setMyCommands` dla `pl` i `en` (best effort).

### 3.8 Tylko czaty prywatne, tożsamość, klient

Dla każdego update'u (w routerze, przed czymkolwiek innym):

1. `message`: `chat.type == "private"` i `from.id == chat.id`; `callback_query`: `message.chat.type == "private"`
   i `from.id == message.chat.id`. `from.is_bot` → ignoruj.
2. Grupa/supergrupa: odpowiedź `bot.private_only` **najwyżej raz na godzinę na czat** (limit `bot:{ns}:grp:{chat}`,
   1/3600); kanał: ignoruj. Callback z grupy: `answer_callback(bot.private_only)`.
3. Upsert klienta: `INSERT INTO bot_customers (telegram_user_id, language, last_seen_at) … ON CONFLICT
   (telegram_user_id) DO UPDATE SET blocked = false, last_seen_at = now() WHERE bot_customers.last_seen_at <
   now() - interval '5 minutes' OR bot_customers.blocked` — mniej zapisów; język tylko przy wstawieniu
   (`language_code` zaczyna się od `pl` → `pl`, inaczej `en`), później `/lang`.
4. Logi: `bot_customer.id` (wewnętrzne), typ update'u, kod akcji, długość tekstu. Nigdy `telegram_user_id`,
   treść wiadomości, adres zwrotu, `callback_data` w całości.

---

## 4. Router, gramatyka `callback_data`, ekrany

### 4.1 Gramatyka

```
callback_data := "v1:" ACTION ":" ARG          (≤ 64 bajty; najdłuższe realne: "v1:ords:" + 16 = 24 B)
pre-regex     := ^v1:([a-z]{2,4}):([A-Za-z0-9-]{1,16})$
```

| `ACTION` | `ARG` (regex) | Znaczenie |
|---|---|---|
| `home` | `-` | menu główne |
| `hlp` | `-` | pomoc |
| `lng` | `pl\|en` | zmiana języka |
| `cat` | `\d{1,2}` | strona katalogu |
| `prd` | `\d{1,9}` | karta produktu (id) |
| `buy` | `\d{1,9}` | podsumowanie zakupu |
| `cfm` | `\d{1,9}` | potwierdzenie zakupu → zamówienie |
| `ords` | `\d{1,2}` | lista moich zamówień |
| `ord` | `REF` | szczegóły zamówienia |
| `ref` | `REF` | odśwież status faktury |
| `cnl` | `REF` | pytanie „anulować?” |
| `cny` | `REF` | anulowanie potwierdzone |
| `rfa` | `REF` | start wpisywania adresu zwrotu |
| `rfy` | `REF` | zapisz podany adres zwrotu |
| `rlk` | `REF` | wyślij link ponownie |

`REF := [A-Z0-9-]{4,16}` (format `public_ref` z MS §5, np. `HB-7KQ2M9`). Prefiks `v1` pozwala zmienić format
bez interpretowania starych przycisków: nieznana wersja/akcja/argument → `answer_callback(bot.stale)`.
`callback_data` to dane od klienta (zmodyfikowany klient może wysłać cokolwiek) — każda akcja ponownie
sprawdza uprawnienia i stan w bazie.

**Identyfikatory produktów w `callback_data`.** MS §8.2 zabrania sekwencyjnych id — to dotyczy zamówień
(IDOR). Produkty widoczne w bocie są publiczne; każda akcja `prd/buy/cfm` sprawdza
`bot_visible ∧ is_active ∧ price_usd IS NOT NULL ∧ kind ∈ BOT_KINDS`, więc ukryty produkt odpowiada
`bot.not_found`. Id ujawnia najwyżej liczbę produktów (rozbieżność R-11).

**Własność zamówienia (IDOR):** akcje z `REF`:
`order = orders.find_by_ref(ref)`; jeśli `order is None or order.channel != "telegram" or
order.bot_customer.telegram_user_id != from.id` → `bot.not_found` (ta sama odpowiedź co dla nieistniejącego —
bez potwierdzania istnienia).

### 4.2 Komendy

| Komenda | Ekran |
|---|---|
| `/start` | powitanie + menu; `/start p<id>` (deep link ze sklepu, `^p(\d{1,9})$`) → karta produktu |
| `/catalog` | katalog, strona 0 |
| `/orders` | moje zamówienia |
| `/help` | pomoc (komendy, prywatność, kontakt) |
| `/lang` | wybór języka |
| `/cancel` | przerwanie kroku rozmowy (adres zwrotu) |

Parser: `^/([a-z]{2,10})(?:@([A-Za-z0-9_]{5,32}))?(?:\s+(\S{1,64}))?$`; sufiks `@nazwa` musi równać się
`bot_username`, inaczej ignoruj. Tekst > 4096 znaków lub niepasujący, poza krokiem rozmowy → `bot.unknown`
(najwyżej raz na minutę: klucz `bot:{ns}:unk:{uid}`, 1/60). Inne typy wiadomości (zdjęcia, naklejki) → to samo.

### 4.3 Ekrany i stan, który czytają

| Ekran | Czyta | Klawiatura |
|---|---|---|
| Menu (`/start`, `home`) | `bot_customers.language`; `app_settings['bot.welcome_pl'/'bot.welcome_en']` (puste → `bot.welcome`); `bot.sales_enabled` | [Katalog `cat:0`] [Moje zamówienia `ords:0`] [Pomoc `hlp:-`] |
| Katalog (`cat:n`) | `products` z warunkiem §4.1, `ORDER BY name, id`, 8 na stronę; dostępność jak `shop.catalog()` (`app/services/shop.py:35-48`: `STOCKED_KINDS` + istnienie `available`) — tylko tak/nie, nigdy liczba sztuk | 1 produkt = 1 wiersz `prd:<id>`; [‹ `cat:n-1`] [› `cat:n+1`]; [Menu] |
| Produkt (`prd:id`) | `name`, `shop_description` (escape, ≤ 800 znaków), `price_usd`, `ui_helpers.xmr_price()` (`app/common/ui_helpers.py:231-244`, ≈ 4 miejsca, data kursu), dostępność | [Kup za XMR `buy:id`] (tylko gdy dostępny i `sales_enabled`) [Wstecz `cat:0`] |
| Podsumowanie (`buy:id`) | jw. + `payments.invoice_ttl_min` | [Potwierdź `cfm:id`] [Anuluj `cat:0`] |
| Tworzenie (`cfm:id`) | wynik `orders.create_bot_order` (§4.4) | brak (usunięta, by nie klikać dwa razy) |
| Faktura (edytowana wiadomość podsumowania) | `orders.bot_view(order)` (§11): ref, adres, kwota, `expires_at`, status faktury, konfirmacje | [Odśwież `ref:REF`] [Anuluj `cnl:REF`] — tylko w stanach bez wpłaty; po wpłacie tylko [Odśwież] |
| Anulować? (`cnl:REF`) | status zamówienia | [Tak, anuluj `cny:REF`] [Wróć `ord:REF`] |
| Moje zamówienia (`ords:0`) | 10 ostatnich `orders` klienta (`(bot_customer_id, created_at)` — indeks z MS §5) | 1 zamówienie = 1 wiersz `ord:REF`; [Menu] |
| Zamówienie (`ord:REF`) | `bot_view`; link: `delivery_links.status` (bez tokenu) | wg stanu: [Odśwież] / [Wyślij link ponownie `rlk:REF`] (gdy `fulfilled` i link `active`) / [Podaj adres zwrotu `rfa:REF`] (gdy wolne `refund_liability > 0` i zwrot nie zatwierdzony) |
| Pomoc | `app_settings['bot.support_contact']` (tekst, escape) | [Menu] |

Wszystkie ekrany z callbacków to **edycja** wiadomości, z której kliknięto (bez spamowania czatu);
komendy wysyłają nową wiadomość.

### 4.4 Zakup (`buy` → `cfm`)

1. `buy:id`: sprawdzenie produktu; podsumowanie: **wiążąca jest cena USD**; kwota XMR jest „≈” i ustala ją
   dopiero faktura (kurs i kwota zamrożone na fakturze, MS §4.3) na `invoice_ttl_min` (30 min).
2. `cfm:id`:
   - **Wiek podsumowania:** `now − callback_query.message.date > bot.summary_ttl_s` (domyślnie 600) →
     `bot.summary.expired` + [Katalog]. (Callback nie ma własnej daty — data wiadomości z przyciskiem jest
     jedyną wiarygodną; chroni też przed przetwarzaniem starych kliknięć po przestoju.)
   - Limity (§7): akcje/min, zamówienia/h — przed zapisem.
   - `orders.create_bot_order(customer, product_id, external_ref=f"tg:{uid}:{message_id}")` — **bez commita**:
     `SELECT bot_customers … FOR UPDATE` (serializuje klienta), limit 3 otwartych faktur, globalny
     `payments.max_open_invoices`, `max_reserved_pct_per_product`, świeżość kursu (`max_rate_age_s`), rezerwacja
     egzemplarza, `INSERT orders … ON CONFLICT (channel, external_ref) DO NOTHING` (podwójne kliknięcie =
     to samo zamówienie; `UNIQUE(channel, external_ref)` istnieje w MS §5), `create_job("payments.open_invoice",
     {"order_id"}, idempotency_key=f"payments.open_invoice:{order_id}")`, wiersz `bot_order_messages`
     z `invoice_message_id = callback_query.message.message_id`.
   - Odmowy jako wyjątek `OrderRefused(code)` → ekran: `sold_out` → `bot.order.sold_out`, `open_limit` →
     `bot.order.limit_open`, `global_limit`/`product_reserved` → `bot.order.busy`, `rate_stale` →
     `bot.order.rate_unavailable`, `sales_paused` → `bot.paused`.
   - Po COMMIT: `refresh_invoice_message(order_id)` (pokazuje `bot.order.creating`) → `push(job)`.
3. Worker: `payments.open_invoice` → faktura `pending` → `bot.notify(order_id, "invoice_ready")`.

### 4.5 Krok rozmowy: adres zwrotu

Stan w Redis: `bot:{ns}:conv:{uid}` = JSON `{"step": "refund_addr" | "refund_confirm", "ref": "HB-…",
"addr_enc": "<Fernet>"?}`, `EX 600`. Redis niedostępny → `bot.unavailable` (fail-closed); prawdą jest baza,
Redis trzyma tylko stan UI.

```
rfa:REF   → właściciel? wolne refund_liability > 0? zwrot nie approved/sent?
            → SET conv {step: refund_addr, ref} EX 600 → bot.refund.ask (z nazwą sieci)
tekst     → conv.step == refund_addr:
              limit bot:{ns}:rfa:{uid} 5/3600 (fixed) → przekroczony: bot.refund.too_many, DEL conv
              addr = text.strip(); validate_address(addr, network)  (§4.6)
              niepoprawny → bot.refund.invalid (conv zostaje)
              addr ∈ payment_invoices.address → bot.refund.own_address
              ok → SET conv {step: refund_confirm, ref, addr_enc: crypto.encrypt(addr)} EX 600
                   → bot.refund.confirm (pełny adres w <code> do sprawdzenia znak po znaku)
                     [Zapisz rfy:REF] [Wpisz inny rfa:REF]
rfy:REF   → conv.step == refund_confirm i conv.ref == REF (inaczej bot.refund.expired)
            → refunds.submit_customer_address(order, crypto.decrypt(addr_enc), source="customer_bot")  (bez commita)
            → DEL conv → bot.refund.saved
/cancel   → DEL conv → bot.refund.cancelled
```

Adres nigdy w logach, `jobs`, audycie (audyt: `{"order_id", "source"}`), ani w `callback_data`.

### 4.6 Walidacja adresu Monero — `app/services/payments/address.py`

Współdzielona z checkoutem web (`/o/`) i panelem; tu specyfikacja, bo bot jej potrzebuje pierwszy.

- Alfabet base58 Monero `123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz`, kodowanie blokowe:
  8 bajtów ↔ 11 znaków, ostatni blok wg tabeli `[0, 2, 3, 5, 6, 7, 9, 10, 11]`.
- Długość: 95 znaków (standard, subaddress: 1 + 32 + 32 + 4 = 69 B) albo 106 (integrated: +8 B payment id = 77 B).
- Prefiks (varint, 1 bajt) musi należeć do skonfigurowanej sieci:

| Sieć | standard | integrated | subaddress |
|---|---|---|---|
| mainnet | 18 | 19 | 42 |
| stagenet | 24 | 25 | 36 |
| testnet | 53 | 54 | 63 |

- Checksum = pierwsze 4 bajty **Keccak-256** (oryginalny Keccak, **nie** SHA3-256 z `hashlib` — inny padding)
  z `prefiks ‖ spend ‖ view [‖ payment_id]`; porównanie `hmac.compare_digest`.
- Keccak-256: stdlib go nie ma, w `.venv` brak `pycryptodome`/`pysha3` (sprawdzone). Rekomendacja: ~40 linii
  czystego Pythona (Keccak-f[1600], rate 136, padding `0x01…0x80`) z wektorami testowymi
  (`keccak256(b"") = c5d24601…5d85a470`). Alternatywa: zależność `pycryptodome` (`Crypto.Hash.keccak`) —
  decyzja właściciela **D-10**.
- Sieć: z konfiguracji płatności (dokument węzła/płatności; zakładam `current_app.config["MONERO_NETWORK"]`
  ∈ `mainnet|stagenet|testnet`). Bot pokazuje nazwę sieci w prośbie o adres.
- Wynik: `AddressCheck(ok: bool, kind: "standard"|"subaddress"|"integrated"|None, reason: str)`; `reason` to kod
  (`length`, `charset`, `network`, `checksum`), nigdy fragment adresu.

---

## 5. Widoki i teksty

### 5.1 Mechanika

- **`i18n.t_for(lang, key, **kwargs)`** — nowa czysta funkcja w `app/common/i18n.py`; dzisiejsze `t()`
  (`app/common/i18n.py:26-34`) staje się `t_for(current_lang(), key, **kw)`. Powód: `current_lang()` czyta
  `request.cookies` (`:19-23`), czego w procesie bota i w workerze nie ma.
- Escaping: `t_for` jak `t` formatuje argumenty przez `markupsafe.escape` i zwraca `Markup` (`:30-31`).
  Zagnieżdżony wynik `t_for` (np. linia statusu) jest już `Markup`, więc nie zostanie escapowany drugi raz.
  `escape` zamienia `'` na `&#39;` — Telegram HTML akceptuje encje numeryczne oraz `&lt; &gt; &amp; &quot;`.
- Teksty katalogu `bot.*` to zaufany HTML w podzbiorze Telegrama: tylko `<b> <i> <code> <a href>`; żadnych
  surowych `<`/`&`. Test (§10) parsuje każdy klucz `bot.*` w obu językach i odrzuca inne tagi.
- Limity Telegrama: tekst ≤ 4096 znaków (opis produktu przycinany do 800), podpis zdjęcia ≤ 1024, tekst
  `answerCallbackQuery` ≤ 200, etykieta przycisku ≤ 64 (nazwa produktu przycinana do 40 + „…”).
- `link_preview_options.is_disabled = true` we **wszystkich** wiadomościach (nie tylko z `/d/`).
- Sumy kontrolne renderu: `sha256(text + json(keyboard))` w `bot_order_messages.last_render_sha` — identyczny
  render → bez wywołania `editMessageText`.

### 5.2 Formatowanie

- Kwota XMR: `format_xmr(atomic: int) -> str` = `f"{atomic // 10**12}.{atomic % 10**12:012d}"` — arytmetyka
  całkowita, 12 miejsc (MS §4.3), bez `float` i bez kontekstu `Decimal`. Ta sama wartość w tekście, w QR i w URI.
- URI: `monero:{address}?tx_amount={format_xmr(amount)}`.
- Czas: `YYYY-MM-DD HH:MM UTC` + „ok. N min” liczone w chwili renderu.
- Cena USD: `Decimal` z bazy, `format(price, "f")` (2 miejsca z kolumny `NUMERIC(12,2)`).

### 5.3 Nowe klucze i18n (`app/i18n/pl.json` i `app/i18n/en.json`)

`\n` = znak nowej linii w JSON. Wszystkie klucze muszą istnieć w obu plikach
(`tests/test_i18n_and_migrations.py:18-19`).

**Ogólne i menu**

| Klucz | PL | EN |
|---|---|---|
| `bot.welcome` | `Witaj! Tu kupisz produkty za Monero (XMR). Płacisz na jednorazowy adres, a po potwierdzeniu płatności dostajesz jednorazowy link do odbioru.` | `Welcome! Here you can buy products with Monero (XMR). You pay to a one-time address and, once the payment is confirmed, you get a one-time pickup link.` |
| `bot.help` | `<b>Pomoc</b>\n/catalog — katalog\n/orders — moje zamówienia\n/lang — język\n/cancel — przerwij bieżący krok\n\nPrzechowujemy tylko Twój identyfikator Telegram, język i zamówienia. Nie zapisujemy treści wiadomości.` | `<b>Help</b>\n/catalog — catalogue\n/orders — my orders\n/lang — language\n/cancel — stop the current step\n\nWe keep only your Telegram ID, language and orders. Message contents are not stored.` |
| `bot.help.support` | `Obsługa: {contact}. Zawsze podawaj numer zamówienia.` | `Support: {contact}. Always quote your order number.` |
| `bot.private_only` | `Napisz do mnie w prywatnej wiadomości — w grupach nie obsługuję zamówień.` | `Message me privately — I do not handle orders in groups.` |
| `bot.unknown` | `Nie rozumiem. Użyj przycisków albo /help.` | `I did not understand that. Use the buttons or /help.` |
| `bot.rate_limited` | `Za dużo akcji naraz. Spróbuj ponownie za minutę.` | `Too many actions at once. Try again in a minute.` |
| `bot.unavailable` | `Usługa jest chwilowo niedostępna. Spróbuj za kilka minut.` | `The service is temporarily unavailable. Try again in a few minutes.` |
| `bot.error` | `Coś poszło nie tak. Spróbuj ponownie; jeśli to się powtarza, podaj obsłudze numer zamówienia.` | `Something went wrong. Try again; if it keeps happening, give support your order number.` |
| `bot.not_found` | `Nie znaleziono. Wybierz ponownie z listy.` | `Not found. Please pick again from the list.` |
| `bot.stale` | `Ten przycisk jest nieaktualny. Otwórz katalog ponownie.` | `This button is out of date. Open the catalogue again.` |
| `bot.paused` | `Sprzedaż przez bota jest chwilowo wstrzymana.` | `Sales through the bot are paused for now.` |
| `bot.lang.choose` | `Wybierz język:` | `Choose a language:` |
| `bot.lang.changed` | `Język: polski.` | `Language: English.` |

**Przyciski**

| Klucz | PL | EN |
|---|---|---|
| `bot.btn.catalog` | `Katalog` | `Catalogue` |
| `bot.btn.orders` | `Moje zamówienia` | `My orders` |
| `bot.btn.help` | `Pomoc` | `Help` |
| `bot.btn.home` | `Menu` | `Menu` |
| `bot.btn.back` | `Wstecz` | `Back` |
| `bot.btn.prev` | `‹ Poprzednie` | `‹ Previous` |
| `bot.btn.next` | `Następne ›` | `Next ›` |
| `bot.btn.buy` | `Kup za XMR` | `Buy with XMR` |
| `bot.btn.confirm` | `Potwierdź zakup` | `Confirm purchase` |
| `bot.btn.cancel` | `Anuluj` | `Cancel` |
| `bot.btn.refresh` | `Odśwież status` | `Refresh status` |
| `bot.btn.cancel_order` | `Anuluj zamówienie` | `Cancel order` |
| `bot.btn.cancel_yes` | `Tak, anuluj` | `Yes, cancel` |
| `bot.btn.refund_address` | `Podaj adres zwrotu` | `Give a refund address` |
| `bot.btn.refund_save` | `Zapisz ten adres` | `Save this address` |
| `bot.btn.refund_retry` | `Wpisz inny` | `Enter another one` |
| `bot.btn.resend_link` | `Wyślij link ponownie` | `Send the link again` |
| `bot.btn.lang_pl` | `Polski` | `Polski` |
| `bot.btn.lang_en` | `English` | `English` |

**Komendy (`setMyCommands`)**

| Klucz | PL | EN |
|---|---|---|
| `bot.cmd.start` | `Start i menu` | `Start and menu` |
| `bot.cmd.catalog` | `Katalog produktów` | `Product catalogue` |
| `bot.cmd.orders` | `Moje zamówienia` | `My orders` |
| `bot.cmd.help` | `Pomoc i prywatność` | `Help and privacy` |
| `bot.cmd.lang` | `Zmień język` | `Change language` |
| `bot.cmd.cancel` | `Przerwij bieżący krok` | `Stop the current step` |

**Katalog, produkt, podsumowanie, zamówienie**

| Klucz | PL | EN |
|---|---|---|
| `bot.catalog.title` | `<b>Katalog</b> (strona {page} z {pages})` | `<b>Catalogue</b> (page {page} of {pages})` |
| `bot.catalog.empty` | `Katalog jest teraz pusty.` | `The catalogue is empty right now.` |
| `bot.catalog.item` | `{name} — {price} USD` | `{name} — {price} USD` |
| `bot.catalog.item_out` | `{name} — niedostępny` | `{name} — out of stock` |
| `bot.product.card` | `<b>{name}</b>\n\n{description}\n\nCena: <b>{price_usd} USD</b> ({xmr})\nDostępność: {availability}` | `<b>{name}</b>\n\n{description}\n\nPrice: <b>{price_usd} USD</b> ({xmr})\nAvailability: {availability}` |
| `bot.product.xmr_approx` | `≈ {amount} XMR wg kursu z {at}` | `≈ {amount} XMR at the rate from {at}` |
| `bot.product.xmr_unknown` | `kurs XMR chwilowo niedostępny` | `XMR rate temporarily unavailable` |
| `bot.product.available` | `dostępny` | `in stock` |
| `bot.product.unavailable` | `chwilowo niedostępny` | `currently out of stock` |
| `bot.summary` | `<b>Podsumowanie</b>\n\nProdukt: {name}\nCena: <b>{price_usd} USD</b>\n\nPo potwierdzeniu wystawię fakturę: dokładną kwotę XMR według bieżącego kursu i jednorazowy adres. Faktura jest ważna {ttl} min. Zapłać dokładnie podaną kwotę.` | `<b>Summary</b>\n\nProduct: {name}\nPrice: <b>{price_usd} USD</b>\n\nOnce you confirm, I will issue an invoice with the exact XMR amount at the current rate and a one-time address. The invoice is valid for {ttl} min. Pay exactly the amount shown.` |
| `bot.summary.expired` | `To podsumowanie wygasło. Wybierz produkt ponownie, aby zobaczyć aktualną cenę.` | `This summary has expired. Pick the product again to see the current price.` |
| `bot.order.creating` | `Tworzę zamówienie {ref} i fakturę… To potrwa kilka sekund.` | `Creating order {ref} and its invoice… This takes a few seconds.` |
| `bot.order.limit_open` | `Masz już {n} otwarte faktury. Opłać lub anuluj jedną z nich przed kolejnym zamówieniem.` | `You already have {n} open invoices. Pay or cancel one of them before ordering again.` |
| `bot.order.limit_rate` | `Wyczerpano limit zamówień na godzinę. Spróbuj później.` | `You have reached the hourly order limit. Try again later.` |
| `bot.order.sold_out` | `Niestety, ten produkt właśnie się wyprzedał.` | `Sorry, this product has just sold out.` |
| `bot.order.busy` | `Sklep ma teraz zbyt wiele otwartych zamówień. Spróbuj za kilka minut.` | `The shop has too many open orders right now. Try again in a few minutes.` |
| `bot.order.rate_unavailable` | `Nie mogę teraz ustalić kursu XMR. Spróbuj za kilka minut.` | `I cannot get the XMR rate right now. Try again in a few minutes.` |
| `bot.order.detail` | `<b>Zamówienie {ref}</b>\nProdukt: {product}\nCena: {price_usd} USD\nStatus: {status}\nZłożone: {created}` | `<b>Order {ref}</b>\nProduct: {product}\nPrice: {price_usd} USD\nStatus: {status}\nPlaced: {created}` |
| `bot.orders.title` | `<b>Twoje ostatnie zamówienia</b>` | `<b>Your recent orders</b>` |
| `bot.orders.empty` | `Nie masz jeszcze zamówień.` | `You have no orders yet.` |
| `bot.orders.row` | `{ref} · {status}` | `{ref} · {status}` |
| `bot.order_status.awaiting_payment` | `czeka na płatność` | `awaiting payment` |
| `bot.order_status.paid` | `opłacone` | `paid` |
| `bot.order_status.fulfilled` | `dostarczone` | `delivered` |
| `bot.order_status.cancelled` | `anulowane` | `cancelled` |
| `bot.order_status.manual_review` | `w weryfikacji` | `under review` |

**Faktura i statusy (edytowana wiadomość)**

| Klucz | PL | EN |
|---|---|---|
| `bot.invoice` | `<b>Faktura — zamówienie {ref}</b>\n\nZapłać dokładnie:\n<code>{amount}</code> XMR\n\nna adres:\n<code>{address}</code>\n\nPortfel: <code>{uri}</code>\n\nWażna do {expires} (ok. {minutes} min). Wymagane potwierdzenia: {required}.\n\nStatus: {status}` | `<b>Invoice — order {ref}</b>\n\nPay exactly:\n<code>{amount}</code> XMR\n\nto the address:\n<code>{address}</code>\n\nWallet: <code>{uri}</code>\n\nValid until {expires} (about {minutes} min). Confirmations required: {required}.\n\nStatus: {status}` |
| `bot.invoice.closed` | `<b>Zamówienie {ref}</b>\n\nStatus: {status}` | `<b>Order {ref}</b>\n\nStatus: {status}` |
| `bot.invoice.qr_caption` | `Kod QR do zamówienia {ref}. Kwota i adres są w wiadomości wyżej.` | `QR code for order {ref}. The amount and address are in the message above.` |
| `bot.invoice.failed` | `Nie udało się wystawić faktury do zamówienia {ref}. Nic nie zostało pobrane — spróbuj ponownie za chwilę.` | `Could not issue an invoice for order {ref}. Nothing was charged — try again shortly.` |
| `bot.invoice.cancel_confirm` | `Anulować zamówienie {ref}? Jeśli płatność została już wysłana, nie anuluj — poczekaj, aż ją wykryję.` | `Cancel order {ref}? If you have already sent the payment, do not cancel — wait until I detect it.` |
| `bot.invoice.cancel_refused` | `Nie mogę anulować — do faktury jest już przypisana wpłata.` | `I cannot cancel — a payment is already linked to this invoice.` |
| `bot.invoice.checking` | `Sprawdzam płatność…` | `Checking the payment…` |
| `bot.status.awaiting` | `czekam na wpłatę` | `waiting for payment` |
| `bot.status.detected` | `wykryto wpłatę, potwierdzenia {conf}/{required}` | `payment detected, confirmations {conf}/{required}` |
| `bot.status.partial` | `otrzymano {received} z {expected} XMR — dopłać <code>{missing}</code> XMR na ten sam adres przed {expires}` | `received {received} of {expected} XMR — send the remaining <code>{missing}</code> XMR to the same address before {expires}` |
| `bot.status.confirming` | `wpłata kompletna, potwierdzenia {conf}/{required} (ok. 2 min na blok)` | `payment complete, confirmations {conf}/{required} (about 2 min per block)` |
| `bot.status.confirmed` | `płatność potwierdzona, przygotowuję dostawę` | `payment confirmed, preparing delivery` |
| `bot.status.fulfilled` | `opłacone i dostarczone — link jest w osobnej wiadomości` | `paid and delivered — the link is in a separate message` |
| `bot.status.expired` | `faktura wygasła bez wpłaty — NIE wysyłaj nic na ten adres` | `invoice expired without payment — do NOT send anything to this address` |
| `bot.status.cancelled` | `zamówienie anulowane — NIE wysyłaj nic na ten adres` | `order cancelled — do NOT send anything to this address` |
| `bot.status.underpaid` | `termin minął, a wpłata jest niepełna — sprawdzamy ręcznie` | `the deadline passed with an incomplete payment — we are checking it manually` |
| `bot.status.manual_review` | `zamówienie wymaga sprawdzenia przez obsługę` | `the order needs a check by support` |
| `bot.status.delayed` | `płatność potwierdzona, dostawa wymaga ręcznej obsługi` | `payment confirmed, delivery needs manual handling` |

**Dostawa i problemy (nowe wiadomości)**

| Klucz | PL | EN |
|---|---|---|
| `bot.delivery.link` | `<b>Zamówienie {ref} — gotowe</b>\n\nTwój jednorazowy link odbioru:\n{url}\n\nOtwiera się tylko raz i jest ważny do {expires}. Otwórz go w zaufanej przeglądarce i od razu zapisz zawartość.` | `<b>Order {ref} — ready</b>\n\nYour one-time pickup link:\n{url}\n\nIt opens only once and is valid until {expires}. Open it in a trusted browser and save the contents straight away.` |
| `bot.delivery.unavailable` | `Link do zamówienia {ref} nie jest już dostępny (wykorzystany lub wygasły). Napisz do obsługi i podaj numer zamówienia.` | `The link for order {ref} is no longer available (used or expired). Contact support and quote the order number.` |
| `bot.delivery.resend_limited` | `Link można wysłać ponownie najwyżej {n} razy na dobę.` | `The link can be sent again at most {n} times a day.` |
| `bot.payment.confirmed` | `Płatność za zamówienie {ref} potwierdzona. Za chwilę wyślę link odbioru.` | `Payment for order {ref} confirmed. I will send the pickup link shortly.` |
| `bot.problem.partial` | `Otrzymaliśmy część płatności za zamówienie {ref}: {received} z {expected} XMR. Dopłać <code>{missing}</code> XMR na ten sam adres przed {expires}.` | `We received part of the payment for order {ref}: {received} of {expected} XMR. Send the remaining <code>{missing}</code> XMR to the same address before {expires}.` |
| `bot.problem.expired` | `Faktura do zamówienia {ref} wygasła bez wpłaty i zamówienie zostało anulowane. NIE wysyłaj nic na ten adres. Możesz złożyć nowe zamówienie.` | `The invoice for order {ref} expired without payment and the order was cancelled. Do NOT send anything to that address. You can place a new order.` |
| `bot.problem.cancelled` | `Zamówienie {ref} zostało anulowane. NIE wysyłaj nic na adres z faktury.` | `Order {ref} was cancelled. Do NOT send anything to the invoice address.` |
| `bot.problem.underpaid` | `Termin faktury {ref} minął, a wpłata ({received} z {expected} XMR) jest niepełna. Obsługa sprawdzi zamówienie ręcznie. Jeśli wolisz zwrot, podaj adres zwrotu.` | `The invoice {ref} deadline passed and the payment ({received} of {expected} XMR) is incomplete. Support will review the order. If you prefer a refund, give a refund address.` |
| `bot.problem.overpaid` | `Za zamówienie {ref} zapłacono o {excess} XMR więcej. Nadwyżkę zwrócimy ręcznie — podaj swój adres Monero do zwrotu.` | `Order {ref} was overpaid by {excess} XMR. We will refund the excess manually — give your Monero refund address.` |
| `bot.problem.late` | `Do zamówienia {ref} wpłynęła płatność po terminie faktury. Obsługa sprawdzi ją ręcznie; możesz podać adres zwrotu.` | `A payment for order {ref} arrived after the invoice deadline. Support will review it; you can give a refund address.` |
| `bot.problem.manual_review` | `Zamówienie {ref} wymaga sprawdzenia przez obsługę. Nie wysyłaj kolejnych płatności. Kontaktując się z obsługą, podaj ten numer.` | `Order {ref} needs a check by support. Do not send further payments. Quote this number when you contact support.` |
| `bot.problem.delayed` | `Płatność za zamówienie {ref} jest potwierdzona, ale dostawa wymaga ręcznej obsługi. Nie musisz nic robić — odezwiemy się. Numer dla obsługi: {ref}.` | `Payment for order {ref} is confirmed, but delivery needs manual handling. You do not need to do anything — we will get back to you. Reference for support: {ref}.` |
| `bot.problem.slow` | `Płatność za zamówienie {ref} czeka na potwierdzenia dłużej niż zwykle. Sieć Monero bywa wolniejsza — nic nie musisz robić.` | `The payment for order {ref} is taking longer than usual to confirm. The Monero network is sometimes slower — you do not need to do anything.` |

**Zwrot**

| Klucz | PL | EN |
|---|---|---|
| `bot.refund.ask` | `Wyślij w odpowiedzi swój adres Monero ({network}) do zwrotu za zamówienie {ref}. Masz 10 minut; /cancel przerywa.` | `Reply with your Monero ({network}) refund address for order {ref}. You have 10 minutes; /cancel stops this.` |
| `bot.refund.invalid` | `To nie jest prawidłowy adres Monero sieci {network}. Sprawdź i wyślij ponownie.` | `That is not a valid Monero {network} address. Check it and send it again.` |
| `bot.refund.own_address` | `To adres naszej faktury, a nie Twojego portfela. Podaj adres ze swojego portfela.` | `That is our invoice address, not your wallet. Give an address from your own wallet.` |
| `bot.refund.confirm` | `Adres zwrotu dla {ref}:\n<code>{address}</code>\n\nSprawdź każdy znak. Zapisać?` | `Refund address for {ref}:\n<code>{address}</code>\n\nCheck every character. Save it?` |
| `bot.refund.saved` | `Zapisane. Zwrot za {ref} wyśle ręcznie administrator po weryfikacji; dostaniesz powiadomienie.` | `Saved. An administrator will send the refund for {ref} manually after review; you will be notified.` |
| `bot.refund.locked` | `Zwrot za {ref} jest już zatwierdzony — adresu nie można zmienić. Skontaktuj się z obsługą.` | `The refund for {ref} is already approved — the address cannot be changed. Contact support.` |
| `bot.refund.not_needed` | `Do zamówienia {ref} nie ma kwoty do zwrotu.` | `There is nothing to refund for order {ref}.` |
| `bot.refund.expired` | `Czas na podanie adresu minął. Naciśnij przycisk ponownie.` | `The time to give an address is up. Press the button again.` |
| `bot.refund.too_many` | `Zbyt wiele błędnych prób. Spróbuj za godzinę.` | `Too many invalid attempts. Try again in an hour.` |
| `bot.refund.cancelled` | `Przerwano.` | `Stopped.` |
| `bot.refund.sent` | `Zwrot za zamówienie {ref} został wysłany: {amount} XMR, transakcja <code>{tx}</code>.` | `The refund for order {ref} has been sent: {amount} XMR, transaction <code>{tx}</code>.` |
| `bot.network.mainnet` | `mainnet` | `mainnet` |
| `bot.network.stagenet` | `stagenet — sieć testowa` | `stagenet — test network` |
| `bot.network.testnet` | `testnet — sieć testowa` | `testnet — test network` |

Łącznie 101 kluczy. Test „statyczne klucze istnieją” (`tests/test_i18n_and_migrations.py:22-32`) skanuje dziś
tylko szablony, `flash(` i `auth.error.*`; należy dodać wzorzec `t_for\(\s*\w+\s*,\s*["']([a-z0-9_.]+)["']`
dla `app/**/*.py`. Klucze składane dynamicznie (`bot.order_status.{status}`, `bot.network.{net}`) — osobny test
iterujący po wartościach CHECK statusów.

---

## 6. Job `bot.notify`

### 6.1 Rejestracja i parametry

```python
@handler("bot.notify", timeout=60, max_attempts=5)          # app/jobs/handlers.py; logika w app/bot/notify.py
def bot_notify(params: dict[str, Any], job: Job) -> dict[str, Any]:
    return bot_notify_service.run(int(params["order_id"]), str(params["event"]))
```

- **Parametry: wyłącznie `{"order_id": int, "event": str}`** (MS §7.4, S-5). Nigdy token `/d/`, URL, adres
  zwrotu, `chat_id`, treść. Wynik: `{"event", "action": "edit"|"new"|"noop"|"skipped", "reason"?}`.
- Backoff jobów jest stały (`BACKOFF_S = (10, 60, 300)`, `app/jobs/core.py:18`); 5 prób ≈ 10 + 60 + 300 + 300 s.
  `retry_after ≤ 10` → sen w handlerze i jedno ponowienie; dłużej → zwykły wyjątek (retry z backoffem).
  `blocked`, `bad_request`, nieznany `event`, brak zamówienia → wynik `skipped` albo `PermanentJobError`
  (bez retry). Po wyczerpaniu prób `_alert_on_failure` (`core.py:218-231`) otwiera alert — istniejące zachowanie.

### 6.2 Przebieg

```
run(order_id, event):
  event ∉ EVENTS → PermanentJobError("unknown_event")
  TX:
    SET LOCAL lock_timeout = '15s'
    SELECT pg_advisory_xact_lock(hashtextextended('bot.msg:' || :order_id, 0))   -- serializuje bot.notify i runner per zamówienie
    order = get(Order); brak → PermanentJobError("order_not_found")
    order.channel != 'telegram' → return skipped(not_telegram)
    customer.blocked → return skipped(blocked)
    token = bot_token()  (app_settings['bot.integration_id'] → Integration → SecretRef); brak → PermanentJobError("bot_not_configured")
    view = orders.bot_view(order)                      # stan TERAZ, nie z chwili zdarzenia
    plan = PLAN[event](view)                           # [edit_invoice?, delete_qr?, send_new(key)?] + warunki wstępne
    wykonaj plan przez BotApi; zapisz message_id / last_render_sha w bot_order_messages
    audit.record("bot.notified", "order", order.id, {"event": event, "action": ...}, actor_label="system")
  COMMIT
```

Renderowanie z bieżącego stanu sprawia, że kolejność jobów nie ma znaczenia: spóźniony `progress` po
`fulfilled` po prostu ponownie narysuje „dostarczone” (a hash renderu zamieni to w `noop`).

### 6.3 Gdzie przechowywać `message_id` — nowa tabela `bot_order_messages` (rozbieżność R-8)

| Kolumna | Uwagi |
|---|---|
| `order_id BIGINT PK FK orders RESTRICT` | jedno zamówienie = jeden wątek wiadomości |
| `chat_id BIGINT NOT NULL` | = `telegram_user_id` (czat prywatny), jawnie dla czytelności |
| `invoice_message_id BIGINT NULL` | wiadomość podsumowania → „tworzę” → faktura → status (edytowana) |
| `qr_message_id BIGINT NULL` | zdjęcie QR; usuwane przy wygaśnięciu/anulowaniu/dostawie (best effort) |
| `last_render_sha CHAR(64) NULL` | §5.1 |
| `link_sends INT NOT NULL DEFAULT 0` | licznik wysyłek linku (limit ponownych wysyłek) |
| `updated_at TIMESTAMPTZ` | |

Osobna tabela zamiast kolumn w `orders`: `orders` zostaje niezależne od kanału (web, API, XMRBazaar).

### 6.4 Zdarzenia

Edycja nie generuje powiadomienia w Telegramie, więc zdarzenia wymagające uwagi klienta wysyłają nową wiadomość.

| `event` | Kto zleca (w TX zmiany stanu) | Klucz idempotencji | Plan |
|---|---|---|---|
| `invoice_ready` | `payments.open_invoice` po `created→pending` | `bot.notify:{o}:invoice_ready` | edycja wiadomości → `bot.invoice`; `sendPhoto` QR (wariant A/B) → `qr_message_id`; QR nie powstał → sam tekst (wariant C) |
| `invoice_failed` | `payments.open_invoice` po porażce trwałej (zamówienie → `cancelled`, rezerwacja zwolniona) | `bot.notify:{o}:invoice_failed` | edycja → `bot.invoice.failed` (bez klawiatury) |
| `progress` | `check_invoice` przy zmianie statusu faktury lub liczby potwierdzeń | `bot.notify:{o}:progress:{inv_status}:{min(conf, required)}` | edycja (`detected`/`confirming`); ≤ 12 jobów na zamówienie |
| `partial` | `check_invoice`: `detected→partially_paid` | `bot.notify:{o}:partial:{received_atomic}` | edycja + **nowa** `bot.problem.partial` |
| `paid` | `check_invoice`: zamówienie `→ paid` (także ręczne rozliczenie, MS §12) | `bot.notify:{o}:paid` | edycja (`confirmed`) + **nowa** `bot.payment.confirmed` |
| `fulfilled` | `order.fulfill` (MS §7.3) | `bot.notify:{o}:fulfilled` | edycja (`fulfilled`, bez klawiatury), usunięcie QR, **nowa** wiadomość z linkiem (§6.5) |
| `link_resend` | runner, przycisk `rlk` | `bot.notify:{o}:link_resend:{epoch_s // 600}` | jak wysyłka linku w `fulfilled`, bez edycji; limit §7 |
| `expired` | `payments.reconcile`: wygaszenie | `bot.notify:{o}:expired` | edycja (`expired`), usunięcie QR, **nowa** `bot.problem.expired` |
| `cancelled` | anulowanie przez admina (anulowanie przez klienta obsługuje runner synchronicznie) | `bot.notify:{o}:cancelled` | edycja, usunięcie QR, **nowa** `bot.problem.cancelled` |
| `underpaid` | `partially_paid→underpaid` | `bot.notify:{o}:underpaid` | edycja + **nowa** `bot.problem.underpaid` z [Podaj adres zwrotu] |
| `overpaid` | ustawienie flagi `overpaid` (dziennik `refund_liability`) | `bot.notify:{o}:overpaid` | **nowa** `bot.problem.overpaid` z [Podaj adres zwrotu] (tylko gdy adres jeszcze niepodany) |
| `late_payment` | `expired/cancelled → manual_review` | `bot.notify:{o}:late_payment` | edycja + **nowa** `bot.problem.late` z [Podaj adres zwrotu] |
| `manual_review` | inne `→ manual_review` (double-spend, regresja, kontrakt) | `bot.notify:{o}:manual_review` | edycja + **nowa** `bot.problem.manual_review`; **bez podawania przyczyny** |
| `fulfill_delayed` | `paid → manual_review` (`PermanentJobError` w `order.fulfill`) | `bot.notify:{o}:fulfill_delayed` | edycja (`delayed`) + **nowa** `bot.problem.delayed` |
| `slow_confirmations` | `reconcile`: `confirming` dłużej niż 45 min | `bot.notify:{o}:slow` | **nowa** `bot.problem.slow` (raz) |
| `refund_sent` | `refunds` po `→ sent` | `bot.notify:{o}:refund_sent:{refund_id}` | **nowa** `bot.refund.sent` (najnowszy wysłany zwrot; pełny `tx_hash` — klient go potrzebuje do weryfikacji) |

Każdy plan ma warunek wstępny sprawdzany na bieżącym stanie (np. `fulfilled` wymaga `order.status ==
'fulfilled'`; `overpaid` — wolnego `refund_liability > 0`); niespełniony → `noop`. `bot.notify` powstaje
tylko dla `orders.channel = 'telegram'` (warunek po stronie zlecającego **i** handlera).

### 6.5 Wysyłka linku `/d/`

```
link = order.delivery_link
link.status != 'active' or not link.token_enc → send bot.delivery.unavailable
token = crypto.decrypt(link.token_enc)                 # dopiero tu (MS §7.4)
url = delivery.public_url(token)                        # PUBLIC_BASE_URL wymagany (§1.1), delivery.py:319-321
res = api.send_message(chat, Rendered(bot.delivery.link, preview_disabled=True, protect_content=True))
bot_order_messages.link_sends += 1
audit.record("order.link_sent", "order", order.id, {"channel": "telegram"})   # nigdy token ani URL
błąd → wyjątek z komunikatem _scrub(res.message, token) i logs.redact (app/common/logs.py:16-20)
```

Token żyje tylko w zmiennej lokalnej; nie trafia do `jobs.params/result/error`, logów, audytu ani alertów.
Timeout odczytu przy `sendMessage` (nie wiadomo, czy wiadomość doszła) → retry może zdublować wiadomość
z linkiem w tym samym prywatnym czacie — akceptowalne. Wysyłka zakłada, że link z zamówienia ma długi TTL
(`payments.order_link_ttl_h`, MS §7.4).

---

## 7. Limity (`app/common/ratelimit.py`)

### 7.1 API dziś i potrzebna zmiana

`hit(key, limit=None, window=None) -> bool` (`app/common/ratelimit.py:14-26`): `INCR rl:{key}` + `EXPIRE` przy
**każdym** wywołaniu (`:20-21`), więc okno liczy się od ostatniego trafienia, nie od pierwszego. Dla logowania to
zamierzone (blokada trwa, dopóki atakujący próbuje). Dla „10 zamówień/h” oznacza to, że klient zamawiający
raz na 50 min nigdy nie wyzeruje licznika i po 10 zamówieniach jest zablokowany na stałe. Fail-closed:
wyjątek Redisa → `LimiterUnavailable` (`:23-25`). Domyślne `limit`/`window` to wartości logowania (`:16-17`).

Zmiana addytywna (logowanie bez zmian):

```python
def hit(key: str, limit: int | None = None, window: int | None = None, *, fixed: bool = False) -> bool:
    ...
        pipe.incr(f"rl:{key}")
        pipe.expire(f"rl:{key}", window, nx=fixed)   # nx: TTL ustawiany tylko przy pierwszym trafieniu (Redis ≥ 7.0)
```

Redis w stosie to `redis:7-alpine` (`docker-compose.yml:116`); `redis-py` ma `expire(..., nx=)` (sprawdzone
w `.venv`). Do sprawdzenia w implementacji: obsługa `EXPIRE … NX` w `fakeredis` 2.41.

### 7.2 Limity bota

Liczby z MS §8.2/§7.2; pozostałe to moje propozycje. Klucz Redis: `rl:bot:{ns}:…`, zawsze `fixed=True`.

| Limit | Klucz / źródło | Wartość | Po przekroczeniu |
|---|---|---|---|
| Akcje użytkownika (każdy update) | `bot:{ns}:act:{uid}` | **30 / 60 s** (MS) | callback: `answer_callback(bot.rate_limited)`; wiadomość: `bot.rate_limited` raz na okno (`bot:{ns}:actwarn:{uid}`, `SET NX EX 60`), potem cisza |
| Zamówienia użytkownika | `bot:{ns}:ord:{uid}` przy `cfm` | **10 / 3600 s** (MS) | `bot.order.limit_rate` |
| Otwarte faktury użytkownika | **DB** w `orders.create_bot_order` pod `FOR UPDATE` na `bot_customers` | **3** (MS) | `bot.order.limit_open` |
| Otwarte faktury globalnie | **DB**, `payments.max_open_invoices` | **50** (MS) | `bot.order.busy` |
| Rezerwacje na produkt | **DB**, `payments.max_reserved_pct_per_product` | **50%, min. 1** (MS) | `bot.order.busy` |
| Wszystkie update'y | `bot:{ns}:global` | 1200 / 60 s (propozycja) | update odnotowany, bez odpowiedzi; alert `warning` raz na 10 min |
| Podpowiedź w grupie | `bot:{ns}:grp:{chat_id}` | 1 / 3600 s | cisza |
| Nieznany tekst | `bot:{ns}:unk:{uid}` | 1 / 60 s | cisza |
| Błędne adresy zwrotu | `bot:{ns}:rfa:{uid}` | 5 / 3600 s | `bot.refund.too_many`, koniec kroku rozmowy |
| Ponowna wysyłka linku | `bot_order_messages.link_sends` (DB) + klucz joba z kubełkiem 10 min | 3 / 24 h | `bot.delivery.resend_limited` |
| Odśwież status | `payments.check_invoice` z kluczem `payments.check_invoice:{inv}:manual:{epoch_s // 30}` | 1 / 30 s na fakturę | ekran z bazy i tak się odświeży |

Limity zależne od pieniędzy i zapasów liczy baza (prawda, transakcyjnie); Redis tylko dławi ruch.
`LimiterUnavailable` → `bot.unavailable` i brak akcji (fail-closed); w praktyce przy awarii Redisa runner
i tak traci lock (§3.3) i przestaje przetwarzać.

Wysyłka do Telegrama: runner wysyła sekwencyjnie (≈ kilka wiadomości/s), joby `bot.notify` — ile workerów;
wytyczne Telegrama (≈ 30 wiadomości/s globalnie, ≈ 1/s na czat) przy tej skali nie są osiągane; 429 obsługuje §6.1.

---

## 8. Diagramy sekwencji

Uczestnicy: **K** klient, **TG** Telegram, **B** bot (runner), **DB** Postgres, **W** worker (RQ), **MP** MoneroPay
(przez adapter płatności), **S** scheduler (`payments.reconcile` co 30 s).

### 8.1 Zakup → faktura → wykrycie → potwierdzenie → dostawa

```
K  → TG : [Potwierdź] (cfm:12)
B  → TG : getUpdates → update U
B  → DB : TX{ fence+offset; INSERT bot_updates(U); limity; create_bot_order:
              order HB-X (awaiting_payment), rezerwacja egzemplarza, bot_order_messages(msg=M),
              job payments.open_invoice (queued) } COMMIT
B  → TG : answerCallbackQuery
B  → DB : TX{ advisory lock(order); render „Tworzę zamówienie HB-X…” } → TG editMessageText(M) COMMIT
B  → W  : push(payments.open_invoice)                          ← dopiero po edycji
W  → MP : create_invoice(amount_atomic, ref)  → subaddress A
W  → DB : TX{ invoice pending; job bot.notify(HB-X, invoice_ready) } COMMIT → push
W  → TG : bot.notify: editMessageText(M, faktura: kwota, A, URI, ważność, [Odśwież][Anuluj]); sendPhoto(QR) → Q
K  → sieć Monero : przelew na A
S  → W  : payments.reconcile → check_invoice
W  → MP : get_invoice → tx (0 konf.)
W  → DB : TX{ pending→detected; bot.notify(progress:detected:0) } → TG editMessageText(M) (cicho)
   … co 30 s: confirming n/10 → bot.notify(progress:confirming:n) → edycja M
W  → DB : TX{ confirming→confirmed; order→paid; job order.fulfill; bot.notify(paid) } COMMIT → push
W  → TG : bot.notify(paid): edycja M + nowa wiadomość „płatność potwierdzona”
W  → DB : order.fulfill: TX{ _build_link na zarezerwowanym egzemplarzu; paid→fulfilled; bot.notify(fulfilled) } COMMIT
W  → TG : bot.notify(fulfilled): edycja M (bez klawiatury), deleteMessage(Q),
          sendMessage(link /d/…, bez podglądu, protect_content)   ← token odszyfrowany tutaj
K  → shop : otwiera /d/… (jednorazowo)
```

### 8.2 Wygaśnięcie

```
S  → W  : payments.reconcile; faktura pending, now > expires_at, brak tx
W  → DB : TX{ CAS pending→expired; order→cancelled; zwolnienie rezerwacji; bot.notify(expired) } COMMIT
W  → TG : edycja M → „wygasła — NIE wysyłaj”; deleteMessage(Q); nowa wiadomość bot.problem.expired
   (gdy później wpłynie tx w oknie watch_until → expired→manual_review → bot.notify(late_payment), §8.4)
```

### 8.3 Niedopłata

```
W  → DB : check_invoice: suma < expected → detected→partially_paid; bot.notify(partial:<received>)
W  → TG : edycja M (status partial: brakuje Z XMR) + nowa bot.problem.partial
  [wariant 1] K dopłaca przed terminem → partially_paid→detected→confirming→… jak w 8.1
  [wariant 2] termin minął (wg wysokości bloku) → partially_paid→underpaid; order→manual_review;
              dziennik suspense→refund_liability; bot.notify(underpaid)
W  → TG : edycja M + nowa bot.problem.underpaid [Podaj adres zwrotu]
K  → B  : rfa:HB-X → bot.refund.ask → adres → walidacja → bot.refund.confirm → rfy:HB-X
B  → DB : TX{ refunds.submit_customer_address(order, adres, customer_bot) } → bot.refund.saved
Admin   : panel — rozlicz ręcznie (→ paid → bot.notify(paid) → fulfillment) ALBO zwrot (dwie osoby, MS §10)
          → po wysłaniu: bot.notify(refund_sent:<id>)
```

### 8.4 Nadpłata + adres zwrotu

```
W  → DB : check_invoice: suma ≥ expected (nadwyżka E) → … → confirmed, flaga overpaid,
          dzienniki settle + overpay (refund_liability E); order→paid; order.fulfill; bot.notify(paid), bot.notify(overpaid)
W  → TG : (paid) edycja M + „potwierdzona”; (overpaid) nowa bot.problem.overpaid [Podaj adres zwrotu]
   … fulfillment jak w 8.1 (nadpłata nie wstrzymuje dostawy)
K  → B  : rfa → adres → rfy → refunds.submit_customer_address (status requested, kwota ≤ wolne zobowiązanie)
Admin A : refunds.request/approve (admin B, step-up MFA) → wysyłka ręczna z osobnego portfela → tx_hash → sent
W  → TG : bot.notify(refund_sent:<id>) → nowa bot.refund.sent
```

### 8.5 Brak towaru

**(a) przy „Potwierdź”** (brak egzemplarza `available` do rezerwacji, produkt wyłączony, limit rezerwacji):

```
B  → DB : TX{ create_bot_order → OrderRefused(sold_out) } ROLLBACK zmian zamówienia; bot_updates+offset w osobnej TX
B  → TG : edycja podsumowania → bot.order.sold_out + [Katalog]       (nic nie zostało wystawione ani pobrane)
```

**(b) przy fulfillmencie** (rezerwacja utracona — egzemplarz wyłączony przez operatora; produkt nieaktywny;
`shared`/`action_only` bez rezerwacji):

```
W  → DB : order.fulfill → PermanentJobError(product_inactive | reservation_lost)
          → order paid→manual_review; alert krytyczny; bot.notify(fulfill_delayed)
W  → TG : edycja M → bot.status.delayed + nowa bot.problem.delayed
Admin   : „wydaj ponownie” / ponów fulfillment (→ fulfilled → bot.notify(fulfilled)) albo pełny zwrot (refund_liability)
```

---

## 9. Ustawienia i uprawnienia bota

| `app_settings` | Domyślnie | Kto zmienia |
|---|---|---|
| `bot.enabled` | `false` | `bot.manage` (operator+), audyt |
| `bot.sales_enabled` | `true` | `bot.manage` |
| `bot.integration_id` | brak | admin (`settings.manage`) — wybór tokenu = wybór tożsamości bota; audyt + alert |
| `bot.welcome_pl`, `bot.welcome_en` | puste (→ `bot.welcome`) | `bot.manage`; tekst escapowany (nie HTML), ≤ 1000 znaków |
| `bot.support_contact` | puste | `bot.manage`; escape, ≤ 200 znaków |
| `bot.summary_ttl_s` | 600 | admin |
| `bot.allow_telegram_account` | `false` (D-3) | admin |

`BOT_KINDS = ("secret_bundle", "action_only")` + `telegram_account` tylko przy `bot.allow_telegram_account`.
`file` (praca w toku, migracja `0013`) — do oceny po jej zamknięciu. Uwaga: sklep web pokazuje
`telegram_account` od decyzji z 2026-12-07 (`app/services/shop.py:22-24`); bot domyślnie nie (D-3).

---

## 10. Plan testów (bez sieci)

### 10.1 Atrapa Telegrama

`tests/bot_fakes.py` (moduł pomocniczy; `tests/` nie ma `__init__.py`, więc w trybie `prepend` import
`from bot_fakes import FakeTelegram` działa):

```python
class FakeTelegram:
    """Podmienia outbound.telegram_call; zapisuje wywołania, odtwarza zaprogramowane odpowiedzi."""
    calls: list[tuple[str, dict, dict | None]]        # (method, payload, files)
    def queue_updates(self, *batches: list[dict]) -> None
    def fail_next(self, method: str, *, code: int, description: str = "", retry_after: int | None = None) -> None
    def network_error_next(self, method: str, exc_name: str = "ConnectionError") -> None
    def __call__(self, token, method, payload=None, timeout=None, *, files=None) -> CheckResult
    # sendMessage/sendPhoto zwracają kolejne message_id; getUpdates oddaje kolejne partie, potem []
```

Fabryki: `upd_message(uid, text, chat_type="private")`, `upd_callback(uid, data, message_id, message_date)`.
Fixture autouse w plikach bota: `monkeypatch.setattr(requests.Session, "request", _no_network)` — każde
niezamockowane wyjście sieciowe kończy test błędem. MoneroPay: atrapa z dokumentu płatności; bot jej nie woła.
Baza: istniejące fixture'y (`tests/conftest.py:36-70`: prawdziwy Postgres `_test`, `fakeredis`, `RQ_SYNC`).
Aplikacja bota jak `shop_app` w `tests/test_shop.py:36-48` (`HUB_ROLE = "bot"`).

### 10.2 Pliki i przypadki

| Plik | Przypadki |
|---|---|
| `tests/test_bot_outbound.py` | `telegram_call`: timeout-krotka przekazana do `requests`; `files=` → multipart, `reply_markup` jako JSON-string; `allow_redirects=False`; `error_code` i `retry_after` w `data` przy błędzie; zły format tokenu/metody → `invalid_token_or_method` bez wywołania sieci; token nie wycieka w `message` ani logach (wzór `tests/test_secrets.py:90-103`); dotychczasowi wywołujący bez zmian |
| `tests/test_bot_config.py` | `validate()`: rola `bot` dozwolona; `bot`/`PAYMENTS_ENABLED` bez `PUBLIC_BASE_URL` → błąd; `http://` w produkcji → błąd; `bot` bez `APP_ENCRYPTION_KEY` → błąd; `register_all` dla `bot` nie rejestruje żadnego blueprintu (`app.url_map` tylko `static`); `flask bot run` przy `HUB_ROLE=panel` → `ClickException`; `flask bot status` nie wypisuje tokenu |
| `tests/test_bot_runner.py` | lock: drugi runner nie przejmuje; odnowienie co ≤ 10 s; utrata locka (zmiana wartości klucza) → stop przetwarzania; **fencing**: stary runner po `fence+1` nowego dostaje `LostFence`, jego offset i `bot_updates` się nie zapisują; offset z bazy po restarcie; duplikat `update_id` → brak drugiego efektu; trujący update (wyjątek w routerze) → offset przesunięty, odpowiedź `bot.error`, kolejne update'y przetworzone; błąd bazy → offset nieruszony, backoff; `getUpdates`: 429 (`retry_after` respektowany), 401 (alert, przerwa), 409 konflikt (alert po 3), webhook aktywny (alert, brak `deleteWebhook`), błąd sieci (backoff rośnie, reset po sukcesie); 403 przy odpowiedzi → `blocked=true`; kolejny update od tego użytkownika → `blocked=false`; SIGTERM w trakcie pollu (symulacja `_Interrupt`) → lock zwolniony, kod 0; `--once`; `bot.enabled=false` → brak pollingu; heartbeat zapisywany także przy pustej partii; `bot.watchdog` otwiera i zamyka alert |
| `tests/test_bot_router.py` | czat grupowy → `private_only` raz na godzinę; kanał → cisza; `from.is_bot` → ignor; `from.id ≠ chat.id` → ignor; cudze zamówienie (`ord/ref/cnl/cny/rfa/rfy/rlk` z cudzym `REF`) → `bot.not_found` identyczne jak dla nieistniejącego; `callback_data`: zła wersja, nieznana akcja, argument spoza regexu, > 64 B → `bot.stale`; produkt ukryty / nieaktywny / bez ceny / `telegram_account` bez zgody → `not_found`; `cfm` ze starego podsumowania (> 600 s) → `summary.expired`; podwójne `cfm` (dwa update'y) → jedno zamówienie (`external_ref`); `cfm` → job `payments.open_invoice` z kluczem idempotencji, push **po** edycji; odmowy `OrderRefused` → właściwe ekrany; `/start p<id>`; `/start@inny_bot` ignorowane; komendy pl/en wg `language_code`; `/lang`; tekst > 4096 → `unknown` |
| `tests/test_bot_limits.py` | `ratelimit.hit(fixed=True)`: okno nie przesuwa się przy kolejnych trafieniach (fakeredis, przesunięcie czasu); `fixed=False` bez zmian zachowania logowania; 31. akcja w minucie → `rate_limited` i jedno ostrzeżenie; 11. zamówienie w godzinie → `limit_rate`; 4. otwarta faktura → `limit_open` (DB); limit globalny i per produkt (DB); Redis niedostępny → `bot.unavailable`, brak zamówienia |
| `tests/test_bot_views.py` | każdy klucz `bot.*` w pl i en; HTML każdego klucza w podzbiorze Telegrama (parser `html.parser`, dozwolone `b i code a`); nazwa produktu z `<script>&` → escapowana; `t_for` bez kontekstu żądania; `Markup` z zagnieżdżonego `t_for` nieescapowany podwójnie; długości (tekst ≤ 4096, podpis ≤ 1024, przycisk ≤ 64, callback answer ≤ 200); `format_xmr` (0, 1, 10^12, 10^12 − 1, duże); URI `monero:` z tą samą kwotą co tekst; `link_preview_options.is_disabled` w każdym wywołaniu `sendMessage`/`editMessageText`; katalog: paginacja, brak liczby sztuk w tekście |
| `tests/test_bot_qr.py` | `qr_png`: sygnatura PNG, `IHDR` (wymiar = moduły × box, 8-bit, grayscale), CRC każdego chunka, `zlib.decompress(IDAT)` odtwarza macierz z `get_matrix()` piksel w piksel; wyjątek kodera → faktura bez `sendPhoto` (wariant C) |
| `tests/test_bot_notify.py` | parametry joba = dokładnie `{order_id, event}`; **żaden** wiersz `jobs` (`params`, `result`, `error`) ani `audit_events`, ani `caplog` nie zawiera tokenu `/d/` ani URL (sprawdzenie po pełnym przebiegu 8.1); `invoice_ready` edytuje `invoice_message_id` i zapisuje `qr_message_id`; `fulfilled`: edycja + `deleteMessage` + nowa wiadomość z `protect_content` i bez podglądu; spóźniony `progress` po `fulfilled` → `noop` (hash renderu); `message is not modified` → sukces; `message to edit not found` → nowa wiadomość i nowy `invoice_message_id`; 403 → `skipped`, `blocked=true`, bez retry; 429 `retry_after=3` → sen i sukces, `retry_after=120` → wyjątek (retry joba); nieznany `event` → `PermanentJobError`; zamówienie `channel='web'` → `skipped`; `link_resend` ponad limit → `resend_limited`; link `claimed` → `delivery.unavailable`; dwa równoległe `bot.notify` dla jednego zamówienia (dwa wątki) serializowane blokadą doradczą |
| `tests/test_bot_refund_flow.py` | `rfa` → stan w Redis z TTL 600; adres niepoprawny → `invalid`, stan zostaje; 5 błędów → `too_many`; adres faktury → `own_address`; poprawny → `confirm` z pełnym adresem, `addr_enc` zaszyfrowany w Redis; `rfy` po TTL → `refund.expired`; `rfy` z innym `REF` niż w stanie → `expired`; zapis `destination_source='customer_bot'`; zwrot zatwierdzony → `locked`; brak zobowiązania → `not_needed`; `/cancel`; adres nie pojawia się w logach ani audycie |
| `tests/test_monero_address.py` | Keccak-256: wektory znane (`b""`, `b"abc"`) — **różne od `hashlib.sha3_256`**; base58 Monero: round-trip bloków, długości pełnego i częściowego bloku; adresy: standard/subaddress/integrated dla każdej sieci, zła suma kontrolna (zmiana jednego znaku), zła sieć, zła długość, znaki spoza alfabetu (`0`, `O`, `I`, `l`); wektory adresów **skopiowane z autorytatywnego źródła** (testy jednostkowe `monero-project`), nie wymyślone |

Kryterium fazy 6B (MS §17) bez zmian: zakup end-to-end przez testowego bota na stagenet — uruchamiany ręcznie,
poza `pytest`.

---

## 11. Kontrakty wymagane od innych części (dla autorów `payments`/`orders`/`refunds`)

| Element | Sygnatura / wymóg |
|---|---|
| `orders.create_bot_order(customer, product_id, *, external_ref) -> Order` | bez commita; rzuca `OrderRefused(code)` z kodami z §4.4; tworzy `bot_order_messages` i job `payments.open_invoice` |
| `orders.find_by_ref(ref) -> Order \| None` | |
| `orders.cancel_by_customer(order) -> None` | bez commita; pod `FOR UPDATE`; odmowa (`OrderRefused("has_payment")`), gdy faktura ma jakąkolwiek tx |
| `orders.bot_view(order) -> OrderBotView` | dataclass: `ref, status, product_name, price_usd, created_at, invoice_status, address, amount_expected_atomic, amount_received_atomic, confirmations, confirmations_required, expires_at, flags, refund_free_atomic, refund_locked, link_status, link_expires_at`; bez tokenu |
| job `payments.open_invoice(order_id)` | nowy (MS §7.3 go nie wymienia); idempotentny; porażka trwała → zamówienie `cancelled`, rezerwacja zwolniona, `bot.notify(invoice_failed)` |
| zlecanie `bot.notify` | w tej samej TX co zmiana stanu, wg tabeli §6.4, tylko dla `channel='telegram'` |
| `refunds.submit_customer_address(order, address, *, source) -> PaymentRefund` | bez commita; tworzy lub aktualizuje wniosek `requested`; po `approved` → `OrderRefused("refund_locked")`; adres przez `crypto.encrypt` |
| `payments.address.validate_address(addr, network) -> AddressCheck` | §4.6 |
| sweeper outboxu | obejmuje także `payments.open_invoice` i `bot.notify` (nie tylko `order.fulfill`) |
| migracja `0014` | dodatkowo `bot_runner_state` (§3.2, z wierszem `id=1`) i `bot_order_messages` (§6.3) |

---

## 12. Rozbieżności z projektem nadrzędnym

| # | MS | Stanowisko tego dokumentu | Uzasadnienie |
|---|---|---|---|
| R-1 | §1.3.8, R-12, S-19: „RQ używa pickle” | W drzewie roboczym (niezacommitowane, 2026-12-13) RQ ma już serializer JSON i allow-listę wywołań (`app/jobs/rq_safety.py:1-19`, `app/jobs/core.py:51-58`, `app/__init__.py:206-208`). Część R-12 o pickle jest prawdopodobnie rozwiązywana równolegle — do potwierdzenia przez właściciela po commicie; część o sieci `internal` bez `internal: true` nadal aktualna (`docker-compose.yml:132-133`). | stan kodu |
| R-2 | §13, §8.2: bot w sieci `payments`, `MONEROPAY_URL` w env bota | Bot **nie** woła MoneroPay; fakturę otwiera job `payments.open_invoice` w workerze. Bot: tylko `internal` + egress do Telegrama. | proces parsujący dane z zewnątrz nie powinien widzieć dostawcy płatności; mniej sieci i sekretów; awaria MoneroPay nie blokuje pętli bota |
| R-3 | §8.2: minimalny `env_file` bez `FLASK_SECRET_KEY` | `FLASK_SECRET_KEY` wymagany przez `validate()` (`app/config.py:122-123`) — bot dostaje własną losową wartość | inaczej proces nie wystartuje |
| R-4 | §8.2: lock w Redis z TTL | Zgodnie z MS (Redis + fencing w DB), z WATCH/MULTI zamiast Lua. Prostsza alternatywa do rozważenia: sesyjna blokada doradcza Postgresa (`pg_try_advisory_lock` na dedykowanym połączeniu) — zwalniana automatycznie z połączeniem, bez TTL i odnawiania; fencing zostaje bez zmian. | mniej ruchomych części; scheduler już używa blokad doradczych (`app/jobs/scheduler.py:32`) |
| R-5 | §8.2: „Redis, fail-closed” dla limitów | Wymaga zmiany `ratelimit.hit` (`fixed=True`): dziś okno przesuwa się przy każdym trafieniu (`ratelimit.py:20-21`) | §7.1 |
| R-6 | §2: `app/i18n` „bot.*” | `t()` nie działa poza żądaniem (`i18n.py:19-23`) → `t_for(lang, …)` | §5.1 |
| R-7 | D-6: `pypng` | Niepotrzebny: koder PNG na stdlib (§2.4, wariant A). D-6 → „bez nowej zależności”. | mniej zależności |
| R-8 | §5: tabele bota to tylko `bot_customers`, `bot_updates` | Dodatkowo `bot_runner_state` (fence, offset, heartbeat) i `bot_order_messages` (`message_id`, hash renderu, licznik wysyłek linku) | MS wymaga offsetu i fencingu „w DB” i edycji wiadomości faktury, ale nie mówi gdzie |
| R-9 | §8.1: „cena zamrożona na 30 min” przy podsumowaniu | Wiąże cena USD; kwota XMR zamrożona dopiero na fakturze (30 min); samo podsumowanie ważne `bot.summary_ttl_s` = 600 s | inaczej podsumowanie musiałoby rezerwować kurs bez zamówienia |
| R-10 | §8.1: „Status → bot edytuje wiadomość” | Edycje są ciche; zdarzenia wymagające działania klienta = nowa wiadomość (§6.4) | zachowanie Telegrama |
| R-11 | §8.2: „nigdy sekwencyjne id” w `callback_data` | Dotyczy zamówień (`public_ref`); produkty publiczne mogą mieć id, z kontrolą widoczności przy każdej akcji | katalog jest publiczny; brak IDOR |
| R-12 | §7.3: sweeper tylko dla `order.fulfill` | Ten sam mechanizm dla `payments.open_invoice` i `bot.notify` | push po commicie może się nie udać w każdym z nich |
| R-13 | §10: walidacja checksum adresu | Keccak-256 nie istnieje w stdlib ani w `.venv` → implementacja własna z wektorami albo `pycryptodome` — **nowa decyzja D-10** | §4.6 |
| R-14 | §8.2: odpowiedź „napisz prywatnie” w grupach | Najwyżej raz na godzinę na czat; kanały ignorowane | bez pętli spamu w grupie |

---

## 13. Ryzyka specyficzne dla bota

| ID | Ryzyko | Mitigacja |
|---|---|---|
| B-1 | Proces bota przetwarza dane z internetu i ma `APP_ENCRYPTION_KEY` (otwiera też payloady magazynu) oraz pełny dostęp do bazy | brak parsowania poza regexami i walidatorem adresu; bez LLM; propozycja: osobna rola Postgres dla bota z `GRANT` tylko na potrzebne tabele (zadanie infra/`postgres-reviewer`) |
| B-2 | Ten sam token używany przez dwa procesy (np. dev i prod) | 409 → alert krytyczny po 3 próbach; `bot.integration_id` zmienia tylko admin |
| B-3 | Telegram blokuje bota (ToS) | D-3; `bot_visible` per produkt; `bot.sales_enabled` jako wyłącznik |
| B-4 | Utrata dostarczenia linku (wyczerpane próby `bot.notify`) | alert joba (`core.py:218-231`), przycisk „Wyślij link ponownie”, panel („wydaj ponownie”, MS §7.4) |
| B-5 | Zdublowane odpowiedzi ekranowe przy utracie locka w trakcie wysyłki | bez skutków biznesowych; efekty w DB chroni fencing |
| B-6 | Dane osobowe: `telegram_user_id`, historia zamówień | minimalny model (MS §5), retencja `bot_updates` 7 dni; retencja `bot_customers` — decyzja właściciela (poza MVP) |

---

## 14. Czego ten dokument nie weryfikował

- Zachowania Bot API sprawdzonego na żywo (brak wywołań sieci): limity długości, `link_preview_options`,
  `protect_content`, kody i opisy błędów 400/403/409 opisane wg dokumentacji Bot API — do potwierdzenia na
  bocie testowym w fazie 6B (opisy błędów porównywać po podciągach, nie dosłownie).
- Obsługi `EXPIRE … NX` w `fakeredis` 2.41 oraz czytelności QR po rekompresji JPEG przez Telegram.
- Wektorów adresów Monero — mają pochodzić z repozytorium `monero-project` przy implementacji.
- Interfejsów §11, które projektują autorzy modułu płatności (w tym dokument `01-…` w tym folderze).
