#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
INSTALLER="$ROOT/infra/backup/install.sh"

cd "$HOME/Dokumenty/programming-projects/5sim-api"

cat > repair-backup-install.sh <<'SCRIPT'
#!/usr/bin/env bash
set -Eeuo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
INSTALLER="$ROOT/infra/backup/install.sh"

echo "=========================================="
echo "  5SIM-API BACKUP INSTALLATION"
echo "=========================================="

if [[ $EUID -ne 0 ]]; then
    echo "Uruchom skrypt przez sudo."
    exit 1
fi

if [[ ! -f "$INSTALLER" ]]; then
    echo "ERROR: Brak $INSTALLER"
    exit 1
fi

if [[ ! -x /usr/bin/restic ]]; then
    echo "ERROR: Restic nie jest zainstalowany."
    exit 1
fi

# Nie nadpisujemy istniejącej konfiguracji.
if [[ -e /etc/platform/backup.env ]]; then
    echo "STOP: /etc/platform/backup.env już istnieje."
    echo "Najpierw sprawdź istniejącą konfigurację."
    exit 1
fi

echo "[1/4] Instalacja mechanizmu backupu..."
bash "$INSTALLER"

echo "[2/4] Sprawdzenie katalogów..."
for path in \
    /usr/local/lib/platform-backup \
    /var/backups/platform \
    /etc/platform
do
    if [[ -d "$path" ]]; then
        echo "OK: $path"
    else
        echo "ERROR: Brak $path"
        exit 1
    fi
done

echo "[3/4] Sprawdzenie plików..."
for file in \
    /usr/local/lib/platform-backup/backup.sh \
    /usr/local/lib/platform-backup/restore-verify.sh \
    /usr/local/lib/platform-backup/on-failure.sh
do
    [[ -x "$file" ]] || {
        echo "ERROR: Brak lub brak uprawnień: $file"
        exit 1
    }
    echo "OK: $file"
done

echo "[4/4] Kontrola systemd..."
systemctl daemon-reload

systemctl list-unit-files 'platform-backup*' --no-pager

echo
echo "INSTALACJA PLIKÓW ZAKOŃCZONA."
echo
echo "Backup NIE został uruchomiony."
echo "Brak konfiguracji S3 i backup.env."
echo "Nie włączono timerów przez ten skrypt."
SCRIPT

chmod +x repair-backup-install.sh

sudo ./repair-backup-install.sh
