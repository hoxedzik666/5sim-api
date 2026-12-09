#!/usr/bin/env bash
# PROPOSED — not deployed (D9). OWNER-run, on the host, from the repository root: creates the new
# secret files of infra/compose.monitoring.yml in infra/secrets/ (same rules as infra/README.md
# "Secrets": 0700 directory, files 0444, no trailing newline, values never on screen or in history).
# Existing files are left alone. Agents never run this and never read the results.
#
#   sudo bash infra/monitoring/integration/secrets.sh
#
# Then, by hand (values come from the owner's Telegram bot, never from an agent):
#   install -m 0444 /dev/null infra/secrets/alertmanager_telegram_bot_token  &&  edit it with the
#   bot token from @BotFather (no newline); same for alertmanager_telegram_chat_id (integer).
set -euo pipefail
umask 0222
dir="$(cd "$(dirname "$0")/../.." && pwd)/secrets"   # infra/secrets
[ -d "$dir" ] || install -d -m 0700 "$dir"
cd "$dir"

gen_hex() { [ -e "$1" ] || { openssl rand -hex 32 | tr -d '\n' > "$1"; echo "created $1"; }; }

for n in infra_status_metrics_token grafana_admin_password grafana_secret_key \
         hub_db_monitor_password waf_db_monitor_password \
         waf_redis_metrics_password hub_redis_metrics_password; do
    gen_hex "$n"
done

# redis_exporter password files: JSON keyed by the URI WITH the user (verified on v1.80.0).
# Built from the password files without printing them; hex values need no JSON escaping.
json_auth() {   # $1 = output, $2 = redis host, $3 = password file
    [ -e "$1" ] && return 0
    printf '{"redis://metrics@%s:6379":"%s"}' "$2" "$(tr -d '\r\n' < "$3")" > "$1"
    echo "created $1"
}
json_auth waf_redis_exporter_auth waf-redis waf_redis_metrics_password
json_auth hub_redis_exporter_auth redis hub_redis_metrics_password

for n in alertmanager_telegram_bot_token alertmanager_telegram_chat_id; do
    [ -e "$n" ] || echo "MISSING (create by hand, see header): infra/secrets/$n"
done
