#Requires -Version 5.1
<#
.SYNOPSIS
  charli3vintage77 Transaction Panel — Windows Installer

.DESCRIPTION
  This script copies all project files to the chosen directory,
  creates a complete .env configuration, installs Python dependencies,
  and starts Docker containers (PostgreSQL + Redis or full stack).

  Run this script from the project root folder (where app.py lives).
#>

$ErrorActionPreference = 'Stop'
$SRC = Split-Path -Parent $MyInvocation.MyCommand.Path

# ─── Banner ───────────────────────────────────────────────────────────────────
Clear-Host
Write-Host ""
Write-Host "   ██████╗██╗  ██╗ █████╗ ██████╗ ██╗     ██╗██████╗  " -ForegroundColor Magenta
Write-Host "  ██╔════╝██║  ██║██╔══██╗██╔══██╗██║     ██║╚════██╗ " -ForegroundColor Magenta
Write-Host "  ██║     ███████║███████║██████╔╝██║     ██║ █████╔╝  " -ForegroundColor Magenta
Write-Host "  ██║     ██╔══██║██╔══██║██╔══██╗██║     ██║ ╚═══██╗ " -ForegroundColor Magenta
Write-Host "  ╚██████╗██║  ██║██║  ██║██║  ██║███████╗██║██████╔╝  " -ForegroundColor Magenta
Write-Host "   ╚═════╝╚═╝  ╚═╝╚═╝  ╚═╝╚═╝  ╚═╝╚══════╝╚═╝╚═════╝ " -ForegroundColor Magenta
Write-Host ""
Write-Host "   vintage77  ·  Transaction Panel  ·  Windows Setup" -ForegroundColor Cyan
Write-Host "   ──────────────────────────────────────────────────────" -ForegroundColor DarkGray
Write-Host ""

# ─── Helpers ──────────────────────────────────────────────────────────────────
function Ask {
    param([string]$Prompt, [string]$Default = '')
    $hint = if ($Default -ne '') { "  (Enter = $Default)" } else { '' }
    Write-Host "     $Prompt$hint" -ForegroundColor Gray -NoNewline
    Write-Host ""
    $val = Read-Host "    >"
    if ($val -eq '' -and $Default -ne '') { return $Default }
    while ($val -eq '') { $val = Read-Host "    > (required)" }
    return $val
}

function AskOptional {
    param([string]$Prompt, [string]$Default = '')
    $hint = if ($Default -ne '') { "  (Enter = $Default)" } else { '  (Enter to skip)' }
    Write-Host "     $Prompt$hint" -ForegroundColor Gray
    $val = Read-Host "    >"
    if ($val -eq '' ) { return $Default }
    return $val
}

function AskSecret {
    param([string]$Prompt)
    Write-Host "     $Prompt  (Enter to auto-generate)" -ForegroundColor Gray
    $secStr = Read-Host -AsSecureString "    >"
    $bstr = [System.Runtime.InteropServices.Marshal]::SecureStringToBSTR($secStr)
    return [System.Runtime.InteropServices.Marshal]::PtrToStringAuto($bstr)
}

function AskChoice {
    param([string]$Prompt, [string[]]$Choices, [string]$Default = '1')
    Write-Host ""
    Write-Host "  $Prompt" -ForegroundColor White
    for ($i = 0; $i -lt $Choices.Count; $i++) {
        Write-Host "    [$($i+1)] $($Choices[$i])" -ForegroundColor Gray
    }
    $val = Read-Host "    > (default: $Default)"
    if ($val -eq '') { $val = $Default }
    $idx = [int]$val - 1
    if ($idx -lt 0 -or $idx -ge $Choices.Count) { $idx = [int]$Default - 1 }
    return $idx
}

function GenRandom {
    param([int]$Len = 40)
    $chars = 'ABCDEFGHJKMNPQRSTUVWXYZabcdefghjkmnpqrstuvwxyz23456789!@#%^&*'
    return -join (1..$Len | ForEach-Object { $chars[(Get-Random -Max $chars.Length)] })
}

function Header {
    param([string]$N, [string]$Total, [string]$Title)
    Write-Host ""
    Write-Host "  ┌─ Step $N/$Total : $Title" -ForegroundColor Cyan
    Write-Host "  └────────────────────────────────────────────────────" -ForegroundColor DarkGray
}

function Ok   { param([string]$M) Write-Host "    ✔  $M" -ForegroundColor Green }
function Warn { param([string]$M) Write-Host "    ⚠  $M" -ForegroundColor Yellow }
function Fail { param([string]$M) Write-Host "    ✖  $M" -ForegroundColor Red }
function Info { param([string]$M) Write-Host "    →  $M" -ForegroundColor DarkGray }
function Blank{ Write-Host "" }

# ─── Check source ─────────────────────────────────────────────────────────────
if (-not (Test-Path (Join-Path $SRC 'app.py'))) {
    Fail "app.py not found next to this script."
    Fail "Run setup.ps1 from the project root folder."
    Read-Host "`n  Press Enter to exit"; exit 1
}

# ─────────────────────────────────────────────────────────────────────────────
# STEP 1 — Deployment mode
# ─────────────────────────────────────────────────────────────────────────────
Header '1' '5' 'Deployment mode'
$modeNames = @(
    'Full Docker  — web + PostgreSQL + Redis all in Docker  (recommended for production)',
    'Hybrid       — PostgreSQL + Redis in Docker, run Python app locally',
    'Manual       — No Docker, configure database and Redis yourself'
)
$modeIdx = AskChoice 'Choose how to run the panel:' $modeNames '1'
$MODE = @('docker', 'hybrid', 'manual')[$modeIdx]
Ok "Mode: $($modeNames[$modeIdx].Split('—')[0].Trim())"

# ─────────────────────────────────────────────────────────────────────────────
# STEP 2 — Install directory
# ─────────────────────────────────────────────────────────────────────────────
Header '2' '5' 'Install directory'
Blank
Info "Source folder: $SRC"
Info "The installer will copy all project files to the target folder."
Blank
$defaultDest = 'C:\panel\charli3vintage77'
$DEST = AskOptional 'Target install folder' $defaultDest
if ($DEST -eq '') { $DEST = $defaultDest }

if ($DEST -eq $SRC) {
    Ok "Installing in-place (no copy needed)"
    $INSTALL = $SRC
} else {
    if (-not (Test-Path $DEST)) {
        New-Item -ItemType Directory -Path $DEST -Force | Out-Null
        Ok "Created: $DEST"
    }
    Blank
    Info "Copying project files..."

    # Use robocopy for reliable recursive copy (built into Windows)
    $excludeDirs  = @('.git', '__pycache__', '.pytest_cache', '.mypy_cache')
    $excludeFiles = @('*.pyc', '*.pyo', '.env')
    $robocopyArgs = @($SRC, $DEST, '/E', '/NP', '/NFL', '/NDL', '/NJH', '/NJS')
    foreach ($d in $excludeDirs)  { $robocopyArgs += "/XD"; $robocopyArgs += $d }
    foreach ($f in $excludeFiles) { $robocopyArgs += "/XF"; $robocopyArgs += $f }

    $rc = Start-Process robocopy -ArgumentList $robocopyArgs -Wait -PassThru -NoNewWindow
    # robocopy exit codes 0-7 are success
    if ($rc.ExitCode -gt 7) {
        Fail "File copy failed (robocopy exit code $($rc.ExitCode))"
        Read-Host "Press Enter to exit"; exit 1
    }

    # Ensure sessions/ dir exists but don't copy session files
    New-Item -ItemType Directory -Path (Join-Path $DEST 'sessions') -Force | Out-Null

    Ok "Files copied to: $DEST"
    $INSTALL = $DEST
}

# ─────────────────────────────────────────────────────────────────────────────
# STEP 3 — Configuration
# ─────────────────────────────────────────────────────────────────────────────
Header '3' '5' 'Configuration'

# ── 5SIM ──────────────────────────────────────────────────────────────────────
Blank
Write-Host "  ◈ 5SIM API key  (https://5sim.net → Account → API)" -ForegroundColor White
$API_KEY = Ask '5SIM API Key'

# ── Telegram ──────────────────────────────────────────────────────────────────
Blank
Write-Host "  ◈ Telegram API  (https://my.telegram.org/apps)" -ForegroundColor White
$TG_ID   = Ask 'Telegram API ID'
$TG_HASH = Ask 'Telegram API Hash'

# ── Panel password ────────────────────────────────────────────────────────────
Blank
Write-Host "  ◈ Panel login password" -ForegroundColor White
$PANEL_PWD = AskSecret 'Panel password'
if ($PANEL_PWD -eq '') {
    $PANEL_PWD = GenRandom 24
    Blank
    Write-Host "    Generated password: " -NoNewline -ForegroundColor Gray
    Write-Host $PANEL_PWD -ForegroundColor Yellow
    Warn "Save this password — it will not be shown again!"
}

# ── Auto-generated secrets ────────────────────────────────────────────────────
Blank
Write-Host "  ◈ Security keys  (auto-generated)" -ForegroundColor White
$FLASK_SECRET = GenRandom 48
$SELL_SECRET  = GenRandom 48
Ok "Flask secret key  : ${FLASK_SECRET.Substring(0,12)}..."
Ok "Sell secret key   : ${SELL_SECRET.Substring(0,12)}..."

# ── PostgreSQL ────────────────────────────────────────────────────────────────
Blank
if ($MODE -eq 'manual') {
    Write-Host "  ◈ PostgreSQL connection" -ForegroundColor White
    $PG_HOST = Ask 'PostgreSQL host' 'localhost'
    $PG_PORT = Ask 'PostgreSQL port' '5432'
    $PG_DB   = Ask 'Database name'   'charli3'
    $PG_USER = Ask 'Database user'   'charli3'
    $PG_PWD  = Ask 'Database password'
} else {
    Write-Host "  ◈ PostgreSQL  (Docker defaults)" -ForegroundColor White
    $PG_DB   = AskOptional 'Database name'     'appdb'
    $PG_USER = AskOptional 'Database user'     'appuser'
    $PG_PWD  = AskOptional 'Database password' (GenRandom 20)
    $PG_HOST = 'db'
    $PG_PORT = '5432'
    Ok "PostgreSQL: db:5432  database=$PG_DB  user=$PG_USER"
}

# ── Redis ─────────────────────────────────────────────────────────────────────
Blank
if ($MODE -eq 'manual') {
    Write-Host "  ◈ Redis connection" -ForegroundColor White
    $REDIS_HOST = Ask 'Redis host' 'localhost'
    $REDIS_PORT = Ask 'Redis port' '6379'
} else {
    $REDIS_HOST = 'redis'
    $REDIS_PORT = '6379'
    Ok "Redis: redis:6379"
}

# ── Flask env ─────────────────────────────────────────────────────────────────
$FLASK_ENV = if ($MODE -eq 'manual') { 'development' } else { 'production' }
$FLASK_DBG = '0'

# ── Write .env ────────────────────────────────────────────────────────────────
$ENV_PATH = Join-Path $INSTALL '.env'
@"
# Generated by setup.ps1  $(Get-Date -Format 'yyyy-MM-dd HH:mm')
# Do NOT share this file — it contains secrets.

# ── 5SIM ─────────────────────────────────────────────────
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
"@ | Out-File -FilePath $ENV_PATH -Encoding utf8 -NoNewline

Ok ".env written to: $ENV_PATH"

# ─────────────────────────────────────────────────────────────────────────────
# STEP 4 — Python dependencies  (skipped for full Docker)
# ─────────────────────────────────────────────────────────────────────────────
Header '4' '5' 'Python dependencies'

if ($MODE -eq 'docker') {
    Info "Skipped — dependencies are installed inside the Docker image."
} else {
    $PYTHON = $null
    foreach ($cmd in @('python', 'python3', 'py')) {
        try {
            $ver = & $cmd --version 2>&1
            if ($LASTEXITCODE -eq 0) { $PYTHON = $cmd; Ok "Python: $ver"; break }
        } catch {}
    }
    if (-not $PYTHON) {
        Fail "Python not found. Install Python 3.10+ from https://python.org"
        Warn "After installing Python, run:  $PYTHON -m pip install -r requirements.txt"
    } else {
        $reqFile = Join-Path $INSTALL 'requirements.txt'
        if (Test-Path $reqFile) {
            Info "Installing packages..."
            try {
                & $PYTHON -m pip install --upgrade pip --quiet 2>&1 | Out-Null
                & $PYTHON -m pip install --no-cache-dir -r $reqFile
                if ($LASTEXITCODE -ne 0) { throw "pip exit code $LASTEXITCODE" }
                Ok "All packages installed"
            } catch {
                Warn "pip issue: $_"
                Warn "Try manually:  $PYTHON -m pip install -r `"$reqFile`""
            }
        } else {
            Warn "requirements.txt not found"
        }
    }
}

# ─────────────────────────────────────────────────────────────────────────────
# STEP 5 — Docker / Start
# ─────────────────────────────────────────────────────────────────────────────
Header '5' '5' 'Start services'

if ($MODE -eq 'manual') {
    Warn "Manual mode — start PostgreSQL and Redis yourself."
    Info "Then run:  python app.py"
} else {
    # Check Docker
    $dockerOk = $false
    try {
        $dv = docker --version 2>&1
        if ($LASTEXITCODE -eq 0) { Ok "Docker: $dv"; $dockerOk = $true }
    } catch {}

    if (-not $dockerOk) {
        Fail "Docker not found. Install Docker Desktop from https://docker.com"
        Warn "After installing Docker, run the following from: $INSTALL"
        if ($MODE -eq 'docker') {
            Info "  docker compose up -d"
        } else {
            Info "  docker compose up -d redis db"
            Info "  python app.py"
        }
    } else {
        Push-Location $INSTALL
        try {
            if ($MODE -eq 'docker') {
                Info "Building and starting all containers (web + redis + db)..."
                Info "This may take a few minutes on first run (downloads images + builds)."
                Blank
                docker compose up -d --build
                if ($LASTEXITCODE -eq 0) {
                    Ok "All containers started!"
                    Ok "web (Flask), redis, db (PostgreSQL) are running"
                } else { throw "docker compose exit $LASTEXITCODE" }
            } else {
                Info "Starting redis and db containers..."
                docker compose up -d redis db
                if ($LASTEXITCODE -eq 0) {
                    Ok "redis and db containers started"
                    Blank
                    Info "Start the panel with:"
                    Write-Host "    cd `"$INSTALL`"" -ForegroundColor White
                    Write-Host "    python app.py" -ForegroundColor White
                } else { throw "docker compose exit $LASTEXITCODE" }
            }
        } catch {
            Warn "Docker issue: $_"
        } finally {
            Pop-Location
        }
    }
}

# ─────────────────────────────────────────────────────────────────────────────
# Summary
# ─────────────────────────────────────────────────────────────────────────────
Blank
Write-Host "  ══════════════════════════════════════════════════════" -ForegroundColor DarkGray
Write-Host "   ✅  Installation complete!" -ForegroundColor Green
Write-Host "  ══════════════════════════════════════════════════════" -ForegroundColor DarkGray
Blank

if ($MODE -eq 'docker') {
    Write-Host "  Panel is running at:" -ForegroundColor Cyan
    Write-Host "    http://localhost:5000" -ForegroundColor White
    Blank
    Write-Host "  Manage containers:" -ForegroundColor Cyan
    Write-Host "    docker compose -f `"$(Join-Path $INSTALL 'docker-compose.yml')`" ps" -ForegroundColor White
    Write-Host "    docker compose -f `"$(Join-Path $INSTALL 'docker-compose.yml')`" logs -f web" -ForegroundColor White
    Write-Host "    docker compose -f `"$(Join-Path $INSTALL 'docker-compose.yml')`" down" -ForegroundColor White
} elseif ($MODE -eq 'hybrid') {
    Write-Host "  Start the panel:" -ForegroundColor Cyan
    Write-Host "    cd `"$INSTALL`"" -ForegroundColor White
    Write-Host "    python app.py" -ForegroundColor White
    Blank
    Write-Host "  Panel URL: http://localhost:5000" -ForegroundColor Cyan
} else {
    Write-Host "  Start the panel:" -ForegroundColor Cyan
    Write-Host "    cd `"$INSTALL`"" -ForegroundColor White
    Write-Host "    python app.py" -ForegroundColor White
    Blank
    Write-Host "  Panel URL: http://localhost:5000" -ForegroundColor Cyan
}

Blank
Write-Host "  ─── Login ───────────────────────────────────────────" -ForegroundColor DarkGray
Write-Host "   Password: " -NoNewline -ForegroundColor Gray
Write-Host $PANEL_PWD -ForegroundColor Yellow
Blank
Write-Host "  ─── Files ───────────────────────────────────────────" -ForegroundColor DarkGray
Write-Host "   Install dir : $INSTALL" -ForegroundColor Gray
Write-Host "   Config (.env): $ENV_PATH" -ForegroundColor Gray
Write-Host "   Sessions dir : $(Join-Path $INSTALL 'sessions')" -ForegroundColor Gray
Blank

Read-Host "  Press Enter to close"
