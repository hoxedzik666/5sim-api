#!/usr/bin/env bash
#
# 5sim-api infrastructure bootstrap for Debian 13
# Safe-by-default: no volume deletion, no pruning, no invented Compose files.
#
# Usage:
#   sudo DOMAIN=example.com ./5sim_infra_bootstrap.sh
#   sudo PROJECT_DIR=/opt/5sim/app/5sim-api DOMAIN=example.com TLS_IP=203.0.113.10 ./5sim_infra_bootstrap.sh
#   sudo PROJECT_DIR=/opt/5sim/app/5sim-api DOMAIN=example.com COMPOSE_FILE=/opt/5sim/app/5sim-api/infra/compose.yml ./5sim_infra_bootstrap.sh
#
set -Eeuo pipefail
IFS=$'\n\t'
umask 077

APP_NAME="${APP_NAME:-5sim}"
PROJECT_DIR="${PROJECT_DIR:-/opt/5sim/app/5sim-api}"
INFRA_DIR="${INFRA_DIR:-/opt/5sim/infra}"
PKI_DIR="${PKI_DIR:-${INFRA_DIR}/certs}"
CA_DIR="${CA_DIR:-${PKI_DIR}/ca}"
SERVER_DIR="${SERVER_DIR:-${PKI_DIR}/server}"
DOCKER_NETWORK="${DOCKER_NETWORK:-5sim_internal}"
DOMAIN="${DOMAIN:-}"
TLS_IP="${TLS_IP:-}"
TLS_DNS="${TLS_DNS:-${DOMAIN}}"
CERT_DAYS="${CERT_DAYS:-397}"
CA_DAYS="${CA_DAYS:-3650}"
COMPOSE_FILE="${COMPOSE_FILE:-}"
START_STACK="${START_STACK:-1}"
INSTALL_DOCKER="${INSTALL_DOCKER:-1}"
LOCK_FILE="/run/lock/5sim-infra-bootstrap.lock"

log() { printf '[%s] %s\n' "$(date -Is)" "$*"; }
die() { log "ERROR: $*"; exit 1; }
has_cmd() { command -v "$1" >/dev/null 2>&1; }
need_root() { [[ "${EUID}" -eq 0 ]] || die "Uruchom przez sudo."; }

trap 'rc=$?; if [[ $rc -ne 0 ]]; then log "Bootstrap zakończony błędem (exit=$rc); bez automatycznego czyszczenia danych."; fi' EXIT
need_root
mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>"$LOCK_FILE"
flock -n 9 || die "Inna instancja bootstrapu już działa."

[[ -r /etc/os-release ]] || die "Brak /etc/os-release."
# shellcheck disable=SC1091
source /etc/os-release
[[ "${ID:-}" == "debian" ]] || die "Ten skrypt wymaga Debiana."
[[ "${VERSION_ID:-}" == "13" ]] || log "UWAGA: przygotowano dla Debian 13; wykryto ${VERSION_ID:-unknown}."

install -d -m 0750 "$PROJECT_DIR" "$INFRA_DIR" "$CA_DIR/certs" "$SERVER_DIR/certs"
install -d -m 0700 "$CA_DIR/private" "$SERVER_DIR/private"

log "Instalacja narzędzi bazowych."
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
  ca-certificates curl gnupg openssl jq git rsync \
  iproute2 iputils-ping dnsutils netcat-openbsd util-linux

if ! has_cmd docker || ! docker compose version >/dev/null 2>&1; then
  [[ "$INSTALL_DOCKER" == "1" ]] || die "Brak Docker/Compose i INSTALL_DOCKER=0."
  log "Instalacja Docker Engine z oficjalnego repozytorium."
  install -m 0755 -d /etc/apt/keyrings
  if [[ ! -s /etc/apt/keyrings/docker.asc ]]; then
    curl -fsSL https://download.docker.com/linux/debian/gpg -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
  fi
  arch="$(dpkg --print-architecture)"
  codename="${VERSION_CODENAME:-trixie}"
  printf 'Types: deb\nURIs: https://download.docker.com/linux/debian\nSuites: %s\nComponents: stable\nArchitectures: %s\nSigned-By: /etc/apt/keyrings/docker.asc\n' \
    "$codename" "$arch" > /etc/apt/sources.list.d/docker.sources
  apt-get update
  apt-get install -y docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
fi

systemctl enable --now docker
docker version >/dev/null
docker compose version

[[ -n "$TLS_DNS" || -n "$TLS_IP" ]] || die "Podaj DOMAIN=host.example lub TLS_IP=adres_IP (można oba)."
[[ "$CERT_DAYS" =~ ^[0-9]+$ && "$CA_DAYS" =~ ^[0-9]+$ ]] || die "Nieprawidłowy okres ważności certyfikatów."
(( CERT_DAYS <= 397 )) || die "CERT_DAYS nie może przekraczać 397 dni."

CA_KEY="${CA_DIR}/private/5sim-root-ca.key"
CA_CERT="${CA_DIR}/certs/5sim-root-ca.crt"
SERVER_KEY="${SERVER_DIR}/private/5sim-server.key"
SERVER_CERT="${SERVER_DIR}/certs/5sim-server.crt"
SERVER_CSR="${SERVER_DIR}/5sim-server.csr"
SERVER_EXT="${SERVER_DIR}/server.ext"

log "Generowanie lokalnego Root CA (bez nadpisywania istniejącego CA)."
if [[ ! -s "$CA_KEY" || ! -s "$CA_CERT" ]]; then
  [[ ! -e "$CA_KEY" && ! -e "$CA_CERT" ]] || die "Niekompletny CA istnieje; przerwano, aby nie nadpisać klucza."
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:4096 -out "$CA_KEY"
  chmod 0600 "$CA_KEY"
  openssl req -x509 -new -sha256 -days "$CA_DAYS" -key "$CA_KEY" -out "$CA_CERT" \
    -subj "/O=5sim Infrastructure/OU=Local PKI/CN=5sim Local Root CA" \
    -addext "basicConstraints=critical,CA:TRUE,pathlen:1" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash"
  chmod 0644 "$CA_CERT"
else
  log "Root CA już istnieje — pozostawiam bez zmian."
fi
openssl x509 -in "$CA_CERT" -noout -subject -issuer -dates

log "Generowanie certyfikatu TLS serwera."
if [[ ! -s "$SERVER_KEY" || ! -s "$SERVER_CERT" ]]; then
  [[ ! -e "$SERVER_KEY" && ! -e "$SERVER_CERT" ]] || die "Niekompletny certyfikat serwera istnieje; nie nadpisuję."
  openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:3072 -out "$SERVER_KEY"
  chmod 0600 "$SERVER_KEY"
  openssl req -new -sha256 -key "$SERVER_KEY" -out "$SERVER_CSR" \
    -subj "/O=5sim Infrastructure/OU=Reverse Proxy/CN=${TLS_DNS:-5sim-origin}"
  {
    printf 'basicConstraints=critical,CA:FALSE\n'
    printf 'keyUsage=critical,digitalSignature,keyEncipherment\n'
    printf 'extendedKeyUsage=serverAuth\n'
    printf 'subjectKeyIdentifier=hash\n'
    printf 'authorityKeyIdentifier=keyid,issuer\n'
    printf 'subjectAltName=@alt_names\n[alt_names]\n'
    i=1
    if [[ -n "$TLS_DNS" ]]; then printf 'DNS.%d=%s\n' "$i" "$TLS_DNS"; i=$((i+1)); fi
    if [[ -n "$TLS_IP" ]]; then printf 'IP.%d=%s\n' "$i" "$TLS_IP"; i=$((i+1)); fi
    printf 'DNS.%d=localhost\n' "$i"; i=$((i+1))
    printf 'IP.%d=127.0.0.1\n' "$i"
  } > "$SERVER_EXT"
  openssl x509 -req -in "$SERVER_CSR" -CA "$CA_CERT" -CAkey "$CA_KEY" \
    -CAcreateserial -out "$SERVER_CERT" -days "$CERT_DAYS" -sha256 -extfile "$SERVER_EXT"
  chmod 0644 "$SERVER_CERT"
  rm -f "$SERVER_CSR" "$SERVER_EXT"
else
  log "Certyfikat serwera istnieje — pozostawiam bez zmian."
fi
openssl verify -CAfile "$CA_CERT" "$SERVER_CERT"
openssl x509 -in "$SERVER_CERT" -noout -subject -issuer -dates -ext subjectAltName

log "Tworzenie prywatnej sieci Docker."
if docker network inspect "$DOCKER_NETWORK" >/dev/null 2>&1; then
  log "Sieć ${DOCKER_NETWORK} już istnieje."
else
  docker network create --driver bridge --internal "$DOCKER_NETWORK" >/dev/null
fi

log "Wykrywanie Compose."
[[ -d "$PROJECT_DIR" ]] || die "Nie istnieje PROJECT_DIR: $PROJECT_DIR"
if [[ -z "$COMPOSE_FILE" ]]; then
  for candidate in compose.yaml compose.yml docker-compose.yaml docker-compose.yml infra/compose.yml infra/compose.yaml; do
    if [[ -f "${PROJECT_DIR}/${candidate}" ]]; then COMPOSE_FILE="${PROJECT_DIR}/${candidate}"; break; fi
  done
fi

if [[ -z "$COMPOSE_FILE" || ! -f "$COMPOSE_FILE" ]]; then
  log "Nie znaleziono pliku Compose. Host, PKI i sieć są przygotowane; nie tworzę fikcyjnego stacka."
  log "Ustaw COMPOSE_FILE=/pełna/ścieżka/do/compose.yml po wskazaniu rzeczywistego pliku."
  exit 0
fi

COMPOSE_DIR="$(dirname "$COMPOSE_FILE")"
COMPOSE_BASE="$(basename "$COMPOSE_FILE")"
[[ ! -f "${COMPOSE_DIR}/.env" ]] || chmod 0600 "${COMPOSE_DIR}/.env" || true
log "Walidacja: $COMPOSE_FILE"
(cd "$COMPOSE_DIR" && docker compose -f "$COMPOSE_BASE" config --quiet)

if [[ "$START_STACK" == "1" ]]; then
  log "Uruchamianie istniejącego stacka."
  (cd "$COMPOSE_DIR" && docker compose -f "$COMPOSE_BASE" up -d --build && docker compose -f "$COMPOSE_BASE" ps)
else
  log "START_STACK=0 — pomijam uruchomienie."
fi

docker network inspect "$DOCKER_NETWORK" --format 'Network={{.Name}} Driver={{.Driver}} Internal={{.Internal}}'
log "Gotowe."
log "Root CA certificate: $CA_CERT"
log "Server certificate: $SERVER_CERT"
log "Server private key: $SERVER_KEY"
log "Root CA private key pozostaje wyłącznie na hoście. Nie montuj go do kontenerów i nie commituj do Git."
