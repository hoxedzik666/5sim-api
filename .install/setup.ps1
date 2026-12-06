#Requires -Version 5.1
<#
.SYNOPSIS
    charli3vintage77 Transaction Panel — Windows Installer

.DESCRIPTION
    Self-contained installer. Run this script from inside the .install folder.
    All project files are bundled in the "project" subfolder next to this script.

    The installer will:
      1. Ask where to install the panel
      2. Copy all project files to that location
      3. Collect your API keys and passwords
      4. Generate a complete .env configuration file
      5. Install Python dependencies (unless using Full Docker)
      6. Start Docker containers (PostgreSQL + Redis, or full stack)

.USAGE
    Right-click setup.ps1 → "Run with PowerShell"
    OR: powershell -ExecutionPolicy Bypass -File setup.ps1
#>

$ErrorActionPreference = 'Stop'

# Where are the bundled project files?
$INSTALLER_DIR = Split-Path -Parent $MyInvocation.MyCommand.Path
$PROJECT_SRC   = Join-Path $INSTALLER_DIR 'project'

# ─── Validate bundle ──────────────────────────────────────────────────────────
if (-not (Test-Path (Join-Path $PROJECT_SRC 'app.py'))) {
    Write-Host "`n  [ERROR] Project files not found in: $PROJECT_SRC" -ForegroundColor Red
    Write-Host "  Make sure the 'project' folder is next to this script." -ForegroundColor Red
    Read-Host "`n  Press Enter to exit"
    exit 1
}

# ─── Banner ───────────────────────────────────────────────────────────────────
Clear-Host
Write-Host ""
Write-Host "   @@@@@@  @  @  @@@@@  @@@@@  @      @  @@@@@ " -ForegroundColor Magenta
Write-Host "  @@       @  @  @   @  @   @  @      @     @@ " -ForegroundColor Magenta
Write-Host "  @@       @@@@@  @@@@@  @@@@@  @      @    @@  " -ForegroundColor Magenta
Write-Host "  @@       @  @   @  @   @  @   @      @   @@   " -ForegroundColor Magenta
Write-Host "   @@@@@@  @  @   @   @  @   @  @@@@@  @  @@@@@ " -ForegroundColor Magenta
Write-Host ""
Write-Host "   charli3vintage77  ·  Transaction Panel" -ForegroundColor Cyan
Write-Host "   Windows Installer  v1.0" -ForegroundColor Cyan
Write-Host "   ────────────────────────────────────────────────" -ForegroundColor DarkGray
Write-Host ""
Write-Host "   Bundled project files: $PROJECT_SRC" -ForegroundColor DarkGray
Write-Host ""

# ─── Helpers ──────────────────────────────────────────────────────────────────
function Prompt-Required {
    param([string]$Label)
    Write-Host ""
    Write-Host "  $Label" -ForegroundColor White
    $val = ''
    while ($val -eq '') {
        $val = (Read-Host '  >').Trim()
        if ($val -eq '') { Write-Host "  This field is required." -ForegroundColor Yellow }
    }
    return $val
}

function Prompt-Optional {
    param([string]$Label, [string]$Default = '')
    Write-Host ""
    Write-Host "  $Label" -ForegroundColor White
    if ($Default -ne '') { Write-Host "  Press Enter to use: $Default" -ForegroundColor DarkGray }
    else                 { Write-Host "  Press Enter to skip." -ForegroundColor DarkGray }
    $val = (Read-Host '  >').Trim()
    if ($val -eq '') { return $Default }
    return $val
}

function Prompt-Secret {
    param([string]$Label)
    Write-Host ""
    Write-Host "  $Label" -ForegroundColor White
    Write-Host "  Press Enter to auto-generate a secure value." -ForegroundColor DarkGray
    $secStr = Read-Host -AsSecureString '  >'
    $bstr   = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secStr)
    $val    = [System.Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
    return $val
}

function Prompt-Choice {
    param([string]$Label, [string[]]$Options, [int]$Default = 1)
    Write-Host ""
    Write-Host "  $Label" -ForegroundColor White
    Write-Host ""
    for ($i = 0; $i -lt $Options.Count; $i++) {
        Write-Host "    [$($i+1)]  $($Options[$i])" -ForegroundColor Gray
    }
    Write-Host ""
    $raw = (Read-Host "  Enter number (default $Default)").Trim()
    if ($raw -eq '') { return $Default - 1 }
    $n = [int]$raw - 1
    if ($n -lt 0 -or $n -ge $Options.Count) { return $Default - 1 }
    return $n
}

function Gen-Secret { param([int]$Len = 40)
    $chars = 'ABCDEFGHJKMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789!@#%^&*'
    return -join (1..$Len | ForEach-Object { $chars[(Get-Random -Max $chars.Length)] })
}

function Step  { param([int]$N,[int]$T,[string]$Title)
    Write-Host ""
    Write-Host "  ┌── STEP $N / $T  :  $Title" -ForegroundColor Cyan
    Write-Host "  └─────────────────────────────────────────────────" -ForegroundColor DarkGray
}
function OK    { Write-Host "    [OK]  $args" -ForegroundColor Green }
function WARN  { Write-Host "    [!!]  $args" -ForegroundColor Yellow }
function INFO  { Write-Host "    [..]  $args" -ForegroundColor DarkGray }
function ERR   { Write-Host "    [XX]  $args" -ForegroundColor Red }


# =============================================================================
# STEP 1 — Choose deployment mode
# =============================================================================
Step 1 5 "Deployment Mode"
$modeOptions = @(
    "Full Docker     —  everything runs in Docker  (web + PostgreSQL + Redis)  [recommended]",
    "Hybrid          —  PostgreSQL + Redis in Docker,  Flask app runs locally via Python",
    "Manual          —  No Docker.  Configure your own PostgreSQL and Redis."
)
$modeIdx = Prompt-Choice "How do you want to run the panel?" $modeOptions 1
$MODE = @('docker','hybrid','manual')[$modeIdx]
OK "Selected: $($modeOptions[$modeIdx].Split('—')[0].Trim())"


# =============================================================================
# STEP 2 — Install directory
# =============================================================================
Step 2 5 "Install Directory"

Write-Host ""
Write-Host "  Where should the panel be installed?" -ForegroundColor White
Write-Host "  All project files will be copied to this folder." -ForegroundColor DarkGray
$DEST = Prompt-Optional "Install path" "C:\panel\charli3vintage77"

# Copy files
if ($DEST -eq $PROJECT_SRC -or $DEST -eq $INSTALLER_DIR) {
    ERR "Cannot install into the installer directory itself."
    Read-Host "Press Enter to exit"; exit 1
}

# Create destination
if (-not (Test-Path $DEST)) {
    New-Item -ItemType Directory -Path $DEST -Force | Out-Null
    OK "Created directory: $DEST"
}

Write-Host ""
INFO "Copying project files from: $PROJECT_SRC"
INFO "                        to: $DEST"
Write-Host ""

# robocopy — built-in Windows tool, handles large trees reliably
# exit codes 0-7 are success (0=no change, 1=copied, 3=extras, etc.)
$rcArgs = @(
    $PROJECT_SRC, $DEST, '/E',        # /E = copy subdirs including empty
    '/NP',                             # no progress percentage
    '/NFL', '/NDL', '/NJH', '/NJS',   # suppress noise
    '/XF', '.env', '*.pyc', '*.pyo',  # exclude per-file
    '/XD', '__pycache__', '.pytest_cache', '.mypy_cache'
)
$rc = Start-Process -FilePath robocopy -ArgumentList $rcArgs -Wait -PassThru -NoNewWindow
if ($rc.ExitCode -gt 7) {
    ERR "File copy failed (robocopy code $($rc.ExitCode)). Check permissions."
    Read-Host "Press Enter to exit"; exit 1
}

# Ensure sessions/ directory exists (robocopy copies the empty dir, but make sure)
New-Item -ItemType Directory -Path (Join-Path $DEST 'sessions') -Force | Out-Null

OK "All project files copied to: $DEST"
$INSTALL = $DEST


# =============================================================================
# STEP 3 — Configuration
# =============================================================================
Step 3 5 "Configuration"

# ── 5SIM ──────────────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "  ─── 5SIM API ────────────────────────────────────────" -ForegroundColor DarkGray
Write-Host "  Get your API key at: https://5sim.net  →  Account  →  API" -ForegroundColor DarkGray
$API_KEY = Prompt-Required "5SIM API Key"

# ── Telegram ──────────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "  ─── Telegram API ────────────────────────────────────" -ForegroundColor DarkGray
Write-Host "  Create an app at: https://my.telegram.org/apps" -ForegroundColor DarkGray
$TG_ID   = Prompt-Required "Telegram API ID"
$TG_HASH = Prompt-Required "Telegram API Hash"

# ── Panel password ────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "  ─── Panel Login Password ────────────────────────────" -ForegroundColor DarkGray
Write-Host "  This is the password you will use to log into the web panel." -ForegroundColor DarkGray
$PANEL_PWD = Prompt-Secret "Panel password"
if ($PANEL_PWD -eq '') {
    $PANEL_PWD = Gen-Secret 24
    Write-Host ""
    Write-Host "  Auto-generated password:" -ForegroundColor DarkGray
    Write-Host "  >>> $PANEL_PWD <<<" -ForegroundColor Yellow
    WARN "Write this down! It will not be shown again."
}

# ── Auto-generated security keys ──────────────────────────────────────────────
Write-Host ""
Write-Host "  ─── Security Keys (auto-generated) ─────────────────" -ForegroundColor DarkGray
$FLASK_SECRET = Gen-Secret 48
$SELL_SECRET  = Gen-Secret 48
OK "Flask secret key : $($FLASK_SECRET.Substring(0,16))..."
OK "Sell secret key  : $($SELL_SECRET.Substring(0,16))..."

# ── PostgreSQL ────────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "  ─── PostgreSQL ──────────────────────────────────────" -ForegroundColor DarkGray
if ($MODE -eq 'manual') {
    Write-Host "  Enter your existing PostgreSQL connection details." -ForegroundColor DarkGray
    $PG_HOST = Prompt-Optional "Host"          "localhost"
    $PG_PORT = Prompt-Optional "Port"          "5432"
    $PG_DB   = Prompt-Optional "Database name" "charli3"
    $PG_USER = Prompt-Optional "Username"      "charli3"
    $PG_PWD  = Prompt-Required "Password"
} else {
    Write-Host "  Docker will create PostgreSQL automatically." -ForegroundColor DarkGray
    Write-Host "  Customize or press Enter for defaults." -ForegroundColor DarkGray
    $PG_DB   = Prompt-Optional "Database name" "appdb"
    $PG_USER = Prompt-Optional "Username"      "appuser"
    $PG_PWD  = Prompt-Optional "Password"      (Gen-Secret 20)
    $PG_HOST = 'db'
    $PG_PORT = '5432'
    OK "PostgreSQL: db:5432  db=$PG_DB  user=$PG_USER"
}

# ── Redis ─────────────────────────────────────────────────────────────────────
Write-Host ""
Write-Host "  ─── Redis ───────────────────────────────────────────" -ForegroundColor DarkGray
if ($MODE -eq 'manual') {
    Write-Host "  Enter your existing Redis connection details." -ForegroundColor DarkGray
    $REDIS_HOST = Prompt-Optional "Host" "localhost"
    $REDIS_PORT = Prompt-Optional "Port" "6379"
} else {
    $REDIS_HOST = 'redis'
    $REDIS_PORT = '6379'
    OK "Redis: redis:6379 (Docker managed)"
}

# ── Flask environment ─────────────────────────────────────────────────────────
$FLASK_ENV = if ($MODE -eq 'manual') { 'development' } else { 'production' }
$FLASK_DBG = '0'

# ── Write .env ────────────────────────────────────────────────────────────────
Write-Host ""
$ENV_PATH = Join-Path $INSTALL '.env'

@"
# ============================================================
#  charli3vintage77 — Panel Configuration
#  Generated: $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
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

# ── Flask ────────────────────────────────────────────────────
FLASK_ENV=$FLASK_ENV
FLASK_DEBUG=$FLASK_DBG

# ── PostgreSQL ───────────────────────────────────────────────
POSTGRES_DB=$PG_DB
POSTGRES_USER=$PG_USER
POSTGRES_PASSWORD=$PG_PWD
POSTGRES_HOST=$PG_HOST
POSTGRES_PORT=$PG_PORT

# ── Redis ────────────────────────────────────────────────────
REDIS_HOST=$REDIS_HOST
REDIS_PORT=$REDIS_PORT

# ── Telegram API ─────────────────────────────────────────────
TELETHON_API_ID=$TG_ID
TELETHON_API_HASH=$TG_HASH
"@ | Out-File -FilePath $ENV_PATH -Encoding utf8 -NoNewline

OK ".env file created at: $ENV_PATH"


# =============================================================================
# STEP 4 — Python dependencies
# =============================================================================
Step 4 5 "Python Dependencies"

if ($MODE -eq 'docker') {
    INFO "Skipped — dependencies are installed inside the Docker image during build."
} else {
    # Find Python
    $PYTHON = $null
    foreach ($cmd in @('python','python3','py')) {
        try {
            $v = & $cmd --version 2>&1
            if ($LASTEXITCODE -eq 0) { $PYTHON = $cmd; OK "Found Python: $v"; break }
        } catch {}
    }

    if (-not $PYTHON) {
        ERR "Python not found!"
        ERR "Install Python 3.10+ from https://python.org, then run:"
        Write-Host "    $PYTHON -m pip install -r `"$(Join-Path $INSTALL 'requirements.txt')`"" -ForegroundColor White
    } else {
        $reqFile = Join-Path $INSTALL 'requirements.txt'
        Write-Host ""
        INFO "Installing packages from requirements.txt..."
        Write-Host ""
        try {
            & $PYTHON -m pip install --upgrade pip --quiet 2>&1 | Out-Null
            & $PYTHON -m pip install --no-cache-dir -r $reqFile
            if ($LASTEXITCODE -ne 0) { throw "pip exit $LASTEXITCODE" }
            OK "All packages installed successfully."
        } catch {
            WARN "pip encountered an error: $_"
            WARN "Try running manually: $PYTHON -m pip install -r `"$reqFile`""
        }
    }
}


# =============================================================================
# STEP 5 — Start services via Docker
# =============================================================================
Step 5 5 "Start Services"

if ($MODE -eq 'manual') {
    WARN "Manual mode — you must start PostgreSQL and Redis yourself."
    Write-Host ""
    Write-Host "  Once your database and Redis are running, start the panel:" -ForegroundColor White
    Write-Host "    cd `"$INSTALL`"" -ForegroundColor Cyan
    Write-Host "    python app.py" -ForegroundColor Cyan

} else {
    # Check Docker availability
    $dockerAvail = $false
    try {
        $dv = docker --version 2>&1
        if ($LASTEXITCODE -eq 0) { OK "Docker found: $dv"; $dockerAvail = $true }
    } catch {}

    if (-not $dockerAvail) {
        ERR "Docker not found. Install Docker Desktop from: https://docker.com/products/docker-desktop"
        Write-Host ""
        Write-Host "  After installing Docker, run from your install folder:" -ForegroundColor White
        if ($MODE -eq 'docker') {
            Write-Host "    cd `"$INSTALL`"" -ForegroundColor Cyan
            Write-Host "    docker compose up -d --build" -ForegroundColor Cyan
        } else {
            Write-Host "    cd `"$INSTALL`"" -ForegroundColor Cyan
            Write-Host "    docker compose up -d redis db" -ForegroundColor Cyan
            Write-Host "    python app.py" -ForegroundColor Cyan
        }
    } else {
        Push-Location $INSTALL
        try {
            if ($MODE -eq 'docker') {
                Write-Host ""
                INFO "Building Docker image and starting all containers..."
                INFO "(web + redis + db)  —  first run may take a few minutes."
                Write-Host ""
                docker compose up -d --build
                if ($LASTEXITCODE -eq 0) {
                    OK "All containers are running!"
                    OK "  ·  web    — Flask app (port 5000)"
                    OK "  ·  db     — PostgreSQL (port 5432)"
                    OK "  ·  redis  — Redis (port 6379)"
                } else { throw "docker compose exited with code $LASTEXITCODE" }

            } else {
                Write-Host ""
                INFO "Starting PostgreSQL and Redis containers..."
                docker compose up -d redis db
                if ($LASTEXITCODE -eq 0) {
                    OK "  ·  db     — PostgreSQL started"
                    OK "  ·  redis  — Redis started"
                } else { throw "docker compose exited with code $LASTEXITCODE" }
            }
        } catch {
            WARN "Docker error: $_"
            WARN "Try manually from your install folder:"
            if ($MODE -eq 'docker') {
                Write-Host "    docker compose up -d --build" -ForegroundColor Cyan
            } else {
                Write-Host "    docker compose up -d redis db" -ForegroundColor Cyan
            }
        } finally {
            Pop-Location
        }
    }
}


# =============================================================================
# DONE — Summary
# =============================================================================
Write-Host ""
Write-Host ""
Write-Host "  ╔══════════════════════════════════════════════════╗" -ForegroundColor Green
Write-Host "  ║         Installation Complete!                   ║" -ForegroundColor Green
Write-Host "  ╚══════════════════════════════════════════════════╝" -ForegroundColor Green
Write-Host ""

if ($MODE -eq 'docker') {
    Write-Host "  The panel is already running in Docker." -ForegroundColor White
    Write-Host ""
    Write-Host "  Access it at:  " -NoNewline; Write-Host "http://localhost:5000" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "  Docker commands:" -ForegroundColor DarkGray
    Write-Host "    cd `"$INSTALL`"" -ForegroundColor Gray
    Write-Host "    docker compose ps           # check status" -ForegroundColor Gray
    Write-Host "    docker compose logs -f web  # view logs" -ForegroundColor Gray
    Write-Host "    docker compose down         # stop all" -ForegroundColor Gray
    Write-Host "    docker compose restart web  # restart app" -ForegroundColor Gray
} else {
    Write-Host "  To start the panel:" -ForegroundColor White
    Write-Host ""
    Write-Host "    cd `"$INSTALL`"" -ForegroundColor Cyan
    Write-Host "    python app.py" -ForegroundColor Cyan
    Write-Host ""
    Write-Host "  Access it at:  " -NoNewline; Write-Host "http://localhost:5000" -ForegroundColor Cyan
}

Write-Host ""
Write-Host "  ──────────────────────────────────────────────────" -ForegroundColor DarkGray
Write-Host "  Panel password:  " -NoNewline -ForegroundColor White
Write-Host $PANEL_PWD -ForegroundColor Yellow
Write-Host "  ──────────────────────────────────────────────────" -ForegroundColor DarkGray
Write-Host ""
Write-Host "  Install folder : $INSTALL" -ForegroundColor DarkGray
Write-Host "  Config file    : $ENV_PATH" -ForegroundColor DarkGray
Write-Host "  Sessions folder: $(Join-Path $INSTALL 'sessions')" -ForegroundColor DarkGray
Write-Host ""

Read-Host "  Press Enter to close"
