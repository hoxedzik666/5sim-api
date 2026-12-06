#!/usr/bin/env bash
# charli3vintage77 Transaction Panel — Linux / macOS Installer
# Run from the project root folder (where app.py lives).
set -euo pipefail

SRC="$(cd "$(dirname "$0")" && pwd)"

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
printf '\033[36m  vintage77  ·  Transaction Panel  ·  Linux/macOS Setup\033[0m\n'
printf '\033[90m  ──────────────────────────────────────────────────────\033[0m\n\n'

# ─── Helpers ──────────────────────────────────────────────────────────────────
ask() {
    # ask "Prompt" "default"  →  prints prompt, reads input, returns value
    # All display goes to >&2 so $(ask ...) captures only the return value.
    local prompt="$1" default="${2:-__required__}"
    local hint
    if [ "$default" = "__required__" ]; then
        hint=""
    elif [ -z "$default" ]; then
        hint="  (Enter to skip)"
    else
        hint="  (Enter = $default)"
    fi
    printf '     \033[90m%s%s\033[0m\n    > ' "$prompt" "$hint" >&2
    local val; IFS= read -r val
    if [ -z "$val" ]; then
        if [ "$default" = "__required__" ]; then
            while [ -z "$val" ]; do
                printf '    > (required) ' >&2
                IFS= read -r val
            done
        else
            val="$default"
        fi
    fi
    printf '%s' "$val"
}

ask_secret() {
    local prompt="$1"
    printf '     \033[90m%s  (Enter to auto-generate)\033[0m\n    > ' "$prompt" >&2
    local val; IFS= read -rs val; printf '\n' >&2
    printf '%s' "$val"
}

ask_choice() {
    # ask_choice "Prompt" default_number "opt1" "opt2" "opt3"
    # All display goes to >&2 so $(ask_choice ...) captures only the index.
    local prompt="$1" default="$2"; shift 2
    local opts=("$@")
    printf '\n' >&2
    printf '  \033[1m%s\033[0m\n' "$prompt" >&2
    for i in "${!opts[@]}"; do
        printf '    [\033[36m%d\033[0m] %s\n' "$((i+1))" "${opts[$i]}" >&2
    done
    printf '    > (default: %s) ' "$default" >&2
    local val; IFS= read -r val
    [ -z "$val" ] && val="$default"
    if ! printf '%d' "$val" >/dev/null 2>&1 || [ "$val" -lt 1 ] || [ "$val" -gt "${#opts[@]}" ]; then
        val="$default"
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

header() {
    printf '\n  \033[36m┌─ Step %s/%s : %s\033[0m\n' "$1" "$2" "$3"
    printf '  \033[90m└────────────────────────────────────────────────────\033[0m\n'
}
ok()   { printf '    \033[32m✔\033[0m  %s\n' "$1"; }
warn() { printf '    \033[33m⚠\033[0m  %s\n' "$1"; }
fail() { printf '    \033[31m✖\033[0m  %s\n' "$1"; }
info() { printf '    \033[90m→\033[0m  %s\n' "$1"; }
blank(){ echo ""; }

# ─── Sanity check ─────────────────────────────────────────────────────────────
if [ ! -f "$SRC/app.py" ]; then
    fail "app.py not found next to this script."
    fail "Run setup.sh from the project root folder."
    exit 1
fi

# ─────────────────────────────────────────────────────────────────────────────
# STEP 1 — Deployment mode
# ─────────────────────────────────────────────────────────────────────────────
header 1 5 "Deployment mode"
OPTS=(
    "Full Docker  — web + PostgreSQL + Redis all in Docker  (recommended for production)"
    "Hybrid       — PostgreSQL + Redis in Docker, run Python app locally"
    "Manual       — No Docker, configure database and Redis yourself"
)
MODE_IDX=$(ask_choice "Choose how to run the panel:" 1 "${OPTS[@]}")
MODES=('docker' 'hybrid' 'manual')
MODE="${MODES[$MODE_IDX]}"
ok "Mode: $(echo "${OPTS[$MODE_IDX]}" | cut -d'—' -f1 | xargs)"

# ─────────────────────────────────────────────────────────────────────────────
# STEP 2 — Install directory
# ─────────────────────────────────────────────────────────────────────────────
header 2 5 "Install directory"
blank
info "Source folder: $SRC"
info "The installer will copy all project files to the target folder."
blank
DEFAULT_DEST="/opt/charli3vintage77"
DEST="$(ask 'Target install folder' "$DEFAULT_DEST")"
[ -z "$DEST" ] && DEST="$DEFAULT_DEST"

if [ "$DEST" = "$SRC" ]; then
    ok "Installing in-place (no copy needed)"
    INSTALL="$SRC"
else
    mkdir -p "$DEST"
    blank
    info "Copying project files..."

    if command -v rsync &>/dev/null; then
        rsync -a \
            --exclude='.git' \
            --exclude='__pycache__' \
            --exclude='.pytest_cache' \
            --exclude='*.pyc' \
            --exclude='*.pyo' \
            --exclude='.env' \
            --exclude='sessions/' \
            "$SRC/" "$DEST/"
    else
        # fallback: cp
        cp -r "$SRC/." "$DEST/"
        rm -rf "$DEST/.git" "$DEST/__pycache__" "$DEST/.env" 2>/dev/null || true
        find "$DEST" -name '*.pyc' -delete 2>/dev/null || true
    fi

    mkdir -p "$DEST/sessions"
    ok "Files copied to: $DEST"
    INSTALL="$DEST"
fi

# ─────────────────────────────────────────────────────────────────────────────
# STEP 3 — Configuration
# ─────────────────────────────────────────────────────────────────────────────
header 3 5 "Configuration"

# ── 5SIM ──────────────────────────────────────────────────────────────────────
blank
printf '  \033[1m◈ 5SIM API key  (https://5sim.net → Account → API)\033[0m\n'
API_KEY="$(ask '5SIM API Key')"

# ── Telegram ──────────────────────────────────────────────────────────────────
blank
printf '  \033[1m◈ Telegram API  (https://my.telegram.org/apps)\033[0m\n'
TG_ID="$(ask 'Telegram API ID')"
TG_HASH="$(ask 'Telegram API Hash')"

# ── Panel password ────────────────────────────────────────────────────────────
blank
printf '  \033[1m◈ Panel login password\033[0m\n'
PANEL_PWD="$(ask_secret 'Panel password')"
if [ -z "$PANEL_PWD" ]; then
    PANEL_PWD="$(gen_random 24)"
    blank
    printf '    Generated password: \033[33m%s\033[0m\n' "$PANEL_PWD"
    warn "Save this password — it will not be shown again!"
fi

# ── Auto-generated secrets ────────────────────────────────────────────────────
blank
printf '  \033[1m◈ Security keys  (auto-generated)\033[0m\n'
FLASK_SECRET="$(gen_random 48)"
SELL_SECRET="$(gen_random 48)"
ok "Flask secret key: ${FLASK_SECRET:0:12}..."
ok "Sell secret key:  ${SELL_SECRET:0:12}..."

# ── PostgreSQL ────────────────────────────────────────────────────────────────
blank
if [ "$MODE" = "manual" ]; then
    printf '  \033[1m◈ PostgreSQL connection\033[0m\n'
    PG_HOST="$(ask 'PostgreSQL host' 'localhost')"
    PG_PORT="$(ask 'PostgreSQL port' '5432')"
    PG_DB="$(ask 'Database name' 'charli3')"
    PG_USER="$(ask 'Database user' 'charli3')"
    PG_PWD="$(ask 'Database password')"
else
    printf '  \033[1m◈ PostgreSQL  (Docker defaults)\033[0m\n'
    PG_DB="$(ask 'Database name' 'appdb')"
    PG_USER="$(ask 'Database user' 'appuser')"
    PG_PWD_DEFAULT="$(gen_random 20)"
    PG_PWD="$(ask 'Database password' "$PG_PWD_DEFAULT")"
    PG_HOST="db"
    PG_PORT="5432"
    ok "PostgreSQL: db:5432  database=$PG_DB  user=$PG_USER"
fi

# ── Redis ─────────────────────────────────────────────────────────────────────
blank
if [ "$MODE" = "manual" ]; then
    printf '  \033[1m◈ Redis connection\033[0m\n'
    REDIS_HOST="$(ask 'Redis host' 'localhost')"
    REDIS_PORT="$(ask 'Redis port' '6379')"
else
    REDIS_HOST="redis"
    REDIS_PORT="6379"
    ok "Redis: redis:6379"
fi

# ── Flask env ─────────────────────────────────────────────────────────────────
[ "$MODE" = "manual" ] && FLASK_ENV="development" || FLASK_ENV="production"
FLASK_DBG="0"

# ── Write .env ────────────────────────────────────────────────────────────────
ENV_PATH="$INSTALL/.env"
cat > "$ENV_PATH" <<ENVFILE
# Generated by setup.sh  $(date '+%Y-%m-%d %H:%M')
# Do NOT share this file — it contains secrets.

# ── 5SIM ──────────────────────────────────────────────────
API_KEY=$API_KEY

# ── Panel access ──────────────────────────────────────────
PANEL_PASSWORD=$PANEL_PWD

# ── Security keys (auto-generated) ───────────────────────
FLASK_SECRET_KEY=$FLASK_SECRET
SELL_SECRET_KEY=$SELL_SECRET

# ── Flask ─────────────────────────────────────────────────
FLASK_ENV=$FLASK_ENV
FLASK_DEBUG=$FLASK_DBG

# ── PostgreSQL ────────────────────────────────────────────
POSTGRES_DB=$PG_DB
POSTGRES_USER=$PG_USER
POSTGRES_PASSWORD=$PG_PWD
POSTGRES_HOST=$PG_HOST
POSTGRES_PORT=$PG_PORT

# ── Redis ─────────────────────────────────────────────────
REDIS_HOST=$REDIS_HOST
REDIS_PORT=$REDIS_PORT

# ── Telegram API ──────────────────────────────────────────
TELETHON_API_ID=$TG_ID
TELETHON_API_HASH=$TG_HASH
ENVFILE

chmod 600 "$ENV_PATH"
ok ".env written to: $ENV_PATH"

# ─────────────────────────────────────────────────────────────────────────────
# STEP 4 — Python dependencies
# ─────────────────────────────────────────────────────────────────────────────
header 4 5 "Python dependencies"

if [ "$MODE" = "docker" ]; then
    info "Skipped — dependencies are installed inside the Docker image."
else
    PYTHON=""
    for cmd in python3 python; do
        if command -v "$cmd" &>/dev/null; then
            VER="$($cmd --version 2>&1)"
            ok "Python: $VER"
            PYTHON="$cmd"
            break
        fi
    done

    if [ -z "$PYTHON" ]; then
        fail "Python not found. Install Python 3.10+ and re-run."
        exit 1
    fi

    REQ="$INSTALL/requirements.txt"
    if [ -f "$REQ" ]; then
        info "Installing packages..."
        $PYTHON -m pip install --upgrade pip -q
        $PYTHON -m pip install --no-cache-dir -r "$REQ"
        ok "All packages installed"
    else
        warn "requirements.txt not found at: $REQ"
    fi
fi

# ─────────────────────────────────────────────────────────────────────────────
# STEP 5 — Start services
# ─────────────────────────────────────────────────────────────────────────────
header 5 5 "Start services"

if [ "$MODE" = "manual" ]; then
    warn "Manual mode — start PostgreSQL and Redis yourself, then:"
    info "cd \"$INSTALL\" && python app.py"
else
    DOCKER_OK=false
    if command -v docker &>/dev/null; then
        DV="$(docker --version 2>&1)"
        ok "Docker: $DV"
        DOCKER_OK=true
    fi

    if [ "$DOCKER_OK" = "false" ]; then
        fail "Docker not found. Install from https://docker.com and re-run step 5."
        if [ "$MODE" = "docker" ]; then
            info "  cd \"$INSTALL\" && docker compose up -d --build"
        else
            info "  cd \"$INSTALL\" && docker compose up -d redis db"
            info "  python app.py"
        fi
    else
        cd "$INSTALL"
        if [ "$MODE" = "docker" ]; then
            info "Building and starting all containers (web + redis + db)..."
            info "This may take a few minutes on first run."
            blank
            if docker compose up -d --build; then
                ok "All containers started!"
                ok "web (Flask), redis, db (PostgreSQL) are running"
            else
                warn "docker compose failed. Try manually: cd \"$INSTALL\" && docker compose up -d --build"
            fi
        else
            info "Starting redis and db containers..."
            if docker compose up -d redis db; then
                ok "redis and db containers started"
            else
                warn "docker compose failed. Try: cd \"$INSTALL\" && docker compose up -d redis db"
            fi
        fi
    fi
fi

# ─────────────────────────────────────────────────────────────────────────────
# Summary
# ─────────────────────────────────────────────────────────────────────────────
blank
printf '  \033[90m══════════════════════════════════════════════════════\033[0m\n'
printf '   \033[32m✅  Installation complete!\033[0m\n'
printf '  \033[90m══════════════════════════════════════════════════════\033[0m\n'
blank

if [ "$MODE" = "docker" ]; then
    printf '  \033[36mPanel is running at:\033[0m\n'
    printf '    http://localhost:5000\n'
    blank
    printf '  \033[36mManage containers:\033[0m\n'
    printf '    docker compose -f "%s/docker-compose.yml" ps\n' "$INSTALL"
    printf '    docker compose -f "%s/docker-compose.yml" logs -f web\n' "$INSTALL"
    printf '    docker compose -f "%s/docker-compose.yml" down\n' "$INSTALL"
elif [ "$MODE" = "hybrid" ]; then
    printf '  \033[36mStart the panel:\033[0m\n'
    printf '    cd "%s"\n' "$INSTALL"
    printf '    python3 app.py\n'
    blank
    printf '  Panel URL: \033[36mhttp://localhost:5000\033[0m\n'
else
    printf '  \033[36mStart the panel:\033[0m\n'
    printf '    cd "%s"\n' "$INSTALL"
    printf '    python3 app.py\n'
    blank
    printf '  Panel URL: \033[36mhttp://localhost:5000\033[0m\n'
fi

blank
printf '  \033[90m─── Login ────────────────────────────────────────────\033[0m\n'
printf '   Password:  \033[33m%s\033[0m\n' "$PANEL_PWD"
blank
printf '  \033[90m─── Files ────────────────────────────────────────────\033[0m\n'
printf '   Install dir : %s\n' "$INSTALL"
printf '   Config (.env): %s\n' "$ENV_PATH"
printf '   Sessions dir : %s/sessions\n' "$INSTALL"
blank
