#!/bin/sh
# PROPOSED — not deployed; see .docs/architecture/INFRA_V2_CONTRACTS.md section 4 (+ D9 metrics user).
# Entry point of the waf-redis container (redis:7-alpine, busybox sh, uid 999), mounted read-only at
# /usr/local/etc/waf-redis/start.sh by infra/compose.yml.
#
# Builds the ACL file on the tmpfs from the per-user secret files and execs redis-server:
#  - `default` user disabled (reset + off: no password, no commands, no keys).
#  - one user per client with exactly the rights of contract section 4. Redis 7 selectors "( ... )"
#    bind a command to its own key patterns, so e.g. the gateway's XADD cannot touch the config key
#    and its GET cannot read the streams.
#  - passwords are stored as SHA-256 hashes ("#<hex>"), so not even the tmpfs file holds a clear
#    password; nothing secret is put in argv or in the environment. The hash is computed from stdin.
#
# Secret files: one value per file; CR/LF are stripped (clients must send the same bytes). Any other
# character is allowed, but keep to [A-Za-z0-9_-] so the redis-cli healthcheck line stays simple.
set -eu
umask 077

SECRETS=/run/secrets
ACL_FILE=/tmp/users.acl
CONF_FILE=/tmp/redis.conf
EMPTY_SHA256=e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855

die() {
    echo "waf-redis: $*" >&2
    exit 1
}

# Prints the SHA-256 hex of a secret file's value (CR/LF removed). Never prints the value itself.
secret_hash() {
    f="$SECRETS/$1"
    [ -f "$f" ] && [ -r "$f" ] || die "secret $1 is missing or unreadable"
    h=$(tr -d '\r\n' < "$f" | sha256sum | cut -d ' ' -f 1)
    case "$h" in
        "$EMPTY_SHA256") die "secret $1 is empty" ;;
        *[!0-9a-f]* | "") die "could not hash secret $1" ;;
    esac
    [ "${#h}" -eq 64 ] || die "could not hash secret $1"
    printf '%s' "$h"
}

# Assignments (not inline substitutions) so a failing secret_hash stops the script under `set -e`.
gateway_hash=$(secret_hash waf_redis_gateway_password)
mgmtgw_hash=$(secret_hash waf_redis_mgmtgw_password)
publisher_hash=$(secret_hash waf_redis_publisher_password)
panel_hash=$(secret_hash waf_redis_panel_password)
sink_hash=$(secret_hash waf_redis_sink_password)
# Optional (D9, infra/compose.monitoring.yml): read-only user for redis_exporter. Absent secret = no
# user, so the stack without the monitoring overlay starts exactly as before.
metrics_hash=""
if [ -e "$SECRETS/waf_redis_metrics_password" ]; then
    metrics_hash=$(secret_hash waf_redis_metrics_password)
fi

rm -f "$ACL_FILE" "$CONF_FILE"
{
    echo "user default reset off"
    # gateway: GET waf:config:current; XADD waf:events / waf:payloads; PING.
    echo "user gateway reset on #$gateway_hash resetchannels ~waf:config:current +get +ping (~waf:events ~waf:payloads +xadd)"
    # mgmtgw (mgmt-gateway, management plane, ADR-018): GET waf:config:current; XADD waf:events; PING.
    # No waf:payloads: that plane never records payload excerpts.
    echo "user mgmtgw reset on #$mgmtgw_hash resetchannels ~waf:config:current +get +ping (~waf:events +xadd)"
    # publisher: SET/GET waf:config:current; PING. The only writer of the config key.
    echo "user publisher reset on #$publisher_hash resetchannels ~waf:config:current +set +get +ping"
    # panel: GET waf:config:current; XINFO/XLEN on the streams; PING. Read-only, except one key: the
    # first-run wizard's one-time code (panels/common/setup_views.py stores only its SHA-256, 30 min TTL,
    # deleted on use) needs SET/GET/DEL on setup:code:waf and nothing else.
    echo "user panel reset on #$panel_hash resetchannels ~waf:config:current +get +ping (~waf:events ~waf:payloads +xinfo +xlen) (~setup:code:waf +set +get +del)"
    # sink: consumer group work and trimming on the two streams (XPENDING finds the oldest entry still
    # needed, XTRIM MINID drops what is below it); PING.
    echo "user sink reset on #$sink_hash resetchannels ~waf:events ~waf:payloads +xgroup +xreadgroup +xack +xautoclaim +xinfo +xpending +xtrim +xlen +ping"
    # metrics (redis_exporter v1.80, D9; command set taken from a live run with ACL denials checked):
    # INFO, PING, SELECT (the exporter selects db 0 before the stream checks), SLOWLOG LEN and LATENCY
    # LATEST/HISTOGRAM, plus XINFO STREAM/GROUPS/CONSUMERS on the two streams for length, group lag and pending.
    # Deliberately NOT granted: SLOWLOG GET (slow-log entries carry command arguments, i.e. event
    # JSON), CLIENT LIST, CONFIG, SCAN, any key read (GET/XRANGE/XREAD) and any write. The exporter
    # logs the missing SLOWLOG GET once and keeps scraping.
    if [ -n "$metrics_hash" ]; then
        echo "user metrics reset on #$metrics_hash resetchannels +ping +info +select +slowlog|len +latency|latest +latency|histogram (~waf:events ~waf:payloads +xinfo|stream +xinfo|groups +xinfo|consumers)"
    fi
} > "$ACL_FILE"

{
    echo "aclfile $ACL_FILE"
    echo "dir /data"
    echo "appendonly yes"
    # noeviction: a full instance refuses writes (the gateway then logs events to its error log only,
    # INFRA_V2 6.11) instead of silently evicting the config key.
    echo "maxmemory 200mb"
    echo "maxmemory-policy noeviction"
} > "$CONF_FILE"

exec redis-server "$CONF_FILE"
