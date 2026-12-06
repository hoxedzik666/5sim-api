#!/usr/bin/env bash
# charli3vintage77 Transaction Panel — Linux / macOS Installer
#
# Self-contained: all project files are in the "project/" subfolder
# next to this script.
#
# Usage:
#   chmod +x setup.sh && ./setup.sh
#   bash setup.sh
set -euo pipefail

INSTALLER_DIR="$(cd "$(dirname "$0")" && pwd)"
PROJECT_SRC="$INSTALLER_DIR/project"

# ─── Validate bundle ──────────────────────────────────────────────────────────
if [ ! -f "$PROJECT_SRC/app.py" ]; then
    printf '\033[31m  [ERROR] Project files not found in: %s\033[0m\n' "$PROJECT_SRC" >&2
    printf '\033[31m  Make sure the "project" folder is next to this script.\033[0m\n' >&2
    exit 1
fi

# ─── Banner ───────────────────────────────────────────────────────────────────
clear
printf '\033[35m'
cat <<'EOF'
   ██████╗██╗  ██╗ █████╗ ██████╗ ██╗     ██╗██████╗
  ██╔════╝██║  ██║██╔══██╗██╔══██╗██║     ██║╚════██╗
  ██║     ███████║███████║██████╔╝██║     ██║ █████╔╝
  ██║     ██╔══██║██╔══██║██╔══██╗██║     ██║ ╚═══██╗
  ╚██████╗██║  ██║██║  ██║██║  ██║███████╗██║██████╔╝
   ╚═════╝╚═╝  ╚═╝╚═╝  ╚═╝╚═╝  ╚═╝╚══════╝╚═╝╚═════╝
EOF
printf '\033[0m'
printf '\033[36m   charli3vintage77  ·  Transaction Panel  ·  Linux/macOS Installer\033[0m\n'
printf '\033[90m   ──────────────────────────────────────────────────────────────\033[0m\n'
printf '\n   Bundled project: \033[90m%s\033[0m\n\n' "$PROJECT_SRC"

# ─── Helpers ──────────────────────────────────────────────────────────────────
# IMPORTANT: all display (printf/echo) inside ask_* MUST go to >&2
# so that $(ask_...) only captures the actual return value, not the UI.

ask_required() {
    local prompt="$1"
    local val=""
    printf '\n  \033[1m%s\033[0m\n' "$prompt" >&2
    while [ -z "$val" ]; do
        printf '  > ' >&2
        IFS= read -r val
        [ -z "$val" ] && printf '  \033[33mThis field is required.\033[0m\n' >&2
    done
    printf '%s' "$val"
}

ask_optional() {
    local prompt="$1" default="${2:-}"
    printf '\n  \033[1m%s\033[0m\n' "$prompt" >&2
    if [ -n "$default" ]; then
        printf '  \033[90mPress Enter to use: %s\033[0m\n' "$default" >&2
    else
        printf '  \033[90mPress Enter to skip.\033[0m\n' >&2
    fi
    printf '  > ' >&2
    local val; IFS= read -r val
    [ -z "$val" ] && val="$default"
    printf '%s' "$val"
}

ask_secret() {
    local prompt="$1"
    printf '\n  \033[1m%s\033[0m\n' "$prompt" >&2
    printf '  \033[90mPress Enter to auto-generate a secure value.\033[0m\n' >&2
    printf '  > ' >&2
    local val; IFS= read -rs val; printf '\n' >&2
    printf '%s' "$val"
}

# ask_choice prints menu to >&2, reads choice, prints 0-indexed result to stdout
ask_choice() {
    local prompt="$1" default_num="$2"; shift 2
    local opts=("$@")
    printf '\n  \033[1m%s\033[0m\n\n' "$prompt" >&2
    local i
    for i in "${!opts[@]}"; do
        printf '    [\033[36m%d\033[0m]  %s\n' "$((i+1))" "${opts[$i]}" >&2
    done
    printf '\n  \033[90mEnter number (default %d):\033[0m\n  > ' "$default_num" >&2
    local val; IFS= read -r val
    [ -z "$val" ] && val="$default_num"
    # validate range; fall back to default
    if ! printf '%d' "$val" >/dev/null 2>&1 || [ "$val" -lt 1 ] || [ "$val" -gt "${#opts[@]}" ]; then
        val="$default_num"
    fi
    printf '%d' "$((val - 1))"
}

gen_random() {
    local len="${1:-40}"
    if command -v python3 &>/dev/null; then
        python3 -c "
import secrets, string
chars = string.ascii_letters + string.digits + '!@#%^&*'
print(''.join(secrets.choice(chars) for _ in range($len)), end='')
" 2>/dev/null && return
    fi
    if command -v openssl &>/dev/null; then
        openssl rand -base64 $((len * 2)) | tr -dc 'A-Za-z0-9!@#%^&*' | head -c "$len"
        return
    fi
    LC_ALL=C tr -dc 'A-Za-z0-9!@#%^&*' </dev/urandom | head -c "$len"
}

step() { printf '\n  \033[36m┌─ Step %s/%s : %s\033[0m\n  \033[90m└────────────────────────────────────────────────────\033[0m\n' "$1" "$2" "$3"; }
ok()   { printf '    \033[32m[OK]\033[0m  %s\n' "$*"; }
warn() { printf '    \033[33m[!!]\033[0m  %s\n' "$*"; }
err()  { printf '    \033[31m[XX]\033[0m  %s\n' "$*"; }
info() { printf '    \033[90m[..]\033[0m  %s\n' "$*"; }


# =============================================================================
# STEP 1 — Deployment mode
# =============================================================================
step 1 5 "Deployment Mode"
MODE_OPTS=(
    "Full Docker     —  everything runs in Docker  (web + PostgreSQL + Redis)  [recommended]"
    "Hybrid          —  PostgreSQL + Redis in Docker,  Flask app runs locally via Python"
    "Manual          —  No Docker.  Configure your own PostgreSQL and Redis."
)
MODE_IDX=$(ask_choice "How do you want to run the panel?" 1 "${MODE_OPTS[@]}")
MODES=('docker' 'hybrid' 'manual')
MODE="${MODES[$MODE_IDX]}"
ok "Selected: $(printf '%s' "${MODE_OPTS[$MODE_IDX]}" | cut -d'-' -f1 | xargs)"


# =============================================================================
# STEP 2 — Install directory
# =============================================================================
step 2 5 "Install Directory"

printf '\n  \033[90mAll project files will be copied to the install folder.\033[0m\n'
DEST=$(ask_optional "Install path" "/opt/charli3vintage77")
[ -z "$DEST" ] && DEST="/opt/charli3vintage77"

if [ "$DEST" = "$PROJECT_SRC" ] || [ "$DEST" = "$INSTALLER_DIR" ]; then
    err "Cannot install into the installer directory."
    exit 1
fi

mkdir -p "$DEST"

printf '\n'
info "Copying from : $PROJECT_SRC"
info "          to : $DEST"
printf '\n'

if command -v rsync &>/dev/null; then
    rsync -a \
        --exclude='.git' \
        --exclude='__pycache__' \
        --exclude='.pytest_cache' \
        --exclude='*.pyc' \
        --exclude='*.pyo' \
        --exclude='.env' \
        "$PROJECT_SRC/" "$DEST/"
else
    cp -r "$PROJECT_SRC/." "$DEST/"
    rm -rf "$DEST/.git" "$DEST/__pycache__" 2>/dev/null || true
    find "$DEST" -name '*.pyc' -delete 2>/dev/null || true
fi

mkdir -p "$DEST/sessions"
ok "Files copied to: $DEST"
INSTALL="$DEST"


# =============================================================================
# STEP 3 — Configuration
# =============================================================================
step 3 5 "Configuration"

# ── 5SIM ──────────────────────────────────────────────────────────────────────
printf '\n  \033[90m─── 5SIM API  (get key at: https://5sim.net → Account → API) ──\033[0m\n'
API_KEY=$(ask_required "5SIM API Key")

# ── Telegram ──────────────────────────────────────────────────────────────────
printf '\n  \033[90m─── Telegram API  (create app at: https://my.telegram.org/apps) ──\033[0m\n'
TG_ID=$(ask_required "Telegram API ID")
TG_HASH=$(ask_required "Telegram API Hash")

# ── Panel password ────────────────────────────────────────────────────────────
printf '\n  \033[90m─── Panel Login Password ─────────────────────────────────────────\033[0m\n'
PANEL_PWD=$(ask_secret "Panel password")
if [ -z "$PANEL_PWD" ]; then
    PANEL_PWD=$(gen_random 24)
    printf '\n    \033[90mAuto-generated password:\033[0m\n'
    printf '    >>> \033[33m%s\033[0m <<<\n' "$PANEL_PWD"
    warn "Write this down! It will not be shown again."
fi

# ── Auto-generated security keys ──────────────────────────────────────────────
printf '\n  \033[90m─── Security Keys (auto-generated) ──────────────────────────────\033[0m\n'
FLASK_SECRET=$(gen_random 48)
SELL_SECRET=$(gen_random 48)
ok "Flask secret key : ${FLASK_SECRET:0:16}..."
ok "Sell secret key  : ${SELL_SECRET:0:16}..."

# ── PostgreSQL ────────────────────────────────────────────────────────────────
printf '\n  \033[90m─── PostgreSQL ──────────────────────────────────────────────────\033[0m\n'
if [ "$MODE" = "manual" ]; then
    PG_HOST=$(ask_optional "PostgreSQL host" "localhost")
    PG_PORT=$(ask_optional "PostgreSQL port" "5432")
    PG_DB=$(ask_optional "Database name" "charli3")
    PG_USER=$(ask_optional "Database user" "charli3")
    PG_PWD=$(ask_required "Database password")
else
    printf '  \033[90m  Docker will create PostgreSQL automatically. Customize or press Enter.\033[0m\n'
    PG_DB=$(ask_optional "Database name" "appdb")
    PG_USER=$(ask_optional "Database user" "appuser")
    PG_PWD_DEFAULT=$(gen_random 20)
    PG_PWD=$(ask_optional "Database password" "$PG_PWD_DEFAULT")
    PG_HOST="db"
    PG_PORT="5432"
    ok "PostgreSQL: db:5432  db=$PG_DB  user=$PG_USER"
fi

# ── Redis ─────────────────────────────────────────────────────────────────────
printf '\n  \033[90m─── Redis ───────────────────────────────────────────────────────\033[0m\n'
if [ "$MODE" = "manual" ]; then
    REDIS_HOST=$(ask_optional "Redis host" "localhost")
    REDIS_PORT=$(ask_optional "Redis port" "6379")
else
    REDIS_HOST="redis"
    REDIS_PORT="6379"
    ok "Redis: redis:6379 (Docker managed)"
fi

# ── Flask environment ─────────────────────────────────────────────────────────
[ "$MODE" = "manual" ] && FLASK_ENV="development" || FLASK_ENV="production"
FLASK_DBG="0"

# ── Write .env ────────────────────────────────────────────────────────────────
ENV_PATH="$INSTALL/.env"
cat > "$ENV_PATH" <<ENVFILE
# ============================================================
#  charli3vintage77 — Panel Configuration
#  Generated: $(date '+%Y-%m-%d %H:%M:%S')
#
#  DO NOT share this file — it contains secrets.
# ============================================================

# ── 5SIM ─────────────────────────────────────────────────────
API_KEY=$API_KEY

# ── Panel Login ──────────────────────────────────────────────
PANEL_PASSWORD=$PANEL_PWD

# ── Security Keys ────────────────────────────────────────────
FLASK_SECRET_KEY=$FLASK_SECRET
SELL_SECRET_KEY=$SELL_SECRET

# ── Flask ─────────────────────────────────────────────────────
FLASK_ENV=$FLASK_ENV
FLASK_DEBUG=$FLASK_DBG

# ── PostgreSQL ────────────────────────────────────────────────
POSTGRES_DB=$PG_DB
POSTGRES_USER=$PG_USER
POSTGRES_PASSWORD=$PG_PWD
POSTGRES_HOST=$PG_HOST
POSTGRES_PORT=$PG_PORT

# ── Redis ─────────────────────────────────────────────────────
REDIS_HOST=$REDIS_HOST
REDIS_PORT=$REDIS_PORT

# ── Telegram API ──────────────────────────────────────────────
TELETHON_API_ID=$TG_ID
TELETHON_API_HASH=$TG_HASH
ENVFILE

chmod 600 "$ENV_PATH"
ok ".env written to: $ENV_PATH"


# =============================================================================
# STEP 4 — Python dependencies
# =============================================================================
step 4 5 "Python Dependencies"

if [ "$MODE" = "docker" ]; then
    info "Skipped — dependencies are installed inside the Docker image during build."
else
    PYTHON=""
    for cmd in python3 python; do
        if command -v "$cmd" &>/dev/null; then
            VER="$($cmd --version 2>&1)"
            ok "Found Python: $VER"
            PYTHON="$cmd"
            break
        fi
    done

    if [ -z "$PYTHON" ]; then
        err "Python not found!"
        err "Install Python 3.10+ (https://python.org), then run:"
        printf '    python3 -m pip install -r "%s/requirements.txt"\n' "$INSTALL"
        exit 1
    fi

    REQ="$INSTALL/requirements.txt"
    if [ -f "$REQ" ]; then
        printf '\n'
        info "Installing packages from requirements.txt..."
        printf '\n'
        $PYTHON -m pip install --upgrade pip --quiet
        $PYTHON -m pip install --no-cache-dir -r "$REQ"
        ok "All packages installed."
    else
        warn "requirements.txt not found at: $REQ"
    fi
fi


# =============================================================================
# STEP 5 — Start services
# =============================================================================
step 5 5 "Start Services"

if [ "$MODE" = "manual" ]; then
    warn "Manual mode — start PostgreSQL and Redis yourself, then run:"
    printf '\n'
    printf '    cd "%s"\n' "$INSTALL"
    printf '    python3 app.py\n'
else
    DOCKER_OK=false
    if command -v docker &>/dev/null; then
        DV=$(docker --version 2>&1)
        ok "Docker: $DV"
        DOCKER_OK=true
    fi

    if [ "$DOCKER_OK" = "false" ]; then
        err "Docker not found."
        err "Install from https://docs.docker.com/get-docker/, then run:"
        if [ "$MODE" = "docker" ]; then
            printf '    cd "%s" && docker compose up -d --build\n' "$INSTALL"
        else
            printf '    cd "%s" && docker compose up -d redis db\n' "$INSTALL"
            printf '    python3 app.py\n'
        fi
    else
        cd "$INSTALL"
        if [ "$MODE" = "docker" ]; then
            printf '\n'
            info "Building Docker image and starting all containers..."
            info "First run may take several minutes."
            printf '\n'
            if docker compose up -d --build; then
                ok "All containers started!"
                ok "  · web   — Flask app  (port 5000)"
                ok "  · db    — PostgreSQL (port 5432)"
                ok "  · redis — Redis      (port 6379)"
            else
                warn "docker compose failed. Try manually:"
                printf '    cd "%s" && docker compose up -d --build\n' "$INSTALL"
            fi
        else
            printf '\n'
            info "Starting PostgreSQL and Redis containers..."
            if docker compose up -d redis db; then
                ok "  · db    — PostgreSQL started"
                ok "  · redis — Redis started"
            else
                warn "docker compose failed. Try manually:"
                printf '    cd "%s" && docker compose up -d redis db\n' "$INSTALL"
            fi
        fi
    fi
fi


# =============================================================================
# Done — Summary
# =============================================================================
printf '\n'
printf '  \033[32m╔══════════════════════════════════════════════════╗\033[0m\n'
printf '  \033[32m║         Installation Complete!                   ║\033[0m\n'
printf '  \033[32m╚══════════════════════════════════════════════════╝\033[0m\n'
printf '\n'

if [ "$MODE" = "docker" ]; then
    printf '  The panel is already running in Docker.\n\n'
    printf '  \033[36mAccess it at:\033[0m  http://localhost:5000\n\n'
    printf '  \033[90mDocker commands:\033[0m\n'
    printf '    cd "%s"\n' "$INSTALL"
    printf '    docker compose ps             # check status\n'
    printf '    docker compose logs -f web    # view logs\n'
    printf '    docker compose down           # stop all\n'
    printf '    docker compose restart web    # restart app\n'
else
    printf '  \033[36mStart the panel:\033[0m\n\n'
    printf '    cd "%s"\n' "$INSTALL"
    printf '    python3 app.py\n\n'
    printf '  \033[36mAccess it at:\033[0m  http://localhost:5000\n'
fi

printf '\n'
printf '  \033[90m──────────────────────────────────────────────────\033[0m\n'
printf '  Panel password:  \033[33m%s\033[0m\n' "$PANEL_PWD"
printf '  \033[90m──────────────────────────────────────────────────\033[0m\n'
printf '\n'
printf '  Install folder  : %s\n' "$INSTALL"
printf '  Config file     : %s\n' "$ENV_PATH"
printf '  Sessions folder : %s/sessions\n' "$INSTALL"
printf '\n'
