#!/usr/bin/env bash
# PROPOSED — not deployed; see .docs/operations/backup-and-restore.md.
# OnFailure= handler (platform-backup-alert@.service) for the backup units. Covers what the scripts'
# own status/metrics cannot: a unit killed by its timeout, a configuration error before the script
# could write status, a missing binary. Emits:
#   - journal (priority err, SyslogIdentifier platform-backup): "platform-backup: ALERT unit=<unit> failed ..."
#   - $TEXTFILE_DIR/backup_unit_failures.prom:
#       platform_backup_unit_failed_timestamp_seconds{unit="<unit>"} <epoch>
#     (one line per unit, newest failure time; the file keeps the other units' lines)
# Alertmanager/Telegram routing is configured in the monitoring stack (D9); this hook only emits.
set -Eeuo pipefail
umask 022

unit=${1:-}
[[ $unit =~ ^[A-Za-z0-9@._:-]{1,128}$ ]] || { echo "platform-backup: on-failure: invalid unit name" >&2; exit 2; }
TEXTFILE_DIR=${TEXTFILE_DIR:-/var/lib/node_exporter/textfile}
now=$(date +%s)

# stderr of a systemd service goes to the journal; "<3>" = priority err (journald stream prefix).
prio=
[[ -n ${INVOCATION_ID:-} ]] && prio='<3>'
printf '%splatform-backup: ALERT unit=%s failed at %s; see journalctl -u %s\n' "$prio" "$unit" "$(date -u +%FT%TZ)" "$unit" >&2

if [[ -d $TEXTFILE_DIR && -w $TEXTFILE_DIR ]]; then
    f=$TEXTFILE_DIR/backup_unit_failures.prom
    tmp=$(mktemp "$TEXTFILE_DIR/.backup_unit_failures.prom.XXXXXX")
    {
        echo '# HELP platform_backup_unit_failed_timestamp_seconds Unix time a backup unit last failed (OnFailure hook).'
        echo '# TYPE platform_backup_unit_failed_timestamp_seconds gauge'
        if [[ -f $f ]]; then
            grep '^platform_backup_unit_failed_timestamp_seconds{' "$f" | grep -vF "{unit=\"$unit\"}" || true
        fi
        printf 'platform_backup_unit_failed_timestamp_seconds{unit="%s"} %s\n' "$unit" "$now"
    } > "$tmp"
    chmod 0644 "$tmp"
    mv -f -- "$tmp" "$f"
fi
