# XMR-SHOPS v1.0

> **Mini sklep internetowy.** Sprzedawaj dobra cyfrowe, pokazuj ceny w Monero, wydawaj towar jednorazowym linkiem i uruchamiaj akcje po dostawie.

**Legenda statusów:** **[Wdrożone]** — działa w repozytorium · **[Szkic — niewdrożone]** — zaprojektowane, nieuruchomione · **[Plan]** — w planach.

![Panel sprzedawcy: stan platformy, statystyki 7 dni i wykres linków](assets/img/01-przeglad-dostaw.png)

---

## 1. Start

XMR-SHOPS: własny, lekki sklep z jednorazowymi linkami dostawy, automatycznymi akcjami po wydaniu towaru i panelem do konfiguracji. Szybki start: [slajd 16](#16-instalacja--dziś).

## 2. Dla kogo i dlaczego

Dla sprzedawców dóbr cyfrowych, którzy rozliczają się w kryptowalutach.

| Dla kogo | Dlaczego |
|---|---|
| **Dobra cyfrowe** — paczki sekretów, produkty z samymi akcjami, konta Telegram | **Typy produktów** — dziś trzy: `secret_bundle`, `action_only`, `telegram_account` |
| **Sprzedaż przez Telegram** — wiadomość po dostawie z Twojego własnego bota | **Integracje API** — podpisany webhook albo bot |
| **Ceny w XMR** — według publicznego kursu CoinGecko XMR/USD **[Wdrożone]** | **Bezpieczeństwo** — limity, audyt, role; WAF na start w trybie monitor **[Wdrożone]** |
| **Prywatność** — instalacja bez danych osobowych, kupujący odbiera towar z linku | **Płatności XMR i XMRBazaar** — automatyczne przetwarzanie płatności i escrow: w fazie badań i projektu **[Plan]** |

## 3. Panel — przegląd **[Wdrożone]**

Produkty, zapasy i wydania w jednym miejscu: stan platformy, statystyki z 7 dni (z porównaniem tydzień do tygodnia), wykres linków dzień po dniu oraz skróty *Dodaj produkt* i *Utwórz link*. Sekcje: przegląd, linki, produkty, magazyn, akcje, integracje, zadania, harmonogramy, audyt, użytkownicy, ustawienia; języki PL/EN.

![Przegląd dostaw](assets/img/01-przeglad-dostaw.png)

## 4. Obieg towaru

**Przyjęcie** (3 metody) → **Magazyn** (available / reserved / delivered) → **Link `/d/<token>`** → **Claim** (compare-and-set) → **Akcje** (webhook, bot)

**Link nigdy nie wydaje dwa razy.**

## 5. Przyjmowanie kont **[Wdrożone]**

Trzy sposoby uzupełnienia magazynu kont Telegram:

1. **Import sesji** — plik lub ciąg istniejącej sesji; najszybciej, bez logowania.
2. **Generator 5SIM** — kupuje wirtualny numer w 5SIM i loguje się za Ciebie.
3. **Ręczne logowanie** — kod z Telegrama wpisujesz w panelu.

Zadania idą kolejką `telegram` obsługiwaną przez `worker-telegram`. Dziennik etapów: w kolejce → wysyłanie żądania kodu → oczekiwanie na kod → logowanie → konto dodane do stanu.

![Konta Telegram: trzy metody dodawania](assets/img/04-konta-telegram.png)

![Dziennik przebiegu zadania logowania](assets/img/08-dziennik-przebiegu.jpg)

## 6. Magazyn **[Wdrożone]**

Stany towaru:

- `available` → `reserved` → `delivered`
- `reserved` → `available` gdy link wygaśnie lub zostanie unieważniony
- `available` ↔ `disabled` (decyzja właściciela)

Sesje są przechowywane wyłącznie zaszyfrowane (Fernet); treść jest czyszczona po okresie retencji (domyślnie 14 dni po dostawie).

> **Uwaga:** `APP_ENCRYPTION_KEY` szyfruje cały magazyn. Utrata klucza oznacza utratę towaru; trzymaj kopię poza serwerem.

> [ZRZUT: Magazyn] — do uzupełnienia

## 7. Wydawanie: link jednorazowy **[Wdrożone]**

Dla każdej sprzedaży tworzysz link `/d/<token>`:

- ważność domyślnie 72 h, limit wyświetleń domyślnie 3, notatka wewnętrzna,
- surowy token widać tylko raz; w bazie zostaje wyłącznie jego SHA-256,
- towar z puli jest rezerwowany w tej samej transakcji (`FOR UPDATE SKIP LOCKED`),
- brak towaru: odpowiedź 409 `out_of_stock`.

![Tworzenie linku dostawy](assets/img/05-utworz-link.png)

*Ekran „Link jest gotowy” pomijamy w tej wersji: zrzut zawiera surowy token w adresie.*

## 8. Wydawanie: strona kupującego i claim **[Wdrożone]**

- Podgląd linku w komunikatorze niczego nie zużywa.
- Przycisk „Odbierz”: `active` → `claimed` (compare-and-set).
- Ciasteczko HttpOnly, SameSite=Strict, ograniczone do linku.
- Zamaskowany telefon i hasło 2FA (Pokaż / Kopiuj), „Pobierz kod”, instrukcja krok po kroku.
- Jednorazowy plik sesji: wylogowuje inne sesje i usuwa naszą kopię.

Stany linku: `active` → `claimed` → `delivered`; stany końcowe: `expired`, `revoked`, `failed`.

![Strona kupującego](assets/img/07-strona-kupujacego.png)

## 9. Akcje po dostawie **[Wdrożone]**

- **Podpisany webhook** — HMAC-SHA256, nagłówek X-Hub-Signature i znacznik czasu; odpowiedź może się wyświetlić kupującemu (np. klucz licencyjny).
- **Wiadomość z Twojego własnego bota.**
- **Do 5 prób z backoffem.** Nieudana akcja nigdy nie cofa dostawy.

![Nowa integracja](assets/img/03-nowa-integracja.png)

## 10. Integracje **[Wdrożone]**

Dostawcy dodawani w panelu: **Bot Telegram**, **API REST** (podpisany webhook), **5SIM**, **CoinGecko** (kurs XMR/USD).

![Ustawienia integracji](assets/img/02-ustawienia-integracji.png)

## 11. Bezpieczeństwo aplikacji **[Wdrożone]**

- Linki `/d/*`: limity 60 na IP i 30 na link na 5 minut; bez Redisa odpowiedź 503 (fail-closed); nagłówki no-store i noindex; tokeny nigdy w logach.
- Role admin / operator / viewer; hasło plus obowiązkowe TOTP (albo bot Telegram), CSRF, CSP bez inline script.
- Dziennik audytu tylko do dopisywania (trigger w bazie).
- Proces sklepu (`shop`) nie ma panelu, API ani logowania. Panel nasłuchuje na 127.0.0.1 i ma stać za VPN lub allowlistą.

## 12. WAF — jak działa **[Wdrożone]**, tryb monitor

OpenResty + silnik w Lua. Na start tryb monitor: ocenia i loguje, nie blokuje. Wszystkie reguły są eksperymentalne; routing zmieniają tylko zwalidowane.

- Kategorie: SQLi, XSS, RCE, LFI, prompt injection, open redirect, rozwinięcia Log4j / Exim `${...}`, nmap / sqlmap / dirb, serie 404, fuzzing parametrów.
- Reputacja IP z wygaszaniem: clean → watch → suspicious → confirmed.
- Drabinka trybów: 1. **monitor** (AKTYWNY NA START) · 2. deceive · 3. challenge (na razie placeholder 429) · 4. enforce (403).
- Atakujący dostaje przynętę (decoy), nigdy kontrataku. Allow-lista `public_paths`: nieznana ścieżka to 404 z przynętą.
- Wyjście z trybu monitor to decyzja właściciela.

## 13. Panel WAF **[Wdrożone]** w repo; brak zrzutu

Ekrany: przegląd, aplikacje, reguły, zdarzenia, podejrzane IP, cache payloadów, deception, anti-DDoS, Cloudflare. Konfiguracja to szkic, podpisywany (Ed25519) i publikowany przez `waf-publisher`; publikacja wymaga step-up. Zdarzenia opisane zwykłym językiem.

**[Plan]:** challenge provider, admin API, eksporter metryk.

> [ZRZUT: Panel WAF — Zdarzenia] — do uzupełnienia

## 14. Infrastruktura v2 — warstwy **[Szkic — niewdrożone]**

> **PROPOZYCJA — niewdrożona; obecna instalacja publikuje port sklepu bezpośrednio, więc WAF można ominąć do czasu wdrożenia v2**

1. Internet
2. Cloudflare — ochrona DDoS, reguły zarządzane, TLS
3. `cloudflared` — tunel tylko wychodzący, brak otwartego portu origin
4. `waf-gateway` — OpenResty + Lua
5. Sieci aplikacji — jedna sieć na aplikację
6. Dane — sieć `internal: true`

Osobna ścieżka zarządzania: `wg0` → `mgmt-gateway` (mTLS). Płaszczyzna sterowania WAF: `waf-redis`, `waf-db`, `event-sink`, `waf-publisher`. Sekrety jako pliki w `/run/secrets`.

## 15. Zarządzanie i monitoring **[Szkic — niewdrożone]**

> **PROPOZYCJA — niewdrożona; obecna instalacja publikuje port sklepu bezpośrednio, więc WAF można ominąć do czasu wdrożenia v2**

- WireGuard `wg0` (10.66.0.1:443) → `mgmt-gateway` z mTLS: prywatne CA, certyfikaty per urządzenie, CRL. SSH na wg0; nftables default-deny (tylko UDP 51820).
- `infra-admin`: usługi, zdrowie, zasoby, restarty z allow-listy (domyślnie wyłączone), backupy, peery WireGuard, certyfikaty.
- Docker wyłącznie przez `socket-proxy` i read-only sidecar `infra-status`.
- Prometheus, Alertmanager (Telegram), Loki, Grafana. Backup restic off-site i próba odtworzenia.

> [ZRZUT: infra-admin] — do uzupełnienia

## 16. Instalacja — dziś **[Wdrożone]**

```bash
docker compose up -d
```

Usługi: `web` (127.0.0.1:5000), `shop` (127.0.0.1:5001), `worker`, `worker-telegram`, `scheduler`, `migrate`, `postgres 16`, `redis 7`. Tryb hybrydowy: baza i Redis w Dockerze, aplikacja na hoście.

- Utwardzenie: `no-new-privileges`, `cap_drop: ALL`, sieć wewnętrzna.
- Kreator pierwszego uruchomienia: jednorazowy kod z CLI; konto admina: e-mail, hasło i TOTP albo bot Telegram; zero danych osobowych.
- Obecny compose publikuje port sklepu bezpośrednio, więc WAF można ominąć do czasu wdrożenia infrastruktury v2.

## 17. Instalator platformy **[Szkic — niewdrożone]**

> **SZKIC — nie uruchomiono na prawdziwym hoście**

```bash
sudo ./install.sh
```

Na czystym Debianie 13. Pyta tylko o: domenę, e-mail właściciela, tryb (`tunnel` / `lab`), token Cloudflare, hasła PKI. `--dry-run` planuje bez zmian. Produkcyjny start tylko przez ręcznie zatwierdzony GitHub Actions Deploy. WireGuard, sshd i nftables wypisuje jako kolejne kroki (nie zmienia).

13 faz (wznawialne):

1. preflight · answers · host · secrets
2. images · registry · pki
3. platform · up/deploy · seed · test
4. owners · summary

## 18. Mapa drogowa i legenda

| Funkcja | Status |
|---|---|
| Merchant TG Bot (sklep + płatności na Telegramie) | **[Plan]** |
| Shop / Landing Builder (ADR-019, w trakcie wdrażania) | **[Szkic — niewdrożone]** |
| „Dropy” InPost | **[Plan]** |
| Kolejne kryptowaluty | **[Plan]** |
| Płatności XMR + XMRBazaar (XMRBazaar w fazie badań i projektu) | **[Plan]** |
| Challenge provider, admin API, metryki WAF | **[Plan]** |

Legenda: **[Wdrożone]** — działa w repozytorium · **[Szkic — niewdrożone]** — zaprojektowane, nieuruchomione · **[Plan]** — w planach.

## 19. Szybki start

Instalacja → konto admina → produkt → link.

**Kontakt / instalacja:** `[TWÓJ KONTAKT / LINK DO INSTALACJI]`

---
*Wersja interaktywna: [index.html](index.html) (Bootstrap 5 + jQuery, działa offline).*



