# XMR 07 — spike V-1 (wallet2 a niezaufany demon) i V-4 (RPC publicznych węzłów stagenet)

> **Status: WYNIK SPIKE'A (2026-12-13), bez kodu aplikacji.** Dotyczy `docs/superpowers/specs/xmr/03-monero-node-access.md`
> (§1.2 „kluczowy argument”, §4.3 M1/M2, §4.9, §10 V-1/V-3/V-4, D-14) i master
> `docs/superpowers/specs/2026-12-12-xmr-payment-gateway-design.md` §21.3. Zgoda właściciela z 2026-12-13 obejmowała
> ruch przez Tor do publicznych węzłów **stagenet**. Żaden inny plik repozytorium nie został zmieniony.

**Oznaczenia źródeł:**

| Znacznik | Znaczenie |
|---|---|
| **[KM]** | kod Monero, tag `v0.18.5.5` (commit `618450bc6b3c9fc87f82156c9b6153f6af00b814`), `plik:linia` |
| **[M]** | pomiar własny przez Tor, 2026-12-13 ok. 08:50–09:00 UTC |
| **[I]** | wniosek autora |
| **[W]** | niezweryfikowane (ani w kodzie, ani w pomiarze) |

---

## 0. Wynik w skrócie

| Weryfikacja | Wynik | Skutek |
|---|---|---|
| **V-1** | **NEGATYWNY.** Podczas synchronizacji `wallet2` **nie wiąże treści transakcji z jej hashem**: txid bierze z listy `tx_hashes` bloku, a treść (wyjścia, zaszyfrowane kwoty) parsuje z osobnego bloba, którego hash nigdy nie jest liczony ani porównywany. Bloki nie są łączone po `prev_id`, PoW nie jest sprawdzany. `--untrusted-daemon` nie dodaje żadnej walidacji. | Złośliwy węzeł główny może podać **prawdziwy blok** (prawdziwy hash, prawdziwe `tx_hashes`) z **podmienioną treścią** jednej transakcji, która „płaci” nasz subadres dowolną kwotę. Świadek-demon (M1 i M2) odpowie wtedy **`agree`**. **Świadek-demon nie wystarcza → etap 2 (świadek-portfel) jest wymagany przed mainnetem** (03 §10 V-1, D-14). |
| **V-4** | **POZYTYWNY.** Na 5/5 publicznych węzłach stagenet (wszystkie `restricted: true`; 3× `.onion`, 2× clearnet przez Tor) działają `get_info`, `get_block_header_by_height`, `get_block` i `/get_transactions`; wysokości, hashe bloków i dane tx są zgodne. | M1 i M2 są wykonalne; świadek-demon zostaje jako tania warstwa anty-fork / anty-fabrykacja bloku — ale **nie** jako dowód kwoty. |
| V-3 (uwagi) | `--proxy` przyjmuje **wyłącznie literał IP**, nie nazwę hosta (`tor:9050` nie zadziała); bez schematu = SOCKS4a. | Korekta 03 §3.2 / entrypointu (§5). |

---

## 1. Metoda

### 1.1 V-1 — czytanie kodu

Najnowszy stabilny tag ustalony przez `git ls-remote --tags` (najwyższy: `v0.18.5.5`, brak `v0.19*`). Płytki,
rzadki klon tylko tego tagu; kod **nie był budowany ani uruchamiany**:

```bash
git ls-remote --tags https://github.com/monero-project/monero 'v0.18.5*' 'v0.19*' 'v1*'
# 618450bc6b3c9fc87f82156c9b6153f6af00b814  refs/tags/v0.18.5.5^{}
git clone --depth 1 --branch v0.18.5.5 --filter=blob:none --sparse --no-recurse-submodules \
    https://github.com/monero-project/monero monero
git -C monero sparse-checkout set src/wallet src/cryptonote_basic src/cryptonote_core src/rpc src/common
git -C monero sparse-checkout add src/net src/cryptonote_protocol
```

Czytane: `src/wallet/wallet2.cpp` (`pull_blocks`, `pull_and_parse_next_blocks`, `parse_block_round`,
`process_parsed_blocks`, `process_new_blockchain_entry`, `process_new_transaction`, `get_pruned_tx`,
`get_tx_proof`, `check_tx_proof`, `handle_reorg`, `fast_refresh`, obsługa `trusted_daemon`),
`src/cryptonote_basic/cryptonote_format_utils.cpp`, `src/cryptonote_protocol/cryptonote_protocol_defs.h`,
`src/wallet/wallet_rpc_server.cpp`, `src/rpc/core_rpc_server.{h,cpp}`, `src/net/{parse,socks_connect}.cpp`.

### 1.2 V-4 — pomiar

- Własny klient Tor jako proces użytkownika (bez ruszania usługi systemowej `tor`, która pozostała `inactive`),
  zatrzymany po pomiarze:
  ```bash
  tor -f <pusty torrc> --defaults-torrc <pusty torrc> --SocksPort 127.0.0.1:19350 \
      --DataDirectory /tmp/user/1000/claude-1000/xmr-spike/tor --ControlPort 0 --Log "notice stdout"
  ```
  (Uwaga: `-f /dev/null` nie zadziałało w tym środowisku — „Unable to open configuration file”.)
- Lista kandydatów z `https://monero.fail/api/v1/nodes/?chain=monero&network=stagenet` (przez Tor; 13 węzłów,
  6 `.onion`).
- Każde zapytanie: `curl --proxy socks5h://<etykieta>:spike@127.0.0.1:19350` (osobna nazwa użytkownika SOCKS
  per węzeł → osobny obwód dzięki `IsolateSOCKSAuth`), `--max-redirs 0`, `--max-filesize 8 MiB`,
  `--max-time 90`, przerwa 1,2 s między zapytaniami. Liczba zapytań: n1 — 6, n2–n5 — po 5 (limit ≤ 20).
- Wyłącznie odczyt: JSON-RPC `get_info`, `get_block_header_by_height`, `get_block`; `/get_transactions`
  (`decode_as_json=false`, `prune=true`) dla jednej prawdziwej tx i jednego sztucznego hasha (`00…01`), żeby
  zobaczyć format `missed_tx`. Bez transakcji, bez wallet-rpc, bez mainnetu.
- Odpowiedzi (dane niezaufane) parsowane `python3 -I` z allow-listą pól.

Przykład (jedno wywołanie):

```bash
curl -sS --max-time 90 --proxy "socks5h://n1:spike@127.0.0.1:19350" -H 'Content-Type: application/json' \
  --max-redirs 0 --data-binary '{"jsonrpc":"2.0","id":"0","method":"get_block","params":{"height":2270893}}' \
  http://ct36dsbe3oubpbebpxmiqz4uqk6zb6nhmkhoekileo4fts23rvuse2qd.onion:38081/json_rpc
curl ... --data-binary '{"txs_hashes":["45d9a83c…3575"],"decode_as_json":false,"prune":true}' \
  http://<węzeł>/get_transactions
```

---

## 2. V-1 — wyniki z kodu

### 2.1 (a) Czy wallet2 liczy hash tx z bloba? — **NIE (w ścieżce synchronizacji)**

1. Portfel pobiera bloki z `/getblocks.bin` z `req.prune = true` [KM `wallet2.cpp:3202`, wywołanie `:3214`].
   Każda tx przychodzi jako `tx_blob_entry { blob, prunable_hash }` [KM `cryptonote_protocol_defs.h:121-131`].
2. Treść tx jest parsowana funkcją `parse_and_validate_tx_base_from_blob(blocks[i].txs[j].blob, …)`
   [KM `wallet2.cpp:3571`], która deserializuje prefiks + bazę RingCT, wywołuje `tx.invalidate_hashes()` i kończy
   — **bez liczenia hasha i bez porównania** [KM `cryptonote_format_utils.cpp:243-253`].
3. txid przekazywany do `process_new_transaction` to **`b.tx_hashes[idx]` — z bloba bloku**, a nie hash treści
   [KM `wallet2.cpp:3063`]. Tak samo w pamięci podręcznej skanowania [KM `wallet2.cpp:3303`].
4. `tx_blob_entry.prunable_hash` w ścieżce synchronizacji **nie jest używany** (jedyne użycie `prunable_hash`
   w `wallet2.cpp` to `get_pruned_tx`, `:982-985`). Bez niego hasha tx v2 z przyciętego bloba nie da się nawet
   policzyć.
5. Jedyne kontrole spójności to rozmiary: liczba tx = liczba `tx_hashes` = liczba indeksów wyjść
   [KM `wallet2.cpp:3042-3045`, `:3059-3060`, `:3291-3292`].
6. Transakcje z puli: hash brany z odpowiedzi demona `pool_tx.tx_hash` [KM `wallet2.cpp:3174`].
7. Kwota: `decodeRct` → `rct::decodeRctSimple` [KM `wallet2.cpp:2204-2220`, `:2270`] sprawdza tylko, czy
   odszyfrowana kwota i maska zgadzają się z commitmentem **z tej samej (podanej przez węzeł) tx**. Takie wyjście
   potrafi zbudować każdy, kto zna nasz **publiczny** adres (to zwykła operacja nadawcy: losowe `r`, `R = rG`,
   wspólny sekret `r·A`). Podpisy pierścieniowe i dowody zakresu leżą w części przycinanej, której portfel w ogóle
   nie pobiera.

**Kontrast (ważne dla etapu 2b, §4.3):** funkcje dowodowe pobierają tx przez `/gettransactions` i **wiążą** treść
z hashem: `get_pruned_tx` liczy hash (pełna tx: `:975-978`; przycięta v2: `get_pruned_transaction_hash` z
`prunable_hash`, `:980-992`), a wołający sprawdzają `tx_hash != txid` (np. `get_tx_proof` `:13219-13222`,
`check_tx_proof` `:13401-13404`, `scan_tx` `:1741`). Wyjątek: dla przyciętej tx **v1** hash jest brany od demona
(„for v1, we trust the dameon”, `:993-997`).

### 2.2 (b) Hash bloku, łańcuch `prev_id`, PoW, checkpointy

| Kontrola | Stan | Źródło [KM] |
|---|---|---|
| Hash (id) bloku liczony lokalnie z bloba | **tak** — `parse_block_round` → `parse_and_validate_block_from_blob` → `calculate_block_hash` | `wallet2.cpp:3114-3117`, `cryptonote_format_utils.cpp:1569-1582`, `:1478` |
| Id bloku obejmuje listę `tx_hashes` | **tak** — nagłówek + korzeń drzewa Merkle (hash coinbase + `tx_hashes`) + liczba tx | `cryptonote_format_utils.cpp:1469-1476`, `:1627-1637` |
| Hash coinbase liczony lokalnie | tak (`get_transaction_hash(b.miner_tx)`) | `wallet2.cpp:3054` |
| Łączenie bloków po `prev_id` | **nie** (0 wystąpień `prev_id` w `wallet2.cpp`) | — |
| Proof-of-work / trudność | **nie** (brak `get_block_longhash`/`check_hash` w portfelu) | — |
| Checkpointy | tylko do zasiania łańcucha hashy przy `fast_refresh` i odmowy reorga poniżej `m_blockchain.offset()`; bloki od demona **nie są** porównywane z checkpointami | `wallet2.cpp:3961-3969`, `:4518-4519` |
| Wersja hard forka vs wysokość | tak (wyłączalne `--allow-mismatched-daemon-version`) | `wallet2.cpp:3545-3559` |
| Reorg | wykrywany przez różny id bloku na tej samej wysokości; głębokość ≤ `m_max_reorg_depth` = `ORPHANED_BLOCKS_MAX_COUNT` = 100 | `wallet2.cpp:3446-3457`, `:1221`; `cryptonote_config.h:75` |
| Genesis | sprawdzany przy otwarciu portfela | `wallet2.cpp:6857-6861` |

### 2.3 (c) Co zmienia `--untrusted-daemon`

Ustawia `trusted_daemon=false`; bez obu flag adres lokalny (`localhost`, loopback, …) jest **automatycznie
uznawany za zaufany** [KM `wallet2.cpp:449-467`, `common/util.cpp:918`]. Skutki flagi — **wyłącznie prywatność
i dostępność funkcji, zero walidacji łańcucha**:

- wyłączone polecenia: `rescan_spent`, `start_mining`, `import_key_images`, sprawdzanie background mining,
  `rescan_spent` po `import_multisig` [KM `wallet_rpc_server.cpp:3483`, `:3511`, `:3175`, `:457`, `:4451`];
- maskowanie komunikatów błędów demona („daemon error”) [KM `wallet2.cpp:16331`, `:13863`, `:13890`];
- pierwsze odświeżenie wysyła krótką historię łańcucha z ziarnistością 1024 zamiast 1 (prywatność)
  [KM `wallet2.cpp:142`, `:4147`];
- `scan_tx` odmawia ponownego przetwarzania niezamówionych tx [KM `wallet2.cpp:1941`];
- histogram wyjść bez listy naszych kwot [KM `wallet2.cpp:12539`].

Flaga **zostaje obowiązkowa** (03 §3.2) z powodów prywatności i dlatego, że lokalne proxy wygląda na adres
lokalny — ale nie jest zabezpieczeniem integralności.

### 2.4 Co złośliwy węzeł główny może, a czego nie może [I na podstawie §2.1–2.3]

| # | Atak | Czy portfel przyjmie? | Czy wykryje świadek-demon M1 (`get_block(H)`: `tx_hash ∈ tx_hashes`, hash bloku) / M2 (`/get_transactions`)? |
|---|---|---|---|
| A1 | **Podmiana treści tx w prawdziwym bloku.** Węzeł zwraca prawdziwy nagłówek i prawdziwe `tx_hashes` bloku `H`, ale blob tx `tx_hashes[k]` zastępuje sfabrykowaną tx z wyjściem na nasz subadres (dowolna kwota). | **Tak.** Id bloku = prawdziwy (lista `tx_hashes` nietknięta), txid = prawdziwy `tx_hashes[k]`. | **NIE.** Blok `H` istnieje, ma ten hash, zawiera ten txid; M2 zwróci `in_pool=false`, `block_height=H`, poprawne potwierdzenia → **`agree`**. |
| A1' | Zawyżenie kwoty prawdziwej, małej wpłaty (ten sam klucz wyjścia, zmienione `ecdhInfo`/`outPk`). | Tak | **Nie** (jw.); nie wykryje tego nawet porównanie kluczy wyjść (`incoming_transfers.pubkey`), bo klucz jest prawdziwy. |
| A2 | Sfabrykowany cały blok `H` (nowe `tx_hashes`) albo fałszywe bloki na szczycie. | Tak (brak PoW i `prev_id`). | **Tak** — inny hash bloku / brak tx na świadku → `conflict`; fałszywa wysokość → rozjazd w monitorze (03 §5.3). |
| A3 | Ukrycie / opóźnienie wpłaty (N-2). | — | Nie (jak w 03 §4.9). |
| A4 | Fałszywy hash tx dla treści, której sieć nie zna (bez podmiany bloku). | Tylko w ramach A1/A2. | jw. |

Dodatkowe skutki A1 [I]:

- **Trwałość:** ponieważ id bloku się nie zmienia, przełączenie portfela na uczciwy węzeł **nie** wywoła reorga
  (`wallet2.cpp:3446`) — fałszywa wpłata zostaje w portfelu do czasu `rescan_blockchain`.
- **Koszt ataku:** wystarczy kontrola nad węzłem głównym (albo MITM na drodze do niego) + znajomość subadresu
  faktury, którą kupujący i tak zna. Nie trzeba kopać ani łamać kryptografii. Węzeł nie zna naszego klucza view,
  ale nie musi: wie, który blok `H` będzie „naszym” blokiem, bo sam go podmienia — atak pasuje dokładnie do
  wzorca „kupujący + operator węzła z monero.fail”.
- „Kluczowy argument” z 03 §1.2 **nie zachodzi**: portfel nie liczy kwoty z treści, „której hash sam obliczył”.

---

## 3. V-4 — wyniki pomiaru

### 3.1 Węzły (z monero.fail, wszystkie `available: true`)

| Id | URL | Transport |
|---|---|---|
| n1 | `http://ct36dsbe3oubpbebpxmiqz4uqk6zb6nhmkhoekileo4fts23rvuse2qd.onion:38081` | `.onion` |
| n2 | `http://ykqlrp7lumcik3ubzz3nfsahkbplfgqshavmgbxb4fauexqzat6idjad.onion:38089` | `.onion` |
| n3 | `http://plowsof3t5hogddwabaeiyrno25efmzfxyro2vligremt7sxpsclfaid.onion:38089` | `.onion` |
| n4 | `https://stage.monero.raubritter.org` | clearnet TLS przez wyjście Tor |
| n5 | `http://node.monerodevs.org:38089` | clearnet **plain HTTP** przez wyjście Tor (tylko pomiar; w projekcie zabronione, 03 §3.4) |

### 3.2 Tabela zbiorcza [M]

| Węzeł | `restricted` | `synchronized` / `untrusted` | `get_info` height / top hash | `get_block_header_by_height` | `get_block` (H=2270893) | `/get_transactions` (tx) | `missed_tx` (hash sztuczny) | Zgodność z resztą |
|---|---|---|---|---|---|---|---|---|
| n1 | true | true / false | 2270904 / `a0429c2c…c93b` | OK | OK | OK (`in_pool=false`, `block_height=2270893`, `confirmations=13`, `double_spend_seen=false`) | OK, lista z hashem | **pełna** |
| n2 | true | true / false | 2270904 / `a0429c2c…c93b` | OK | OK | OK (identycznie) | OK | **pełna** |
| n3 | true | true / false | 2270904 / `a0429c2c…c93b` | OK | OK | OK (identycznie) | OK | **pełna** |
| n4 | true | true / false | 2270904 / `a0429c2c…c93b` | OK | OK | OK (identycznie) | OK | **pełna** |
| n5 | true | true / false | 2270904 / `a0429c2c…c93b` | OK | OK | OK (identycznie) | OK | **pełna** |

Wspólne wartości dla bloku `H = 2270893` (2026-12-13 08:36:22 UTC) na wszystkich 5 węzłach:

```
hash        2f8e0dacaebfc84de351929fbb017f198e53d5a35e4e1e547cfeef24d46bf655
prev_hash   491dcffa7159293b63eeb097b2460ed1c63969d0b5992963b2f4916f688a64ea
orphan_status false, num_txes 2
tx_hashes   45d9a83c12ba1d728b1024c11c19b6e35197a032d125835b71d258f2bc043575
            341e116b936d52691d11a72249d49aac7b9ae02b7a367b2327efa45a1de18acb
/get_transactions(45d9a83c…3575): pruned_as_hex 538 znaków hex, as_hex "", output_indices [10270269, 10270270],
            prunable_hash 3c4cda234620e08f8f43aa64c18b8da2e1a81cf5eb5644141ed24b95c3b7447f
missed tx:  {"status":"OK","missed_tx":["00…01"],"txs":[]}
```

### 3.3 Opóźnienia (czas całkowity `curl`, s) [M]

`time_connect` mierzy tylko lokalne połączenie z SOCKS (~0,0002 s) — nieprzydatne; liczy się `time_total`
(obwód Tor + rendezvous `.onion` + odpowiedź).

| Węzeł | `get_info` | header | `get_block` | `/get_transactions` (tx) | `/get_transactions` (missed) |
|---|---|---|---|---|---|
| n1 | 2,04 | 0,86* | 0,86 | **7,49** | **20,97** |
| n2 | 2,32 | 0,50 | 0,56 | 0,28 | 0,26 |
| n3 | 1,43 | 0,93 | 0,65 | 0,44 | 0,51 |
| n4 | 0,89 | 1,13 | 1,65 | 1,23 | 1,73 |
| n5 | 0,40 | 0,61 | 0,73 | 0,57 | 0,52 |

\* n1: header dla H pobrany w rundzie szukania bloku z tx (najpierw H+1, pusty). Pierwsze zapytanie do węzła
(nowy obwód) jest najwolniejsze. Rozmiary odpowiedzi: `get_info` 1414 B, header 1037 B, `get_block` 2755 B
(blok z 2 tx), `/get_transactions` 1120 B. Błędów sieci, odmów i przekierowań: **0**.

### 3.4 Obserwacje istotne dla projektu [M/I]

1. **`get_block` i `/get_transactions` nie są blokowane w trybie restricted** na żadnym z 5 węzłów — zgodnie
   z kodem: `get_block`, `get_block_header_by_height`, `get_info` są w `MAP_JON_RPC_WE` (bez warunku
   `!m_restricted`), `/get_transactions` w `MAP_URI_AUTO_JON2` [KM `core_rpc_server.h:111-112`, `:160`, `:164`,
   `:167`]; jedynym ograniczeniem jest liczba hashy na zapytanie (`RESTRICTED_TRANSACTIONS_COUNT`,
   `core_rpc_server.cpp:984-986`). Stan `refused` z 03 §4.3 jest więc przypadkiem rzadkim, nie typowym.
2. **Semantyka `depth`/`confirmations` potwierdzona:** przy `get_info.height = 2270904` (szczyt = 2270903) blok
   2270893 miał `depth = 10`; w trakcie pomiaru `depth` rosło 10→12, a `/get_transactions` zwróciło
   `confirmations = 13` przy `depth = 12` → **`confirmations = depth + 1`** (03 §4.3 [W] → potwierdzone).
3. W trybie restricted `get_info.version = ""` (ukryta), `database_size` zaokrąglone, `pow_hash = ""`
   w nagłówkach. Monitor (03 §5) **nie może** opierać się na wersji węzła.
4. `get_info.untrusted = false` na wszystkich (pole dotyczy bootstrap daemona) — ok jako kryterium
   uprawnienia świadka.
5. `/get_transactions` z `prune=true` zwraca `pruned_as_hex` + `prunable_hash` → z odpowiedzi świadka **można**
   samodzielnie przeliczyć txid. Nie pomaga to jednak przeciw A1, bo podmieniona treść jest tylko w odpowiedzi
   węzła głównego dla portfela, a aplikacja jej nie widzi (MoneroPay/wallet-rpc nie zwracają bloba ani
   commitmentów; `incoming_transfers` zwraca tylko klucz wyjścia `pubkey` [KM
   `wallet_rpc_server_commands_defs.h:1084-1095`] — za mało przeciw A1').
6. Limity 03 §4.2 (Tor: connect 15 s, odczyt 30 s) mieszczą wszystkie obserwacje oprócz ryzyka, że pierwszy
   obwód do `.onion` + wolny węzeł zbliży się do 30 s (n1: 21 s). Zostawić 30 s, liczyć `unavailable` → retry.
7. Limit `MONERO_NODE_MAX_BYTES = 4 MiB` (03 §4.2) jest bardzo hojny dla tych wywołań (≤ 3 KB tutaj; duże bloki
   mainnetu będą większe, ale rzędu dziesiątek–setek KB [W]).

---

## 4. Wpływ na projekt

### 4.1 Odpowiedź na pytanie spike'a

**Świadek-demon (MVP z 03 §4) nie wystarcza do zabezpieczenia przed N-1.** Wykrywa sfabrykowane bloki (A2)
i rozjazd łańcuchów, ale **nie** podmianę treści transakcji w prawdziwym bloku (A1/A1'), która jest dla
złośliwego węzła głównego najtańszym atakiem. Zgodnie z 03 §10 (V-1 negatywne) i D-14: **etap 2 —
świadek-portfel — jest wymagany przed mainnetem.** Na stagenecie (bez realnych pieniędzy) MVP ze świadkiem-demonem
może zostać.

### 4.2 Zmiany do naniesienia w 03 / master §21.3 (propozycja, do akceptacji właściciela) [I]

1. **03 §1.2 „kluczowy argument”** — zastąpić wynikiem V-1: założenie „portfel sam liczy hash” jest fałszywe
   (`wallet2.cpp:3063`, `:3571`).
2. **03 §0 pkt 7, §4.9, D-14** — świadek-portfel z „przed wzrostem wolumenu / jeśli V-1 negatywne” na
   **„wymagany przed mainnetem”**. `evaluate()` na mainnecie liczy tx jako potwierdzoną tylko przy zgodzie
   świadka-portfela co do **txid, kwoty, subadresu i wysokości** (porównanie `get_transfer_by_txid` obu portfeli);
   świadek-demon pozostaje jako dodatkowa, tania warstwa (A2, forki, monitor).
3. **03 §4.4** — opis `agree` świadka-demona: „blok i txid istnieją w niezależnym łańcuchu”, **nie** „wpłata
   potwierdzona”. Nazwa werdyktu w UI/zdarzeniach nie powinna sugerować potwierdzenia kwoty.
4. **03 §4.9** — dopisać: świadek-portfel **musi** mieć własny węzeł innego operatora niż główny (niezmiennik
   §3.5 pkt 2) i własne obwody Tor; jego koszt (druga synchronizacja przez Tor) jest teraz ceną mainnetu, nie
   opcją.
5. **Runbook** — przy podejrzeniu A1 (konflikt świadka-portfela): nie wystarczy przełączyć węzła głównego —
   potrzebny `rescan_blockchain` portfela (fałszywa wpłata nie zniknie przez reorg, §2.4).
6. **N-7 (Sybil)** — na monero.fail 3 z 6 adresów `.onion` stagenet mają prefiks `plowsof…` (vanity), czyli
   najpewniej jednego operatora. Walidacja puli powinna traktować wspólny prefiks vanity jako ten sam `operator`
   (albo właściciel nadaje etykiety ręcznie — jak w 03 §4.6).

### 4.3 Wariant tańszy do sprawdzenia (nowa weryfikacja V-7, nie zastępuje decyzji z §4.1) [I/W]

Zamiast pełnej drugiej synchronizacji: **dowód wpłaty sprawdzany na węźle świadka.**
Portfel główny tworzy `get_tx_proof(txid, subadres)` (dla wpłaty przychodzącej używa klucza view; tx pobiera
z hash-check, `wallet2.cpp:13197-13222`), a **osobna, niesynchronizowana instancja wallet-rpc** podłączona do
węzła świadka wykonuje `check_tx_proof` — pobiera tx od świadka, wiąże ją z txid (`:13401-13404`) i zwraca
kwotę odszyfrowaną z prawdziwej treści. A1 daje wtedy `received = 0` lub nieważny podpis. Zastrzeżenia:
przycięta tx v1 jest przyjmowana z hashem od demona (`:993-997`; nieszkodliwe, gdy demon świadka jest uczciwy),
wariant wymaga nowej ścieżki sieciowej do kontenera portfela (izolacja master §13) i **nie był testowany** —
osobny spike na stagenecie przed ewentualnym wyborem. Nie wykrywa ukrywania wpłat (N-2), co świadek-portfel
wykrywa.

### 4.4 V-3 — uwagi praktyczne (proxy / `.onion`) [KM/M]

1. **`--proxy` przyjmuje wyłącznie literał IP**: opis opcji `"[<ip>:]<port> socks proxy"`
   [KM `wallet2.cpp:249`]; parser `socks::endpoint::get` → `get_tcp_endpoint` akceptuje tylko IPv4/IPv6, nazwa
   hosta kończy się `unsupported_address` [KM `net/parse.cpp:158-199`, `:225-257`, `:270-298`]. **`tor:9050`
   z 03 §3.1/§3.2 nie zadziała** — kontener `tor` potrzebuje stałego IP w sieci `tor_wallet` albo entrypoint
   rozwiązuje nazwę na IP przed startem.
2. Format: bez schematu lub `socks`/`socks4a` = SOCKS4a; `socks5://[user:pass@]<ip>:<port>` = SOCKS5 z
   uwierzytelnieniem (tylko v5) [KM `net/parse.cpp:280-293`] — `socks5://` z nazwą użytkownika daje izolację
   obwodu portfela.
3. Adres `.onion` w `--daemon-address`: nazwy hostów są przekazywane do proxy (zdalne rozwiązywanie)
   [KM `net/socks_connect.cpp:93-98`] → `.onion` powinien działać [W: nie uruchamiano wallet-rpc].
4. Automatyczne „trusted” dla adresów lokalnych [KM `wallet2.cpp:456-464`] — potwierdza regułę 03 §3.2
   „zawsze jawnie `--untrusted-daemon`”.
5. **monero.fail:** `https://monero.fail/api/v1/nodes?…` (bez końcowego `/`) zwraca **308 na `http://`** —
   cichy downgrade do plain HTTP. Ewentualne automatyczne pobieranie listy: tylko URL z `/`, bez podążania za
   przekierowaniami (w MVP lista i tak jest ręczna, 03 §6).
6. Węzły clearnet przez wyjście Tor działają (n4, n5), ale plain HTTP (n5) jest podatne na MITM wyjścia (N-6) —
   potwierdza zakaz z 03 §3.4.

---

## 5. Czego nie zweryfikowano

- Ataku A1 nie odtworzono w praktyce (wymagałby złośliwego węzła i budowy kodu) — wniosek wynika z czytania kodu
  `v0.18.5.5`; inne wersje mogą się różnić (przypiąć wersję portfela i powtórzyć przegląd przy aktualizacji).
- Nie uruchamiano `monero-wallet-rpc` (format `--proxy` i `.onion` w `--daemon-address` tylko z kodu).
- Nie sprawdzano MoneroPay (czy sam nie wiąże hashy — z architektury: korzysta z wallet-rpc, więc nie ma
  dostępu do blobów [W]).
- Wariant `get_tx_proof`/`check_tx_proof` (§4.3) — niezweryfikowany.
- Pomiar: 5 węzłów, jedna chwila, stagenet; zachowanie węzłów mainnet i limity zapytań mogą być inne.
- Operatorzy węzłów n1/n2 nieznani (niezależność tylko deklaratywna, N-7).

Katalogi robocze spike'a (`/tmp/user/1000/claude-1000/xmr-spike*`) zostały usunięte; proces Tor zatrzymany.

---

## Przegląd i weryfikacja (2026-12-13)

- `security-reviewer`: wnioski potwierdzone, z dwoma zastrzeżeniami.
  - **A1'** (zawyżenie prawdziwej wpłaty z tym samym kluczem wyjścia) wymaga `r` tej transakcji, czyli współpracy płacącego z operatorem węzła.
  - **C5b, nowa hipoteza:** podrobiona transakcja v1 z jawną kwotą mogłaby być tańszym wariantem A1. Wtedy `get_tx_proof` po stronie głównej jej nie wykryje, bo dla v1 ufa demonowi. Niepotwierdzone.
- Sesja główna sprawdziła cytaty w źródłach v0.18.5.5 (GitHub raw, tylko odczyt):
  - **C1:** `wallet2.cpp:3063` (txid z `b.tx_hashes[idx]`) i `:3054` (hash liczony tylko dla coinbase);
  - **C2:** `cryptonote_format_utils.cpp:243-253` (bez hasha);
  - **C7:** `net/parse.cpp:159-199` (`unsupported_address` dla nazw hostów) i `:280-284` (schematy `socks4a`/`socks4`/`socks5`).
- Wymagane zmiany projektu: plan §10.
