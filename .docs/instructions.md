# charli3vintage77 — Transaction Panel · Technical Documentation

> Complete reference for all features, configuration, and installation.

---

## Table of Contents

1. [Overview](#overview)
2. [Architecture](#architecture)
3. [Features](#features)
4. [Configuration (`.env`)](#configuration)
5. [Installation](#installation)
6. [API Reference](#api-reference)
7. [Database Schema](#database-schema)
8. [Security Model](#security-model)
9. [Sell Flow — Detailed](#sell-flow)
10. [Telegram Flow — Detailed](#telegram-flow)
11. [Session Management](#session-management)
12. [Deployment Modes](#deployment-modes)

---

## Overview

**charli3vintage77 Transaction Panel** is a self-hosted web panel for automated Telegram account acquisition and resale. It integrates with the [5SIM](https://5sim.net) virtual number service to purchase phone numbers, registers Telegram accounts using those numbers via the Telethon MTProto library, stores sessions in PostgreSQL, and provides a unique buyer-facing sell page for account handoff.

**Tech stack:**

| Layer | Technology |
|-------|-----------|
| Web framework | Flask 3.x (Python 3.13) |
| Telegram | Telethon 1.44+ (MTProto, StringSession) |
| Number provider | 5SIM API via `fivesim` library |
| Database | PostgreSQL 16 |
| Cache / Rate limiting | Redis 7 |
| Real-time push | SSE (Server-Sent Events) |
| Container | Docker + Docker Compose |

---

## Architecture

```
Browser
  │
  ├── GET /dashboard          → session-protected Flask route
  ├── GET /accounts           → session-protected Flask route
  ├── GET /sell?code=X&sk=Y   → public sell page (HMAC-protected)
  │
  ├── POST /api/run           → starts background job thread → returns job_id
  ├── GET  /api/stream/:id    → SSE stream (auth required)
  ├── GET  /api/sell/stream/:id → SSE stream (public, job_id is the secret)
  │
  ├── POST /api/accounts/manual-login
  ├── POST /api/accounts/import-session
  ├── POST /api/accounts/:id/set-api
  ├── POST /api/accounts/:id/set-status
  └── POST /api/sell/push-code
       └── POST /api/sell/get-session

Background threads
  ├── _run_job_thread(job, country_id)     — buy number + Telegram login
  ├── _run_manual_login_thread(job, phone) — manual phone login
  ├── _run_import_session_thread(job, path)— import .json session file
  ├── _run_delete_chats_thread(job, acc_id)— clean Telegram history
  └── _sell_push_code_flow(...)            — sell handoff async flow

Storage
  ├── PostgreSQL: tgacc table (accounts)
  ├── Redis: login rate-limiting keys
  └── sessions/ folder: per-account JSON files with StringSession
```

---

## Features

### 1. Dashboard — Buy Numbers

- Fetches all available countries from 5SIM via `guest.get_prices(product=TELEGRAM)`
- Filters out countries where `total_qty == 0` (no numbers available)
- Displays: flag, country name, min price (USD), total qty badge (color-coded: green ≥ 10, yellow 1–9)
- **Sort:** cheapest first / priciest first toggle
- **Search:** real-time client-side filter
- **Collapsible list:** toggleable panel to save screen space
- **Balance display:** fetches 5SIM wallet balance in real time
- **Buy flow:** click country → POST `/api/run` → SSE stream updates UI step-by-step

### 2. Telegram Registration Flow (Automated)

The panel automatically:

1. Buys a virtual number from 5SIM for the selected country
2. Opens a Telethon client, sends `send_code_request(phone)`
3. Polls 5SIM every ~5 seconds for the incoming SMS code (up to 10 minutes)
4. Signs in using the code
5. If `SessionPasswordNeededError` → prompts operator for 2FA password via panel UI
6. If `PhoneNumberUnoccupiedError` → creates new Telegram account (signup)
7. Saves the StringSession + phone to both disk (`sessions/PHONE.json`) and PostgreSQL
8. Finishes the 5SIM order
9. Cancels and refunds order on any fatal error

SSE events pushed during flow:
- `step` — progress message
- `code` — SMS code received
- `need_2fa` — 2FA prompt needed
- `ok` — account created successfully
- `error` — fatal error with message
- `done` — stream end sentinel

### 3. Manual Login

- Operator enters an existing phone number
- Panel sends Telegram auth code to that phone
- Operator enters received code in the panel UI
- 2FA password prompt if needed
- Account saved to DB

### 4. Session Import

- Scans `sessions/` folder for `.json` files
- Each file contains: `phone`, `session` (StringSession string), `saved_at`
- Import validates the session against Telegram, fetches `get_me()`
- Saves to DB with `upsert` logic (updates if phone exists)

### 5. Accounts Management

**Per-account actions:**

| Action | Description |
|--------|-------------|
| View details | Phone, country, order ID, 2FA code, 2FA email, created at |
| Set status | `active` / `for_sell` / `sold` / `disabled` |
| Set API credentials | Buyer's `api_id` + `api_hash` (embedded in sell output) |
| Generate sell link | URL to `/sell?code=ACC_ID&sk=SELL_SECRET_KEY` |
| Copy sell link | One-click clipboard copy |
| Delete chats | Runs `delete_dialog(777000)` via Telethon |
| Delete account | Removes from DB and disk |

**Status lifecycle:**
```
active → for_sell → (buyer uses sell page) → sold
                 → disabled (manually)
```

### 6. Sell Flow (Buyer-Facing)

The `/sell` page is publicly accessible with `?code=ACC_ID&sk=SELL_SECRET_KEY`.

**Two delivery modes:**

**Mode A — Push Code (default):**
1. Seller marks account as `for_sell`, copies sell link
2. Buyer opens the link in browser
3. Panel's stored Telethon session connects to Telegram, waits for incoming message from `777000`
4. Buyer opens official Telegram app, enters the phone number → Telegram sends code to `777000` in the stored session
5. Panel captures the code via event handler (`@client.on(events.NewMessage(from_users=777000))`)
6. Code displayed to buyer in browser (real-time via SSE)
7. Panel monitors `GetAuthorizationsRequest()` for new session detection (up to 10 min)
8. On login detected: deletes `777000` dialog, logs out stored session, marks account `sold` in DB
9. Session file deleted from disk

**Mode B — Download Session File:**
1. Same sell link
2. Buyer clicks "Download session"
3. Panel invalidates all other Telegram sessions (`ResetAuthorizationRequest` for each non-current auth)
4. Returns JSON with StringSession + buyer API credentials
5. Account marked `sold`, session deleted

### 7. Delete Chats

- Connects to Telegram using stored StringSession
- Calls `delete_dialog(777000)` to remove Telegram's verification message history
- Useful to clean accounts before selling

### 8. Internationalisation

- Client-side i18n via `static/i18n.js`
- Languages: `pl` (Polish), `en` (English)
- System: `window.t('key')` for JS strings, `data-i18n="key"` for HTML text, `data-i18n-html="key"` for HTML content, `data-i18n-ph="key"` for input placeholders
- Language preference stored in `localStorage`

---

## Configuration

All configuration is in `.env` (loaded via `python-dotenv`). The app will throw `RuntimeError` on startup if any required variable is missing.

### Required Variables

| Variable | Description |
|----------|-------------|
| `API_KEY` | 5SIM API key — get from https://5sim.net → Account → API |
| `PANEL_PASSWORD` | Password to log into the web panel |
| `FLASK_SECRET_KEY` | Flask session encryption key (min 32 random chars) |
| `SELL_SECRET_KEY` | HMAC key used to authenticate sell page URLs |
| `TELETHON_API_ID` | Telegram app ID — get from https://my.telegram.org/apps |
| `TELETHON_API_HASH` | Telegram app hash — same source |

### Optional Variables

| Variable | Default | Description |
|----------|---------|-------------|
| `FLASK_ENV` | `production` | Flask environment |
| `FLASK_DEBUG` | `0` | Debug mode (cannot be `1` in production) |
| `POSTGRES_DB` | `appdb` | Database name |
| `POSTGRES_USER` | `appuser` | Database user |
| `POSTGRES_PASSWORD` | `password` | Database password |
| `POSTGRES_HOST` | `db` | Database host (`db` = Docker service name) |
| `POSTGRES_PORT` | `5432` | Database port |
| `REDIS_HOST` | `redis` | Redis host |
| `REDIS_PORT` | `6379` | Redis port |

### Example `.env`

```env
API_KEY=your_5sim_api_key_here
PANEL_PASSWORD=your_panel_password
FLASK_SECRET_KEY=a_very_long_random_string_48_chars
SELL_SECRET_KEY=another_very_long_random_string_48
FLASK_ENV=production
FLASK_DEBUG=0
POSTGRES_DB=appdb
POSTGRES_USER=appuser
POSTGRES_PASSWORD=secure_db_password
POSTGRES_HOST=db
POSTGRES_PORT=5432
REDIS_HOST=redis
REDIS_PORT=6379
TELETHON_API_ID=12345678
TELETHON_API_HASH=abcdef1234567890abcdef1234567890
```

---

## Installation

### Option A — Self-contained Installer (Recommended)

The `.install/` folder is fully self-contained. Copy it anywhere:

```bash
# Linux / macOS
bash .install/setup.sh

# Windows
powershell -ExecutionPolicy Bypass -File .install\setup.ps1
```

The installer will:
1. Ask for deployment mode (Full Docker / Hybrid / Manual)
2. Ask where to install (copies project files there)
3. Collect all API keys and passwords
4. Generate `FLASK_SECRET_KEY`, `SELL_SECRET_KEY` automatically
5. Install Python dependencies (unless Full Docker)
6. Start Docker containers

### Option B — Manual Setup

**Prerequisites:** Python 3.10+, Docker + Docker Compose, Git

```bash
# 1. Clone / copy project
cd /opt/charli3vintage77

# 2. Create .env (see Configuration section)
cp .env.example .env
nano .env

# 3. Full Docker (everything in containers)
docker compose up -d --build

# 4. OR: Hybrid (DB+Redis in Docker, Flask local)
docker compose up -d redis db
pip install -r requirements.txt
python app.py

# 5. OR: Manual (no Docker)
pip install -r requirements.txt
# Configure your own PostgreSQL and Redis, then:
python app.py
```

**The app starts on `http://localhost:5000`**

### Database Initialization

The app auto-creates the `tgacc` table on first run. No manual migration needed.

Table created by the app:
```sql
CREATE TABLE IF NOT EXISTS tgacc (
    id             VARCHAR(30)  PRIMARY KEY,
    phone          VARCHAR(20)  UNIQUE NOT NULL,
    country        VARCHAR(50),
    order_id       VARCHAR(50),
    session_file   TEXT,
    session_string TEXT,
    two_fa_code    VARCHAR(100),
    two_fa_email   VARCHAR(200),
    created_at     TIMESTAMP DEFAULT NOW(),
    status         VARCHAR(20) DEFAULT 'active',
    buyer_api_id   VARCHAR(20),
    buyer_api_hash VARCHAR(50)
);
```

---

## API Reference

All `/api/` endpoints (except sell endpoints) require a valid Flask session cookie (login first).

### Auth

| Method | Path | Description |
|--------|------|-------------|
| `GET/POST` | `/login` | Login page. POST with `password` field; on success redirects to `/login/2fa` |
| `GET/POST` | `/login/2fa` | Google Authenticator step. POST with `code` (6 digits). Shows QR setup when 2FA is not configured yet |
| `GET` | `/logout` | Clear session |

### Dashboard

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/balance` | Returns `{"balance": float, "currency": "USD"}` |
| `GET` | `/api/available-countries` | Returns list of countries with `id, name, flag, price, qty` |
| `POST` | `/api/run` | Start buy+register job. Body: `{"country": "poland"}`. Returns `{"job_id": "..."}` |
| `GET` | `/api/stream/:job_id` | SSE stream for a job |
| `POST` | `/api/input/:job_id` | Send input to a waiting job. Body: `{"type": "2fa_password", "value": "..."}` |

### Accounts

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/api/accounts` | List all accounts (max 200, newest first) |
| `DELETE` | `/api/accounts/:id` | Delete account from DB |
| `POST` | `/api/accounts/manual-login` | Start manual login. Body: `{"phone": "+48..."}` |
| `GET` | `/api/accounts/list-session-files` | List `.json` files in `sessions/` |
| `POST` | `/api/accounts/import-session` | Import session file. Body: `{"session_file": "/path/to/file.json"}` |
| `POST` | `/api/accounts/:id/set-api` | Set buyer API credentials. Body: `{"api_id": "...", "api_hash": "..."}` |
| `POST` | `/api/accounts/:id/set-status` | Set status. Body: `{"status": "for_sell"}` |
| `POST` | `/api/delete-chats/:id` | Delete 777000 dialog for account |

### Sell (Public — no auth cookie needed)

| Method | Path | Description |
|--------|------|-------------|
| `GET` | `/sell?code=ID&sk=SECRET` | Buyer-facing sell page |
| `GET` | `/api/sell/stream/:job_id` | Public SSE stream for sell flow |
| `POST` | `/api/sell/push-code` | Start push-code flow. Body: `{"acc_id": "...", "sk": "..."}` |
| `POST` | `/api/sell/get-session` | Download session file. Body: `{"acc_id": "...", "sk": "..."}` |

### SSE Event Types

| Type | Payload | Description |
|------|---------|-------------|
| `step` | `{icon, msg}` | Progress step |
| `code` | `{code}` | SMS code received from 5SIM |
| `need_2fa` | `{msg}` | 2FA password required |
| `need_email` | `{msg}` | Email code required |
| `ok` | `{phone, acc_id, two_fa, two_fa_code}` | Account created |
| `code_received` | `{code}` | Sell: code captured from 777000 |
| `waiting_login` | `{msg}` | Sell: waiting for buyer to log in |
| `login_detected` | `{msg}` | Sell: new Telegram session detected |
| `success` | `{msg, buyer_api_id, buyer_api_hash}` | Sell: handoff complete |
| `error` | `{msg}` | Fatal error |
| `done` | `{}` | Stream ended |

---

## Database Schema

```sql
tgacc
├── id              VARCHAR(30) PK     — alphanumeric, generated by app
├── phone           VARCHAR(20) UNIQUE — international format: +48...
├── country         VARCHAR(50)        — 5SIM country ID: "poland"
├── order_id        VARCHAR(50)        — 5SIM order number
├── session_file    TEXT               — path to sessions/PHONE.json
├── session_string  TEXT               — Telethon StringSession (nullable after sell)
├── two_fa_code     VARCHAR(100)       — 2FA password if set
├── two_fa_email    VARCHAR(200)       — recovery email if provided
├── created_at      TIMESTAMP          — auto-set on insert
├── status          VARCHAR(20)        — active | for_sell | sold | disabled
├── buyer_api_id    VARCHAR(20)        — custom Telegram API ID for buyer
└── buyer_api_hash  VARCHAR(50)        — custom Telegram API hash for buyer

panel_auth                             — one row (id = 1) once 2FA is set up
├── id              SMALLINT PK CHECK (id = 1)
├── totp_secret_enc TEXT               — Fernet-encrypted TOTP secret
├── last_used_step  BIGINT             — last accepted 30 s step (blocks code reuse)
└── created_at      TIMESTAMPTZ
```

**Reset 2FA** (lost phone or changed `FLASK_SECRET_KEY`):
`POSTGRES_HOST=localhost .venv/bin/python reset_totp.py` (Hybrid) or
`docker compose exec web python reset_totp.py` (Full Docker). The next login shows the QR setup again.

---

## Security Model

| Mechanism | Details |
|-----------|---------|
| Login rate limiting | Max 5 failed attempts per IP → 5-minute lockout via Redis |
| Password comparison | `hmac.compare_digest()` prevents timing attacks |
| Two-factor login | After the password, a TOTP code from Google Authenticator (30 s steps, ±1 step). Without a stored secret the panel shows a QR setup and saves the secret only after a valid code. A used code cannot be reused. Code failures count toward the same 5-attempt lockout, which is cleared only after a full login. The password step expires after 5 minutes |
| TOTP secret storage | Table `panel_auth`, encrypted with Fernet; key derived (HKDF-SHA256) from `FLASK_SECRET_KEY`. Changing that key, or losing the phone, needs `reset_totp.py` on the server |
| Session auth | Flask session cookie, 8-hour lifetime; panel routes require both `authenticated` and `mfa` flags |
| Sell page auth | Two-factor: account ID must exist + `HMAC(SELL_SECRET_KEY)` must match |
| Account ID format | Validated with `^[0-9a-z]{10,30}$` regex |
| Job ID format | UUID v4, validated before stream access |
| Session file path | `os.path.realpath()` + prefix check prevents path traversal |
| Allowed input types | Whitelist: `{app_manual_code, sms_manual_code, email_code, 2fa_password}` |
| Input length limit | Max 512 chars per input value |
| Security headers | `X-Content-Type-Options`, `X-Frame-Options: DENY`, `Referrer-Policy`, `X-XSS-Protection` |
| Server header | Removed from all responses |

---

## Sell Flow — Detailed

```
Seller                       Panel                        Buyer
  │                            │                            │
  ├── set status: for_sell ──►│                            │
  ├── copy sell link ─────────►│                            │
  │                            │                            │
  │                            │◄── GET /sell?code&sk ──────┤
  │                            │    validate acc_id + sk    │
  │                            │    load session_string     │
  │                            ├── start sell job ─────────►│ SSE stream open
  │                            │   connect Telethon         │
  │                            │   register event handler   │
  │                            │   on messages from 777000  │
  │                            │                            │
  │                            │                  Buyer enters phone in
  │                            │                  official Telegram app
  │                            │◄── 777000 message with code
  │                            │   code_received event ────►│ code shown
  │                            │                            │
  │                            │   monitor GetAuthorizations│
  │                            │   every 6 seconds          │
  │                            │◄──────────────────────────── Buyer logs in
  │                            │   login_detected event ───►│
  │                            │                            │
  │                            │   delete_dialog(777000)    │
  │                            │   log_out() stored session │
  │                            │   UPDATE status=sold       │
  │                            │   delete session file      │
  │                            │   success event ──────────►│
```

---

## Telegram Flow — Detailed

```
_run_job_thread(job, country_id)
  │
  ├── FiveSim.buy_number(country, ANY_OPERATOR, TELEGRAM)
  │       → order object with phone number
  │
  ├── TelegramClient(StringSession(""), API_ID, API_HASH)
  ├── client.connect()
  ├── client.send_code_request(phone)
  │
  ├── Poll loop (max 10 min):
  │     FiveSim.order(CHECK, order)
  │     if order.sms_code → break
  │     sleep 5s
  │
  ├── client.sign_in(phone, code)
  │     ├── OK → continue
  │     ├── SessionPasswordNeededError
  │     │     → push need_2fa
  │     │     → wait_input("2fa_password", timeout=300)
  │     │     → client.sign_in(password=pwd)
  │     └── PhoneNumberUnoccupiedError
  │           → client.sign_up(phone, first_name, last_name)
  │
  ├── session_string = client.session.save()
  ├── _save_session(phone, session_string)  → sessions/PHONE.json
  ├── _upsert_account(phone, country, ...)  → PostgreSQL
  ├── FiveSim.order(FINISH, order)
  │
  └── push ok{phone, acc_id}
```

---

## Session Management

Sessions are stored in two places:

1. **`sessions/` folder** — `PHONENUMBER.json` files:
   ```json
   {
     "phone": "+48123456789",
     "session": "1BVtsOK8Bu...(StringSession)...",
     "saved_at": 1720000000.0
   }
   ```

2. **PostgreSQL `tgacc.session_string`** — same StringSession string, NULL after account is sold

**Priority:** `session_string` from DB is used first. If NULL, falls back to reading the JSON file.

After a successful sell:
- DB `session_string` set to `NULL`
- DB `status` set to `sold`
- JSON file deleted from disk

---

## Deployment Modes

| Mode | Description | Command |
|------|-------------|---------|
| **Full Docker** | All 3 services in containers: `web`, `redis`, `db` | `docker compose up -d --build` |
| **Hybrid** | Redis + DB in Docker, Flask runs locally | `docker compose up -d redis db` then `python app.py` |
| **Manual** | No Docker. Self-manage PostgreSQL and Redis | `python app.py` (with correct `.env`) |

### Docker Services

| Service | Image | Port | Notes |
|---------|-------|------|-------|
| `web` | Built from `Dockerfile` (python:3.13-slim) | 5000 | Flask app |
| `redis` | `redis:7-alpine` | 6379 | Rate limiting |
| `db` | `postgres:16-alpine` | 5432 | Persistent volume: `postgres_data` |

### Volume Mounts

The `docker-compose.yml` mounts `.:/app:cached` for the `web` service, so code changes are reflected immediately without rebuilding.

---

*Documentation generated for charli3vintage77 Transaction Panel.*
