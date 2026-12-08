#!/bin/sh
# PROPOSED — not deployed (D9). Entry point of the alertmanager container (busybox sh, uid 65534).
# Renders /tmp/alertmanager.yml (tmpfs, umask 077) from the read-only template, putting the numeric
# Telegram chat id from its Compose secret into the marked chat_id lines (Alertmanager has
# bot_token_file but no chat_id_file), then execs alertmanager. The chat id is validated as an integer
# so nothing else can be injected into the YAML; nothing is printed, nothing goes to argv or Env.
set -eu
umask 077

TEMPLATE=/etc/alertmanager/alertmanager.yml
OUT=/tmp/alertmanager.yml
SECRET=/run/secrets/alertmanager_telegram_chat_id

die() {
    echo "alertmanager-start: $*" >&2
    exit 1
}

[ -f "$SECRET" ] && [ -r "$SECRET" ] || die "secret alertmanager_telegram_chat_id is missing or unreadable"
chat_id=$(tr -d '\r\n' < "$SECRET")
case "$chat_id" in
    "" | "-" | *[!0-9-]* | ?*-*) die "alertmanager_telegram_chat_id must be an integer (e.g. 123456789 or -1001234567890)" ;;
esac
[ "${#chat_id}" -le 20 ] || die "alertmanager_telegram_chat_id is too long"

rm -f "$OUT"
sed "s/^\( *\)chat_id: 1  # @TELEGRAM_CHAT_ID@.*\$/\1chat_id: $chat_id/" "$TEMPLATE" > "$OUT"
if grep -q '@TELEGRAM_CHAT_ID@' "$OUT"; then
    die "template marker not replaced (template changed?)"
fi

exec /bin/alertmanager \
    --config.file="$OUT" \
    --storage.path=/alertmanager \
    --web.listen-address="${AM_LISTEN_ADDRESS:-172.30.20.11:9093}" \
    --cluster.listen-address= \
    --data.retention=120h
