# charli3vintage77 — Transaction Panel

## Automate. Manage. Sell.

> A self-hosted web panel for automated Telegram account acquisition and resale — built for operators who need precision, speed, and full control over their pipeline.

---

## What Is This?

**charli3vintage77 Transaction Panel** is a private web application that connects your 5SIM balance directly to a Telegram registration pipeline. You open the dashboard, pick a country, and the panel buys a virtual number, registers the account, intercepts the verification code, handles 2FA — all automatically, streamed live to your browser.

When you're ready to hand off an account to a buyer, you generate a secure link. The buyer opens it, signs into Telegram on their device, and your panel delivers the code in real time — then wipes its own session automatically. No manual steps. No leaked data.

---

## Why Use It?

Most operators in this space work with:
- Manual copy-paste of session files
- Spreadsheets tracking account status
- Multiple tools for buying numbers, logging in, and handing off

This panel replaces all of that with a **single, self-hosted interface** that covers the entire lifecycle from "buy a number" to "sold."

---

## Core Features

### Dashboard & Number Buying
Browse 150+ countries with live number availability and pricing from 5SIM. Numbers with zero available stock are hidden automatically. Sort by cheapest or priciest, search by country name, see stock levels color-coded in real time. Buy with a single click.

### Real-Time Telegram Registration
The entire registration process streams to your browser via Server-Sent Events — no polling, no page refreshes. You watch each step: number purchased → code requested → SMS received → account created. If 2FA is needed, you enter the password directly in the panel. Everything is logged per-session.

### Account Library
Every account you create is saved to PostgreSQL with its full context: phone number, country of origin, 5SIM order ID, 2FA code, 2FA email, Telethon StringSession, and current status. View and manage up to 200 accounts from a single table. Change status, set buyer API credentials, generate sell links, delete chat history — all from the panel.

### The Sell Flow
Mark an account `for_sell`. Copy the generated link (includes a secret key). Send it to your buyer.

The buyer opens the link in a browser. Your panel's stored session connects to Telegram in the background, listening for a message from `777000`. The buyer enters the phone number in the official Telegram app. The code arrives — your panel captures it instantly via an event handler — and shows it to the buyer on screen, live.

Your panel then monitors Telegram's active sessions until a new login is detected. The moment the buyer logs in: dialog deleted, your session terminated, account marked sold, file erased. The handoff is clean, verifiable, and fully automated.

**Alternative:** If the buyer just wants the session file, one click downloads a ready-to-use JSON with the StringSession — all other sessions pre-terminated.

### Security First
- Rate-limited login (5 attempts → 5-minute lockout via Redis)
- `hmac.compare_digest()` for timing-safe password checks
- Sell page authentication: account ID + HMAC-signed secret key
- Path traversal protection on session file imports
- Security headers on every response (`X-Frame-Options: DENY`, etc.)

### Flexible Deployment
Three modes out of the box:
- **Full Docker** — one command, everything containerized
- **Hybrid** — PostgreSQL + Redis in Docker, Flask running locally
- **Manual** — bring your own database and Redis

Self-contained installer for both Windows (`setup.ps1`) and Linux/macOS (`setup.sh`). Copy the `.install/` folder anywhere, run the script, follow the prompts.

---

## Technology

```
Python 3.13 + Flask 3.x      — web framework
Telethon 1.44 (MTProto)      — Telegram protocol client
5SIM API via fivesim          — virtual number acquisition
PostgreSQL 16                 — account storage
Redis 7                       — rate limiting
SSE (Server-Sent Events)      — real-time browser updates
Docker + Compose              — containerized deployment
```

---

## Who Is This For?

- Operators who buy, register, and resell Telegram accounts at scale
- Teams that need a shared, auditable interface instead of scripts per person
- Anyone tired of losing sessions, forgetting 2FA codes, or botching handoffs

---

## Supporting the Project

This panel was built and refined over real operational use. Every feature exists because it was needed. If it saves you time or simplifies your workflow:

- **Star the repo** on GitHub — it helps other operators find it
- **Report issues** — if something breaks, open an issue with the SSE logs from your browser console
- **Contribute** — pull requests welcome, especially for new features or additional country name translations

The project is maintained as a personal tool first. If it's useful to the wider community, even better.

---

## Quick Start

```bash
# Linux / macOS — copy .install/ folder anywhere, then:
bash setup.sh

# Windows — copy .install\ folder anywhere, then:
powershell -ExecutionPolicy Bypass -File setup.ps1
```

You'll be asked for your 5SIM API key, Telegram API ID/Hash, and a panel password. Everything else is generated automatically.

Panel starts at `http://localhost:5000`.

---

*charli3vintage77 Transaction Panel — private, self-hosted, automated.*
