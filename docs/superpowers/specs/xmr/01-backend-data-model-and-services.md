# XMR 01 — model danych, migracja `0014`, warstwa usług, refaktor dostawy, RBAC, testy (backend)

> **Status: PROJEKT (bez kodu), 2026-12-13.** Rozwinięcie §5–§7, §10, §12 i §15 dokumentu nadrzędnego
> `docs/superpowers/specs/2026-12-12-xmr-payment-gateway-design.md` (rewizja 2, dalej „**master**”).
> Nic tu nie zmienia mastera po cichu: każda różnica jest w §7 „Rozbieżności”.
>
> **Decyzja właściciela 2026-12-13:** na razie bez własnego `monerod`; `monero-wallet-rpc` (view-only) za
> MoneroPay łączy się ze zdalnymi węzłami. Dostęp do węzłów projektuje `03-monero-node-access.md` — ten
> dokument go **nie** projektuje; dostarcza tylko tabele i wejścia, których 03 potrzebuje (§1, §2, §3.3).
>
> Zakres: Python w `app/` (`models.py`, `services/`, `common/auth.py`, `jobs/`), `migrations/versions/`, `tests/`.
> Poza zakresem: szablony, i18n (tylko lista kluczy błędów), Docker, bot (`app/bot/*`) poza tym, czego
> potrzebuje warstwa usług, adapter HTTP MoneroPay (tylko kontrakt, z którego korzystamy).
>
> Konwencja cytowań: `plik:linia` według commita `1727b13` (2026-12-13 03:36) — po nim praca nad `file`
> (`0013`), `rq_safety.py` i zmiany w `delivery.py`/`core.py` są już w repozytorium. Linie sprawdzone
> ponownie po tym commicie. Nadal niezacommitowane (oznaczone „(WIP)”): `app/services/file_delivery.py`.
> **[Z]** = założenie, niezweryfikowane w kodzie lub w dokumentacji zewnętrznej.
>
> **Zgodność z `03-monero-node-access.md` (świadek):** model danych z §4.10 tamtego dokumentu
> (`payment_witness_checks`, kolumny `witness_*` w `payment_transactions`, nowe flagi faktury) jest tu
> wpięty do `0014` (§1, §2), a `evaluate()` przyjmuje `WitnessEvidence` i `NodeHealth` (§3.3). Różnice — §7 D-23…D-27.

---

## 0. Fakty z kodu, na których opiera się projekt

| # | Fakt | Gdzie |
|---|---|---|
| F-1 | PK to `BigInteger` przez stałą `PK`; znaczniki czasu przez `_now_col()` i `TimestampMixin` (`onupdate=func.now()`) | `app/models.py:36`, `:39-40`, `:43-47` |
| F-2 | Nazwy ograniczeń: `ck_<tabela>_<co>`, indeksy `ix_…`, częściowy unikalny `uq_…` z `postgresql_where` | `app/models.py:240-241`, `:268-269`, `:352` |
| F-3 | Nowe kolumny dostają `server_default` (bezpieczny `ADD COLUMN`) | `app/models.py:255`, `migrations/versions/0011_client_hub.py:26-28` |
| F-4 | `users` **nie ma** kolumny `created_by` (master §10 jej używa) | `app/models.py:65-89`, `migrations/versions/0001_initial_schema.py:48-63` |
| F-5 | Kto założył użytkownika, jest zapisane w audycie: `audit.record("user.created", "user", user.id, …)` z aktorem = `current_user` | `app/modules/admin.py:91`, `app/common/audit.py:37-38` |
| F-6 | Trigger append-only `audit_events` blokuje UPDATE/DELETE z wyjątkiem `SET NULL` na `actor_id`; **brak `BEFORE TRUNCATE`** | `migrations/versions/0001_initial_schema.py:314-334` |
| F-7 | Alembic uruchamia **wszystkie** oczekujące migracje w jednej transakcji (brak `transaction_per_migration`) | `migrations/env.py:98-106` |
| F-8 | Testy czyszczą bazę `TRUNCATE <wszystkie tabele> RESTART IDENTITY CASCADE` przed każdym testem | `tests/conftest.py:59-66` |
| F-9 | Test round-trip migracji schodzi do `0006` i wraca — przejdzie przez downgrade `0014` | `tests/test_i18n_and_migrations.py:136-175` |
| F-10 | `create_link` commituje (`:396`), wybiera tylko `status == 'available'` (`:369`), w `pool` rezerwuje `FOR UPDATE SKIP LOCKED` (`:371`), przy ostatnim egzemplarzu woła `notify.stock_empty` (`:389-392`); dla `file` szyfruje plik GnuPG-iem **wewnątrz** tej transakcji (`:377-384`) | `app/services/delivery.py:352-397` |
| F-11 | `notify_later` robi `create_job` → **`db.session.commit()`** → `push` (bez tłumienia błędu) | `app/services/notify.py:69-77` (commit `:75`) |
| F-12 | `emit` → `open_alert` (flush + audyt, bez commita) → `notify_later` tylko dla `severity >= warning` | `app/services/notify.py:36-53`, `:80-87` |
| F-13 | `push` przy błędzie kolejki ustawia `failed` + **commit** + rzuca `ApiError(503)` | `app/jobs/core.py:99-115` |
| F-14 | `_run`: przy wyjątku `rollback()` (`:199`), retry z backoffem 10/60/300 s przez `push(delay_s=…)` bez zmiany `queued_at` (`:205-210`), po wyczerpaniu `failed` + `_alert_on_failure` | `app/jobs/core.py:179-215` |
| F-15 | `create_job` używa `begin_nested()` (SAVEPOINT) | `app/jobs/core.py:88-95` |
| F-16 | `maintenance.prune` **usuwa** zakończone joby starsze niż `retention.jobs_days` | `app/jobs/handlers.py:166-183` |
| F-17 | `platform_reset` usuwa produkty, stock, linki, joby, integracje i użytkowników | `app/services/platform_reset.py:60-72`, `:123-154` |
| F-18 | `delete_product` kasuje linki i stock `db.delete(...)` przez `execute` (`:334`, `:336`) — błąd FK poleci w `execute`, nie w commicie CRUD | `app/services/delivery.py:311-343`, `app/common/crud.py:167-176` |
| F-19 | `audit._scrub` **wyrzuca** klucze pasujące do `hash|token|code|auth|…` — `tx_hash` w szczegółach audytu zniknie | `app/common/audit.py:10`, `:14-25` |
| F-20 | `price.refresh` zapisuje tylko bieżący kurs `{"rate","fetched_at"}` (`:337`), bez poprzedniego | `app/jobs/handlers.py:308-345` |
| F-21 | `SETTINGS_SCHEMA` to allow-lista strony Ustawień; klucze spoza niej nie są nadpisywane | `app/modules/admin.py:24-55`, `:295-315` |
| F-22 | Wzorzec step-up już istnieje: reset platformy sprawdza najpierw resztę formularza, potem `totp_match_step` + `mark_step`, i commituje zużyty krok przed akcją | `app/modules/admin.py:404-431`, `:463` |
| F-23 | `create_link` przyjmuje `recipient_public_key`; dla `file` klucz jest **obowiązkowy** (`validate_recipient_public_key` → `required`), szyfrowanie to podproces `gpg` z timeoutem 10 s | `app/services/delivery.py:352-361`, `app/services/file_delivery.py:19`, `:43-56`, `:58-` (WIP) |
| F-24 | Kolejka RQ utwardzona (JSON + allow-lista callable) | `app/jobs/rq_safety.py`, `app/jobs/core.py:51-58` (commit `1727b13`) |
| F-28 | Migracja `0013` istnieje; jej downgrade odmawia, gdy są produkty `file` | `migrations/versions/0013_file_product.py:12-13`, `:27-30` |
| F-25 | Postgres 16 (`pg_current_xact_id()`, `gen_random_uuid()` wbudowane) | `docker-compose.yml:99` |
| F-26 | Sterownik `psycopg2`: SQLSTATE klasy `23` → `sqlalchemy.exc.IntegrityError` | `requirements.txt:7` |
| F-27 | Brak biblioteki Keccak-256 w zależnościach (`cryptography` ma tylko SHA3, nie Keccak) | `requirements.txt` |

---

## 1. Modele SQLAlchemy 2 (szkice do `app/models.py`)

Zasady wspólne:
- `id: Mapped[int] = mapped_column(PK, primary_key=True)` (F-1); wyjątek: `ledger_journals.id` UUID (master §5)
  i `bot_updates.update_id` (naturalny klucz Telegrama).
- Tabele mutowalne → `TimestampMixin`. Tabele append-only → tylko `created_at = _now_col()`.
- **Każde FK z tabel append-only jest `RESTRICT`** — dzięki temu triggery append-only nie potrzebują wyjątku
  na `SET NULL` jak w `audit_events` (F-6). Użytkowników aplikacja i tak nie usuwa (jedyny `DELETE` na
  `users` jest w resecie platformy, F-17 — patrz §4.6).
- Listy statusów jako stałe modułu (używane też przez testy i usługi); w `CheckConstraint` wpisane literalnie
  (migracje nie importują `app.models`, jak w całym repo).
- Kwoty XMR: `BigInteger` (piconero). Nigdy `Numeric` dla kwot krypto, nigdy `float`.

```python
import uuid
from sqlalchemy import UniqueConstraint, Uuid

ORDER_STATUSES = ("awaiting_payment", "paid", "fulfilled", "cancelled", "manual_review")
ORDER_CHANNELS = ("telegram", "web", "api", "xmrbazaar")
INVOICE_STATUSES = ("created", "pending", "detected", "partially_paid", "underpaid", "confirming",
                    "confirmed", "expired", "cancelled", "failed", "manual_review")
INVOICE_OPEN = ("created", "pending", "detected", "partially_paid", "confirming")   # liczone do limitów
LEDGER_ACCOUNTS = ("customer_receipts", "suspense", "revenue", "refund_liability", "write_off")
LEDGER_KINDS = ("receipt", "settle", "overpay", "extra", "refund_due", "refund_sent",
                "manual_settlement", "reject")
REFUND_STATUSES = ("requested", "approved", "rejected", "sent", "cancelled")


class BotCustomer(TimestampMixin, Model):
    """Klient bota. Tylko identyfikator Telegrama i język — bez username, imienia, telefonu (master §5)."""
    __tablename__ = "bot_customers"
    __table_args__ = (CheckConstraint("language IN ('pl', 'en')", name="ck_bot_customers_language"),)
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    telegram_user_id: Mapped[int] = mapped_column(BigInteger, unique=True)
    language: Mapped[str] = mapped_column(String(2), default="en", server_default="en")
    blocked: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class BotUpdate(Model):
    """Deduplikacja update'ów Telegrama: INSERT … ON CONFLICT DO NOTHING przed obsługą. Retencja 7 dni."""
    __tablename__ = "bot_updates"
    __table_args__ = (Index("ix_bot_updates_received", "received_at"),)
    update_id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    received_at: Mapped[datetime] = _now_col()


class Order(TimestampMixin, Model):
    __tablename__ = "orders"
    __table_args__ = (
        CheckConstraint("channel IN ('telegram', 'web', 'api', 'xmrbazaar')", name="ck_orders_channel"),
        CheckConstraint("status IN ('awaiting_payment', 'paid', 'fulfilled', 'cancelled', 'manual_review')",
                        name="ck_orders_status"),
        CheckConstraint("quantity = 1", name="ck_orders_quantity"),
        CheckConstraint("price_usd > 0", name="ck_orders_price"),
        CheckConstraint("public_ref ~ '^HB-[0-9A-HJKMNP-TV-Z]{8}$'", name="ck_orders_public_ref"),
        CheckConstraint("status <> 'fulfilled' OR delivery_link_id IS NOT NULL", name="ck_orders_fulfilled_link"),
        CheckConstraint("channel <> 'telegram' OR bot_customer_id IS NOT NULL", name="ck_orders_telegram_customer"),
        CheckConstraint("fulfill_attempts >= 0", name="ck_orders_fulfill_attempts"),
        CheckConstraint("flags <@ ARRAY['delivery_expired', 'delivery_revoked']::varchar[]", name="ck_orders_flags"),
        CheckConstraint("refund_address_source IS NULL OR refund_address_source IN ('customer_bot', 'customer_web')",
                        name="ck_orders_refund_address_source"),
        UniqueConstraint("channel", "external_ref", name="uq_orders_channel_external_ref"),
        Index("ix_orders_status_updated", "status", "updated_at"),
        Index("ix_orders_customer_created", "bot_customer_id", "created_at"),
        Index("ix_orders_product", "product_id"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    #: Pokazywany klientowi (np. HB-7KQ2M9AB); nie daje dostępu do niczego.
    public_ref: Mapped[str] = mapped_column(String(16), unique=True)
    #: SHA-256 tokenu `/o/<token>` (kanał web). Surowy token tylko w odpowiedzi, która go utworzyła.
    access_token_hash: Mapped[str | None] = mapped_column(String(64), unique=True)
    channel: Mapped[str] = mapped_column(String(12))
    bot_customer_id: Mapped[int | None] = mapped_column(ForeignKey("bot_customers.id", ondelete="RESTRICT"))
    product_id: Mapped[int] = mapped_column(ForeignKey("products.id", ondelete="RESTRICT"))
    quantity: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    price_usd: Mapped[Decimal] = mapped_column(Numeric(12, 2))            # snapshot ceny produktu
    status: Mapped[str] = mapped_column(String(20), default="awaiting_payment")
    flags: Mapped[list[str]] = mapped_column(ARRAY(String(30)), default=list, server_default=text("'{}'"))
    delivery_link_id: Mapped[int | None] = mapped_column(
        ForeignKey("delivery_links.id", ondelete="RESTRICT"), unique=True)
    #: SET NULL, bo `maintenance.prune` kasuje stare joby (F-16); orders nie jest append-only.
    fulfill_job_id: Mapped[int | None] = mapped_column(ForeignKey("jobs.id", ondelete="SET NULL"))
    fulfill_attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    external_ref: Mapped[str | None] = mapped_column(String(100))
    #: Adres zwrotu podany przez KLIENTA (Fernet), zanim operator złoży wniosek (§3.6, Rozbieżność D-6).
    refund_address_enc: Mapped[str] = mapped_column(Text, default="", server_default="")
    refund_address_source: Mapped[str | None] = mapped_column(String(15))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    fulfilled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Podbijany w każdym CAS statusu (bot edytuje wiadomość tylko, gdy wersja się zmieniła).
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1")
    product: Mapped[Product] = relationship()
    bot_customer: Mapped[BotCustomer | None] = relationship()


class PaymentInvoice(TimestampMixin, Model):
    __tablename__ = "payment_invoices"
    __table_args__ = (
        CheckConstraint("status IN ('created', 'pending', 'detected', 'partially_paid', 'underpaid', 'confirming', "
                        "'confirmed', 'expired', 'cancelled', 'failed', 'manual_review')", name="ck_payment_invoices_status"),
        CheckConstraint("amount_expected_atomic > 0", name="ck_payment_invoices_expected"),
        CheckConstraint("amount_received_atomic >= 0 AND amount_confirmed_atomic >= 0 "
                        "AND amount_confirmed_atomic <= amount_received_atomic", name="ck_payment_invoices_amounts"),
        CheckConstraint("price_usd > 0 AND rate_usd > 0", name="ck_payment_invoices_price_rate"),
        CheckConstraint("confirmations_required >= 1", name="ck_payment_invoices_confirmations"),
        CheckConstraint("watch_until >= expires_at", name="ck_payment_invoices_watch"),
        CheckConstraint("status IN ('created', 'failed') OR (address IS NOT NULL AND external_id IS NOT NULL)",
                        name="ck_payment_invoices_address_set"),
        CheckConstraint("address IS NULL OR address ~ '^[1-9A-HJ-NP-Za-km-z]{95,106}$'",
                        name="ck_payment_invoices_address_format"),
        # witness_pending / witness_conflict / node_degraded: 03-monero-node-access.md §4.10.
        CheckConstraint("flags <@ ARRAY['overpaid', 'late', 'witness_pending', 'witness_conflict', "
                        "'node_degraded']::varchar[]", name="ck_payment_invoices_flags"),
        UniqueConstraint("provider", "external_id", name="uq_payment_invoices_provider_external"),
        # Jedno zamówienie = jedna żywa faktura (master §5, P-9).
        Index("uq_payment_invoices_order_live", "order_id", unique=True, postgresql_where=text("status <> 'failed'")),
        Index("ix_payment_invoices_status_checked", "status", "last_checked_at"),
        Index("ix_payment_invoices_status_expires", "status", "expires_at"),
        Index("ix_payment_invoices_status_watch", "status", "watch_until"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    provider: Mapped[str] = mapped_column(String(30))                     # niezmienne (trigger, §2.4c)
    integration_id: Mapped[int] = mapped_column(ForeignKey("integrations.id", ondelete="RESTRICT"))  # niezmienne
    external_id: Mapped[str | None] = mapped_column(String(120))          # u MoneroPay = adres subaddress
    address: Mapped[str | None] = mapped_column(String(106))
    amount_expected_atomic: Mapped[int] = mapped_column(BigInteger)
    amount_received_atomic: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    amount_confirmed_atomic: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    price_usd: Mapped[Decimal] = mapped_column(Numeric(12, 2))
    rate_usd: Mapped[Decimal] = mapped_column(Numeric(18, 8))
    rate_fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    confirmations_required: Mapped[int] = mapped_column(Integer)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at_height: Mapped[int | None] = mapped_column(BigInteger)     # źródło: §3.3 [Z]
    watch_until: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="created")
    flags: Mapped[list[str]] = mapped_column(ARRAY(String(20)), default=list, server_default=text("'{}'"))
    #: Kod powodu dla kolejki manual review (mismatch, regression, double_spend, unlock_time, contract, late,
    #: underpaid, witness_conflict). Dodatek względem mastera — panel nie musi czytać ostatniego zdarzenia.
    review_reason: Mapped[str | None] = mapped_column(String(30))
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_provider_error: Mapped[str] = mapped_column(String(60), default="", server_default="")  # tylko kod
    order: Mapped[Order] = relationship()


class PaymentTransaction(Model):
    """Ostatni ZAAKCEPTOWANY stan tx. Regresja (spadek konf., zniknięcie) nie nadpisuje wiersza — §3.3."""
    __tablename__ = "payment_transactions"
    __table_args__ = (
        UniqueConstraint("provider", "tx_hash", "address", name="uq_payment_tx_provider_hash_address"),
        Index("ix_payment_tx_invoice", "invoice_id"),
        CheckConstraint("tx_hash ~ '^[0-9a-f]{64}$'", name="ck_payment_tx_hash"),
        CheckConstraint("amount_atomic > 0", name="ck_payment_tx_amount"),
        CheckConstraint("confirmations >= 0 AND unlock_time >= 0 AND (height IS NULL OR height >= 0)",
                        name="ck_payment_tx_counters"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("payment_invoices.id", ondelete="RESTRICT"))
    provider: Mapped[str] = mapped_column(String(30))
    tx_hash: Mapped[str] = mapped_column(String(64))
    address: Mapped[str] = mapped_column(String(106))
    amount_atomic: Mapped[int] = mapped_column(BigInteger)
    confirmations: Mapped[int] = mapped_column(Integer, default=0)
    height: Mapped[int | None] = mapped_column(BigInteger)
    block_timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    unlock_time: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    locked: Mapped[bool] = mapped_column(Boolean, default=True)
    double_spend_seen: Mapped[bool] = mapped_column(Boolean, default=False)
    first_seen_at: Mapped[datetime] = _now_col()
    last_seen_at: Mapped[datetime] = _now_col()
    # Świadek (03 §4.10): ustawiane RAZ, tylko NULL → wartość (trigger §2.4d), tylko przy werdykcie `agree`.
    # Informacyjne dla panelu; o potwierdzeniu decyduje świeży dowód z payment_witness_checks (§3.3).
    witness_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    witness_check_id: Mapped[int | None] = mapped_column(ForeignKey("payment_witness_checks.id", ondelete="RESTRICT"))
    witness_block_hash: Mapped[str | None] = mapped_column(String(64))


class PaymentWitnessCheck(Model):
    """Jedno sprawdzenie świadka (03 §4.10). Append-only (trigger §2.4a) — dowód rozliczenia, bez retencji.
    `txs` to allow-lista budowana w kodzie: [{tx_hash, primary_height, witness_height, witness_confirmations,
    block_hash, verdict, reason}] — nigdy surowa odpowiedź węzła."""
    __tablename__ = "payment_witness_checks"
    __table_args__ = (
        Index("ix_payment_witness_checks_invoice_created", "invoice_id", "created_at"),
        CheckConstraint("transport IN ('tor', 'tls', 'docker')", name="ck_payment_witness_checks_transport"),
        CheckConstraint("method IN ('block_inclusion', 'get_transactions')", name="ck_payment_witness_checks_method"),
        CheckConstraint("verdict IN ('agree', 'inconclusive', 'conflict')", name="ck_payment_witness_checks_verdict"),
        CheckConstraint("reason ~ '^[a-z_]{1,32}$'", name="ck_payment_witness_checks_reason"),
        CheckConstraint("witness_top_hash IS NULL OR witness_top_hash ~ '^[0-9a-f]{64}$'",
                        name="ck_payment_witness_checks_top_hash"),
        CheckConstraint("jsonb_typeof(txs) = 'array'", name="ck_payment_witness_checks_txs"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    invoice_id: Mapped[int] = mapped_column(ForeignKey("payment_invoices.id", ondelete="RESTRICT"))
    node_id: Mapped[str] = mapped_column(String(40))
    operator: Mapped[str] = mapped_column(String(80))
    transport: Mapped[str] = mapped_column(String(10))
    method: Mapped[str] = mapped_column(String(20))
    verdict: Mapped[str] = mapped_column(String(12))
    reason: Mapped[str] = mapped_column(String(32), default="", server_default="")
    witness_height: Mapped[int | None] = mapped_column(BigInteger)
    witness_top_hash: Mapped[str | None] = mapped_column(String(64))
    txs: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, default=list, server_default=text("'[]'::jsonb"))
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = _now_col()


class MoneroNodeObservation(Model):
    """Wynik sondy `payments.node_probe` (03 §5.1). Dane operacyjne: NIE append-only, prune po 14 dniach."""
    __tablename__ = "monero_node_observations"
    __table_args__ = (
        Index("ix_monero_node_observations_node_time", "node_id", "observed_at"),
        CheckConstraint("top_block_hash IS NULL OR top_block_hash ~ '^[0-9a-f]{64}$'",
                        name="ck_monero_node_observations_hash"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    node_id: Mapped[str] = mapped_column(String(40))
    observed_at: Mapped[datetime] = _now_col()
    ok: Mapped[bool] = mapped_column(Boolean)
    reason: Mapped[str] = mapped_column(String(32), default="", server_default="")
    height: Mapped[int | None] = mapped_column(BigInteger)
    top_block_hash: Mapped[str | None] = mapped_column(String(64))
    synchronized: Mapped[bool | None] = mapped_column(Boolean)
    untrusted: Mapped[bool | None] = mapped_column(Boolean)
    restricted: Mapped[bool | None] = mapped_column(Boolean)
    latency_ms: Mapped[int | None] = mapped_column(Integer)


class PaymentEvent(Model):
    """Append-only (trigger, §2.4a). `data` to allow-lista pól budowana w kodzie, nigdy surowa odpowiedź."""
    __tablename__ = "payment_events"
    __table_args__ = (
        Index("ix_payment_events_invoice_created", "invoice_id", "created_at"),
        Index("ix_payment_events_order_created", "order_id", "created_at"),     # oś czasu zamówienia w panelu
        CheckConstraint("kind ~ '^[a-z][a-z_.]{2,39}$'", name="ck_payment_events_kind"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("payment_invoices.id", ondelete="RESTRICT"))
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    kind: Mapped[str] = mapped_column(String(40))
    from_status: Mapped[str | None] = mapped_column(String(20))
    to_status: Mapped[str | None] = mapped_column(String(20))
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    actor_label: Mapped[str] = mapped_column(String(254), default="system", server_default="system")
    created_at: Mapped[datetime] = _now_col()


class LedgerJournal(Model):
    """Nagłówek dziennika. Append-only; `txid` ustawia trigger (§2.4b) — ORM nigdy go nie zapisuje."""
    __tablename__ = "ledger_journals"
    __table_args__ = (
        CheckConstraint("kind IN ('receipt', 'settle', 'overpay', 'extra', 'refund_due', 'refund_sent', "
                        "'manual_settlement', 'reject')", name="ck_ledger_journals_kind"),
        CheckConstraint("tx_hash IS NULL OR tx_hash ~ '^[0-9a-f]{64}$'", name="ck_ledger_journals_tx_hash"),
        Index("ix_ledger_journals_invoice", "invoice_id"),
        Index("ix_ledger_journals_order", "order_id"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, server_default=text("gen_random_uuid()"))
    kind: Mapped[str] = mapped_column(String(20))
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("payment_invoices.id", ondelete="RESTRICT"))
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    tx_hash: Mapped[str | None] = mapped_column(String(64))
    idem_key: Mapped[str] = mapped_column(String(160), unique=True)       # NOT NULL (master P-1)
    txid: Mapped[int] = mapped_column(BigInteger, server_default=text("0"))  # nadpisywane przez trigger
    created_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    memo: Mapped[str] = mapped_column(String(300), default="", server_default="")
    created_at: Mapped[datetime] = _now_col()


class LedgerEntry(Model):
    """Ze znakiem: + debet, − kredyt. Append-only; bilans dziennika sprawdza deferred trigger przy COMMIT."""
    __tablename__ = "ledger_entries"
    __table_args__ = (
        CheckConstraint("account IN ('customer_receipts', 'suspense', 'revenue', 'refund_liability', 'write_off')",
                        name="ck_ledger_entries_account"),
        CheckConstraint("amount_atomic <> 0", name="ck_ledger_entries_amount"),
        Index("ix_ledger_entries_journal", "journal_id"),                    # master P-6
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    journal_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("ledger_journals.id", ondelete="RESTRICT"))
    account: Mapped[str] = mapped_column(String(20))
    amount_atomic: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = _now_col()


class PaymentRefund(TimestampMixin, Model):
    __tablename__ = "payment_refunds"
    __table_args__ = (
        CheckConstraint("amount_atomic > 0", name="ck_payment_refunds_amount"),
        CheckConstraint("destination_source IN ('customer_bot', 'customer_web', 'operator')",
                        name="ck_payment_refunds_source"),
        CheckConstraint("status IN ('requested', 'approved', 'rejected', 'sent', 'cancelled')",
                        name="ck_payment_refunds_status"),
        CheckConstraint("approved_by IS NULL OR approved_by <> requested_by", name="ck_payment_refunds_two_people"),
        CheckConstraint("status NOT IN ('approved', 'sent') OR approved_by IS NOT NULL",
                        name="ck_payment_refunds_approved_by"),
        CheckConstraint("status <> 'sent' OR (tx_hash IS NOT NULL AND sent_at IS NOT NULL)",
                        name="ck_payment_refunds_sent"),
        CheckConstraint("tx_hash IS NULL OR tx_hash ~ '^[0-9a-f]{64}$'", name="ck_payment_refunds_tx_hash"),
        CheckConstraint("destination_source <> 'operator' OR length(operator_note) >= 10",
                        name="ck_payment_refunds_operator_note"),
        Index("ix_payment_refunds_status_created", "status", "created_at"),
        Index("ix_payment_refunds_order", "order_id"),
    )
    id: Mapped[int] = mapped_column(PK, primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="RESTRICT"))
    invoice_id: Mapped[int | None] = mapped_column(ForeignKey("payment_invoices.id", ondelete="RESTRICT"))
    amount_atomic: Mapped[int] = mapped_column(BigInteger)
    destination_address_enc: Mapped[str] = mapped_column(Text)             # Fernet (crypto.encrypt)
    destination_source: Mapped[str] = mapped_column(String(15))
    operator_note: Mapped[str] = mapped_column(String(300), default="", server_default="")
    reason: Mapped[str] = mapped_column(String(300), default="", server_default="")
    status: Mapped[str] = mapped_column(String(12), default="requested")
    requested_by: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    approved_by: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tx_hash: Mapped[str | None] = mapped_column(String(64))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
```

Zmiany istniejących modeli:

```python
class Product(TimestampMixin, Model):
    ...
    #: Merchant bot (D-4): w katalogu bota tylko gdy true (i active, i price_usd > 0, i rodzaj sprzedawalny §3.1).
    bot_visible: Mapped[bool] = mapped_column(Boolean, default=False, server_default=false())


class StockItem(TimestampMixin, Model):
    __table_args__ = (
        Index("ix_stock_product_status", "product_id", "status"),
        CheckConstraint("status IN ('available', 'reserved', 'delivered', 'disabled', 'failed')", name="ck_stock_status"),
        # Dodane w 0014 jako NOT VALID + VALIDATE (§2.2):
        CheckConstraint("NOT (reserved_link_id IS NOT NULL AND reserved_order_id IS NOT NULL)",
                        name="ck_stock_single_reservation"),
        CheckConstraint("reserved_order_id IS NULL OR status = 'reserved'", name="ck_stock_order_reserved_status"),
        # quantity = 1 ⇒ jedno zamówienie rezerwuje co najwyżej jeden egzemplarz.
        Index("uq_stock_items_reserved_order", "reserved_order_id", unique=True,
              postgresql_where=text("reserved_order_id IS NOT NULL")),
    )
    ...
    #: Jedyne źródło prawdy rezerwacji dla zamówienia (master §5). `use_alter` przerywa cykl
    #: orders → delivery_links → stock_items → orders, inaczej `db.metadata.sorted_tables`
    #: (używane w tests/conftest.py:64) zgłasza SAWarning o nierozwiązywalnym cyklu.
    reserved_order_id: Mapped[int | None] = mapped_column(
        ForeignKey("orders.id", ondelete="RESTRICT", use_alter=True, name="fk_stock_items_reserved_order_id"))
```

`__all__` (`app/models.py:394-398`) dostaje nowe nazwy. Kolejność klas w pliku: `BotCustomer`, `BotUpdate`
przed `Order`; `Order` po `DeliveryLink` (FK po nazwie tabeli i tak działa, ale czytelniej).

---

## 2. Migracja `0014_payments` (`down_revision = '0013'`)

`0013` (`migrations/versions/0013_file_product.py`, F-28) dodała `Product.kind = 'file'` i
`DeliveryLink.file_enc` (`app/models.py:240`, `:307`) — faza 0.5 mastera jest wykonana. `0014` nie dotyka tych
kolumn. Downgrade przez `0014` → `0013` → `0012` zadziała w teście round-trip (F-9) tylko przy pustych
tabelach płatności i braku produktów `file` (obie migracje odmawiają przy danych).

Zakres `0014` obejmuje też tabele świadka z 03 §4.10 (`payment_witness_checks`, `witness_*` w
`payment_transactions`) i `monero_node_observations` z 03 §5.1 — 03 dopuszcza to „jeśli zaakceptowane przed
fazą 1”. Jeśli właściciel nie zaakceptuje 03 przed fazą 1, te elementy wypadają do `0015` bez zmian w reszcie.

### 2.1 Kolejność operacji

```
upgrade():
  0. op.execute("SET LOCAL lock_timeout = '5s'")          # szybka porażka zamiast kolejki za długą transakcją
  1. products  ADD COLUMN bot_visible boolean NOT NULL DEFAULT false   -- PG11+: tylko metadane
  2. stock_items ADD COLUMN reserved_order_id bigint NULL             -- bez FK (orders jeszcze nie ma)
  3. CREATE TABLE bot_customers, bot_updates (+ indeksy)
  4. CREATE TABLE orders (FK: products RESTRICT, bot_customers RESTRICT, delivery_links RESTRICT,
                          jobs SET NULL; UNIQUE public_ref, access_token_hash, delivery_link_id,
                          (channel, external_ref); CHECK-i; indeksy)
  5. stock_items: FK + CHECK-i jako NOT VALID, potem VALIDATE, potem unikalny indeks częściowy (§2.2)
  6. CREATE TABLE payment_invoices, payment_witness_checks, payment_transactions, payment_events,
                  ledger_journals, ledger_entries, payment_refunds (+ indeksy, w tej kolejności — FK;
                  payment_transactions.witness_check_id wskazuje na payment_witness_checks)
  6a. CREATE TABLE monero_node_observations (03 §5.1; bez FK, bez triggerów)
  7. funkcje i triggery (§2.4)
  8. op.execute("SET LOCAL lock_timeout = DEFAULT")       # kolejne migracje w tej samej transakcji (F-7)
```

Brak kroków na danych: żadna istniejąca wartość się nie zmienia, `bot_visible` startuje jako `false`
(nikt nie zaczyna sprzedawać w bocie bez decyzji właściciela). Opcjonalny krok `users.created_by` —
patrz Rozbieżność D-5 (rekomenduję **nie** dodawać).

### 2.2 `stock_items`: NOT VALID + VALIDATE

```python
op.execute("""ALTER TABLE stock_items ADD CONSTRAINT fk_stock_items_reserved_order_id
              FOREIGN KEY (reserved_order_id) REFERENCES orders (id) ON DELETE RESTRICT NOT VALID""")
op.execute("""ALTER TABLE stock_items ADD CONSTRAINT ck_stock_single_reservation
              CHECK (NOT (reserved_link_id IS NOT NULL AND reserved_order_id IS NOT NULL)) NOT VALID""")
op.execute("""ALTER TABLE stock_items ADD CONSTRAINT ck_stock_order_reserved_status
              CHECK (reserved_order_id IS NULL OR status = 'reserved') NOT VALID""")
op.execute("ALTER TABLE stock_items VALIDATE CONSTRAINT fk_stock_items_reserved_order_id")
op.execute("ALTER TABLE stock_items VALIDATE CONSTRAINT ck_stock_single_reservation")
op.execute("ALTER TABLE stock_items VALIDATE CONSTRAINT ck_stock_order_reserved_status")
op.create_index("uq_stock_items_reserved_order", "stock_items", ["reserved_order_id"], unique=True,
                postgresql_where=sa.text("reserved_order_id IS NOT NULL"))
```

Uwaga techniczna (F-7): ponieważ cała migracja idzie w jednej transakcji, blokada `ACCESS EXCLUSIVE` z
`ADD CONSTRAINT` trwa do COMMIT, więc `NOT VALID` + `VALIDATE` **nie skraca** tu blokady. Przy ~8 wierszach
(master §5) to bez znaczenia; realną ochroną jest `lock_timeout`. Wzorzec zostaje, bo jest poprawny
i gotowy do rozdzielenia (Rozbieżność D-9). Nowa kolumna jest wszędzie NULL, więc oba CHECK-i i FK walidują się
na pewno; `CREATE INDEX` (nie `CONCURRENTLY` — niedozwolone w transakcji) na 8 wierszach trwa milisekundy.

### 2.3 Tabele (fragment — reszta 1:1 z §1)

```python
op.create_table("orders",
    sa.Column("id", sa.BigInteger(), nullable=False),
    sa.Column("public_ref", sa.String(16), nullable=False),
    sa.Column("access_token_hash", sa.String(64), nullable=True),
    sa.Column("channel", sa.String(12), nullable=False),
    sa.Column("bot_customer_id", sa.BigInteger(), nullable=True),
    sa.Column("product_id", sa.BigInteger(), nullable=False),
    sa.Column("quantity", sa.Integer(), server_default="1", nullable=False),
    sa.Column("price_usd", sa.Numeric(12, 2), nullable=False),
    sa.Column("status", sa.String(20), nullable=False),
    sa.Column("flags", postgresql.ARRAY(sa.String(30)), server_default=sa.text("'{}'"), nullable=False),
    sa.Column("delivery_link_id", sa.BigInteger(), nullable=True),
    sa.Column("fulfill_job_id", sa.BigInteger(), nullable=True),
    sa.Column("fulfill_attempts", sa.Integer(), server_default="0", nullable=False),
    sa.Column("external_ref", sa.String(100), nullable=True),
    sa.Column("refund_address_enc", sa.Text(), server_default="", nullable=False),
    sa.Column("refund_address_source", sa.String(15), nullable=True),
    sa.Column("paid_at", sa.DateTime(timezone=True)), sa.Column("fulfilled_at", sa.DateTime(timezone=True)),
    sa.Column("cancelled_at", sa.DateTime(timezone=True)),
    sa.Column("version", sa.Integer(), server_default="1", nullable=False),
    sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    sa.ForeignKeyConstraint(["product_id"], ["products.id"], ondelete="RESTRICT"),
    sa.ForeignKeyConstraint(["bot_customer_id"], ["bot_customers.id"], ondelete="RESTRICT"),
    sa.ForeignKeyConstraint(["delivery_link_id"], ["delivery_links.id"], ondelete="RESTRICT"),
    sa.ForeignKeyConstraint(["fulfill_job_id"], ["jobs.id"], ondelete="SET NULL"),
    sa.PrimaryKeyConstraint("id"),
    sa.UniqueConstraint("public_ref"), sa.UniqueConstraint("access_token_hash"),
    sa.UniqueConstraint("delivery_link_id"),
    sa.UniqueConstraint("channel", "external_ref", name="uq_orders_channel_external_ref"),
    sa.CheckConstraint(..., name="ck_orders_channel"),  # … wszystkie CHECK-i z §1 dosłownie
)
op.create_table("ledger_journals",
    sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
    ...,
    sa.Column("txid", sa.BigInteger(), server_default=sa.text("0"), nullable=False),
    ...)
```

### 2.4 Funkcje i triggery (dokładny PL/pgSQL)

**(a) Append-only: `payment_events`, `payment_witness_checks`, `ledger_journals`, `ledger_entries`** — wzorowane na
`audit_events_append_only` (`0001_initial_schema.py:315-334`), ale bez wyjątku na `SET NULL` (wszystkie FK
w tych tabelach to `RESTRICT`, §1) i z blokadą `TRUNCATE`. Komunikat zawiera `append-only` jak w istniejącym
teście (`tests/test_i18n_and_migrations.py:73-77`).

```sql
CREATE OR REPLACE FUNCTION payments_append_only() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION '% is append-only (% refused)', TG_TABLE_NAME, TG_OP
        USING ERRCODE = 'P0001';
END;
$$ LANGUAGE plpgsql;

-- dla każdej z czterech tabel
-- (<t> = payment_events | payment_witness_checks | ledger_journals | ledger_entries):
CREATE TRIGGER <t>_append_only
    BEFORE UPDATE OR DELETE ON <t>
    FOR EACH ROW EXECUTE FUNCTION payments_append_only();
CREATE TRIGGER <t>_no_truncate
    BEFORE TRUNCATE ON <t>
    FOR EACH STATEMENT EXECUTE FUNCTION payments_append_only();
```

Rekomendowane rozszerzenie (Rozbieżność D-8): ta sama para triggerów **tylko na DELETE/TRUNCATE** (UPDATE
dozwolony, bo statusy się zmieniają) dla `orders`, `payment_invoices`, `payment_transactions`,
`payment_refunds` — funkcja `payments_no_delete()` z identycznym ciałem i komunikatem `'% rows are never deleted'`.

**(b) Ledger: dziennik tylko z bieżącej transakcji + bilans przy COMMIT**

Zamiast porównywania `xmin` (master §5) — kolumna `txid` stemplowana triggerem identyfikatorem **transakcji
nadrzędnej**. Powód: `xmin` wiersza wstawionego w SAVEPOINT to xid **podtransakcji**, a aplikacja używa
SAVEPOINT-ów (`create_job` → `begin_nested`, F-15; `orders.fulfill` też, §3.5) — porównanie z
`pg_current_xact_id()` dawałoby fałszywe odrzucenia. `pg_current_xact_id()` zwraca xid nadrzędny także
wewnątrz SAVEPOINT (Postgres 13+, F-25). Szczegóły: Rozbieżność D-2.

```sql
-- Nagłówek: txid zawsze ustawia baza (wartość podana przez aplikację jest ignorowana).
CREATE OR REPLACE FUNCTION ledger_journals_stamp() RETURNS trigger AS $$
BEGIN
    NEW.txid := pg_current_xact_id()::text::bigint;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER ledger_journals_stamp
    BEFORE INSERT ON ledger_journals
    FOR EACH ROW EXECUTE FUNCTION ledger_journals_stamp();

-- Wpis: tylko do dziennika utworzonego w TEJ transakcji (natychmiast, przy INSERT).
CREATE OR REPLACE FUNCTION ledger_entries_same_transaction() RETURNS trigger AS $$
DECLARE
    journal_txid bigint;
BEGIN
    SELECT txid INTO journal_txid FROM ledger_journals WHERE id = NEW.journal_id;
    IF journal_txid IS NULL OR journal_txid <> pg_current_xact_id()::text::bigint THEN
        RAISE EXCEPTION 'ledger entry refused: journal % was not created in this transaction', NEW.journal_id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER ledger_entries_same_transaction
    BEFORE INSERT ON ledger_entries
    FOR EACH ROW EXECUTE FUNCTION ledger_entries_same_transaction();

-- Bilans: przy COMMIT każdy dziennik ma >= 2 wpisy i SUM = 0. Jedna funkcja dla obu tabel.
CREATE OR REPLACE FUNCTION ledger_journal_balanced() RETURNS trigger AS $$
DECLARE
    jid uuid;
    total numeric;          -- SUM(bigint) w Postgresie to numeric: brak przepełnienia
    n integer;
BEGIN
    IF TG_TABLE_NAME = 'ledger_journals' THEN
        jid := NEW.id;
    ELSE
        jid := NEW.journal_id;
    END IF;
    SELECT COALESCE(SUM(amount_atomic), 0), count(*) INTO total, n
      FROM ledger_entries WHERE journal_id = jid;
    IF n < 2 OR total <> 0 THEN
        RAISE EXCEPTION 'ledger journal % is not balanced (entries=%, sum=%)', jid, n, total
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NULL;
END;
$$ LANGUAGE plpgsql;

CREATE CONSTRAINT TRIGGER ledger_entries_balanced
    AFTER INSERT ON ledger_entries
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION ledger_journal_balanced();

-- Nagłówek bez wpisów też jest błędem (master: „dla każdego dziennika, który ma wpisy” — Rozbieżność D-3).
CREATE CONSTRAINT TRIGGER ledger_journals_have_entries
    AFTER INSERT ON ledger_journals
    DEFERRABLE INITIALLY DEFERRED
    FOR EACH ROW EXECUTE FUNCTION ledger_journal_balanced();
```

`ERRCODE = 'check_violation'` (23514) → psycopg2 `IntegrityError` → `sqlalchemy.exc.IntegrityError` (F-26):
usługi łapią jeden typ wyjątku. Błąd bilansu pojawia się dopiero przy `db.session.commit()` — dlatego
`ledger.post()` dodatkowo waliduje bilans w Pythonie (§3.2), a trigger jest siatką bezpieczeństwa.
Koszt: N wywołań funkcji na dziennik z N wpisami (2–3), pomijalny.

**(c) `payment_invoices`: pola niezmienne**

Master wymaga blokady `provider`/`integration_id`. Rozszerzam (Rozbieżność D-4) o pola, których zmiana
też byłaby nadużyciem: `order_id`, kwotę, cenę, kurs; `address`/`external_id` — niezmienne od chwili ustawienia.

```sql
CREATE OR REPLACE FUNCTION payment_invoices_immutable() RETURNS trigger AS $$
BEGIN
    IF NEW.provider IS DISTINCT FROM OLD.provider
       OR NEW.integration_id IS DISTINCT FROM OLD.integration_id THEN
        RAISE EXCEPTION 'payment_invoices.provider and integration_id are immutable (invoice %)', OLD.id
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.order_id IS DISTINCT FROM OLD.order_id
       OR NEW.amount_expected_atomic IS DISTINCT FROM OLD.amount_expected_atomic
       OR NEW.price_usd IS DISTINCT FROM OLD.price_usd
       OR NEW.rate_usd IS DISTINCT FROM OLD.rate_usd
       OR NEW.rate_fetched_at IS DISTINCT FROM OLD.rate_fetched_at
       OR NEW.confirmations_required IS DISTINCT FROM OLD.confirmations_required
       OR (OLD.address IS NOT NULL AND NEW.address IS DISTINCT FROM OLD.address)
       OR (OLD.external_id IS NOT NULL AND NEW.external_id IS DISTINCT FROM OLD.external_id) THEN
        RAISE EXCEPTION 'payment_invoices: frozen invoice terms cannot change (invoice %)', OLD.id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER payment_invoices_immutable
    BEFORE UPDATE ON payment_invoices
    FOR EACH ROW EXECUTE FUNCTION payment_invoices_immutable();
```

Celowo `BEFORE UPDATE` bez `OF kolumny`: działa niezależnie od tego, które kolumny ORM wpisze do `SET`.

**(d) `payment_transactions`: kolumny świadka ustawiane raz (03 §4.10)**

```sql
CREATE OR REPLACE FUNCTION payment_transactions_witness_once() RETURNS trigger AS $$
BEGIN
    IF (OLD.witness_verified_at IS NOT NULL AND NEW.witness_verified_at IS DISTINCT FROM OLD.witness_verified_at)
       OR (OLD.witness_check_id IS NOT NULL AND NEW.witness_check_id IS DISTINCT FROM OLD.witness_check_id)
       OR (OLD.witness_block_hash IS NOT NULL AND NEW.witness_block_hash IS DISTINCT FROM OLD.witness_block_hash) THEN
        RAISE EXCEPTION 'payment_transactions witness columns are set once (tx row %)', OLD.id
            USING ERRCODE = 'check_violation';
    END IF;
    IF NEW.provider IS DISTINCT FROM OLD.provider OR NEW.tx_hash IS DISTINCT FROM OLD.tx_hash
       OR NEW.address IS DISTINCT FROM OLD.address OR NEW.invoice_id IS DISTINCT FROM OLD.invoice_id
       OR NEW.amount_atomic IS DISTINCT FROM OLD.amount_atomic THEN
        RAISE EXCEPTION 'payment_transactions identity and amount are immutable (tx row %)', OLD.id
            USING ERRCODE = 'check_violation';
    END IF;
    RETURN NEW;
END;
$$ LANGUAGE plpgsql;

CREATE TRIGGER payment_transactions_witness_once
    BEFORE UPDATE ON payment_transactions
    FOR EACH ROW EXECUTE FUNCTION payment_transactions_witness_once();
```

Druga część (tożsamość i kwota tx) to dodatek w duchu D-4: zmiana kwoty i tak oznacza regresję (§3.3 p. 5),
więc kod jej nie zapisuje; baza to wymusza.

### 2.5 Downgrade (odmawia przy danych)

```python
def downgrade():
    bind = op.get_bind()
    has_data = bind.execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM orders) OR EXISTS (SELECT 1 FROM ledger_journals)"
        " OR EXISTS (SELECT 1 FROM ledger_entries)")).scalar()
    if has_data:
        raise RuntimeError("0014 downgrade refused: orders or ledger rows exist. Take scripts/backup.sh, "
                           "export the payment tables, then remove them deliberately; this migration will not.")
    op.execute("SET LOCAL lock_timeout = '5s'")
    # 1. triggery i funkcje (DROP TRIGGER IF EXISTS … ON …; DROP FUNCTION IF EXISTS …)
    # 2. DROP TABLE monero_node_observations, payment_refunds, ledger_entries, ledger_journals, payment_events,
    #    payment_transactions, payment_witness_checks, payment_invoices
    #    (odwrotnie do FK; DROP nie odpala triggerów TRUNCATE)
    # 3. stock_items: DROP INDEX uq_stock_items_reserved_order; DROP CONSTRAINT ck_stock_order_reserved_status,
    #    ck_stock_single_reservation, fk_stock_items_reserved_order_id; DROP COLUMN reserved_order_id
    # 4. DROP TABLE orders, bot_updates, bot_customers
    # 5. products DROP COLUMN bot_visible
    op.execute("SET LOCAL lock_timeout = DEFAULT")
```

`payment_invoices` nie może istnieć bez `orders` (FK), więc sprawdzenie `orders` obejmuje faktury, zdarzenia
i zwroty. Test round-trip (F-9) przechodzi, bo `_clean` czyści tabele przed każdym testem (wymaga §4.7).
Przed **jakimkolwiek** downgrade na produkcji: `bash scripts/backup.sh` (master §5).

---

## 3. Warstwa usług

### 3.0 Zasady wspólne

1. **Kolejność blokad (anty-deadlock), wszędzie ta sama:** `orders` → `payment_invoices` → `stock_items` →
   `delivery_links` → `payment_refunds`. Kto potrzebuje faktury, najpierw czyta `order_id` bez blokady, potem
   `SELECT … FROM orders … FOR UPDATE`, potem fakturę `FOR UPDATE` (Rozbieżność D-10).
2. **Wzorzec commit/push:** usługa zbiera joby w `deferred: list[Job]` (tworzone `create_job` bez commita,
   `app/jobs/core.py:75-96`), robi **jeden** `db.session.commit()`, a potem `notify.push_deferred(deferred)`,
   które tłumi `ApiError` z `push` (jak `claim`, `app/services/delivery.py:474-478`). Zgubiony push odzyskuje
   sweeper (§3.4 `sweep_fulfillment`).
3. **CAS statusów:** `UPDATE … WHERE id = :id AND status = :from` + `rowcount == 1`, zawsze w transakcji, która
   wcześniej zrobiła `FOR UPDATE` na tym wierszu; każda para `(from, to)` musi być w tabeli przejść, inaczej
   `IllegalTransition` jeszcze przed SQL. Każdy CAS dopisuje `payment_events`.
4. **HTTP do dostawcy pod blokadą wiersza** (master P-8): dozwolone, bo klient ma twardy timeout 10 s
   (master §4.2). Rekoncyliacja: jedna faktura = jedna transakcja (błąd jednej nie cofa innych).
5. **Wyjątki pakietu** w `app/services/payments/__init__.py`: `PaymentsDisabled`, `RateUnavailable(reason)`,
   `ProviderUnavailable(code)`, `ProviderContractError(code)`, `IllegalTransition(entity, frm, to)`,
   `LedgerError(code)`, `LimitExceeded(code)`. Moduły HTTP/bot mapują je na `ApiError` z kodem i18n.
6. **Nic wrażliwego w logach/jobach/audycie:** adresy i `tx_hash` w logach skracane `8…8`; w audycie klucz
   `tx` zamiast `tx_hash` (F-19); adres zwrotu nigdy (tylko Fernet w kolumnie); token `/d/` i `/o/` nigdy w
   `jobs.params/result/error`.
7. **Zero `float`** w `app/services/payments/**` i `app/services/orders.py` (test statyczny §6.9).

### 3.1 `app/services/payments/policy.py`

```python
@dataclass(frozen=True)
class Policy:
    confirmations_required: int          # ≥ 1, domyślnie 10 (D-8)
    invoice_ttl: timedelta               # 30 min
    late_watch: timedelta                # 7 dni
    underpay_tolerance_atomic: int       # 0
    max_rate_age: timedelta              # 900 s
    max_rate_jump_pct: int               # 20
    late_payment_policy: str             # tylko 'manual_review' w MVP (D-5)
    max_open_invoices: int               # 50 (globalnie)
    max_open_invoices_per_customer: int  # 3 (master §8.2)
    max_reserved_pct_per_product: int    # 50
    order_link_ttl_h: int                # 720
    sell_telegram_accounts: bool         # False (D-3)
    # Świadek i zdrowie węzłów — 03-monero-node-access.md §7.4 (zmiana: admin + step-up MFA):
    witness_required: bool               # True (False tylko przy węźle głównym operator=self, 03 §4.7)
    witness_min_agree: int               # 1
    witness_max_age: timedelta           # 300 s
    witness_retry: timedelta             # 120 s
    witness_pending_alert: timedelta     # 15 min
    expiry_requires_healthy: timedelta   # 300 s

@dataclass(frozen=True)
class Rate:
    rate_usd: Decimal
    fetched_at: datetime

def load() -> Policy:
    """Czyta klucze `payments.*` z `app_settings` z domyślnymi wartościami; wartości spoza zakresu są
    przycinane (np. confirmations < 1 → 1), nigdy nie rzuca. Klucze NIE są w SETTINGS_SCHEMA (F-21)."""

def update(changes: dict[str, Any], *, actor: User) -> Policy:
    """Waliduje allow-listę kluczy i zakresy, zapisuje, `audit.record("payments.policy_updated", …,
    {"fields": sorted(changes)})`, `notify.emit(... 'critical' …, deferred=…)`. Bez commita.
    Wołający: widok z `require("payments.configure")` PO `verify_step_up` (§5.2)."""

def node_health(now: datetime) -> NodeHealth:
    """`NodeHealth` (03 §7.2) z `app_settings['payments.node_state']` (pisze go sonda z 03 §5.1).
    Nigdy nie rzuca. Brak wiersza albo stan starszy niż 3 min → status 'unknown', intake_paused=True
    (fail-closed: bez wiedzy o węźle nie przyjmujemy nowych pieniędzy)."""

def payments_enabled() -> bool:            # Config.PAYMENTS_ENABLED (env) — nie app_settings
def ensure_enabled() -> None:              # PaymentsDisabled

def current_rate(policy: Policy, now: datetime) -> Rate:
    """Kurs z `app_settings['price.xmr_usd']` (`app/jobs/handlers.py:305-345`).
    RateUnavailable('missing' | 'stale' | 'held'): brak, starszy niż max_rate_age, albo wstrzymany
    po skoku > max_rate_jump_pct do ręcznego potwierdzenia (wymaga zmiany price.refresh, §7 D-11)."""

def confirm_rate(*, actor: User, manual_rate: Decimal | None = None) -> Rate:
    """Admin + step-up: zdejmuje `held` albo zapisuje kurs ręczny; audyt + alert. Bez commita."""

def quote_atomic(price_usd: Decimal, rate_usd: Decimal) -> int:
    """ceil(price_usd × 10^12 / rate_usd) w `decimal.localcontext()` z prec=40 i ROUND_CEILING
    (master §4.3). ValueError dla wartości ≤ 0, nieskończonych, NaN lub nie-Decimal (także bool/float)."""

def format_xmr(atomic: int) -> str:        # Decimal(atomic).scaleb(-12) → zawsze 12 miejsc, bez notacji wykładniczej

def sellable(product: Product, policy: Policy, *, channel: str) -> str | None:
    """None = można sprzedać; inaczej kod powodu: inactive, hidden (bot_visible/shop_visible wg kanału),
    unpriced (price_usd is None or <= 0), kind_not_sellable. Sprzedawalne: secret_bundle, action_only;
    telegram_account tylko gdy sell_telegram_accounts; `file` NIE w MVP (§7 D-7)."""
```

### 3.2 `app/services/payments/ledger.py`

```python
Account = Literal["customer_receipts", "suspense", "revenue", "refund_liability", "write_off"]

@dataclass(frozen=True)
class LedgerOp:
    idem_key: str
    kind: str
    entries: tuple[tuple[Account, int], ...]
    invoice_id: int | None
    order_id: int
    tx_hash: str | None = None
    memo: str = ""

def post(op: LedgerOp, *, created_by: int | None = None) -> uuid.UUID | None:
    """Jeden dziennik w bieżącej transakcji, bez commita.
    1. Walidacja w Pythonie: każda kwota to `int` (nie bool), ≠ 0; konta z Account; ≥ 2 wpisy; suma == 0;
       idem_key ≤ 160 znaków i pasuje do `^(receipt|settle|overpay|extra|refund_due|refund_sent|manual|reject):`.
       Naruszenie → LedgerError (zanim cokolwiek trafi do bazy).
    2. INSERT INTO ledger_journals … ON CONFLICT (idem_key) DO NOTHING RETURNING id.
       Brak id → zwraca None (już zaksięgowane; idempotencja).
    3. INSERT wpisów (executemany). Bilans sprawdzi też trigger przy COMMIT (§2.4b)."""

def balance(account: Account, *, invoice_id: int | None = None, order_id: int | None = None) -> int:
    """SUM(amount_atomic) przez JOIN z ledger_journals (indeksy ix_ledger_journals_invoice/_order)."""

def suspense_credit(invoice_id: int) -> int:        # = -balance('suspense', invoice_id=…); niezmiennik ≥ 0
def refund_liability_credit(order_id: int) -> int:  # = -balance('refund_liability', order_id=…)
```

Idem-klucze (uzupełnienie listy mastera, Rozbieżność D-12): `receipt:{inv}:{tx}`, `settle:{inv}`,
`overpay:{inv}`, `extra:{inv}:{tx}` (wpłata potwierdzona po rozliczeniu lub po odrzuceniu),
`reject:{inv}`, `refund_due:{refund}`, `refund_sent:{refund}`, `manual:{inv}:{n}`.

Precyzja reguły „gdzie leżą pieniądze” (master §5 tabela, Rozbieżność D-13): każda potwierdzona tx trafia
najpierw do `suspense` (`receipt`). Z `suspense` schodzą wyłącznie: `settle` (→ `revenue`, z `write_off`
przy tolerancji), `overpay`/`extra` (→ `refund_liability`), `reject` (→ `refund_liability`), `manual`
(→ `revenue`). Faktura w `underpaid`/`manual_review` **trzyma środki w `suspense` do decyzji admina** —
dopiero decyzja przenosi je do przychodu albo do zobowiązania.

### 3.3 `app/services/payments/verification.py` (czysta funkcja)

```python
@dataclass(frozen=True)
class TxSnapshot:            # zapisany wiersz payment_transactions
    tx_hash: str; address: str; amount_atomic: int; confirmations: int; height: int | None
    block_timestamp: datetime | None; unlock_time: int; locked: bool; double_spend_seen: bool
    first_seen_at: datetime

@dataclass(frozen=True)
class InvoiceSnapshot:
    id: int; order_id: int; status: str; address: str; amount_expected_atomic: int
    confirmations_required: int; expires_at: datetime; expires_at_height: int | None
    watch_until: datetime; flags: frozenset[str]; known_txs: tuple[TxSnapshot, ...]
    receipts_posted: frozenset[str]          # tx_hash z już zaksięgowanym receipt

@dataclass(frozen=True)
class Decision:
    path: tuple[str, ...]                    # kolejne statusy, każda krawędź z INVOICE_TRANSITIONS
    review_reason: str | None
    flags_add: frozenset[str]
    tx_upserts: tuple[TxSnapshot, ...]       # tylko nowe/zmienione monotonicznie
    ledger_ops: tuple[LedgerOp, ...]
    order_effect: Literal["paid", "cancelled", "manual_review"] | None
    release_reservation: bool
    alerts: tuple[str, ...]                  # kody: double_spend, regression, mismatch, contract, late,
                                             # unlock_time, witness_conflict
    amount_received_atomic: int
    amount_confirmed_atomic: int
    needs_witness: bool                      # 03 §7.3: są tx liczone wg węzła głównego bez świeżego `agree`
    witness_tx_hashes: tuple[str, ...]       # które tx sprawdzić (wejście joba payments.witness_check)

def evaluate(invoice: InvoiceSnapshot, state: ProviderInvoiceState | None, policy: Policy,
             evidence: WitnessEvidence | None, health: NodeHealth, now: datetime) -> Decision:
    """Bez bazy, bez zegara (now z parametru), bez I/O. state=None = tylko sprawdzenie wygaśnięcia.
    `WitnessEvidence` i `NodeHealth` to typy z `app/services/payments/chain/` (03 §7.2), budowane przez
    orchestrator z `payment_witness_checks` i `app_settings['payments.node_state']` przed wywołaniem."""
```

Algorytm (master §7.1 + doprecyzowania):

1. `state.address != invoice.address` → `manual_review(mismatch)`, alert.
2. Deduplikacja po `(tx_hash, address)`; dwa różne wpisy z tym samym kluczem → `manual_review(contract)`.
3. Jakakolwiek tx z `double_spend_seen` → `manual_review(double_spend)`.
4. Jakakolwiek tx z `unlock_time > 0` → `manual_review(unlock_time)` — przy 0 konf., niezależnie od polityki.
4a. (03 §7.3) Jakakolwiek tx z werdyktem świadka `conflict` → `manual_review(witness_conflict)`, flaga
   `witness_conflict`, alert krytyczny — twarde, jak `double_spend_seen`.
4b. (03 §7.3) `health.status == 'forked'` → żadnego przejścia do `confirmed` w tej obserwacji (pozostałe
   kroki działają), flaga `node_degraded`.
5. Monotoniczność względem `known_txs`: tx zniknęła, spadły `confirmations` albo zmieniła się `amount_atomic`
   → `manual_review(regression)`. Zmiana `height` jest regresją **tylko dla tx już policzonej** (jest w
   `receipts_posted`); dla tx poniżej `required` to zwykły krótki reorg — wiersz się aktualizuje, a dowód
   świadka dla starej wysokości przestaje być świeży (03 §4.8). Przy regresji wiersz NIE jest nadpisywany.
6. `received` = Σ wszystkich tx; `confirmed` = Σ tx z `confirmations ≥ required` **i** `locked == false`
   **i** (gdy `policy.witness_required`) świeży dowód: `evidence.txs[tx].verdict == 'agree'`,
   `primary_height == tx.height`, `now − evidence.checked_at ≤ witness_max_age`. Tx spełniające wszystko
   poza dowodem trafiają do `witness_tx_hashes`, `needs_witness=True`, flaga `witness_pending`
   (faktura zostaje w `confirming`). Pole `complete` dostawcy ignorowane.
7. Spóźnienie tx (Rozbieżność D-14): tx jest **na czas**, gdy `height ≤ expires_at_height` (jeśli oba znane),
   albo `block_timestamp ≤ expires_at`, albo `first_seen_at ≤ expires_at + 120 s` (widzieliśmy ją w mempoolu
   przed terminem; 120 s = 4 cykle pollingu). Inaczej spóźniona.
8. Ścieżka statusów (krawędzie wyłącznie z tabeli §6.1 mastera + D-15):
   - `pending`, brak tx: `now > expires_at` → `(expired)`, `order_effect='cancelled'`, `release_reservation`.
   - tx na czas: `pending → detected`; `received < expected` → `+partially_paid`; `received ≥ expected` →
     `+confirming`; `confirmed ≥ expected − tolerance` → `+confirmed`, `order_effect='paid'`.
     Jedna obserwacja może przejść całą ścieżkę (np. pierwsze zobaczenie przy 10 konf.).
   - `partially_paid`, termin minął, brak tx na czas, która by dopełniła → `(underpaid)`, `order_effect='manual_review'`.
   - `expired`/`cancelled` + spóźniona tx w oknie `watch_until` → `(manual_review)`, `review_reason='late'`,
     flaga `late`, `order_effect='manual_review'`.
   - `detected`/`confirming` **nie wygasają**.
9. Księgowanie: dla każdej tx, która właśnie spełnia warunek z p. 6 i nie ma jej w `receipts_posted` →
   `receipt`. Przy wejściu w `confirmed`: `settle` (z `write_off`, gdy `confirmed < expected`), `overpay`
   przy `confirmed > expected` (+ flaga `overpaid`). Faktura już `confirmed` + nowa potwierdzona tx → `receipt` + `extra`.

`INVOICE_TRANSITIONS` i `ORDER_TRANSITIONS` żyją w `orchestrator.py` / `orders.py`; test sprawdza, że
każda `Decision.path` z macierzy testowej składa się wyłącznie z dozwolonych krawędzi.

Źródło `expires_at_height` (propozycja, D-26): `open_invoice` bierze najnowszą wysokość aktywnego węzła
głównego z `monero_node_observations` (03 §5.1; `ok`, `synchronized`, `untrusted = false`, nie starszą niż
3 min) i ustawia `expires_at_height = h + ceil(invoice_ttl / 120 s)`; bez takiej obserwacji — NULL i reguła
czasowa z p. 7. Wysokość pochodzi z węzła głównego, któremu nie ufamy w pełni — dlatego to tylko jeden z
trzech warunków „na czas”, a spóźnienie zawsze kończy się `manual_review`, nigdy automatyczną stratą.

### 3.4 `app/services/payments/orchestrator.py`

```python
INVOICE_TRANSITIONS: frozenset[tuple[str, str]]   # master §6.1 + D-15

def open_invoice(order_id: int, *, lock: Literal["wait", "nowait"] = "nowait") -> PaymentInvoice:
    """Idempotentne. TX: order FOR UPDATE [NOWAIT] (status musi być awaiting_payment) → żywa faktura
    FOR UPDATE. Jest i nie 'created' → zwróć ją (bez HTTP, bez commita). Brak → INSERT 'created'
    (requote, gdy kurs starszy niż max_rate_age). Potem provider.create_invoice(amount, reference=public_ref)
    pod blokadą; sukces → CAS created→pending + external_id/address + expires_at_height (§3.3) + event;
    błąd → CAS created→failed
    + last_provider_error + event. COMMIT (jeden). Błąd dostawcy → ProviderUnavailable po commicie.
    Osierocony subaddress po timeoucie jest nieszkodliwy (nikt go nie zobaczył)."""

def refresh_invoice(invoice_id: int, *, lock: Literal["wait", "nowait", "skip"] = "nowait") -> str:
    """Treść joba `payments.check_invoice` i jednego kroku `reconcile`. Zwraca kod wyniku
    ('busy', 'unchanged', 'changed', 'provider_error', 'terminal').
    TX: order FOR UPDATE → invoice FOR UPDATE (NOWAIT/SKIP LOCKED → 'busy').
        Status terminalny i now > watch_until → 'terminal' (rollback, zero commitów).
        state = provider.get_invoice(external_id)                 # PO założeniu blokady
          ProviderUnavailable → last_checked_at, last_provider_error; COMMIT; 'provider_error'
          ProviderContractError → decision = manual_review(contract)
        evidence = witness_store.latest_evidence(invoice_id, max_age=policy.witness_max_age)  # odczyt DB (03 §4.8)
        health = policy.node_health(now)                                                      # odczyt DB
        decision = verification.evaluate(snapshot, state, policy, evidence, health, now)
        _apply(decision, deferred)                                # upsert tx, CAS-y, events, ledger,
                                                                  # orders.apply_invoice_outcome(...)
        decision.needs_witness → create_job("payments.witness_check", {"invoice_id": id},
            idempotency_key=f"payments.witness:{id}:{now_ts // witness_retry_s}") do deferred (03 §4.8);
            flaga witness_pending dłużej niż witness_pending_alert → notify (warning, deferred)
        last_checked_at = now
    COMMIT → notify.push_deferred(deferred)
    Sieć świadka NIGDY tutaj (pod blokadą) — tylko w jobie payments.witness_check (03 §4.8), który po
    zapisie dowodu wywołuje ponownie payments.check_invoice."""

def _apply(invoice: PaymentInvoice, order: Order, decision: Decision, deferred: list[Job]) -> None:
    """Upsert tx: INSERT … ON CONFLICT (provider, tx_hash, address) DO UPDATE SET confirmations, height,
    block_timestamp, locked, last_seen_at WHERE EXCLUDED.confirmations >= payment_transactions.confirmations.
    CAS po kolei dla decision.path; ledger.post dla każdej operacji; alerty przez notify.*(…, deferred)."""

def expire_due(now: datetime, *, batch: int = 50) -> int:
    """Wstrzymane w całości, gdy węzeł główny nie jest 'healthy' nieprzerwanie od expiry_requires_healthy
    (03 §5.4) — ukrycie lub opóźnienie wpłaty nie może zamienić płatności w terminie w `expired`.
    Faktury 'created'/'pending' z expires_at < now (SKIP LOCKED po zamówieniu). 'pending' → evaluate(state=None)
    → expired + order cancelled + zwolnienie rezerwacji (orders.release_reservation). 'created' starsza niż
    expires_at (provider nie odpowiedział, adresu nikt nie widział) → 'failed' (D-15). Commit per faktura."""

def reconcile(*, batch: int = 50) -> dict[str, int]:
    """Treść SYSTEM_JOB `payments.reconcile` (30 s). Kolejno: expire_due; refresh_invoice(lock='skip') dla
    faktur w INVOICE_OPEN ∪ (terminalne z watch_until > now), ORDER BY last_checked_at NULLS FIRST LIMIT batch;
    sweep_fulfillment; licznik kolejnych błędów dostawcy → alert po N (N z policy). Zwraca liczniki."""

def sweep_fulfillment(now: datetime) -> dict[str, int]:
    """Outbox recovery dla zamówień 'paid' (Rozbieżność D-16):
    - job 'queued', attempts == 0, queued_at < now − 5 min → push TEGO SAMEGO joba (CAS w _run chroni);
    - job 'queued', attempts > 0 (backoff) → re-push dopiero gdy started_at < now − 15 min;
    - job 'failed' z attempts == 0 (push się nie udał, F-13) → nowy job, NIE liczy się do limitu;
    - job 'failed' z attempts > 0 lub fulfill_job_id NULL (prune) → fulfill_attempts += 1, nowy job
      z kluczem f"order.fulfill:{order_id}:{fulfill_attempts}";
    - fulfill_attempts ≥ 5 → order paid→manual_review + alert 'critical'.
    Każde zamówienie: order FOR UPDATE SKIP LOCKED, własny commit, push po commicie."""

def cancel_invoice(invoice_id: int, *, actor_label: str, actor_id: int | None = None) -> None:
    """Klient/operator (payments.manage): pending→cancelled tylko bez żadnej tx (sprawdzane pod blokadą,
    z świeżym get_invoice); zamówienie → cancelled, zwolnienie rezerwacji. Commit."""

def settle_manually(invoice_id: int, *, actor: User, comment: str) -> None:
    """Admin (payments.settle), PO step-up. Pod blokadą: świeże get_invoice + evaluate; tylko z
    underpaid/manual_review; confirmed ≥ expected − tolerance → ledger `manual:{inv}:{n}` (suspense→revenue,
    kwota = suspense_credit), CAS → confirmed, order manual_review/cancelled→paid, create_job order.fulfill.
    Także wyjście awaryjne przy długim `witness_pending` (03 §4.5): powód `witness_unavailable` w
    payment_events. confirmed < expected → LimitExceeded('second_person_required') — patrz D-17. Komentarz
    wymagany (≥ 10 znaków), trafia do payment_events.data (nie do audytu w całości)."""

def reject_review(invoice_id: int, *, actor: User, comment: str) -> None:
    """Admin (payments.settle), PO step-up. underpaid/manual_review → cancelled (D-15); ledger `reject:{inv}`
    (suspense_credit → refund_liability); zamówienie → cancelled; zwolnienie rezerwacji; alert. Commit."""
```

### 3.5 `app/services/orders.py`

```python
ORDER_TRANSITIONS: frozenset[tuple[str, str]]   # master §6.2

@dataclass(frozen=True)
class PlacedOrder:
    order_id: int
    public_ref: str
    access_token: str | None      # surowy token /o/ (tylko kanał web), NIGDY zapisywany ani logowany

def place(product_id: int, *, channel: str, bot_customer_id: int | None = None,
          external_ref: str | None = None, actor_label: str) -> PlacedOrder:
    """Zamówienie + rezerwacja + faktura 'created'. JEDEN commit; HTTP do dostawcy NIE tutaj.
    TX:
      policy.ensure_enabled(); pol = policy.load()
      policy.node_health(now).intake_paused → LimitExceeded('intake_paused') → 503 „płatności chwilowo
        niedostępne” (03 §5.4)
      bot_customers FOR UPDATE (serializuje limity jednego klienta); blocked → LimitExceeded('blocked')
      SELECT pg_advisory_xact_lock(<PAYMENTS_LOCK>, product_id)   -- serializuje rezerwacje produktu
      product = products FOR SHARE; policy.sellable(...) → ApiError 409 z kodem
      limity w DB: otwarte faktury klienta < 3; globalnie < max_open_invoices; rezerwacje zamówień
        produktu ≤ max_reserved_pct_per_product % (dostępne + zarezerwowane dla zamówień), min. 1
      rate = policy.current_rate(pol, now) → RateUnavailable → ApiError 503 'rate_unavailable'
      amount = policy.quote_atomic(product.price_usd, rate.rate_usd)
      pool: StockItem available ORDER BY id LIMIT 1 FOR UPDATE SKIP LOCKED; brak → ApiError 409 out_of_stock
      shared: wymagany ≥ 1 available (bez blokady); action_only: nic
      INSERT orders (public_ref z secrets, retry przy kolizji w begin_nested; access_token_hash dla web)
      pool: item.status='reserved', item.reserved_order_id=order.id; jeśli to był ostatni →
        notify.stock_empty(product, deferred=d)
      INSERT payment_invoices 'created' (expires_at = now + invoice_ttl, watch_until = expires_at + late_watch,
        confirmations_required = pol.confirmations_required, provider/integration z registry.active())
      payment_events: order.created, invoice.created; audit.record("order.created", "order", id,
        {"channel", "product_id", "ref"}, actor_label=actor_label)
    COMMIT → push_deferred. Wołający (bot/web) potem orchestrator.open_invoice(order_id)."""

def apply_invoice_outcome(order: Order, invoice: PaymentInvoice, effect: str | None,
                          deferred: list[Job]) -> None:
    """Wołane z orchestrator._apply w TEJ SAMEJ transakcji (zamówienie już zablokowane). paid →
    CAS awaiting_payment|manual_review→paid, paid_at, create_job('order.fulfill', {'order_id'},
    idempotency_key=f'order.fulfill:{id}:{fulfill_attempts}'), fulfill_job_id; cancelled → CAS + release;
    manual_review → CAS + alert. Każde: version+1, event, ewentualnie bot.notify (deferred)."""

def fulfill(order_id: int) -> dict[str, Any]:
    """Treść handlera `order.fulfill` (max_attempts=5). Ścieżka sukcesu = DOKŁADNIE JEDEN commit.
    TX:
      order = orders FOR UPDATE; brak → PermanentJobError('order_not_found')
      delivery_link_id IS NOT NULL → return {'status': 'already_fulfilled'}     (zero commitów)
      status != 'paid' → return {'status': 'skipped', 'order_status': status}  (zero commitów)
      item_id = SELECT id FROM stock_items WHERE reserved_order_id = :o FOR UPDATE (może być None)
      try:
        with db.session.begin_nested():                       # SAVEPOINT — porażka nie zdejmuje blokady
          link, _ = delivery._build_link(product, stock_item_id=item_id, order_id=order.id,
                                         ttl_h=pol.order_link_ttl_h, deferred=d,
                                         actor_label=f"order:{order.public_ref}")
      except ApiError as exc (product_inactive | out_of_stock | reservation_lost):
          CAS paid→manual_review, event, notify (critical, deferred); COMMIT; push_deferred;
          raise PermanentJobError(exc.code)                   # _run zrobi rollback — nic już nie cofa
      CAS paid→fulfilled (delivery_link_id, fulfilled_at, version+1); event; audit('order.fulfilled');
      telegram → create_job('bot.notify', {'order_id', 'event': 'fulfilled'}, key=f'bot.notify:{id}:fulfilled')
    COMMIT → push_deferred(d + bot.notify)
    return {'status': 'fulfilled', 'link_id': link.id}        # token NIGDY w wyniku"""

def release_reservation(order_id: int) -> int:
    """UPDATE stock_items SET status='available', reserved_order_id=NULL WHERE reserved_order_id=:o
    AND status='reserved'; + notify.stock_refilled. Bez commita. Zwraca rowcount."""

def reissue_link(order_id: int, *, actor: User) -> tuple[DeliveryLink, str]:
    """payments.manage: zamówienie 'fulfilled' z flagą delivery_expired/delivery_revoked i starym linkiem
    expired/revoked → nowy link na TEN SAM egzemplarz: _build_link(..., reissue_from_link_id=old) z CAS
    reserved_link_id old→new; orders.delivery_link_id=new; flaga zdjęta; audit. Commit. Token zwracany
    tylko do widoku panelu (jak create_link)."""

def mark_delivery_lapsed(link_id: int, flag: Literal["delivery_expired", "delivery_revoked"]) -> bool:
    """Wołane z delivery.expire_due/revoke: dodaje flagę i event; bez commita. False, gdy link nie jest z zamówienia."""

def store_refund_address(order_id: int, address: str, *, source: str) -> None:
    """Klient (bot/web) podaje adres zwrotu: refunds.validate_address → Fernet do orders.refund_address_enc.
    Tylko gdy refund_liability_credit(order) > 0. Audit bez adresu. Commit."""
```

### 3.6 `app/services/payments/refunds.py`

```python
def validate_address(address: str, *, network: Literal["mainnet", "stagenet"]) -> str:
    """Base58 Monero (bloki 8→11 znaków), prefiks sieci (standard/subaddress; integrated odrzucany),
    checksum = pierwsze 4 bajty Keccak-256 — wymaga implementacji Keccak (F-27, Rozbieżność D-18).
    ValueError z kodem: invalid_length | invalid_chars | wrong_network | bad_checksum."""

def free_liability(order_id: int) -> int:
    """refund_liability_credit(order) − Σ amount wniosków 'requested' i 'approved' (Rozbieżność D-19)."""

def request(order_id: int, amount_atomic: int, *, actor: User, reason: str,
            use_customer_address: bool = True, operator_address: str = "", operator_note: str = "") -> PaymentRefund:
    """refunds.request (operator+). TX: order FOR UPDATE; amount ≤ free_liability → inaczej 409
    'refund_exceeds_liability'. Pełny zwrot OPŁACONEGO zamówienia: najpierw ledger refund_due:{refund}
    (revenue→refund_liability) w tej samej transakcji. Adres: z orders.refund_address_enc (customer_*) albo
    operator_address (+ notatka ≥ 10 znaków, destination_source='operator'). INSERT 'requested',
    requested_by=actor.id; event; audit (bez adresu); commit."""

def approve(refund_id: int, *, actor: User) -> PaymentRefund:
    """refunds.approve (admin), PO step-up. TX: order FOR UPDATE → refund FOR UPDATE; status 'requested';
    actor.id != requested_by; actor nie został założony przez wnioskującego (§5.3); ponowne sprawdzenie
    amount ≤ free_liability + amount (bo ten wniosek już się liczy). CAS → approved, approved_by, decided_at;
    alert 'warning' do pozostałych adminów (notify, deferred); audit; commit → push."""

def reject(refund_id: int, *, actor: User, reason: str) -> PaymentRefund      # admin; requested→rejected
def cancel(refund_id: int, *, actor: User) -> PaymentRefund                    # wnioskujący lub admin; requested|approved→cancelled

def mark_sent(refund_id: int, *, actor: User, tx_hash: str) -> PaymentRefund:
    """refunds.approve, PO step-up. approved→sent; tx_hash 64 hex; ledger refund_sent:{refund}
    (refund_liability +z / customer_receipts −z); sent_at; audit z 'tx' skróconym; commit."""

def reveal_destination(refund_id: int, *, actor: User) -> str:
    """Admin: odszyfrowanie adresu do ręcznej wysyłki; audit 'refund.destination_revealed'; commit."""
```

### 3.7 Klej: handlery i scheduler (poza listą plików, ale potrzebne do testów)

`app/jobs/handlers.py`: `@handler("payments.reconcile", timeout=120, max_attempts=1)`,
`@handler("payments.check_invoice", timeout=30, max_attempts=2)` (klucz
`payments.check_invoice:{inv}:{ts // 15}` — „Odśwież status” co najwyżej raz na 15 s),
`@handler("order.fulfill", timeout=60, max_attempts=5)`. `notify.job_failed` (`app/services/notify.py:114`)
ma traktować `order.fulfill` jako `critical`, jak `delivery.action`. `maintenance.prune` (`handlers.py:166`)
dostaje retencję `bot_updates` (7 dni) i `monero_node_observations` (14 dni, 03 §5.1); tabele append-only
(`payment_events`, `payment_witness_checks`, ledger) nigdy nie są przycinane. `SYSTEM_JOBS`
(`app/jobs/scheduler.py:16-17`) — `payments.reconcile` co 30 s, `payments.node_probe` co 60 s (03 §5.1) i
`price.refresh` co 300 s **tylko przy `PAYMENTS_ENABLED`** (tuple jest dziś statyczny).
Handlery `payments.witness_check` i `payments.node_probe` (kolejka `payments`) projektuje 03 §4.8/§5.1;
ten dokument dostarcza im tylko tabele (§1) i wejście (`Decision.witness_tx_hashes`).

---

## 4. Refaktor `delivery.py` / `notify.py` i miejsca wywołań

**Warunek wstępny spełniony:** praca nad `file` jest w commicie `1727b13` (`0013`, F-28) i `create_link`
już przyjmuje `recipient_public_key` (F-23). Refaktor poniżej przenosi ten parametr i gałąź `file`
(`app/services/delivery.py:358-361`, `:377-384`) do `_build_link` bez zmiany semantyki.

### 4.1 `app/services/notify.py` (additive)

```python
def notify_later(alert: Alert, *, deferred: list[Job] | None = None) -> None:
    """deferred is None → zachowanie bez zmian (create_job + commit + push, :69-77).
    deferred podane → tylko create_job; jeśli utworzony, dopisz do listy. Zero commitów."""

def emit(source_type, source_id, title, message, severity, *, deferred: list[Job] | None = None) -> Alert | None
def stock_empty(product: Product, *, deferred: list[Job] | None = None) -> None

def push_deferred(jobs: Iterable[Job]) -> None:
    """Po commicie wołającego: push każdego joba; ApiError (kolejka niedostępna) tłumione — job ma już
    status failed i widać go na przeglądzie (ten sam kontrakt co claim, delivery.py:474-478)."""

# nowe zdarzenia (tylko metadane: public_ref, id faktury, kod powodu — nigdy adres, pełny tx_hash, token):
def order_needs_review(order: Order, reason: str, *, deferred: list[Job]) -> None      # critical
def payment_anomaly(invoice: PaymentInvoice, reason: str, *, deferred: list[Job]) -> None  # critical
def refund_approved(refund: PaymentRefund, *, deferred: list[Job]) -> None              # warning
def policy_changed(fields: list[str], *, deferred: list[Job]) -> None                    # critical
```

Wszystkie istniejące wywołania z domyślnym `deferred=None` zachowują dzisiejsze zachowanie (§4.5).

### 4.2 `app/services/delivery.py`: `_build_link` + `create_link`

```python
def _build_link(product: Product, *, deferred: list[Job], stock_item_id: int | None = None,
                order_id: int | None = None, reissue_from_link_id: int | None = None,
                ttl_h: int | None = None, max_views: int | None = None, note: str = "",
                actor_label: str | None = None, recipient_public_key: str = "") -> tuple[DeliveryLink, str]:
    """Wszystko, co dziś robi create_link (:352-397), BEZ commita.
    - product inactive → ApiError('product_inactive', 409)            (bez zmian)
    - `file`: walidacja recipient_public_key (wymagany) i szyfrowanie gpg wybranego egzemplarza do
      link.file_enc (:358-361, :377-384)                              (bez zmian; patrz uwaga niżej)
    - stock_item_id is None → dotychczasowy wybór: available, pool FOR UPDATE SKIP LOCKED / shared najnowszy;
      brak → ApiError('out_of_stock', 409); pool: reserved + reserved_link_id; ostatni → notify.stock_empty(product,
      deferred=deferred)                                               (bez zmian poza deferred)
    - stock_item_id podany (zamówienie): wymaga order_id XOR reissue_from_link_id;
        po flush linku: UPDATE stock_items SET reserved_link_id=:link, reserved_order_id=NULL
          WHERE id=:item AND product_id=:p AND status='reserved' AND reserved_order_id=:order
        (reissue: … AND reserved_link_id=:old_link); rowcount != 1 → ApiError('reservation_lost', 409).
        Bez stock_empty (dostępność się nie zmienia).
    - audit 'link.created' (+ 'order_id' w details, gdy jest)."""

def create_link(product, *, ttl_h=None, max_views=None, note="", actor_label=None,
                recipient_public_key: str = "") -> tuple[DeliveryLink, str]:
    deferred: list[Job] = []
    link, token = _build_link(product, deferred=deferred, ttl_h=ttl_h, max_views=max_views, note=note,
                              actor_label=actor_label, recipient_public_key=recipient_public_key)
    db.session.commit()
    notify.push_deferred(deferred)
    return link, token
```

**Jedyna obserwowalna zmiana zachowania `create_link` (świadoma, do testu):** dziś przy ostatnim egzemplarzu
`notify_later` commituje link **w środku** funkcji (`notify.py:75`), a gdy kolejka leży, `push` rzuca
`ApiError(503)` (`core.py:115`) — link jest już zapisany, ale wołający dostaje 503, token przepada, a audyt
`link.created` (`delivery.py:393-395`) nie zostaje zapisany. Po zmianie: jeden commit z linkiem, rezerwacją,
alertem i audytem; błąd kolejki tylko oznacza job alertu jako `failed`. To jest poprawka błędu, nie regresja.

Uwaga o `file`: szyfrowanie `gpg` (do 10 s, `app/services/file_delivery.py:19`) biegnie dziś wewnątrz
transakcji trzymającej `FOR UPDATE` na egzemplarzu — tak zostaje w `create_link`. Dla zamówień `file` jest i
tak niesprzedawalny (D-7); gdyby wszedł, `orders.fulfill` trzymałby blokadę zamówienia przez czas `gpg` —
do oceny wtedy (np. szyfrowanie przed transakcją na odszyfrowanej kopii z krótkiej transakcji odczytu).

### 4.3 `_release_item`, `revoke`, `expire_due` świadome zamówień

```python
def _order_id_for_link(link_id: int) -> int | None:
    return db.session.scalar(db.select(Order.id).where(Order.delivery_link_id == link_id))

def _release_item(link: DeliveryLink) -> bool:
    """False i brak zmian, gdy link należy do zamówienia (master §7.4): egzemplarz zostaje 'reserved'
    z reserved_link_id = ten link, żeby operator mógł wydać go ponownie (orders.reissue_link)."""
```

- `revoke` (`:630-637`): po CAS → `if not _release_item(link): orders.mark_delivery_lapsed(link.id, "delivery_revoked")`.
  Import `orders` lokalnie w funkcji (unikamy cyklu `orders` ↔ `delivery`), albo `mark_delivery_lapsed`
  wykonane SQL-em w `delivery.py` — decyzja implementacyjna, wynik ten sam.
- `expire_due` (`:652-661`): to samo z `"delivery_expired"`. Token i plik nadal czyszczone (`token_enc=""`, `file_enc=""`).
- `delete_product` (`:311-343`): przed czymkolwiek `if exists(orders where product_id)` → `rollback()` +
  `ApiError("product_has_orders", "…", 409)`. Bez tego `db.delete(DeliveryLink)` (`:334`) wywaliłby FK
  `RESTRICT` w `execute`, poza `_commit_or_conflict` (F-18) → 500. `product_delete_impact` (`:294-308`)
  dostaje licznik `orders`, a moduł `_product_delete` (`app/modules/delivery.py:67-83`) sprawdza go przed
  pytaniem o potwierdzenie.

### 4.4 Inne miejsca, które `0014` łamie, jeśli ich nie poprawić

| Miejsce | Problem | Zmiana |
|---|---|---|
| `platform_reset.busy_reason` (`app/services/platform_reset.py:101`) | reset usuwa produkty/stock/joby/integracje/użytkowników (F-17) → FK `RESTRICT` z tabel płatności → błąd w połowie | nowy powód `reset_payments_present`, gdy istnieje jakiekolwiek `orders` (dane finansowe zostają, jak `audit_events`); klucz i18n `error.reset_payments_present` |
| `maintenance.prune` (`app/jobs/handlers.py:171-173`) | usuwa joby wskazywane przez `orders.fulfill_job_id` | rozwiązane `ON DELETE SET NULL` (§1); sweeper traktuje NULL jak brak joba |
| usuwanie integracji (`app/common/crud.py:167-176`) | `payment_invoices.integration_id RESTRICT` | CRUD mapuje `IntegrityError` na 409 `conflict` (`crud.py:112-119`) — działa; ładniejszy komunikat opcjonalnie w `_before_delete` (`app/modules/integrations.py:121`) |
| `tests/conftest.py:59-66` | `TRUNCATE` odbije się od `BEFORE TRUNCATE` | §4.7 |

### 4.5 Miejsca wywołań, które MUSZĄ zachować dzisiejsze zachowanie

`create_link` (sygnatura publiczna bez zmian, łącznie z `recipient_public_key`):

| Wywołanie | Plik:linia |
|---|---|
| `_new_link` → UI `links_new` i API `POST /api/v1/links` | `app/modules/delivery.py:483-490`, `:509-526`, `:582-586` |
| `POST /api/v1/external/links` (komentarz „One transaction: create_link commits…” pozostaje prawdziwy) | `app/modules/api_tokens.py:271-282` |
| testy bezpośrednie | `tests/test_notifications.py:109`, `:132`, `:257` |
| testy przez HTTP | `tests/test_delivery.py`, `tests/test_api_tokens.py`, `tests/test_file_delivery.py` (WIP), `tests/test_shop.py`, `tests/test_telegram.py`, `tests/test_warehouse.py` |

Funkcje `notify` z domyślnym `deferred=None` (bez zmiany zachowania):

| Wywołanie | Plik:linia | Uwagi |
|---|---|---|
| `notify.stock_empty` | `app/services/delivery.py:392` | przenosi się do `_build_link` z `deferred` (jedyna zmiana, §4.2) |
| `notify.stock_refilled` | `app/services/delivery.py:95`, `:116`, `:145` | bez commita już dziś |
| `notify.delivery_delivered` | `app/services/delivery.py:464` (w `claim`) | `info` → `notify_later` się nie odpala |
| `notify.job_failed` | `app/jobs/core.py:227` | commit w `notify_later` + commit w `_alert_on_failure` — zostaje |
| `notify.integration_test_ok/failed` | `app/jobs/handlers.py:49`, `:51` | commit w `notify_later` przed commitem handlera — zostaje |
| reeksport `open_alert`, `resolve_alerts`, `notify_later` | `app/jobs/handlers.py:22-24`, import w `app/modules/operations.py:14` | sygnatury tylko rozszerzone o kwarg |
| `notify.emit`, `open_alert`, `resolve_alerts` w testach | `tests/test_notifications.py:70`, `:74`, `:85-91`, `:329`, `:384-385`, `:405`, `:422`, `:434`, `:467-468`, `:487-489` | — |

`_release_item`: `delete_product` (`:329`), `revoke` (`:634`), `expire_due` (`:658`) — dla linków spoza
zamówień zachowanie identyczne.

### 4.6 Transakcja `order.fulfill` krok po kroku (kontrola „jednego commita”)

```
BEGIN
  SELECT … FROM orders WHERE id=:o FOR UPDATE
  SELECT id FROM stock_items WHERE reserved_order_id=:o FOR UPDATE
  SAVEPOINT                                  -- begin_nested
    INSERT delivery_links …                  -- _build_link
    UPDATE stock_items SET reserved_link_id=:l, reserved_order_id=NULL WHERE … (rowcount 1)
    INSERT audit_events ('link.created')
  RELEASE SAVEPOINT
  UPDATE orders SET status='fulfilled', delivery_link_id=:l, … WHERE id=:o AND status='paid'
  INSERT payment_events; INSERT audit_events ('order.fulfilled')
  INSERT jobs ('bot.notify')                 -- create_job (SAVEPOINT wewnątrz)
COMMIT                                       -- jedyny after_commit
push(bot.notify); push(odroczone alerty)     -- po commicie
```

`_run` (`app/jobs/core.py:194-197`) commituje potem własny status joba — to osobna, późniejsza
transakcja wołającego; test liczy commity wewnątrz `orders.fulfill` (§6.6).

### 4.7 `tests/conftest.py`

`_clean` musi obejść `BEFORE TRUNCATE` bez furtki w produkcji: w tej samej transakcji
`ALTER TABLE <t> DISABLE TRIGGER USER` → `TRUNCATE …` → `ALTER TABLE <t> ENABLE TRIGGER USER` dla tabel
z triggerami z §2.4 (lista z `pg_trigger` albo stała). Wymaga bycia właścicielem tabel — użytkownik testowy
tworzy je migracjami, więc jest **[Z: zweryfikować na dev DB]**. Odrzucona alternatywa: GUC
`hub.allow_truncate` sprawdzany w triggerze (furtka dostępna też na produkcji).

---

## 5. RBAC i step-up MFA (`app/common/auth.py`)

### 5.1 Uprawnienia (master §12)

```python
_READ = {"view", "payments.view"}
_OPERATE = _READ | { …dotychczasowe…, "payments.manage", "refunds.request", "bot.manage"}
ROLE_PERMISSIONS["admin"] = _OPERATE | { …dotychczasowe…, "payments.settle", "refunds.approve", "payments.configure"}

#: Każda trasa z tymi uprawnieniami MUSI wywołać verify_step_up (test introspekcyjny §6.8).
STEP_UP_PERMISSIONS = frozenset({"payments.settle", "refunds.approve", "payments.configure"})
```

`require()` (`app/common/auth.py:94-116`) dostaje jedną linię: `wrapper.required_permission = permission`
(atrybut do testu introspekcyjnego; zachowanie bez zmian).

Klucze `payments.*` **nie trafiają** do `SETTINGS_SCHEMA` (F-21) — inaczej `settings.manage` zmieniałby
politykę z pominięciem step-up. Zapis tylko przez `policy.update`.

### 5.2 Step-up

```python
STEP_UP_FIELD = "step_up_code"
STEP_UP_MAX_ATTEMPTS = 5
STEP_UP_WINDOW_SEC = 900

def verify_step_up(user: User, code: str, *, action: str, target: str = "") -> None:
    """Zużywa JEDEN świeży kod TOTP dla JEDNEJ akcji i commituje to zużycie. Rzuca ApiError:
    step_up_locked (429), step_up_unavailable (503 limiter / 403 brak MFA), step_up_invalid (403),
    step_up_replayed (403), mfa_unreadable (500)."""
    # 1. ratelimit.hit(f"stepup:{user.id}", STEP_UP_MAX_ATTEMPTS, STEP_UP_WINDOW_SEC) — liczone PRZED
    #    sprawdzeniem, fail-closed (LimiterUnavailable → 503), jak app/modules/auth_routes.py:42-51
    # 2. user.mfa_secret_enc is None → step_up_unavailable
    # 3. secret = crypto.decrypt(...); step = totp_match_step(secret, code.replace(" ", ""))   (:120-128)
    # 4. step is None → audit('auth.step_up_failed', {'action', 'reason': 'invalid'}); commit; raise
    # 5. not mark_step(user, step) (:141-149) → rollback; audit(… 'replayed'); commit; raise
    # 6. audit.record('auth.step_up', 'user', user.id, {'action': action, 'target': target}); commit
    #    — zużyty krok zostaje zużyty bez względu na wynik akcji (wzorzec app/modules/admin.py:463)

def require_fresh_totp(action: str) -> Callable:
    """Dekorator dla tras /api/v1 (JSON): czyta STEP_UP_FIELD z ciała, woła verify_step_up z target =
    wartości argumentu trasy (np. refund_id). Stosowany POD @require(...). Ustawia wrapper.step_up_action."""
```

Gdzie wpisywany jest kod: **w tym samym formularzu POST co akcja** (pole `step_up_code`,
`autocomplete="one-time-code"`, `inputmode="numeric"`), nigdy w URL ani w nagłówku. Strony panelu wołają
`verify_step_up` wprost w widoku, żeby błąd wrócił jako błąd pola formularza (wzorzec `_reset_checks`,
`app/modules/admin.py:404-431`); API używa dekoratora.

Kolejność w widoku: `@require(perm)` → walidacja reszty formularza (literówka w komentarzu nie pali kodu,
jak w resecie) → `verify_step_up` (commit) → transakcja akcji z blokadami `FOR UPDATE` → commit.

Ochrona przed powtórzeniem: `mark_step` to atomowy CAS na `users.mfa_last_step` (`auth.py:141-149`),
wspólny z logowaniem — kod użyty do logowania nie przejdzie jako step-up i odwrotnie.

Zakres jednej akcji: nie ma „okna świeżego MFA” w sesji. Weryfikacja i akcja dzieją się w jednym żądaniu;
następna akcja potrzebuje kolejnego kroku TOTP (≥ 30 s). UI musi to mówić („odczekaj nowy kod”), bo
`totp_match_step` akceptuje kroki ±1 (`auth.py:125`), a `mark_step` tylko rosnące.

### 5.3 „Zatwierdzający nie założony przez wnioskującego” bez `users.created_by`

F-4: kolumny nie ma. Rekomendacja (Rozbieżność D-5): sprawdzać w `audit_events` (append-only, F-6),
łańcuchowo:

```python
def created_by_chain(user_id: int, *, depth: int = 5) -> set[int]:
    """Id użytkowników, którzy założyli user_id, jego twórcę itd. (≤ depth), z audit_events
    action='user.created', target_type='user', target_id=str(id), actor_id IS NOT NULL."""
```

`refunds.approve` i drugi podpis przy rozliczeniu odrzucają, gdy `requested_by ∈ created_by_chain(actor.id)`.
Konto z kreatora (`actor_label="setup"`, `app/modules/setup.py:373`) nie ma twórcy — pusty łańcuch.

---

## 6. Testy (pytest; baza `_test`, `RQ_SYNC`, fake dostawca — nigdy prawdziwy MoneroPay/Telegram)

### 6.1 `tests/test_payments_schema.py` (migracja i ograniczenia)
| Test | Sprawdza |
|---|---|
| `test_0014_creates_tables_columns_and_triggers` | tabele z §1, `products.bot_visible` = false dla istniejących, triggery z §2.4 w `pg_trigger` |
| `test_0014_downgrade_refuses_with_orders` | wiersz w `orders` → `downgrade(revision="0013")` rzuca, schemat nietknięty |
| `test_0014_downgrade_roundtrip_when_empty` | `0013` i z powrotem bez błędu; nazwy ograniczeń odtworzone |
| `test_stock_item_cannot_hold_link_and_order_reservation` | UPDATE ustawiający oba wskaźniki → `IntegrityError` |
| `test_order_reservation_requires_reserved_status` | `reserved_order_id` przy `available` → `IntegrityError` |
| `test_one_reserved_item_per_order` | drugi egzemplarz z tym samym `reserved_order_id` → `IntegrityError` |
| `test_live_invoice_unique_per_order_but_failed_allowed` | druga żywa faktura → błąd; po `failed` nowa przechodzi |
| `test_invoice_provider_and_integration_immutable` | UPDATE `provider`/`integration_id` → błąd z komunikatem triggera |
| `test_invoice_terms_and_address_frozen_once_set` | zmiana kwoty/kursu/`address` po ustawieniu → błąd; pierwsze ustawienie `address` OK |
| `test_append_only_tables_refuse_update_delete_truncate` (parametryzowany: `payment_events`, `payment_witness_checks`, `ledger_journals`, `ledger_entries`) | UPDATE, DELETE, TRUNCATE → `append-only` |
| `test_tx_witness_columns_set_once` | NULL → wartość przechodzi; zmiana ustawionej → błąd; zmiana `amount_atomic`/`tx_hash` → błąd |
| `test_invoice_flags_allow_witness_values` | `witness_pending`, `witness_conflict`, `node_degraded` przechodzą; nieznana flaga → `IntegrityError` |
| `test_witness_check_txs_must_be_array` | `txs = '{}'::jsonb` → `IntegrityError` |
| `test_ledger_unbalanced_journal_fails_at_commit` | INSERT +5/−4 przechodzi, `commit()` → `IntegrityError` |
| `test_ledger_single_entry_and_empty_journal_fail` | 1 wpis / 0 wpisów → błąd przy commit |
| `test_ledger_cannot_append_to_old_journal` | dziennik z poprzedniej transakcji + para +x/−x → błąd przy INSERT |
| `test_ledger_journal_inside_savepoint_accepted` | dziennik i wpisy w `begin_nested()` → commit OK (regresja D-2) |
| `test_ledger_txid_cannot_be_forged` | INSERT z jawnym `txid` → trigger nadpisuje |
| `test_order_fulfilled_requires_link` | `status='fulfilled'` bez linku → `IntegrityError` |
| `test_conftest_cleanup_handles_append_only_tables` | po teście z danymi następny startuje z pustymi tabelami |

### 6.2 `tests/test_payments_policy.py`
| Test | Sprawdza |
|---|---|
| `test_quote_atomic_rounds_up` | tabela przypadków (np. 10.00 USD / 150.12345678 → ceil), wynik `int` |
| `test_quote_atomic_never_undercharges` | 10 000 losowych par (stały seed): `atomic × rate ≥ price × 10^12` i `(atomic−1) × rate < price × 10^12` |
| `test_quote_atomic_rejects_bad_input` | 0, ujemne, NaN, Inf, `float`, `bool` → `ValueError` |
| `test_quote_atomic_keeps_global_decimal_context` | `getcontext().prec` i zaokrąglanie bez zmian po wywołaniu |
| `test_format_xmr_twelve_places` | 1 → `0.000000000001`, 10^12 → `1.000000000000`, brak notacji `E` |
| `test_load_defaults_and_clamps` | brak kluczy → wartości z §3.1 (także `witness_*`); `confirmations_required=0` → 1 |
| `test_node_health_missing_or_stale_is_paused` | brak `payments.node_state` lub starszy niż 3 min → `unknown`, `intake_paused=True` |
| `test_current_rate_missing_stale_held` | trzy kody `RateUnavailable` |
| `test_update_policy_audits_and_alerts_critical` | audyt z listą pól, alert `critical`, brak commita w funkcji |
| `test_settings_schema_has_no_payment_keys` | żaden klucz `SETTINGS_SCHEMA` nie zaczyna się od `payments.` |
| `test_sellable_rules` | inactive/hidden/unpriced/`price_usd=0`/`file`/`telegram_account` (domyślnie) → kody |

### 6.3 `tests/test_payments_ledger.py`
| Test | Sprawdza |
|---|---|
| `test_post_writes_balanced_journal` | nagłówek + wpisy, suma 0, zwraca UUID |
| `test_post_is_idempotent` | drugi `post` z tym samym `idem_key` → `None`, jeden dziennik |
| `test_post_validates_before_db` | niezbalansowany, `0`, `True`, `1.0`, złe konto, zły prefiks klucza → `LedgerError`, zero INSERT |
| `test_balances_per_invoice_and_order` | `suspense_credit`, `refund_liability_credit` po scenariuszu |
| `test_invariants_across_scenarios` | dokładna / nadpłata / tolerancja / odrzucenie / zwrot: `suspense_credit ≥ 0`, `refund_liability_credit ≥ Σ requested+approved` |

### 6.4 `tests/test_payments_verification.py` (bez bazy)
| Test | Sprawdza |
|---|---|
| `test_exact_payment_confirms` | ścieżka `detected→confirming→confirmed`, `receipt`+`settle`, `order_effect='paid'` |
| `test_first_seen_fully_confirmed_walks_whole_path` | jedna obserwacja przy 10 konf. → cała ścieżka |
| `test_partial_then_topup` | `partially_paid` → `detected`/`confirming` |
| `test_overpay_flags_and_books_liability` | flaga `overpaid`, `overpay` = nadwyżka |
| `test_multiple_txs_summed` | dwie tx, suma dokładna |
| `test_locked_or_unconfirmed_not_counted` | `locked=True` lub konf. < wymaganych nie liczą się do `confirmed` |
| `test_unlock_time_reviews_at_zero_conf` | `unlock_time>0`, 0 konf. → `manual_review(unlock_time)` |
| `test_double_spend_reviews` | — |
| `test_regression_reviews_and_keeps_row` | zniknięcie tx / spadek konf. → review, brak `tx_upserts` dla tej tx |
| `test_address_mismatch_reviews` | — |
| `test_conflicting_duplicate_is_contract_error` | — |
| `test_provider_complete_flag_ignored` | `complete=True` przy za małej kwocie nie potwierdza |
| `test_pending_without_tx_expires` / `test_detected_never_expires` | — |
| `test_late_by_height` / `test_late_by_block_time` / `test_mempool_seen_before_deadline_is_on_time` | reguła D-14 |
| `test_partial_after_deadline_underpaid` | `underpaid`, `order_effect='manual_review'` |
| `test_late_payment_after_expiry_reviews` | `expired` + tx w `watch_until` → `manual_review(late)` |
| `test_tolerance_write_off` | tolerancja > 0: `settle` z `write_off`, suma 0 |
| `test_extra_payment_after_confirmed` | `receipt` + `extra`, status bez zmian |
| `test_every_decision_path_uses_allowed_edges` | wszystkie powyższe ścieżki ⊂ `INVOICE_TRANSITIONS` |
| `test_no_evidence_stays_confirming_and_requests_witness` | `witness_required`, brak dowodu → `confirming`, `needs_witness`, flaga `witness_pending`, brak `receipt`/`settle` |
| `test_stale_or_wrong_height_evidence_ignored` | dowód starszy niż `witness_max_age` albo `primary_height ≠ tx.height` → jak brak dowodu |
| `test_one_of_two_txs_without_agree_not_counted` | liczy się tylko tx z `agree` |
| `test_witness_conflict_reviews` | `conflict` → `manual_review(witness_conflict)`, alert |
| `test_forked_blocks_confirmation_only` | `health.status='forked'` → brak `confirmed`, flaga `node_degraded`, `detected` nadal działa |
| `test_height_change_before_counted_is_not_regression` / `test_height_change_after_counted_is_regression` | reguła §3.3 p. 5 |
| `test_witness_not_required_counts_without_evidence` | `witness_required=False` (węzeł `self`) → zachowanie z master §7.1 |

Testy `witness.judge`, `node_health.assess` i fałszywego `monerod` — 03 §8 (nie powtarzane tutaj).

### 6.5 `tests/test_payments_transitions.py`
`test_invoice_transitions_match_spec`, `test_order_transitions_match_spec` (dokładne zbiory),
`test_cas_rejects_edge_outside_table` (`IllegalTransition` bez SQL), `test_cas_false_when_status_moved`.

### 6.6 `tests/test_orders.py`
| Test | Sprawdza |
|---|---|
| `test_place_reserves_item_and_creates_created_invoice` | egzemplarz `reserved` z `reserved_order_id`, faktura `created`, kwota z kursu |
| `test_place_refusals` (parametryzowany) | out_of_stock, inactive, hidden, unpriced, stale rate, limity klienta/produktu/globalny, `intake_paused` |
| `test_place_last_item_single_commit_and_deferred_alert` | listener `after_commit` = 1; job `alert.notify` wypchnięty po commicie |
| `test_place_concurrent_last_item` | dwa wątki, jeden egzemplarz → dokładnie jedno zamówienie |
| `test_public_ref_format_and_token_hash_only` | regex `public_ref`; w bazie tylko SHA-256 tokenu `/o/` |
| `test_fulfill_creates_link_and_moves_reservation` | `reserved_link_id` = link, `reserved_order_id` NULL, order `fulfilled` |
| **`test_fulfill_commits_exactly_once`** | `event.listen(db.session(), "after_commit", …)` + `monkeypatch` na `push` w `app.jobs.core`, `app.services.delivery`, `app.services.orders` (rejestrator); asercje: 1 commit; każdy push zarejestrowany przy liczniku commitów = 1; SAVEPOINT nie liczy się jako commit |
| `test_fulfill_idempotent_when_link_exists` | drugi przebieg: 0 commitów, ten sam link |
| `test_fulfill_inactive_product_manual_review_permanent` | `PermanentJobError`, order `manual_review`, alert `critical`, jeden commit |
| `test_fulfill_reservation_lost_manual_review` | egzemplarz zabrany ręcznie → `reservation_lost` |
| `test_fulfill_without_reservation_takes_available` | zamówienie rozliczone po wygaśnięciu (rezerwacja zwolniona) dostaje wolny egzemplarz |
| `test_fulfill_never_stores_token_in_jobs` | po pełnym przepływie żaden `jobs.params/result/error` nie zawiera tokenu ani `/d/` |
| `test_fulfill_job_failure_alert_is_critical` | `notify.job_failed` dla `order.fulfill` → `critical` |
| `test_reissue_link_same_item` | po wygaśnięciu: nowy link, ten sam egzemplarz, flaga zdjęta, audyt |
| `test_cancel_releases_reservation` | `available`, `reserved_order_id` NULL, alert stock rozwiązany |
| `test_store_refund_address_encrypted_and_validated` | Fernet w kolumnie, brak adresu w audycie i logach (`caplog`) |

### 6.7 `tests/test_payments_orchestrator.py` (fake dostawca wg kontraktu master §1.4)
| Test | Sprawdza |
|---|---|
| `test_open_invoice_sets_pending_and_address` / `test_open_invoice_idempotent` | drugi raz: zero wywołań HTTP |
| `test_open_invoice_provider_error_then_retry` | `failed`, potem nowa faktura `pending` |
| `test_refresh_nowait_busy_when_locked` | drugi wątek trzyma blokadę zamówienia → `'busy'` |
| `test_refresh_confirms_and_enqueues_fulfill_once` | jeden job `order.fulfill:{id}:0` |
| `test_refresh_same_state_twice_is_noop` | bez nowych dzienników, zdarzeń, jobów |
| `test_parallel_refresh_two_threads` | jeden dziennik `settle`, jeden job fulfill |
| `test_contract_error_reviews_and_alerts` / `test_provider_unavailable_keeps_status` | — |
| `test_expire_only_created_pending_without_tx` | `detected` nie wygasa; `created` → `failed` |
| `test_expiry_held_while_node_unhealthy` | węzeł `lagging` albo `healthy` krócej niż `expiry_requires_healthy` → `pending` zostaje |
| `test_refresh_enqueues_witness_check_once_per_window` | `needs_witness` → jeden job `payments.witness:{id}:{okno}`; drugi refresh w tym oknie nie dubluje |
| `test_open_invoice_sets_expires_at_height_from_fresh_observation` | świeża obserwacja → `h + ceil(ttl/120 s)`; brak/stara → NULL |
| `test_expiry_cancels_order_and_releases` | — |
| `test_reconcile_orders_by_last_checked_and_batches` | `LIMIT`, `NULLS FIRST` |
| `test_sweeper_repushes_never_started_job` / `test_sweeper_skips_job_in_backoff` | D-16 |
| `test_sweeper_new_attempt_after_failed` / `test_sweeper_push_failure_not_counted` / `test_sweeper_gives_up_after_five` | klucz `:{n}`, limit, `manual_review` + alert |
| `test_settle_manually_full_amount_after_reprobe` | ponowne `get_invoice` przed decyzją; `manual:{inv}:{n}` |
| `test_settle_manually_short_amount_needs_second_person` | `second_person_required` |
| `test_reject_review_moves_suspense_to_liability` | — |
| `test_cancel_invoice_only_without_tx` | — |

### 6.8 `tests/test_refunds.py` i `tests/test_step_up.py`
| Test | Sprawdza |
|---|---|
| `test_request_capped_by_free_liability` / `test_parallel_requests_cannot_exceed` | dwa wątki, suma ≤ zobowiązanie |
| `test_full_refund_of_paid_order_books_refund_due` | `revenue → refund_liability` |
| `test_approve_by_requester_forbidden` / `test_approve_by_user_created_by_requester_forbidden` | także łańcuch 2 poziomy |
| `test_approve_alerts_other_admins` / `test_mark_sent_books_and_validates_tx_hash` | — |
| `test_validate_address_vectors` | znane poprawne adresy mainnet/stagenet, zła sieć, zły checksum, zła długość, adres zintegrowany |
| `test_destination_never_in_audit_logs_or_jobs` | — |
| `test_operator_address_requires_note` | CHECK + walidacja usługi |
| `test_step_up_fresh_code_audited` | audyt `auth.step_up` z `action`/`target`, bez kodu |
| `test_step_up_rejects_login_code_replay` | ten sam krok co logowanie → `step_up_replayed` |
| `test_step_up_one_code_one_action` | ten sam kod do drugiej akcji → odrzucony |
| `test_step_up_consumed_even_if_action_fails` | akcja rzuca 409 → `mfa_last_step` podbity |
| `test_step_up_rate_limit_and_fail_closed` | 6. próba → 429; limiter niedostępny → 503 |
| `test_step_up_routes_complete` | dla każdego `app.view_functions` z `required_permission ∈ STEP_UP_PERMISSIONS`: widok ma `step_up_action` albo jest na jawnej liście stron formularzowych wołających `verify_step_up` |
| `test_operator_cannot_change_policy_or_approve` | 403 |

### 6.9 `tests/test_payments_static.py`
- `test_no_float_in_payment_code`: AST wszystkich `app/services/payments/**/*.py` i `app/services/orders.py`;
  zabronione: `ast.Constant` z wartością `float`, wywołanie nazwy `float`, `import math`/`from math`,
  `json.loads` bez `parse_float=` w tych modułach. Komunikat wskazuje plik:linię.
- `test_payment_code_has_no_bare_commit_outside_allowlist`: `db.session.commit` tylko w funkcjach z
  allow-listy (`orders.place`, `orders.fulfill`, `orchestrator.open_invoice`, …) — pilnuje §3.0 p. 2.

### 6.10 Zmiany w istniejących testach (`tests/test_delivery.py`, `tests/test_notifications.py`, `tests/test_platform_reset.py`)
| Test | Sprawdza |
|---|---|
| `test_build_link_does_not_commit` | listener: 0 commitów |
| `test_create_link_single_commit_then_push` | 1 commit, push alertu po nim |
| `test_create_link_last_item_queue_down_returns_link` | zmiana z §4.2: link zwrócony, audyt `link.created` jest, job alertu `failed` |
| `test_build_link_rejects_item_of_other_order` | `reservation_lost` |
| `test_expire_due_keeps_order_item_reserved` / `test_revoke_order_link_keeps_item` | egzemplarz `reserved`, flaga na zamówieniu |
| `test_delete_product_with_orders_is_409` | usługa i trasa HTTP: 409 `product_has_orders`, nic nieusunięte |
| `test_platform_reset_refused_with_orders` | `busy_reason() == 'reset_payments_present'` |
| bez zmian i nadal zielone | `tests/test_notifications.py:122-140` (ostatni egzemplarz → alert), `tests/test_delivery.py:237` (expire), idempotencja `tests/test_api_tokens.py` |

---

## 7. Rozbieżności z masterem (z uzasadnieniem — master NIE został zmieniony)

| # | Master | Ten dokument | Dlaczego |
|---|---|---|---|
| D-1 | §5: „`orders`…” bez `flags`, bez adresu zwrotu | `orders.flags`, `refund_address_enc/_source`; `payment_invoices.review_reason`; indeks `payment_events(order_id, created_at)` | §7.4 mastera wymaga flagi `delivery_expired`, a nie ma na nią kolumny; adres klienta musi gdzieś czekać na wniosek operatora (D-6); kolejka manual review i oś czasu zamówienia bez skanowania zdarzeń |
| D-2 | §5: „`xmin` nagłówka = bieżąca transakcja” | kolumna `txid` stemplowana `pg_current_xact_id()` | `xmin` wiersza z SAVEPOINT to xid podtransakcji, a `create_job` i `fulfill` używają SAVEPOINT-ów (F-15) — fałszywe odrzucenia |
| D-3 | §5: bilans „dla każdego dziennika, który ma wpisy” | także dziennik bez wpisów i z jednym wpisem odrzucany | pusty nagłówek blokowałby `idem_key` na zawsze (`ON CONFLICT DO NOTHING`) — zdarzenie „zaksięgowane”, którego nie ma |
| D-4 | §4.2/§5: trigger tylko na `provider`/`integration_id` | też `order_id`, kwota, cena, kurs, konf., `address`/`external_id` po ustawieniu | te same argumenty insiderskie (S-3) dotyczą kwoty i adresu |
| D-5 | §10: `users.created_by` | sprawdzanie łańcuchowo przez `audit_events` `user.created` | kolumny nie ma (F-4); audyt jest append-only i działa wstecz; kolumna wymagałaby backfillu i jest edytowalna. Uwaga: reguła jednopoziomowa jest łatwa do obejścia (A zakłada B, B zakłada C) — stąd łańcuch |
| D-6 | §10: „Adres zwrotu podaje klient… → wniosek w panelu” | klient zapisuje adres na zamówieniu; wniosek (`requested_by`) zawsze składa operator | gdyby klient tworzył `payment_refunds`, `requested_by` byłby NULL i zasada dwóch osób znika |
| D-7 | §8.1: bot sprzedaje produkty `bot_visible` | `file` niesprzedawalny w MVP | `create_link` wymaga `recipient_public_key` dla `file` (F-23, `app/services/file_delivery.py:47-48`); bot nie ma klucza PGP klienta, a `gpg` w transakcji fulfillmentu trzymałby blokadę do 10 s (§4.2). Wariant „hasło losowe zamiast klucza” jest wciąż dyskusją (`.docs/handoff/claude-ux-review-2026-12-12.md:11-12`) — decyzja właściciela |
| D-8 | §5: append-only tylko events/ledger | dodatkowo zakaz DELETE/TRUNCATE na `orders`, `payment_invoices`, `payment_transactions`, `payment_refunds` | to dane finansowe; żadna ścieżka aplikacji ich nie kasuje; reset platformy i tak odmawia (§4.4) |
| D-9 | §5: „NOT VALID, potem VALIDATE, z `lock_timeout`” | wykonane, ale w jednej transakcji nie skraca blokady | F-7; przy 8 wierszach bez znaczenia; przy dużej tabeli `VALIDATE` musiałoby pójść do osobnej rewizji z `transaction_per_migration=True` lub `autocommit_block()` |
| D-10 | §7.3: „`SELECT invoice FOR UPDATE`” | najpierw `orders`, potem faktura | jedna globalna kolejność blokad; `fulfill`, anulowanie i rozliczenie blokują zamówienie — odwrotna kolejność w `check_invoice` dawałaby deadlocki |
| D-11 | §4.3: odmowa przy skoku > 20% „od poprzedniego” | `price.refresh` musi trzymać `prev_rate` i flagę `held` | dziś zapisuje tylko bieżący kurs (F-20); `_xmr_rate` czyta tylko `rate`/`fetched_at` (`app/common/ui_helpers.py:212-213`), więc dodatkowe pola są zgodne wstecz |
| D-12 | §5: lista `idem_key` | + `extra:{inv}:{tx}`, `reject:{inv}` | wpłata po rozliczeniu i odrzucenie review nie miały klucza |
| D-13 | §5 tabela: niedopłata/manual review → `refund_liability` od razu | środki zostają w `suspense` do decyzji admina | inaczej późniejsze „Rozlicz” (`suspense → revenue`) zeszłoby poniżej zera, a §6.2 i tak przewiduje „odrzucenie + dziennik zwrotu” jako decyzję |
| D-14 | §6.1/§7.1: spóźnienie tylko wg wysokości/czasu bloku | tx widziana w mempoolu przed terminem (+120 s) jest na czas | dosłowna reguła czyni spóźnioną tx wykrytą przed terminem i wykopaną po nim — sprzeczne z „`detected` nie wygasa”; czas bloku ustala górnik (niedokładny) |
| D-15 | §6.1 tabela | + `created → failed` (porzucona), + `underpaid → cancelled` i `manual_review → cancelled` (odrzucenie) | §7.3 wygasza `created`, a tabela nie ma krawędzi; §6.2 ma odrzucenie zamówienia, faktura nie miała stanu końcowego |
| D-16 | §7.3 sweeper: `queued` > 5 min → push; `failed` → próba + 1 | rozróżnienie joba w backoffie i nieudanego pusha | retry z backoffem zostaje `queued` z pierwotnym `queued_at` (F-14) — sweeper łamałby backoff; awaria Redis przez 3 min wypaliłaby 5 prób i wrzuciła opłacone zamówienia do manual review |
| D-17 | §12: rozliczenie niedopłaty „druga osoba (jak przy zwrotach)” | w MVP tylko rozliczenie pełnej kwoty; niedopłata → odrzucenie albo osobna tabela zatwierdzeń później | master nie ma struktury na oczekujące zatwierdzenie rozliczenia; budowanie jej z `payment_events` byłoby kruche |
| D-18 | §10: walidacja checksum base58 | wymaga Keccak-256 | brak w zależnościach (F-27); `hashlib.sha3_256` to inny algorytm. Decyzja: `pycryptodome` (nowa zależność) albo własna Keccak-f[1600] (~60 linii + wektory testowe). Rekomenduję własną implementację z wektorami z dokumentacji Monero — bez nowej zależności |
| D-19 | §5: „`refund_liability` ≥ suma wniosków `approved` + `sent`” | ≥ suma `requested` + `approved` | dziennik `refund_sent` już zmniejsza zobowiązanie; liczenie `sent` drugi raz dawałoby fałszywe naruszenie |
| D-20 | §1.3 p. 8, §19 R-12: „RQ używa pickle” | część „pickle” R-12 jest nieaktualna | `app/jobs/rq_safety.py` (JSON + allow-lista callable) jest w commicie `1727b13` (F-24); w R-12 zostaje sieć `internal` |
| D-21 | §1.3 p. 7: „`0013` nie istnieje” | `0013` istnieje (F-28) | faza 0.5 wykonana; refaktor §4 startuje od obecnego `create_link` z gałęzią `file` |
| D-22 | brak | `platform_reset` musi odmawiać przy zamówieniach | F-17; bez tego reset kończy się błędem FK w połowie (cała transakcja wycofana, ale komunikat byłby 500) |

**Względem `03-monero-node-access.md`** (dokument 03 nie został zmieniony):

| # | 03 | Ten dokument | Dlaczego |
|---|---|---|---|
| D-23 | §4.8: „`check_invoice` bez zmian: `FOR UPDATE` faktury” | blokada zamówienia, potem faktury | ta sama globalna kolejność blokad co D-10; nie zmienia przepływu 03 (świadek i tak działa bez blokad) |
| D-24 | §4.8: reorg (zmiana wysokości) unieważnia dowód → nowe sprawdzenie | zgoda dla tx jeszcze niepoliczonej; dla tx już policzonej (po `receipt`) → `manual_review(regression)` | po zaksięgowaniu wpłaty i ewentualnej dostawie automatyczne „odliczenie” jest niemożliwe (ledger append-only, dostawa nieodwracalna) — potrzebna decyzja człowieka. Wcześniejsza wersja tego dokumentu traktowała **każdą** zmianę wysokości jako regresję — to było za ostre (krótkie reorgi przy 1–2 konf. są normalne) i zostało poprawione |
| D-25 | §4.10: dowód w `payment_witness_checks` + `witness_*` w `payment_transactions` | przyjęte w całości; dodatkowo CHECK-i formatu (`reason`, `witness_top_hash`, `jsonb_typeof(txs)`) i niezmienność `tx_hash`/`amount_atomic`/`invoice_id` w tym samym triggerze set-once | spójność z D-4; zmiana kwoty tx i tak jest regresją, baza ma to wymuszać |
| D-26 | §7.1: `wallet_height` z `/health` „jeśli jest” | `expires_at_height` z `monero_node_observations` (węzeł główny, świeża obserwacja) | 03 dostarcza wysokość przez sondę; to zamyka otwarte pytanie z §3.3. Źródło to węzeł główny (niezaufany) — dlatego wysokość jest tylko jednym z warunków „na czas” (D-14) |
| D-27 | §5.1: stan zbiorczy w `app_settings['payments.node_state']` | czytany przez `policy.node_health()` fail-closed (brak/stary → pauza) | 03 nie mówi, co zrobić, gdy sonda nigdy nie zapisała stanu; bez tej reguły świeża instalacja przyjmowałaby płatności bez żadnej wiedzy o węźle |

---

## 8. Założenia, otwarte pytania, czego nie zweryfikowano

- **Wysokość łańcucha** dla `expires_at_height` — propozycja D-26 (z sondy 03); wymaga akceptacji autora 03.
  Brak własnego `monerod` jest obsłużony przez świadka (03) — schemat z §1 już go zawiera.
- **[Z]** Wymagany świadek (`witness_required=true`) oznacza, że bez działającej puli świadków **żadne**
  zamówienie nie zostanie dostarczone automatycznie (03 §4.5) — to świadoma decyzja 03, nie tego dokumentu.
- **[Z] Kontrakt MoneroPay** (pola, łączenie wyjść tej samej tx na jeden subaddress) — z master §1.4; od
  wyniku fazy 3 zależy, czy klucz `uq_payment_tx_provider_hash_address` potrzebuje indeksu wyjścia.
- **[Z]** Użytkownik bazy testowej jest właścicielem tabel (potrzebne do `DISABLE TRIGGER USER`, §4.7).
- **Dwóch adminów:** zasada dwóch osób przy zwrotach blokuje instalację z jednym adminem. Właściciel musi
  zdecydować, czy to akceptuje (zwroty wtedy tylko ręcznie poza systemem).
- **Stan bota** (offset `getUpdates`, licznik fencing — master §8.2) nie ma tabeli w §5 mastera; propozycja:
  wiersz `app_settings['bot.poller']` z CAS na wartości `fence` — do projektu bota.
- **Nie uruchamiałem** testów, migracji, `ruff` ani `mypy` — to dokument projektowy; żaden plik poza tym
  nie został zmieniony. PL/pgSQL nie był wykonany na Postgresie; składnia sprawdzona tylko przeglądem
  (zwłaszcza rzutowanie `pg_current_xact_id()::text::bigint` i `CREATE CONSTRAINT TRIGGER … DEFERRABLE
  INITIALLY DEFERRED` — do potwierdzenia testami §6.1 w fazie 1 przez `postgres-reviewer`).
- Numery linii plików WIP mogą się zmienić, zanim właściciel je zacommituje.
