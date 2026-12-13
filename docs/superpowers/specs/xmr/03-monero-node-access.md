# XMR 03 — dostęp do sieci Monero bez własnego węzła (design)

> **Aktualizacja 2026-12-13 (V-1 negatywne):** świadek-demon dowodzi tylko istnienia bloku i txid, nie kwoty; przed mainnetem wymagany świadek z kwotą, a `--proxy` przyjmuje tylko literał IP. Wiążące poprawki: `07-spike-v1-v4.md` i plan `docs/superpowers/plans/2026-12-13-xmr-payment-gateway.md` §10. Tam, gdzie ten dokument mówi inaczej (§0 pkt 7, §1.2, §3.1–3.2, §4.4, §4.9, §4.10, §7.2–7.3, D-14), pierwszeństwo ma §10 planu.

> **Status: PROJEKT, bez kodu (2026-12-13).** Uzupełnia `docs/superpowers/specs/2026-12-12-xmr-payment-gateway-design.md`
> (rewizja 2, dalej „master”) w §1.4, §3.3, §4.2, §7.1, §13, §14. Powód: decyzja właściciela z 2026-12-13 —
> **na razie bez własnego `monerod`** („chyba że jest jakieś API do XMR”). Żaden plik aplikacji nie został
> zmieniony, nic nie zainstalowano, nie wykonano żadnego połączenia z węzłem ani dostawcą.

**Oznaczenia źródeł** (stosowane w całym dokumencie):

| Znacznik | Znaczenie |
|---|---|
| **[F]** | fakt udokumentowany — z researchu 2026-12-13, ze wskazanym źródłem |
| **[K]** | fakt z kodu repozytorium, `plik:linia` (stan drzewa roboczego 2026-12-13) |
| **[W]** | wiedza ogólna, **niezweryfikowana** w researchu 2026-12-13 — do potwierdzenia (lista V w §10) |
| **[I]** | wniosek lub decyzja projektowa autora tego dokumentu |

Źródła [F]: `docs.getmonero.org/interacting/monero-wallet-rpc-reference/` (opcje wallet-rpc),
`docs.getmonero.org/interacting/remote-nodes/` (model zaufania), `docs.getmonero.org/rpc-library/monerod-rpc/`
(RPC demona, streszczone częściowo), `monero.fail` (lista węzłów), strony NOWNodes, dokumentacja
onion-monero-blockchain-explorer, MoneroPay, XMR Checkout.

---

## 0. Streszczenie i rekomendacja

**Odpowiedź na pytanie właściciela.** „API do XMR”, które nie wymaga oddania nikomu klucza, **istnieje** — to
RPC zdalnego węzła Monero (publicznego albo płatnego). `monero-wallet-rpc` łączy się z nim zamiast z własnym
`monerod` i **sam** skanuje bloki kluczem view, którego węzeł nigdy nie dostaje [F remote-nodes]. Usługi typu
„podaj adres i prywatny klucz view, a powiemy, ile wpłynęło” (API eksploratorów, XMR Checkout) również
istnieją, ale **odrzucamy je** (§2.3).

**Rekomendacja [I]:**

1. **Ścieżka główna:** `monero-wallet-rpc` (view-only, bez zmian względem master D-1) z flagą
   **`--untrusted-daemon`**, połączony z **węzłem głównym** z puli publicznych węzłów, **przez Tor**
   (`--proxy`, adres `.onion` — uwierzytelniony samym adresem, bez TLS i bez ujawniania IP serwera).
2. **Reguła dwóch węzłów („świadek”)**: zanim faktura przejdzie do `confirmed`, każda liczona transakcja musi
   zostać potwierdzona na **drugim, niezależnym węźle innego operatora**. Domyślna metoda „inkluzja w bloku”
   (`get_block` po wysokości) ujawnia świadkowi tylko wysokość bloku, nie hash naszej transakcji.
3. **Brak świadka = brak automatycznej dostawy.** Faktura czeka w `confirming` z flagą `witness_pending`,
   alert; jedyną drogą obejścia jest istniejące ręczne rozliczenie admina ze step-up MFA (master §12).
   Nie ma ustawienia „dostarczaj na dowodzie jednego węzła”.
4. **Monitor węzłów** co 60 s: wysokość, hash szczytu, `synchronized`, `untrusted`; opóźnienie lub rozjazd
   łańcuchów **wstrzymuje przyjmowanie nowych faktur** (i wygaszanie starych), nigdy nie zmienia reguł weryfikacji.
5. **Konfiguracja węzłów w pliku tylko do odczytu na serwerze** + Docker secrets — nieedytowalna z panelu.
   Przejście na własny `monerod` = dopisanie węzła `operator: self` i restart kontenera portfela, bez zmian
   kodu ani schematu.
6. **Płatny węzeł (np. NOWNodes) — jako drugi świadek** (znany operator, inny niż społeczność), pod warunkiem
   pozytywnej weryfikacji jego interfejsu (V-2). Darmowy limit ~100k zapytań/mies. [F] nie wystarczy na węzeł
   główny portfela, ale wystarczy na świadka (§2.2).
7. **Etap 2 (przed wzrostem wolumenu lub gdy V-1 wypadnie negatywnie):** „świadek-portfel” — drugi
   view-only `monero-wallet-rpc` na innym węźle. Wykrywa także **ukrywanie** wpłat, czego reguła dwóch
   węzłów w wersji demona nie potrafi.

---

## 1. Model zaufania zdalnego węzła

### 1.1 Co mówi dokumentacja [F remote-nodes]

| Węzeł zdalny… | Stan |
|---|---|
| może wydać środki / poznać saldo | **nie** — portfel skanuje lokalnie kluczem view |
| poznaje IP klienta i transakcje wysyłane przez portfel | **tak** (my nie wysyłamy — portfel view-only) |
| może ukryć lub wstrzymać dane, „tak że wpłaty pojawią się późno albo wcale” | **tak** |
| może zwracać wprowadzające w błąd dane; portfel „nie może w pełni zweryfikować wszystkiego” | **tak** |
| może sfabrykować wpłatę przychodzącą | **nieudokumentowane w żadną stronę** |
| zalecenie | własny węzeł dla biznesu; inaczej zaufany węzeł przez Tor/I2P |
| plain HTTP | obserwator na ścieżce może podmieniać odpowiedzi |

monero.fail oznacza węzeł jako niesprawny, gdy nie odpowiada albo jest > 1500 bloków w tyle, i ostrzega, że
część węzłów może być złośliwa [F monero.fail].

### 1.2 Zagrożenia, które projekt musi pokryć [I]

| ID | Zagrożenie | Skutek dla nas | Kontrola (sekcja) |
|---|---|---|---|
| N-1 | **Fabrykacja** wpłaty (fałszywa tx lub fałszywe bloki) — przyjmujemy najgorszy przypadek, bo nieudokumentowane | wydanie towaru bez zapłaty (**strata nieodwracalna**) | reguła dwóch węzłów (§4) |
| N-2 | **Ukrycie / opóźnienie** wpłaty | klient zapłacił, nie dostaje towaru; faktura wygasa | monitor lagów (§5), wstrzymanie wygaszania (§5.4), okno spóźnień (master §6.1), etap 2 (§4.9) |
| N-3 | Węzeł w tyle / zatrzymany | wpłaty „wiszą”, klienci czekają | monitor (§5), pauza przyjmowania faktur |
| N-4 | Fork / eclipse (węzeł na innym łańcuchu) | fałszywe potwierdzenia | porównanie hashy bloków między węzłami (§5.3), świadek |
| N-5 | Deanonimizacja: węzeł wiąże IP serwera z portfelem; świadek wiąże nas z transakcjami kupujących | utrata prywatności sklepu i kupujących | Tor (§3.3), metoda „inkluzja w bloku” (§4.3) |
| N-6 | Podmiana odpowiedzi na ścieżce (MITM) | jak N-1/N-2 | tylko `.onion` albo HTTPS z przypiętym odciskiem (§3.4) |
| N-7 | Sybil: wiele „niezależnych” węzłów publicznych jednego operatora | świadek nie jest niezależny | etykieta operatora, różnorodność puli, płatny świadek jako znany operator (§4.6) |
| N-8 | Insider zmienia listę węzłów z panelu | podstawienie złośliwego węzła | konfiguracja tylko z pliku na serwerze (§6), jak `MONEROPAY_URL` w master §1.3 pkt 4 |

**Kluczowy argument za wystarczalnością świadka [I/W]:** hash transakcji Monero jest skrótem jej zawartości
(prefiks z wyjściami i zaszyfrowanymi kwotami + części RingCT). Jeżeli niezależny łańcuch zawiera transakcję
o tym samym hashu na tej samej wysokości, a nasz portfel policzył kwotę z zawartości, **której hash sam
obliczył**, to wpłata jest prawdziwa. Warunek „portfel sam liczy hash z bloba, a nie przyjmuje hasha od
węzła” to weryfikacja **V-1** (§10). Jeżeli V-1 wypadnie negatywnie, świadek w wersji demona przestaje
wystarczać i etap 2 (świadek-portfel, §4.9) staje się wymagany przed mainnetem.

---

## 2. Macierz opcji

### 2.1 Porównanie

| Kryterium | (a) publiczny węzeł społeczności | (b) płatny węzeł z kluczem API (np. NOWNodes) | (c) API eksploratora z kluczem view | (d) XMR Checkout (SaaS) | (e) własny `monerod` (później) |
|---|---|---|---|---|---|
| **Integralność weryfikacji** | węzeł może ukryć/opóźnić/wprowadzić w błąd [F]; z `--untrusted-daemon` + świadkiem → akceptowalna [I] | jak (a) — to nadal zdalny węzeł; lepsza rozliczalność operatora [I] | **brak** — eksplorator jest jedynym oracle, nic nie skanujemy lokalnie [I] | brak — ich serwer decyduje; `confirmation_target` ≤ 10, potem przestaje sprawdzać (reorg niewykrywany) [F master §1.4] | najlepsza (pełna walidacja) |
| **Prywatność: IP** | widoczne bez Tor; przez Tor ukryte | widoczne + powiązane z kontem i płatnością; Tor — nie wiadomo, czy wpuszczają [W] | widoczne | widoczne | brak strony trzeciej (P2P widzi IP węzła) |
| **Prywatność: klucz view** | zostaje u nas [F] | zostaje u nas [F] | **wysyłany w query string** [F] | **na ich serwerze** [F] | u nas |
| **Powiązanie serwera z tx kupujących** | węzeł główny: nie (portfel pobiera wszystkie bloki) [I]; świadek: tylko wysokość bloku (§4.3) | jw. | pełne (zna wszystkie nasze wpłaty) | pełne | brak |
| **Dostępność** | zmienna; monero.fail pomaga wybrać [F] | SLA-podobna, współdzielone węzły z limitem [F] | zależna od jednej małej instancji [I] | zależna od SaaS | zależna od nas (sync, dysk) |
| **Koszt** | 0 | free ~100k zapytań/mies. (START) [F]; płatne plany — cena niepotwierdzona | 0 | wg cennika | ~100 GB SSD, transfer, utrzymanie (master R-7) |
| **ToS / limity** | brak formalnych; limity nieudokumentowane [I] | wymaga konta; format endpointu, uwierzytelnienia i lista metod **niepotwierdzone** [F] | nieokreślone | wymaga konta | brak |
| **Zgodność z wallet-rpc** | pełna (`--daemon-address`) [F] | **niepewna**: wallet-rpc umie tylko `--daemon-login user:pass` [F]; klucz w nagłówku/ścieżce wymagałby lokalnego proxy (V-2) | nie dotyczy (zastępuje portfel) | nie dotyczy (zastępuje MoneroPay) | pełna |

### 2.2 Rachunek limitu darmowego planu [I/W]

`monero-wallet-rpc` odświeża portfel automatycznie co ok. 20 s [W]; to ≥ 1 zapytanie (realnie kilka: wysokość,
bloki) → 30 × 86 400 / 20 ≈ **129 600 cykli/mies.** — powyżej ~100k [F]. Wniosek: darmowy plan **nie nadaje się
na węzeł główny**. Jako świadek: sonda co 5 min (2 zapytania) ≈ 17 300/mies. + kilka zapytań na fakturę —
**mieści się**, jeśli V-2 potwierdzi interfejs. Węzła sondy pilnuje budżet per węzeł (§5.1).

### 2.3 Odrzucone: opcje wymagające oddania prywatnego klucza view stronie trzeciej — (c) i (d)

**Decyzja [I]: (c) i (d) odrzucone dla produkcji i dla stagenetu.** Powody:

1. **Nieodwracalność.** Wyciek klucza view ujawnia *wszystkie przeszłe i przyszłe* wpłaty na portfel; „rotacja”
   oznacza nowy portfel i nowe adresy. Klucz nie pozwala wydać środków, więc ryzykiem jest prywatność i
   integralność, nie kradzież — ale tego ryzyka nie da się cofnąć.
2. **Prywatność kupujących.** Strona trzecia dostaje pełną listę: kto (tx), kiedy i ile zapłacił sklepowi.
3. **Klucz w query string** (c) [F] trafia do logów serwera, proxy i CDN eksploratora.
4. **Brak niezależnej weryfikacji.** Odpowiedź eksploratora/SaaS jest jedynym źródłem — dokładnie to, przed
   czym chroni reguła dwóch węzłów. (d) dodatkowo przestaje sprawdzać po `confirmation_target` [F master §1.4].
5. **Sprzeczność z master** §0 pkt 8, D-7 i §14 („wyciek klucza view”).

(d) pozostaje opcją D-7 tylko w wersji self-hosted (wtedy to w praktyce wariant (a)/(e) z innym silnikiem).

### 2.4 Wybór [I]

**(a) przez Tor jako węzeł główny + reguła dwóch węzłów; (b) jako drugi świadek, jeśli V-2 przejdzie;
(e) jako docelowa zmiana konfiguracji.** (b) jako węzeł główny ma sens dopiero przy płatnym planie i
potwierdzonej zgodności z wallet-rpc — wtedy zamienia się z (a) rolami w pliku konfiguracji (§6), bez kodu.

---

## 3. Architektura rekomendowana

### 3.1 Diagram

```
 worker-payments (HUB_ROLE=panel, kolejka "payments")         monero-wallet-rpc (view-only)
   │  payments.check_invoice / payments.witness_check             │ --untrusted-daemon
   │  payments.node_probe                                         │ --proxy tor:9050
   │                                                              │ --daemon-address <primary>.onion:18089
   │ sieć payments (internal) ──► moneropay ── sieć wallet ──────►│
   │                                                              │ sieć tor_wallet (internal)
   │ sieć tor_worker (internal)                                   ▼
   └──────────────────────────────────────────────────────────► tor (klient, SocksPort) ── sieć tor_egress ──► Tor
                                                                      │
                     ┌────────────────────────────────────────────────┼───────────────────────────┐
                     ▼                                                ▼                           ▼
           węzeł GŁÓWNY (.onion, operator A)          świadek W1 (.onion, operator B)   świadek W2 (płatny, operator C,
           (portfel synchronizuje się z nim;          (reguła dwóch węzłów,             HTTPS z przypiętym odciskiem
            monitor sonduje get_info)                  monitor)                          albo przez Tor, jeśli wpuszcza)
```

`web`, `shop` i `bot` nie są w żadnej z nowych sieci i **nie mają** drogi do węzłów (zgodnie z master §13).

### 3.2 `monero-wallet-rpc` — flagi [F wallet-rpc-reference] i reguły [I]

| Flaga | Wartość | Reguła |
|---|---|---|
| `--daemon-address` | `host:port` aktywnego węzła głównego | z pliku węzłów (§6), nigdy z panelu |
| `--untrusted-daemon` | zawsze | **entrypoint odmawia startu z `--trusted-daemon`**. Jawna flaga, bo portfel może automatycznie uznać za zaufany adres wyglądający na lokalny [W] — a lokalne proxy (Tor, proxy nagłówka z V-2) tak wygląda |
| `--proxy` | `tor:9050` (format do potwierdzenia: research podaje `socks5://host:port`, V-3) | obowiązkowe dla `transport: tor` |
| `--daemon-login` | z Docker secret | tylko gdy węzeł wymaga; przekazywane przez plik konfiguracyjny w tmpfs `0600` (`--config-file` [W]), nie w argv (widoczne w `/proc`) |
| `--daemon-ssl` | `enabled` dla `transport: tls`, `disabled` dla `.onion` i sieci Docker | nigdy `autodetect` na produkcji (cichy downgrade) |
| `--daemon-ssl-allowed-fingerprints` | odciski z pliku węzłów | wymagane dla `transport: tls`, chyba że podano `--daemon-ssl-ca-certificates` |

Entrypoint (`docker/monero-wallet/entrypoint.sh`, przyszły plik) czyta **ten sam** plik węzłów co aplikacja,
waliduje go tymi samymi regułami (§6.3) i loguje wyłącznie `id` węzła, nigdy URL z danymi logowania.

### 3.3 Tor [I]

- Usługa `tor` — tylko klient (bez relay, bez exit, bez ControlPort), `SocksPort 0.0.0.0:9050` z `SocksPolicy`
  dopuszczającą wyłącznie podsieci `tor_wallet` i `tor_worker`. Obraz budowany przez nas z pakietu Debiana,
  przypięty digestem (Tor Project nie publikuje oficjalnego obrazu [W]).
- **Izolacja obwodów:** świadek używa losowej nazwy użytkownika SOCKS per zadanie, co przy domyślnym
  `IsolateSOCKSAuth` [W] daje osobny obwód — świadek nie skoreluje kolejnych zapytań po obwodzie.
- **`.onion` jest samouwierzytelniony** (adres = klucz publiczny usługi) [W], więc HTTP do `.onion` nie ma
  problemu N-6; TLS niepotrzebny.
- Rozwiązywanie nazw zawsze po stronie Tora (`socks5h://`), żeby zapytanie DNS o `.onion` ani o nazwę
  świadka nie wyciekło do lokalnego resolwera.
- **Nowa zależność dla klienta aplikacji:** `requests` obsługuje SOCKS tylko z `PySocks` (`requests[socks]`) —
  dziś niezainstalowane [K `requirements.txt` — brak `PySocks`; brak modułu `socks` w `.venv`]. Alternatywa bez zależności,
  `HTTPTunnelPort` Tora, obsługuje tylko CONNECT [W], a `requests` nie używa CONNECT dla `http://` → nie zadziała
  z `http://….onion`. → decyzja **D-11**.

### 3.4 Reguły transportu (walidowane przy starcie) [I]

| `transport` | Dozwolony URL | Uwierzytelnienie kanału |
|---|---|---|
| `tor` | `http://<56 znaków base32>.onion:<port>` (v3) | adres `.onion` |
| `tls` | `https://<host>:<port>` | **obowiązkowo** przypięty odcisk SHA-256 albo własny CA; sam publiczny CA nie wystarcza dla węzła głównego |
| `docker` | `http://<nazwa-bez-kropek>:<port>` (np. `monerod`) | sieć `internal: true` — tylko dla własnego węzła (§6.5) |

Plain HTTP do węzła w clearnecie jest **zabroniony** (N-6, [F remote-nodes]).

### 3.5 Pula węzłów i failover — semantyka weryfikacji się nie zmienia [I]

Niezmienniki (testowane w walidacji konfiguracji):

1. Portfel zawsze `--untrusted-daemon`; reguła dwóch węzłów zawsze włączona dla operatora ≠ `self` (§4.7).
2. **Zbiory operatorów puli głównej i puli świadków są rozłączne.** Dzięki temu dowolne przełączenie węzła
   głównego (ręczne dziś, automatyczne kiedyś) nie może sprawić, że świadek i węzeł główny mają tego samego
   operatora.
3. Dokładnie jeden węzeł `role: primary` ma `active: true`.
4. Pula świadków ma ≥ 2 węzły (minimum jeden musi odpowiedzieć, §4.5).

**Failover w MVP: ręczny** — zmiana `active` w pliku + `docker compose … restart monero-wallet-rpc`
(runbook w fazie 12). Monitor wykrywa zmianę aktywnego węzła (hash pliku konfiguracji) i zapisuje
`audit.record("payments.node_switched", …)` + alert. Do czasu przełączenia przyjmowanie faktur jest
wstrzymane (§5.4) — żadne pieniądze nie giną, klienci czekają.

Automatyczny failover (później, poza MVP): wrapper w kontenerze portfela przechodzi do następnego węzła z puli
głównej po N nieudanych healthcheckach. Bezpieczny dzięki niezmiennikowi 2; aplikacja nie potrzebuje dostępu
do wallet-rpc. Odrzucone: przełączanie przez RPC `set_daemon` portfela [W] wołane z aplikacji — wymagałoby
wpuszczenia workera do sieci `wallet` (łamie izolację master §13).

---

## 4. Reguła dwóch węzłów (świadek)

### 4.1 Kiedy

Świadek jest pytany **tylko** o transakcje, które według węzła głównego (przez MoneroPay) już spełniają
warunki liczenia z master §7.1 pkt 4: `confirmations ≥ required`, `locked == false`, `unlock_time == 0`,
`double_spend_seen == false`. Wcześniej nie ma czego potwierdzać, a każde zapytanie to ruch i ślad.

### 4.2 Gdzie i jak (proces, sieć) [I]

- **Proces:** nowa usługa `worker-payments` = ten sam obraz, `flask jobs worker --queue payments`, wzorem
  usługi `worker-telegram` w `docker-compose.yml` (`HEAD`: linie 75-87); handlery z `queue="payments"` —
  mechanizm istnieje [K `app/jobs/core.py:39-43`, przykład `app/jobs/handlers.py:350`].
- **Nie `web`:** „test połączenia” węzła = job w `worker-payments` (jak w master §13); `web` nie dostaje
  sieci Tor ani `payments`.
- **Nie ogólny `worker`.** Stan sieci compose zmienia się w trakcie pisania tego dokumentu:
  - w `HEAD` sieć `internal` nie ma `internal: true` (`docker-compose.yml:131-132` w `HEAD`), więc każdy
    kontener aplikacji ma egress;
  - w drzewie roboczym 2026-12-13 (niezacommitowane, praca innej osoby, master R-12) `internal` ma
    `internal: true`, a `web`, `shop`, `worker`, `worker-telegram` dostają osobną sieć `egress`
    [K `git diff docker-compose.yml`].

  Projekt pasuje do drugiego wariantu: `worker-payments` **nie** dostaje `egress` — jego jedyną drogą na
  zewnątrz jest Tor (§6.6), więc wymóg „ruch do węzłów tylko przez Tor” jest wymuszony siecią, a nie tylko
  konfiguracją klienta. W wariancie `HEAD` ten wymóg trzyma tylko kod (`trust_env=False`, jawne `proxies`).
- **Klient HTTP:** nowa funkcja w `app/services/outbound.py` (konwencja projektu: całe wyjście przez
  `outbound.py`), np. `monero_rpc(node, method, params, *, path=None) -> NodeRpcResult`. **Nie** może
  użyć obecnych `_get`/`json_check`:
  - `_check_destination` robi `socket.getaddrinfo` [K `app/services/outbound.py:67-83`] — dla `.onion`
    to wyciek DNS i błąd `dns_failure`; ochrona SSRF jest tu zbędna, bo URL pochodzi z pliku właściciela, nie
    od użytkownika;
  - `_session()` nie wyłącza `trust_env` [K `app/services/outbound.py:51-55`] — zmienne `HTTP(S)_PROXY`/
    `ALL_PROXY` mogłyby przekierować ruch obok Tora; nowy klient: `trust_env = False`, jawne `proxies`;
  - `json_check` czyta całe ciało bez limitu [K `app/services/outbound.py:140-141`]; nowy klient: strumień,
    limit `MONERO_NODE_MAX_BYTES` (4 MiB — `get_block` niesie blob i JSON bloku [W]), `allow_redirects=False`,
    `Content-Type: application/json` wymagany, parsowanie przez allow-listę pól (jak master §4.2).
  - Uwierzytelnienie: `HTTPDigestAuth` dla `--rpc-login` węzła [W] albo nagłówek dla dostawcy (V-2);
    sekret nigdy w URL. Błędy przez `logs.redact` [K `app/common/logs.py:16-20`] i `_scrub`.
- **Limity czasu [I]:** Tor — connect 15 s, odczyt 30 s; TLS — `OUTBOUND_TIMEOUT_SEC` (10 s)
  [K `app/config.py:112`]; budżet całego zadania 120 s; job `timeout=180`, `max_attempts=3` z backoffem
  istniejącego mechanizmu.

### 4.3 Metody (kolejność preferencji)

**M1 — inkluzja w bloku (domyślna) [I; metoda `get_block` W — w tej samej dokumentacji co
`get_block_header_by_height`, niezweryfikowana w researchu, V-4]:**

1. `get_info` → `height`, `top_block_hash`, `synchronized`, `untrusted` [F].
2. `get_block {height: H}` gdzie `H` = wysokość tx według węzła głównego → `block_header.{hash, depth,
   orphan_status}` + `tx_hashes`.
3. Warunki: `tx_hash ∈ tx_hashes`, `orphan_status == false`, potwierdzenia świadka `depth + 1 ≥ required` [W:
   tx w bloku szczytowym ma 1 potwierdzenie, a jego `depth` = 0].

Prywatność: świadek poznaje tylko **wysokość** bloku, w którym jest kilka-kilkadziesiąt transakcji — nie hash
naszej. Opcjonalnie (tani dodatek) zapytanie o jeden losowy blok-wabik z okolicy.

**M2 — `/get_transactions` (zapasowa) [F pola]:** `txs_hashes=[…]`, `prune=true`, `decode_as_json=false` →
`txs[].in_pool`, `block_height`, `confirmations`, `double_spend_seen`, `missed_tx`. Używana, gdy M1 odmówiono
albo tx nie ma w bloku `H` (żeby odróżnić „jest na innej wysokości” od „nie istnieje”). **Ujawnia hash
naszej transakcji** → dozwolona wyłącznie przez Tor (ustawienie `payments.witness_txhash_lookup`, domyślnie
`tor_only`). Czy publiczne węzły z `--restricted-rpc` jej nie blokują — **nieudokumentowane** [F]; odmowa jest
obsługiwana jako `refused`.

**Rozpoznanie odmowy** [I] (format błędu w trybie restricted nieudokumentowany): HTTP 401/403/404/405, obiekt
JSON-RPC `error`, `status != "OK"`, brak wymaganych pól → `refused` (nie `conflict`).

### 4.4 Ocena — czysta funkcja `witness.judge(...)` [I]

Wejście: transakcje kandydujące (`tx_hash`, `height`, `confirmations` z MoneroPay), raport świadka,
polityka, `required`. Wynik per tx i łącznie: `agree | inconclusive | conflict` + kod przyczyny z allow-listy.

| Obserwacja świadka | Świadek zsynchronizowany i `height_w ≥ H + required − 1` | W przeciwnym razie |
|---|---|---|
| `get_info.synchronized == false` albo `untrusted == true` (bootstrap przez niezaufany węzeł) | — | `inconclusive(not_synchronized / untrusted_bootstrap)`, świadek nieuprawniony |
| tx w bloku `H`, `orphan_status=false`, `depth+1 ≥ required` | **`agree`** | — |
| tx w bloku `H`, ale `depth+1 < required` | — | `inconclusive(witness_lagging)` |
| blok `H` bez tx; M2: tx na wysokości `H' ≠ H` | `inconclusive(height_mismatch)` → ponowna próba; **utrzymuje się po `required` blokach → `conflict`** | `inconclusive` |
| blok `H` bez tx; M2: `missed_tx` zawiera tx | **`conflict(tx_missing)`** | `inconclusive` |
| M2: `in_pool == true` | **`conflict(in_pool)`** (węzeł główny twierdzi „≥ required potwierdzeń”) | `inconclusive` |
| M2: `double_spend_seen == true` | **`conflict(double_spend)`** — zawsze | `conflict` |
| `orphan_status == true` | `inconclusive(orphan)` → ponowna próba | `inconclusive` |
| timeout / błąd sieci / odmowa / zły kontrakt | `inconclusive(unavailable / refused / contract_error)` | jw. |

### 4.5 Agregacja i polityka „drugi węzeł niedostępny” — decyzja [I]

- Świadkowie pytani **po kolei** (najpierw ten, który najdawniej zawiódł), aż `agree` uzyska
  `payments.witness_min_agree` (domyślnie **1**) z nich.
- **Dowolny `conflict` → faktura `manual_review(witness_conflict)`** + alert krytyczny + pauza przyjmowania
  z przyczyną `witness_conflict` (zdejmuje admin ze step-up MFA). Uzasadnienie: jeśli kłamie świadek, to
  kosztuje to ręczny przegląd (DoS); jeśli kłamie węzeł główny, to chroni przed stratą. Asymetria kosztów
  przemawia za ostrożnością.
- **Żaden świadek nie dał `agree` (wszyscy `inconclusive`)** → faktura **zostaje w `confirming`** z flagą
  `witness_pending`; ponowienie co `payments.witness_retry_s` (120 s); alert po
  `payments.witness_pending_alert_min` (15 min); bot wysyła istniejący komunikat „opóźnione potwierdzenia”
  (master §8.1).
- **Decyzja: brak automatycznej dostawy na dowodzie jednego węzła, bez progu kwotowego i bez ustawienia,
  które by to włączało.** Uzasadnienie:
  1. dostawa jest nieodwracalna (link jednorazowy, towar cyfrowy), a czekanie kosztuje tylko czas;
  2. przy puli ≥ 2 świadków różnych operatorów całkowity brak świadka jest rzadki i krótki;
  3. ustawienie osłabiające weryfikację byłoby samo w sobie celem dla insidera z kontem admina;
  4. wyjście awaryjne już istnieje: ręczne rozliczenie (master §12) — admin, step-up MFA, komentarz,
     ponowne pobranie stanu, alert; tu z przyczyną `witness_unavailable` widoczną w osi czasu.
- Odrzucony wariant „pojedynczy węzeł do X USD przy 2× potwierdzeń”: więcej potwierdzeń nie pomaga przeciw
  węzłowi, który fabrykuje całe bloki (N-1) — próg dawałby fałszywe poczucie bezpieczeństwa.

### 4.6 Niezależność świadka (N-7) [I]

- Każdy węzeł ma w konfiguracji `operator` (etykieta właściciela, np. `community:<handle>`, `nownodes`, `self`).
  Świadek jest uprawniony tylko, gdy jego operator **nie występuje w puli głównej** (niezmiennik §3.5 pkt 2).
- Etykieta jest deklaracją właściciela, nie dowodem — węzły z jednej listy publicznej mogą należeć do jednej
  osoby. Dlatego zalecana różnorodność: **co najmniej jeden świadek ze znanym, rozliczalnym operatorem**
  (płatny dostawca albo znany operator społeczności), nie losowy wpis z monero.fail.

### 4.7 Wyjątek dla własnego węzła

Gdy aktywny węzeł główny ma `operator: self` (§6.5), polityka `payments.witness_required` może być ustawiona
na `false` (admin + step-up MFA + audyt + alert). `Config.validate()` odrzuca `false` przy węźle głównym
innego operatora. Domyślnie także przy własnym węźle świadek **zostaje** — tani test poprawności własnej
infrastruktury.

### 4.8 Przepływ w zadaniach (zmiana master §7.3) [I]

Wywołania sieciowe świadka **nie mogą** odbywać się pod `SELECT … FOR UPDATE` faktury (Tor: do ~30 s na
zapytanie; `reconcile` przetwarza 50 faktur w partii). Dlatego dwie fazy:

```
payments.check_invoice(invoice_id)                     [bez zmian: FOR UPDATE, stan po blokadzie]
  state    = provider.get_invoice(...)
  evidence = witness_store.latest_evidence(invoice_id, max_age=policy.witness_max_age_s)   # tylko odczyt DB
  health   = node_health.current()                                                         # tylko odczyt DB
  decision = evaluate(invoice, state, policy, evidence, health)                            # czysta
  ... jak w master ...
  jeśli decision.needs_witness:
      create_job("payments.witness_check", {"invoice_id": id},
                 idempotency_key=f"payments.witness:{id}:{now_ts // policy.witness_retry_s}")
  COMMIT → push

payments.witness_check(invoice_id)        @handler(queue="payments", timeout=180, max_attempts=3)
  odczyt bez blokady: faktura + kandydujące payment_transactions (wg decision.witness_tx_hashes)
  dla świadka w eligible_witnesses():
      report  = outbound.monero_rpc(...)          # sieć, poza transakcją
      verdict = witness.judge(candidates, report, policy)     # czysta
      INSERT payment_witness_checks (append-only)
      payment_events(kind="witness_<verdict>")  — tylko przy zmianie werdyktu
      stop, gdy agree ≥ min_agree albo conflict
  UPDATE payment_transactions SET witness_* WHERE witness_verified_at IS NULL (set-once) — tylko dla agree
  COMMIT → create_job("payments.check_invoice", …, idempotency_key=f"payments.check:{id}:witness:{check_id}") → push
```

Dowód jest „świeży”, gdy: ma ≤ `witness_max_age_s` (300 s), obejmuje **wszystkie** liczone tx, a wysokość
każdej tx w dowodzie równa się wysokości w aktualnym stanie z MoneroPay. Zmiana wysokości (reorg) unieważnia
dowód → nowe sprawdzenie; spadek potwierdzeń dalej łapie reguła monotoniczności master §7.1 pkt 5.

### 4.9 Etap 2 — świadek-portfel (poza MVP) [I]

Drugi kontener `monero-wallet-rpc` (view-only, te same klucze) zsynchronizowany z węzłem świadka; zadanie
`witness_check` pyta go `get_transfer_by_txid` [W] o kwotę, subaddress, wysokość i potwierdzenia.

| | Świadek-demon (MVP) | Świadek-portfel (etap 2) |
|---|---|---|
| Potwierdza kwotę i adres | pośrednio (zależy od V-1) | **bezpośrednio** |
| Wykrywa ukrycie wpłaty (N-2) | nie | **tak** — porównanie list wpłat obu portfeli |
| Co widzi świadek | wysokość bloku (M1) / hash tx (M2) | tylko pobieranie wszystkich bloków |
| Koszt | zapytania na fakturę | drugi kontener, synchronizacja (~setki MB/dobę przez Tor [W]), druga kopia klucza view na naszym serwerze |

Wymagany przed mainnetem, jeśli V-1 wypadnie negatywnie; w przeciwnym razie zalecany przy wzroście wolumenu.

### 4.10 Zapis wyników (do `0014`, jeśli zaakceptowane przed fazą 1; inaczej nowa migracja) [I]

**`payment_witness_checks`** (append-only, trigger jak `payment_events`; zachowywane — to dowód rozliczenia):

| Kolumna | Uwagi |
|---|---|
| `id BIGINT PK`, `created_at` | |
| `invoice_id` FK RESTRICT | indeks `(invoice_id, created_at)` |
| `node_id varchar(40)`, `operator varchar(80)` | z pliku konfiguracji w chwili sprawdzenia |
| `transport` CHECK (`tor`,`tls`,`docker`), `method` CHECK (`block_inclusion`,`get_transactions`) | |
| `verdict` CHECK (`agree`,`inconclusive`,`conflict`), `reason varchar(32)` | kod z allow-listy §4.4 |
| `witness_height BIGINT NULL`, `witness_top_hash char(64) NULL` | |
| `txs jsonb` | allow-lista: `[{tx_hash, primary_height, witness_height, witness_confirmations, block_hash, verdict, reason}]` — bez surowych odpowiedzi |
| `latency_ms int` | |

**`payment_transactions`** — nowe kolumny, ustawiane raz (trigger: tylko `NULL → wartość`):
`witness_verified_at timestamptz NULL`, `witness_check_id BIGINT NULL FK`, `witness_block_hash char(64) NULL`.

**`payment_invoices.flags`** — nowe wartości: `witness_pending`, `witness_conflict`, `node_degraded`.

**`payment_events.kind`** — nowe: `witness_agree`, `witness_conflict`, `witness_pending`.

Hash tx w bazie jest pełny (nie jest sekretem, jest już w `payment_transactions`); w logach skracany `8…8`
(master §14).

---

## 5. Zdrowie węzłów i wykrywanie opóźnień

### 5.1 Sonda `payments.node_probe` [I]

- `SYSTEM_JOBS` + `("payments.node_probe", 60)` [K `app/jobs/scheduler.py:16-17`], `queue="payments"`,
  `timeout=90`, `max_attempts=1` (następny tick i tak ponowi).
- Per węzeł (z własnym `probe_interval_s`, domyślnie 60 s; dla płatnego świadka 300 s — budżet §2.2):
  `get_info` → `height`, `top_block_hash`, `synchronized`, `untrusted`, `restricted` [F]; co drugi cykl
  `get_block_header_by_height(c)` na wspólnej wysokości `c` (§5.3) → `hash`, `orphan_status` [F].
- Budżet zapytań per węzeł (`monthly_request_budget` w konfiguracji) liczony w Redis; 80% → alert; 100% →
  węzeł pomijany do końca miesiąca (fail-closed, nie fail-open).
- Zapis: **`monero_node_observations`** (`node_id`, `observed_at`, `ok`, `reason`, `height`, `top_block_hash`,
  `synchronized`, `untrusted`, `restricted`, `latency_ms`; indeks `(node_id, observed_at)`); czyszczone po
  14 dniach przez `maintenance.prune`. To dane operacyjne, nie księgowe — nie append-only.
- Stan zbiorczy w `app_settings['payments.node_state']`: `{primary_id, status, reason, since,
  intake_paused, config_hash}` — pisany tylko przez sondę i akcję admina „wznów” (`payments.configure` +
  step-up MFA + `audit.record`).

### 5.2 Ocena — czysta funkcja `node_health.assess(observations, policy, now)` [I]

- **Wysokość referencyjna:** mediana `height` węzłów osiągalnych, `synchronized`, `untrusted == false`,
  obserwowanych w ostatnich 3 min; wymaga ≥ 2 węzłów. Mediana (a nie maksimum), bo złośliwy węzeł może
  zgłosić absurdalnie wysoki `height`.
- **Wysokość oczekiwana z czasu:** `anchor_h + (now − anchor_t) / 120 s` [W: docelowy czas bloku Monero
  2 min], kotwica = ostatni zdrowy konsensus. Służy tylko do alertu informacyjnego (wszystkie węzły w tyle
  ⇒ podejrzenie problemu z Torem/eclipse), nie do pauzy — wariancja czasu bloku jest duża.

| Stan węzła głównego | Warunek | Skutek |
|---|---|---|
| `healthy` | osiągalny, `synchronized`, `!untrusted`, `ref − height ≤ node_max_lag_blocks` (5 ≈ 10 min) | — |
| `lagging` | `ref − height > 5` w 2 kolejnych sondach **albo** brak nowego bloku > 20 min, gdy referencja rośnie (master §16) | pauza przyjmowania; auto-wznowienie po 3 kolejnych `healthy` |
| `unreachable` | 3 kolejne błędy | pauza; alert „przełącz węzeł” (runbook §3.5) |
| `unsynced` | `synchronized == false` albo `untrusted == true` | pauza |
| `forked` | różne hashe na wspólnej wysokości z ≥ 1 zsynchronizowanym świadkiem (§5.3) | pauza **i** wstrzymanie potwierdzeń; wznowienie tylko przez admina |
| `unknown` | < 2 węzłów do porównania | jak niżej |

**Brak jakiegokolwiek uprawnionego świadka > 15 min** → pauza przyjmowania (`no_witness`): nowe faktury i tak
nie mogłyby zostać potwierdzone, więc uczciwiej odmówić niż przyjąć pieniądze i trzymać klienta w niepewności.

### 5.3 Wykrywanie forka / eclipse [I]

Wspólna wysokość `c = min(h_primary, h_witness) − 2` (margines na naturalne, krótkie rozgałęzienia). Różne
`hash` przy obu węzłach `synchronized` → `forked`, alert krytyczny. Ta sama reguła pokrywa świadka na innym
łańcuchu: rozjazd z większością (mediana) → świadek nieuprawniony + alert ostrzegawczy.

Uwaga [I]: złośliwy węzeł główny może odpowiadać sondzie inaczej niż portfelowi, więc porównanie hashy to
kontrola zdrowia, nie dowód integralności — dowodem jest świadek §4.

### 5.4 Pauza przyjmowania i wygaszanie

- Pauza (`intake_paused`): `orders`/bot/`/checkout` odmawiają nowej faktury komunikatem „płatności chwilowo
  niedostępne” (nowy klucz i18n w `pl.json` i `en.json`). Faktury już otwarte są dalej przetwarzane.
- **Wstrzymanie wygaszania [I]:** `reconcile` nie przenosi `pending → expired`, dopóki węzeł główny nie jest
  `healthy` nieprzerwanie od ≥ 5 min (`payments.expiry_requires_healthy_s`). Bez tego ukrycie/lag (N-2, N-3)
  zamieniałoby wpłaty wysłane w terminie w `expired → manual_review`. Rezerwacja egzemplarza trwa dłużej —
  ograniczone przez `payments.max_open_invoices` (master §7.2).
- Pauza z przyczyn `forked` / `witness_conflict` jest zdejmowana tylko ręcznie (admin + step-up MFA), bo
  oznacza możliwą wrogą aktywność; pozostałe przyczyny zdejmują się same z histerezą.

### 5.5 Alerty (przez `notify.emit`)

| Zdarzenie | Waga |
|---|---|
| `witness_conflict`, `forked` | krytyczny |
| węzeł główny `lagging` / `unreachable` / `unsynced`, `no_witness`, faktura `witness_pending` > 15 min | ostrzeżenie |
| zmiana aktywnego węzła (`config_hash`), budżet zapytań ≥ 80%, wszystkie węzły w tyle względem czasu | informacja |

Panel (master §12, „Przegląd”): tabela węzłów — `id`, rola, operator, transport, wysokość, opóźnienie, czas
odpowiedzi, ostatni sukces. Bez URL-i (nie są sekretem, ale nie są panelowi potrzebne).

---

## 6. Konfiguracja i sekrety

### 6.1 Zmienne środowiskowe (przez `app/config.py`, z wartościami domyślnymi; opis w `.docs/instructions.md`)

| Zmienna | Domyślnie | Uwagi |
|---|---|---|
| `MONERO_NETWORK` | `stagenet` | `mainnet` tylko po akceptacji fazy 12 |
| `MONERO_NODES_FILE` | `""` | wymagany przy `PAYMENTS_ENABLED`; ścieżka pliku tylko do odczytu |
| `MONERO_TOR_SOCKS` | `""` | np. `socks5h://tor:9050`; wymagany, gdy jakikolwiek węzeł ma `transport: tor` |
| `MONERO_NODE_TIMEOUT_SEC` | `30` | odczyt przez Tor; connect 15 s |
| `MONERO_NODE_MAX_BYTES` | `4194304` | limit ciała odpowiedzi |
| `MONERO_SECRETS_DIR` | `/run/secrets` | katalog Docker secrets |

### 6.2 Plik węzłów (bez sekretów; edytuje wyłącznie właściciel na serwerze)

```json
{
  "version": 1,
  "network": "mainnet",
  "nodes": [
    {"id": "p-a", "role": "primary", "active": true,  "operator": "community:alpha",
     "transport": "tor", "url": "http://<v3>.onion:18089"},
    {"id": "p-b", "role": "primary", "active": false, "operator": "community:bravo",
     "transport": "tor", "url": "http://<v3>.onion:18089"},
    {"id": "w-c", "role": "witness", "operator": "community:charlie",
     "transport": "tor", "url": "http://<v3>.onion:18089"},
    {"id": "w-h", "role": "witness", "operator": "nownodes",
     "transport": "tls", "url": "https://<host>:443", "tls_fingerprints": ["sha256:<hex>"],
     "secret": "monero_node_w_h", "probe_interval_s": 300, "monthly_request_budget": 90000}
  ]
}
```

Dlaczego plik, a nie `Integration` w bazie [I]:
- `Integration` jest edytowalna przez `integrations.write` (operator), a przy `auth_type=none` można zmienić
  `base_url` bez sekretu [K `app/models.py:116-138`; master §1.3 pkt 4] — to dokładnie N-8.
- Plik czyta także kontener portfela, który nie ma bazy aplikacji ani `APP_ENCRYPTION_KEY`.
- Lista z rolami i odciskami nie mieści się czytelnie w pojedynczych zmiennych env.

### 6.3 Walidacja (`Config.validate()` w roli z płatnościami + entrypoint portfela, te same reguły)

Schemat i typy; unikalne `id`; reguły transportu §3.4; dokładnie jeden aktywny `primary`; ≥ 2 świadków;
rozłączne zbiory operatorów (§3.5); `network` pliku == `MONERO_NETWORK`; każdy `secret` istnieje jako plik w
`MONERO_SECRETS_DIR`; `witness_required=false` tylko przy `operator: self`. Błąd → proces nie startuje
(`RuntimeError`, jak istniejące `validate()` [K `app/config.py:121-133`]).

### 6.4 Sekrety

- Dane logowania węzła / klucz API: **Docker secret** `monero_node_<id>`, montowany tylko do kontenerów, które
  go potrzebują (portfel — gdy węzeł jest głównym; `worker-payments` — do sondy i świadka). Spójne z master
  §13 (hasło RPC portfela jako Docker secret).
- **Nie `SecretRef`** [I]: `SecretRef` odszyfruje każdy proces z `APP_ENCRYPTION_KEY` (także `web`), a kontener
  portfela go nie ma. To świadome odstępstwo od reguły „sekrety w `secret_refs`” — do zatwierdzenia (D-15).
- Nigdy w bazie, `jobs.params/result/error`, logach, odpowiedziach API; nigdy w URL (Digest/nagłówek).
  Komunikaty błędów przez `logs.redact` + `_scrub`.

### 6.5 Przejście na własny `monerod` — czysta konfiguracja

1. Włączyć usługę `monerod` z master §13 (w overlay jako profil compose `own-node`, domyślnie wyłączony).
2. Dopisać `{"id":"own","role":"primary","operator":"self","transport":"docker","url":"http://monerod:18081"}`,
   przestawić `active`, przenieść dotychczasowe węzły główne do roli świadków (operatorzy nadal rozłączni).
3. `docker compose … restart monero-wallet-rpc worker-payments`.

Bez zmian kodu, schematu i reguł weryfikacji; świadek zostaje domyślnie włączony (§4.7).

### 6.6 Zmiany w overlay `docker-compose.payments.yml` względem master §13 [I]

| Usługa | Sieci | Zmiana |
|---|---|---|
| `tor` (nowa) | `tor_wallet`, `tor_worker` (obie `internal: true`), `tor_egress` (egress) | klient Tor, non-root, `read_only`, `cap_drop: [ALL]` |
| `monero-wallet-rpc` | `wallet`, `tor_wallet` (+ `node_egress` tylko dla węzła `tls` bez Tora) | zamiast sieci `monero` |
| `worker-payments` (nowa) | `internal`, `payments`, `tor_worker` — **bez** `egress` | kolejka `payments`; Docker secrets węzłów; wyjście tylko przez Tor (wymuszone, gdy `internal` ma `internal: true`, §4.2) |
| `worker`, `scheduler` | bez `payments` | zawężenie master §13 — scheduler tylko kolejkuje |
| `monerod` | `monero`, `monero_p2p` | tylko profil `own-node` |

Dwie osobne sieci klienckie Tora, żeby `worker-payments` nie widział portu RPC portfela.

---

## 7. Wpływ na interfejsy (master §4.2 i §7.1)

### 7.1 `PaymentProvider` (§4.2) — bez zmian sygnatur

`ProviderInvoiceState` już niesie `height` i `confirmations` per tx (master §1.4, §4.2) — to wystarcza
świadkowi. `check_health()` dostaje pole informacyjne `wallet_height` (jeśli MoneroPay `/health` je wystawia —
V-5); brak pola nie jest błędem kontraktu.

### 7.2 Nowe interfejsy (`app/services/payments/chain/`) [I]

```python
NodeRole = Literal["primary", "witness"]
Transport = Literal["tor", "tls", "docker"]
Verdict = Literal["agree", "inconclusive", "conflict"]

@dataclass(frozen=True)
class NodeConfig:
    id: str; role: NodeRole; operator: str; transport: Transport; url: str
    active: bool = False; secret: str | None = None; tls_fingerprints: tuple[str, ...] = ()
    probe_interval_s: int = 60; monthly_request_budget: int | None = None

@dataclass(frozen=True)
class ChainInfo:
    height: int; top_block_hash: str; synchronized: bool; untrusted: bool; restricted: bool

@dataclass(frozen=True)
class BlockView:
    height: int; hash: str; depth: int; orphan: bool; tx_hashes: frozenset[str]

@dataclass(frozen=True)
class TxView:                                   # z /get_transactions
    tx_hash: str; found: bool; in_pool: bool; block_height: int | None
    confirmations: int | None; double_spend_seen: bool

class ChainWitness(Protocol):                   # implementacja: DaemonWitness (MVP), WalletWitness (etap 2)
    node: NodeConfig
    def chain_info(self) -> ChainInfo: ...
    def block_at(self, height: int) -> BlockView: ...
    def lookup_txs(self, tx_hashes: Sequence[str]) -> list[TxView]: ...   # M2; może rzucić WitnessRefused

@dataclass(frozen=True)
class TxWitness:
    tx_hash: str; primary_height: int; verdict: Verdict; reason: str
    witness_confirmations: int | None; block_hash: str | None

@dataclass(frozen=True)
class WitnessEvidence:                          # wejście evaluate(); budowane z payment_witness_checks
    checked_at: datetime; node_ids: tuple[str, ...]
    txs: Mapping[str, TxWitness]                # klucz: tx_hash

@dataclass(frozen=True)
class NodeHealth:                               # wejście evaluate(); z app_settings['payments.node_state']
    status: Literal["healthy", "lagging", "unreachable", "unsynced", "forked", "unknown"]
    intake_paused: bool; reason: str | None; witness_available: bool
```

Funkcje czyste: `witness.judge(candidates, chain_info, block_or_txs, policy) -> list[TxWitness]`,
`node_health.assess(observations, policy, now) -> NodeHealth`, `nodes.load(path) -> list[NodeConfig]`
(walidacja §6.3). Sieć tylko w `DaemonWitness` przez `outbound.monero_rpc`.

### 7.3 `verification.evaluate` (§7.1) — nowa sygnatura, nadal czysta

```python
def evaluate(invoice, state, policy, evidence: WitnessEvidence | None, health: NodeHealth) -> Decision
```

Zmiany kroków master §7.1:

- **Krok 4 (kwota potwierdzona)** liczy tx, która spełnia dotychczasowe warunki **i** (`policy.witness_required`
  ⇒ `evidence.txs[tx].verdict == "agree"` z `primary_height == tx.height` i dowodem nie starszym niż
  `witness_max_age_s`).
- **Nowy krok 4a:** jakakolwiek tx z `verdict == "conflict"` → `manual_review(witness_conflict)` — twarde,
  jak `double_spend_seen`.
- **Nowy krok 4b:** `health.status == "forked"` → żadnego przejścia do `confirmed` (stan bez zmian, flaga
  `node_degraded`).
- **Krok 7 (wynik):** `Decision` dostaje `needs_witness: bool`, `witness_tx_hashes: tuple[str, ...]` (tx
  spełniające warunki według węzła głównego, bez świeżego `agree`) oraz flagi `witness_pending`/`node_degraded`.

Brak nowych stanów w master §6.1 — `confirming → confirmed` wymaga po prostu spełnionego kroku 4;
`witness_conflict` korzysta z istniejącego przejścia „dowolny nieterminalny → `manual_review`”.

### 7.4 Nowe ustawienia polityki (master §7.2; zmiana: admin + step-up MFA)

| Ustawienie | Domyślnie |
|---|---|
| `payments.witness_required` | `true` (`false` tylko przy `operator: self`, §4.7) |
| `payments.witness_min_agree` | 1 (max = liczba świadków) |
| `payments.witness_max_age_s` / `witness_retry_s` | 300 / 120 |
| `payments.witness_pending_alert_min` | 15 |
| `payments.witness_txhash_lookup` | `tor_only` (`never` / `tor_only`) |
| `payments.node_max_lag_blocks` | 5 |
| `payments.expiry_requires_healthy_s` | 300 |

---

## 8. Plan testów

Bez prawdziwej sieci Monero w CI (wzorem zakazu prawdziwych wywołań Telegram/5SIM). Testy w `tests/`
(pytest, baza `_test`, `RQ_SYNC`).

### 8.1 Jednostkowe (funkcje czyste)

- `witness.judge`: każdy wiersz tabeli §4.4 (zgoda; świadek w tyle; tx w innym bloku → `inconclusive`, potem
  `conflict` po `required` blokach; `missed_tx`; `in_pool`; `double_spend_seen`; `orphan`; `not_synchronized`;
  `untrusted_bootstrap`; `refused`).
- `evaluate` z dowodem: brak dowodu → `confirming` + `needs_witness`; dowód nieświeży; dowód dla innej
  wysokości (reorg); jedna z dwóch tx bez `agree`; `conflict` → `manual_review`; `forked` blokuje
  potwierdzenie; `witness_required=false` przy `self`.
- `node_health.assess`: mediana odporna na węzeł z absurdalnym `height`; lag w 2 sondach; histereza
  wznowienia; `stall` przy rosnącej referencji vs. wszystkie węzły stoją; `forked`; `no_witness` po 15 min.
- `nodes.load`: odrzuca plain HTTP w clearnecie, `tls` bez odcisku, onion v2/zły format, dwa aktywne
  `primary`, wspólnego operatora w obu pulach, < 2 świadków, brak pliku sekretu, niezgodny `network`,
  `--trusted-daemon` w entrypoincie (test skryptu, `bash -n` + przypadki).

### 8.2 Integracyjne — fałszywe serwery RPC demona

Fixture `fake_monerod` na `http.server.ThreadingHTTPServer` (biblioteka standardowa, bez nowej zależności),
`127.0.0.1:<port losowy>`, transport `docker` w konfiguracji testowej; scenariusz wybierany per test. Obsługuje
`/json_rpc` (`get_info`, `get_block`, `get_block_header_by_height`) i `/get_transactions`.

| Scenariusz | Oczekiwany wynik |
|---|---|
| `agreeing` — ten sam łańcuch co główny | `agree`, `witness_verified_at` ustawione, faktura `confirmed` po `check_invoice` |
| `lagging` — `height` o 3 bloki niżej | `inconclusive(witness_lagging)`; po „dosunięciu” łańcucha w fake → `agree` |
| `hiding` — blok `H` bez naszej tx, `missed_tx` ją zawiera | `conflict(tx_missing)` → `manual_review` + alert krytyczny + `intake_paused` |
| `restricted_refuses` — `get_block` i `/get_transactions` → 403 / JSON-RPC `error` | `inconclusive(refused)`, przejście do następnego świadka; gdy wszyscy odmawiają → `witness_pending` |
| `double_spend` — `/get_transactions` z `double_spend_seen: true` | `conflict(double_spend)` |
| `in_pool` | `conflict(in_pool)` |
| `forked` — inny `hash` na wspólnej wysokości | sonda: `forked`, pauza, `evaluate` nie potwierdza; wznowienie wymaga admina + step-up |
| `not_synchronized`, `untrusted: true` | świadek nieuprawniony |
| `slow` (odpowiedź po > timeout) | `inconclusive(unavailable)`, job nie przekracza budżetu |
| `oversized` (> `MONERO_NODE_MAX_BYTES`), `redirect` (302), `wrong_types` (`height: "abc"`, ujemne), zły `Content-Type` | `contract_error`, bez wyjątku na zewnątrz, bez treści odpowiedzi w logach/`jobs.error` |
| dwóch świadków: A `conflict`, B `agree` | `manual_review` (dowolny konflikt wygrywa) |

### 8.3 Transport i prywatność

- Klient węzła ma `trust_env == False` (ustawienie `HTTPS_PROXY` w teście nie zmienia celu).
- Dla `transport: tor` nie wywołuje `socket.getaddrinfo` (monkeypatch, który rzuca) i przekazuje
  `proxies={"http": "socks5h://…", "https": "socks5h://…"}`; losowy użytkownik SOCKS różny między zadaniami.
- `witness_txhash_lookup=tor_only`: świadek `tls` nigdy nie dostaje `/get_transactions` (fake rejestruje
  ścieżki).
- Sekret węzła nie pojawia się w `jobs.params/result/error`, `payment_witness_checks`, logach (przechwycony
  `caplog`) ani w URL zapytania.
- Wywołania sieciowe świadka nie odbywają się pod blokadą faktury (asercja: `witness_check` nie wykonuje
  `FOR UPDATE`; `check_invoice` nie woła `outbound.monero_rpc`).

### 8.4 E2E (ręcznie, faza 3, stagenet, poza CI)

Dwa węzły stagenet z monero.fail przez Tor (różni operatorzy) + płatność testowa: wykrycie, potwierdzenie,
zgoda świadka; potem świadek wyłączony (`witness_pending`), przełączenie węzła głównego wg runbooka.

---

## 9. Zmiany w master design (do naniesienia po akceptacji)

| Master | Zmiana |
|---|---|
| §0 pkt 1, §3.3, D-2 | „Na start bez własnego `monerod`: zdalne węzły przez Tor, `--untrusted-daemon`, reguła dwóch węzłów; własny węzeł = zmiana konfiguracji” |
| §2 diagram | `monero-wallet-rpc ──Tor──► węzeł główny`; `worker-payments ──Tor──► świadkowie` |
| §5 | `payment_witness_checks`, `monero_node_observations`, kolumny `witness_*` w `payment_transactions`, nowe flagi/rodzaje zdarzeń |
| §7.1–7.3 | §7.3–7.4 tego dokumentu; job `payments.witness_check`; `payments.node_probe` w `SYSTEM_JOBS`; wstrzymanie wygaszania |
| §13 | tabela §6.6; `monerod` jako profil `own-node` |
| §14 „Złośliwy węzeł” | zamiast „własny `monerod`”: untrusted-daemon + świadek innego operatora + Tor + monitor; ukrywanie wpłat tylko częściowo (lag, wstrzymanie wygaszania) do etapu 2 |
| §16 | metryki i alerty z §5.5 |
| §17 faza 3 | + Tor, `outbound.monero_rpc`, świadek, sonda, fake RPC; faza 12: V-1…V-6 zamknięte przed mainnetem |
| §19 | R-13…R-17 poniżej |

Nowe ryzyka:

| ID | Ryzyko | Mitygacja |
|---|---|---|
| R-13 | Sybil w węzłach publicznych (N-7) | etykiety operatorów, znany operator w puli świadków |
| R-14 | Tor niedostępny / wolny | pauza przyjmowania zamiast cichego degradowania; świadek `tls` jako zapas |
| R-15 | Ukrycie wpłaty niewykrywane w MVP (N-2) | wstrzymanie wygaszania, okno spóźnień, etap 2 |
| R-16 | Warunki/limity płatnego dostawcy, powiązanie konta z ruchem | tylko jako świadek; M1 ujawnia tylko wysokości; budżet zapytań |
| R-17 | Nowa zależność `PySocks` | mała, dojrzała; `pip-audit` w CI; alternatywą tylko świadkowie `tls` |

---

## 10. Weryfikacje przed implementacją / mainnetem (faza 3)

| ID | Co sprawdzić | Jeśli negatywnie |
|---|---|---|
| **V-1** | Czy `wallet2` sam liczy hash tx (i bloku) z bloba otrzymanego od węzła, czy przyjmuje hash od węzła — kod źródłowy przypiętej wersji Monero | świadek-demon nie wystarcza → etap 2 (świadek-portfel) **przed mainnetem** |
| V-2 | NOWNodes: format endpointu, sposób uwierzytelnienia (nagłówek / ścieżka / login), lista metod (`get_info`, `get_block`, `/get_transactions`, `get_blocks.bin`), ToS, czy wpuszczają Tor; GetBlock — czy w ogóle wspiera Monero | rola tylko świadka przez `outbound` (nagłówek możliwy); jako węzeł główny wymagałby lokalnego proxy wstrzykującego nagłówek; albo inny świadek ze społeczności |
| V-3 | Dokładny format `--proxy` i obsługa `.onion` w `--daemon-address` w przypiętej wersji wallet-rpc (`-h`) | dostosować entrypoint |
| V-4 | `get_block` i `/get_transactions` na typowych węzłach `--restricted-rpc` (stagenet) | M1/M2 → `refused`; jeśli obie zablokowane powszechnie, świadek-portfel (etap 2) staje się MVP |
| V-5 | Czy MoneroPay `/health` wystawia wysokość portfela | brak pola = tylko informacja |
| V-6 | Domyślny okres auto-odświeżania wallet-rpc i liczba zapytań na cykl (wpływ na budżet §2.2) | korekta budżetu / `--auto-refresh` |

---

## 11. Decyzje i pytania do właściciela

| ID | Pytanie | Rekomendacja |
|---|---|---|
| **D-2 (zmiana)** | Węzeł produkcyjny | zdalne węzły przez Tor + reguła dwóch węzłów; własny `monerod` później jako zmiana konfiguracji |
| **D-10** | Czy Tor (tylko klient, bez relay/exit) jest akceptowalny na serwerze? Czy regulamin hostingu VPS na to pozwala? | **Tak** — bez Tora IP serwera jest widoczne dla każdego węzła i (przy M2) wiązane z transakcjami kupujących |
| **D-11** | Nowa zależność `PySocks` (`requests[socks]`) | **Tak** (alternatywa: tylko świadkowie `tls`, gorsza prywatność) |
| **D-12** | Budżet na płatny węzeł? Jaki? | na start: darmowy plan jako **świadek** (po V-2); płatny plan dopiero, gdy węzeł główny z puli społeczności okaże się zawodny |
| **D-13** | Dostawa na dowodzie jednego węzła, gdy świadków brak | **Nigdy automatycznie**; tylko ręczne rozliczenie admina (step-up MFA) |
| **D-14** | Kiedy etap 2 (świadek-portfel) | przed mainnetem, jeśli V-1 lub V-4 negatywne; w przeciwnym razie po przekroczeniu progu wolumenu ustalonego przez właściciela |
| **D-15** | Sekrety węzłów jako Docker secrets, nie `SecretRef` | **Tak** (kontener portfela nie ma klucza Fernet; panel nie może edytować węzłów) |
| **D-16** | Failover węzła głównego w MVP | **ręczny** wg runbooka (pauza przyjmowania do czasu przełączenia); automatyczny później |

Pytania otwarte:

1. Czy właściciel zna operatorów węzłów, którym ufa bardziej niż losowym wpisom z monero.fail (np. znani
   członkowie społeczności)? To najtańsza poprawa niezależności świadków (R-13).
2. Jakie opóźnienie dostawy jest dla klienta akceptowalne, zanim wolimy pauzę niż przyjmowanie płatności
   (dziś: ~20 min na 10 potwierdzeń + do 15 min oczekiwania na świadka przed alertem)?
3. Próg wolumenu (liczba lub wartość zamówień/mies.), przy którym wracamy do decyzji o własnym `monerod` (e).
4. Zgoda na połączenia z publicznymi węzłami **stagenet** przez Tor w fazie 3 (pierwszy realny ruch sieciowy
   tego projektu do sieci Monero).
