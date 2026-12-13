#!/usr/bin/env bash
# Configure the local 5sim.home.arpa / admin.5sim.home.arpa routing.
# This script edits repository source files and regenerates derived local configs.
# It does NOT start/restart containers, change UFW/nftables, or touch databases/volumes.
set -Eeuo pipefail
umask 077

REPO="${REPO:-$HOME/Dokumenty/programming-projects/5sim-api}"
PLATFORM_LOCAL_DIR="${PLATFORM_LOCAL_DIR:-$HOME/.local/share/5sim-platform}"
PKI_DIR="${PKI_DIR:-$HOME/.local/share/5sim-homearpa-pki}"

fail() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
info() { printf '\n== %s ==\n' "$*"; }

[[ $EUID -ne 0 ]] || fail 'Uruchom jako zwykły użytkownik, bez sudo. Skrypt sam nie potrzebuje roota.'
[[ -d "$REPO/.git" ]] || fail "Nie znaleziono repozytorium: $REPO"
[[ -d "$PLATFORM_LOCAL_DIR/tls" ]] || fail "Brak katalogu TLS: $PLATFORM_LOCAL_DIR/tls"
[[ -s "$PLATFORM_LOCAL_DIR/created-by-infra-local-bootstrap.sh.env" ]] || fail 'Brak pliku bootstrap env. Nie uruchamiam bootstrapu automatycznie.'
[[ -s "$PKI_DIR/server.crt" && -s "$PKI_DIR/server.key" && -s "$PKI_DIR/ca.crt" ]] || fail "Brak certyfikatu lub klucza w $PKI_DIR"

for cmd in python3 openssl git install ip; do command -v "$cmd" >/dev/null 2>&1 || fail "Brak wymaganego polecenia: $cmd"; done

cd "$REPO"

ip -4 -o addr show | awk '{print $4}' | grep -q '^192\.168\.2\.207/' || fail 'Adres 192.168.2.207 nie jest obecnie przypisany do hosta. Sprawdź DHCP/rezerwację IP.'

TARGETS=(
  infra/compose.yml
  infra/local/compose.local.yml
  infra/local/compose.env
  infra/local/bootstrap.sh
  infra/mgmt/nginx.conf
  waf/apps/apps.example.json
)
for f in "${TARGETS[@]}"; do
  [[ -f "$f" ]] || fail "Brak pliku: $f"
  if ! git diff --quiet HEAD -- "$f"; then
    fail "Plik $f ma już lokalne zmiany w Git. Zapisz je/utwórz commit lub świadomie dostosuj patch przed ponownym uruchomieniem."
  fi
done

info 'Walidacja certyfikatu'
openssl verify -CAfile "$PKI_DIR/ca.crt" -verify_hostname 5sim.home.arpa "$PKI_DIR/server.crt" >/dev/null || fail 'Certyfikat nie przechodzi weryfikacji dla 5sim.home.arpa.'
openssl verify -CAfile "$PKI_DIR/ca.crt" -verify_hostname admin.5sim.home.arpa "$PKI_DIR/server.crt" >/dev/null || fail 'Certyfikat nie przechodzi weryfikacji dla admin.5sim.home.arpa.'
CERT_PUB="$(openssl x509 -in "$PKI_DIR/server.crt" -pubkey -noout | openssl pkey -pubin -outform DER | sha256sum | awk '{print $1}')"
KEY_PUB="$(openssl pkey -in "$PKI_DIR/server.key" -pubout -outform DER | sha256sum | awk '{print $1}')"
[[ "$CERT_PUB" == "$KEY_PUB" ]] || fail 'Klucz prywatny nie pasuje do certyfikatu.'

info 'Kontrola kolizji sieci Docker'
if command -v docker >/dev/null 2>&1; then
  if docker network ls --format '{{.Name}}' 2>/dev/null | grep -qx 'platform_public-proxy'; then
    printf 'INFO: sieć platform_public-proxy już istnieje; Compose użyje istniejącej sieci o tej nazwie.\n'
  fi
  if docker network ls --format '{{.Name}}' 2>/dev/null | while read -r n; do docker network inspect "$n" --format '{{range .IPAM.Config}}{{.Subnet}}{{"\n"}}{{end}}' 2>/dev/null; done | grep -qx '172.30.15.0/24'; then
    fail 'Podsieć 172.30.15.0/24 jest już używana przez inną sieć Docker.'
  fi
fi

STAMP="$(date +%Y%m%d-%H%M%S)"
BACKUP="$PLATFORM_LOCAL_DIR/patch-backups/homearpa-$STAMP"
mkdir -p -m 0700 "$BACKUP/repo" "$BACKUP/local"
for f in "${TARGETS[@]}"; do
  mkdir -p "$BACKUP/repo/$(dirname "$f")"
  cp -a -- "$f" "$BACKUP/repo/$f"
done
for f in apps.json mgmt-nginx.conf created-by-infra-local-bootstrap.sh.env; do
  [[ ! -e "$PLATFORM_LOCAL_DIR/$f" ]] || cp -a -- "$PLATFORM_LOCAL_DIR/$f" "$BACKUP/local/$f"
done
for f in homearpa-server.crt homearpa-server.key; do
  [[ ! -e "$PLATFORM_LOCAL_DIR/tls/$f" ]] || cp -a -- "$PLATFORM_LOCAL_DIR/tls/$f" "$BACKUP/local/$f"
done
printf '%s\n' "$BACKUP" > "$PLATFORM_LOCAL_DIR/patch-backups/LATEST-homearpa"
printf 'Backup: %s\n' "$BACKUP"

info 'Edytowanie źródeł repozytorium'
python3 - <<'PY'
from pathlib import Path
import json

pending = {}

def replace_once(path: str, old: str, new: str) -> None:
    p = Path(path)
    s = pending.get(path, p.read_text())
    count = s.count(old)
    if count == 0:
        if new in s:
            return  # already applied
        raise SystemExit(f"Patch przerwany: nie znaleziono oczekiwanego fragmentu w {path}: {old[:100]!r}")
    if count != 1:
        raise SystemExit(f"Patch przerwany: fragment w {path} występuje {count} razy, oczekiwano 1.")
    pending[path] = s.replace(old, new, 1)

# 1) Give both gateways a dedicated, internal-only shared network.
replace_once(
    "infra/compose.yml",
    "      waf-gw: {}                         # only waf-redis; never waf-db, panels or infra-admin\n",
    "      waf-gw: {}                         # only waf-redis; never waf-db, panels or infra-admin\n"
    "      public-proxy: {}                   # only mgmt-gateway <-> waf-gateway for the public virtual host\n",
)
replace_once(
    "infra/compose.yml",
    "    networks: [mgmt-ingress, mgmt, admin-hub, waf-mgmt]   # waf-mgmt: only waf-redis (WAF events, config)\n",
    "    networks: [mgmt-ingress, mgmt, admin-hub, waf-mgmt, public-proxy]   # public-proxy: only public WAF hop\n",
)
replace_once(
    "infra/compose.yml",
    "    networks: [mgmt-ingress, mgmt, admin-hub, waf-mgmt, public-proxy]   # public-proxy: only public WAF hop\n"
    "    healthcheck:\n",
    "    networks: [mgmt-ingress, mgmt, admin-hub, waf-mgmt, public-proxy]   # public-proxy: only public WAF hop\n"
    "    depends_on:\n"
    "      waf-gateway:\n"
    "        condition: service_healthy\n"
    "    healthcheck:\n",
)
replace_once(
    "infra/compose.yml",
    "  mgmt-ingress:\n"
    "    internal: false\n"
    "    driver_opts:\n"
    "      com.docker.network.bridge.name: br-mgmt-in\n"
    "    ipam:\n"
    "      config:\n"
    "        - subnet: 172.30.7.0/24\n",
    "  mgmt-ingress:\n"
    "    internal: false\n"
    "    driver_opts:\n"
    "      com.docker.network.bridge.name: br-mgmt-in\n"
    "    ipam:\n"
    "      config:\n"
    "        - subnet: 172.30.7.0/24\n"
    "  public-proxy:\n"
    "    internal: true\n"
    "    driver_opts:\n"
    "      com.docker.network.bridge.name: br-public-proxy\n"
    "    ipam:\n"
    "      config:\n"
    "        - subnet: 172.30.15.0/24\n",
)

# 2) Preserve loopback access for existing *.internal panels and add the selected LAN address.
replace_once(
    "infra/local/compose.local.yml",
    '#  - mgmt-gateway   -> published on 127.0.0.1:443 instead of the WireGuard address, with a generated\n'
    '#                      copy of mgmt/nginx.conf (one extra `allow 172.30.7.1;` per server: the userland\n'
    '#                      proxy source) and the local PKI. mTLS stays REQUIRED. The port must stay 443:\n',
    '#  - mgmt-gateway   -> published on 127.0.0.1:443 (existing local panels) and 192.168.2.207:443\n'
    '#                      (trusted LAN), with a generated copy of mgmt/nginx.conf (one extra\n'
    '#                      `allow 172.30.7.1;` per server: the userland proxy source) and local PKI.\n'
    '#                      mTLS remains required for management panels; only 5sim.home.arpa disables it.\n'
    '#                      The port must stay 443:\n',
)
replace_once(
    "infra/local/compose.local.yml",
    '      - "127.0.0.1:443:8443"\n',
    '      - "127.0.0.1:443:8443"\n      - "192.168.2.207:443:8443"\n',
)

# 3) Make 5sim.home.arpa the primary generated public host while retaining both old local aliases.
replace_once(
    "infra/local/compose.env",
    "PUBLIC_HOST=shop.local\n",
    "PUBLIC_HOST=5sim.home.arpa\n",
)
replace_once(
    "infra/local/bootstrap.sh",
    'gen_apps() { mat_gen_apps_json "$REPO/waf/apps/apps.example.json" "$1" "$PUBLIC_HOST" shop.localhost; }\n',
    'gen_apps() { mat_gen_apps_json "$REPO/waf/apps/apps.example.json" "$1" "$PUBLIC_HOST" shop.local shop.localhost; }\n',
)
replace_once(
    "infra/local/bootstrap.sh",
    '     127.0.0.1 ${MGMT_NAMES[*]} $PUBLIC_HOST\n',
    '     127.0.0.1 ${MGMT_NAMES[*]}\n     192.168.2.207 5sim.home.arpa admin.5sim.home.arpa\n',
)
replace_once(
    "infra/local/bootstrap.sh",
    '3. Shop through the WAF (monitor mode):\n     http://shop.localhost:$SHOP_PORT/      or  http://$PUBLIC_HOST:$SHOP_PORT/   (SHOP_PORT from .env wins if set there)\n\n4. Panels over mTLS (https on 127.0.0.1:443):\n     https://waf.internal/   https://infra.internal/   https://hub-admin.internal/\n',
    '3. Shop through the WAF (monitor mode):\n     https://$PUBLIC_HOST/   (LAN gateway on 192.168.2.207:443; normal entry point)\n     http://shop.localhost:$SHOP_PORT/      (loopback-only direct WAF diagnostic endpoint)\n\n4. Panels (https on 127.0.0.1:443 for *.internal; admin.5sim.home.arpa on LAN):\n     https://waf.internal/   https://infra.internal/   https://hub-admin.internal/   https://admin.5sim.home.arpa/\n     The management panels and admin.5sim.home.arpa require a client certificate; 5sim.home.arpa does not.\n',
)
replace_once(
    "infra/local/compose.env",
    '# Public shop through the WAF: http://<PUBLIC_HOST>:<SHOP_PORT>/ (127.0.0.1 only). shop.localhost\n# works without /etc/hosts. infra/local/bootstrap.sh reads PUBLIC_HOST from here for apps.json:\n',
    '# Main shop hostname, routed by the local TLS management gateway into the public WAF on port 443.\n# The WAF gateway keeps a loopback-only diagnostic listener on SHOP_PORT; shop.local and\n# shop.localhost remain registered aliases for direct local WAF testing. bootstrap.sh uses PUBLIC_HOST:\n',
)

# 4) Add the admin hostname as an alias of the existing management WAF app.
p = Path("waf/apps/apps.example.json")
doc = json.loads(pending.get(str(p), p.read_text()))
admin_apps = [a for a in doc.get("apps", []) if a.get("id") == "hub-admin"]
if len(admin_apps) != 1:
    raise SystemExit("Oczekiwano dokładnie jednej aplikacji WAF o id=hub-admin.")
hosts = admin_apps[0].setdefault("hosts", [])
if "admin.5sim.home.arpa" not in hosts:
    hosts.append("admin.5sim.home.arpa")
pending[str(p)] = json.dumps(doc, ensure_ascii=False, indent=1) + "\n"

# 5) Add SNI-specific virtual hosts. Public app bypasses client-certificate auth only on its own
# server block and forwards into the public WAF. Admin retains mTLS and management-plane inspection.
nginx = Path("infra/mgmt/nginx.conf")
s = pending.get(str(nginx), nginx.read_text())
marker = "    # Grafana (D9): dashboards and Explore; Grafana's own login (admin password secret) behind mTLS.\n"
if "server_name 5sim.home.arpa;" not in s:
    if s.count(marker) != 1:
        raise SystemExit("Nie znaleziono jednoznacznego miejsca wstawienia nowych server blocków w infra/mgmt/nginx.conf.")
    blocks = '''    # Local public shop: TLS without client certificates, then the dedicated public WAF gateway.
    # The WAF gateway is reachable only over the isolated public-proxy Docker network.
    server {
        listen 8443 ssl;
        http2 on;
        server_name 5sim.home.arpa;
        ssl_certificate     /etc/openresty/mgmt-tls/homearpa-server.crt;
        ssl_certificate_key /etc/openresty/mgmt-tls/homearpa-server.key;
        ssl_verify_client off;

        allow 192.168.2.0/24;
        allow 10.66.0.0/24;
        deny all;
        limit_req zone=mgmt_req burst=40 nodelay;
        limit_conn mgmt_conn 30;
        set $waf_app "hub-public";
        set $waf_action "proxy";
        set $waf_upstream "";

        location / {
            set $public_waf_upstream waf-gateway;
            proxy_pass http://$public_waf_upstream:8080;
        }
    }

    # Local Delivery Hub administrator UI: client certificate remains mandatory.
    server {
        listen 8443 ssl;
        http2 on;
        server_name admin.5sim.home.arpa;
        ssl_certificate     /etc/openresty/mgmt-tls/homearpa-server.crt;
        ssl_certificate_key /etc/openresty/mgmt-tls/homearpa-server.key;
        ssl_verify_client on;
        set $waf_mgmt_host admin.5sim.home.arpa;
        allow 192.168.2.0/24;
        allow 10.66.0.0/24;
        deny all;
        limit_req zone=mgmt_req burst=40 nodelay;
        limit_conn mgmt_conn 30;
        set $waf_app "-";
        set $waf_action "-";
        set $waf_upstream "";

        client_max_body_size 10m;
        client_body_timeout 30s;
        error_page 495 496 = @mtls_refused;
        location @mtls_refused {
            return 444;
        }
        location / {
            set $mgmt_upstream web;
            access_by_lua_block { require("waf.ngx_adapter").access() }
            log_by_lua_block { require("waf.ngx_adapter").log() }
            proxy_pass http://$mgmt_upstream:5000;
        }
    }

'''
    pending[str(nginx)] = s.replace(marker, blocks + marker, 1)

# Write only after every expected source fragment and generated template has passed validation.
for name, contents in pending.items():
    Path(name).write_text(contents)

print("Źródła zaktualizowane.")
PY

info 'Instalacja certyfikatu w istniejącym katalogu TLS'
# The container runs as uid 65534 (nobody); keep the mounted key readable there.
install -m 0644 "$PKI_DIR/server.crt" "$PLATFORM_LOCAL_DIR/tls/.homearpa-server.crt.tmp"
install -m 0444 "$PKI_DIR/server.key" "$PLATFORM_LOCAL_DIR/tls/.homearpa-server.key.tmp"
mv -f -- "$PLATFORM_LOCAL_DIR/tls/.homearpa-server.crt.tmp" "$PLATFORM_LOCAL_DIR/tls/homearpa-server.crt"
mv -f -- "$PLATFORM_LOCAL_DIR/tls/.homearpa-server.key.tmp" "$PLATFORM_LOCAL_DIR/tls/homearpa-server.key"

info 'Regenerowanie plików pochodnych bootstrapu'
env -u PUBLIC_HOST PLATFORM_LOCAL_DIR="$PLATFORM_LOCAL_DIR" bash infra/local/bootstrap.sh --refresh

info 'Walidacja Docker Compose'
sudo env HOME="$HOME" PLATFORM_LOCAL_DIR="$PLATFORM_LOCAL_DIR" docker compose config -q
sudo env HOME="$HOME" PLATFORM_LOCAL_DIR="$PLATFORM_LOCAL_DIR" docker compose config --services >/dev/null

info 'Walidacja wygenerowanego rejestru WAF'
python3 - "$PLATFORM_LOCAL_DIR/apps.json" <<'PY'
import json, sys
p = json.load(open(sys.argv[1]))
apps = p.get("apps", [])
hub = [a for a in apps if a.get("id") == "hub"]
admin = [a for a in apps if a.get("id") == "hub-admin"]
assert len(hub) == 1 and set(["5sim.home.arpa", "shop.local", "shop.localhost"]).issubset(set(hub[0].get("hosts", []))), hub
assert len(admin) == 1 and "admin.5sim.home.arpa" in admin[0].get("hosts", []), admin
print("OK: hosty publiczne i alias panelu admina są w apps.json")
PY

info 'Gotowe — bez restartu usług'
printf 'Backup: %s\n' "$BACKUP"
printf '\nNastępne kroki (wykonaj dopiero po przejrzeniu zmian):\n'
printf '  1. sudo ufw allow in from 192.168.2.0/24 to 192.168.2.207 port 443 proto tcp\n'
printf '  2. sudo env HOME="$HOME" PLATFORM_LOCAL_DIR="%s" docker compose exec -T mgmt-gateway openresty -t\n' "$PLATFORM_LOCAL_DIR"
printf '  3. sudo env HOME="$HOME" PLATFORM_LOCAL_DIR="%s" docker compose exec -T waf-gateway openresty -t\n' "$PLATFORM_LOCAL_DIR"
printf '  4. sudo env HOME="$HOME" PLATFORM_LOCAL_DIR="%s" docker compose up -d --no-deps waf-gateway mgmt-gateway\n' "$PLATFORM_LOCAL_DIR"
printf '  5. sudo env HOME="$HOME" PLATFORM_LOCAL_DIR="%s" docker compose ps\n' "$PLATFORM_LOCAL_DIR"
printf '\nNie uruchamiano docker compose down, nie dotykano wolumenów ani innych projektów.\n'
