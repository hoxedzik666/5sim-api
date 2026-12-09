# shellcheck shell=bash
# PROPOSED — not deployed; see .docs/operations/backup-and-restore.md (owner decision D10).
# Shared code for infra/backup/backup.sh and infra/backup/restore-verify.sh. Sourced, never run.
#
# Configuration comes from a root-only env file (BACKUP_ENV_FILE, default /etc/platform/backup.env,
# mode 0600, owner = the user running the script). It is PARSED, never sourced or eval'ed: only the
# keys in BACKUP_ENV_KEYS are accepted, values are taken literally (one optional pair of surrounding
# quotes is removed). For settings a variable already set in the process environment wins over the
# file; repository and credential keys (REPO_KEYS) are taken from the file ONLY.
#
# Secrets (restic password, S3 keys) are kept in unexported shell variables and handed only to the
# restic process (restic_run: a subshell that drops every other exported variable, exports the few
# restic needs and execs restic). They are never put on a command line, never logged and never
# written anywhere by these scripts. The restic password must be a FILE (RESTIC_PASSWORD_FILE); an
# inline RESTIC_PASSWORD is refused.

BACKUP_ENV_FILE=${BACKUP_ENV_FILE:-/etc/platform/backup.env}

# Accepted keys of the env file. Anything else is a configuration error (typos fail loudly).
BACKUP_ENV_KEYS=(
    # repository and credentials (secret material only through files where restic allows it)
    RESTIC_REPOSITORY RESTIC_PASSWORD_FILE RESTIC_CACERT
    AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SHARED_CREDENTIALS_FILE AWS_PROFILE AWS_DEFAULT_REGION
    # what is backed up
    BACKUP_HOST COMPOSE_PROJECT DUMP_TARGETS HUB_DB_CONTAINER WAF_DB_CONTAINER WAF_EXCLUDE_TABLE_DATA
    BACKUP_PATHS BACKUP_EXCLUDES ALLOW_FOREIGN_CONTAINER
    # where things go on the host
    BACKUP_ROOT STATE_DIR TEXTFILE_DIR RESTORE_TEST_STAMP RESTIC_BIN RESTIC_CACHE_DIR
    # retention and verification
    LOCAL_KEEP KEEP_HOURLY KEEP_DAILY KEEP_WEEKLY KEEP_MONTHLY PRUNE_HOUR PRUNE_EVERY_RUN CHECK_SUBSET
    LOCK_WAIT RETRY_LOCK
    VERIFY_IMAGE VERIFY_PREFIX VERIFY_WORK_DIR VERIFY_CONFIG HUB_REQUIRED_TABLES WAF_REQUIRED_TABLES
)
SECRET_KEYS=(AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY)
# Never taken from the process environment when the env file exists (see load_env_file).
REPO_KEYS=(RESTIC_REPOSITORY RESTIC_PASSWORD_FILE RESTIC_PASSWORD RESTIC_PASSWORD_COMMAND RESTIC_CACERT
    AWS_ACCESS_KEY_ID AWS_SECRET_ACCESS_KEY AWS_SESSION_TOKEN AWS_SHARED_CREDENTIALS_FILE AWS_PROFILE
    AWS_DEFAULT_REGION)

PB_MODE=${PB_MODE:-backup}

# Under systemd (INVOCATION_ID set) stderr goes to the journal; a <N> prefix sets the priority
# (3 err, 4 warning), so alert rules can match priority as well as text.
_prio() { [[ -n ${INVOCATION_ID:-} ]] && printf '<%s>' "$1"; return 0; }
log() { printf 'platform-backup[%s]: %s\n' "$PB_MODE" "$*" >&2; }
warn() { printf '%splatform-backup[%s]: WARN %s\n' "$(_prio 4)" "$PB_MODE" "$*" >&2; }
# The ALERT line is the contract with log-based alerting (Loki rule on `platform-backup` + `ALERT`).
alert() { printf '%splatform-backup[%s]: ALERT %s\n' "$(_prio 3)" "$PB_MODE" "$*" >&2; }
# A script may define pb_on_die (records the failure in status.json and emits the ALERT line). It runs
# at most once, so a failure inside it cannot loop.
die() {
    printf '%splatform-backup[%s]: ERROR %s\n' "$(_prio 3)" "$PB_MODE" "$*" >&2
    if declare -F pb_on_die >/dev/null && [[ -z ${_PB_DYING:-} ]]; then
        _PB_DYING=1
        pb_on_die "$*" || true
    fi
    exit 2
}

is_uint() { [[ ${1:-} =~ ^[0-9]{1,19}$ ]]; }

# Fail unless $1 is a regular file (not a symlink) owned by the current user with no group/other
# permission bits. $2 names the setting in messages (never the content).
require_private_file() {
    local f=$1 what=$2 mode owner
    [[ -n $f ]] || die "$what is not set"
    [[ -f $f && ! -L $f ]] || die "$what ($f) is missing or not a regular file"
    read -r mode owner < <(stat -c '%a %u' -- "$f")
    [[ $owner == "$(id -u)" ]] || die "$what ($f) must be owned by uid $(id -u)"
    ((8#$mode & 8#077)) && die "$what ($f) must not be readable by group/other (chmod 0600)"
    return 0
}

load_env_file() {
    local f=$BACKUP_ENV_FILE line key val n=0
    if [[ ! -e $f ]]; then
        [[ -n ${RESTIC_REPOSITORY:-} ]] || die "env file $f missing (see infra/backup/backup.env.example)"
        warn "env file $f missing; using the process environment only"
        return 0
    fi
    require_private_file "$f" "BACKUP_ENV_FILE"
    # Repository and credential keys come ONLY from the file: an inherited AWS_* or RESTIC_* value
    # (other tooling in root's shell) would otherwise win and send backups to the wrong account.
    for key in "${REPO_KEYS[@]}"; do
        if [[ -n ${!key:-} ]]; then warn "ignoring $key from the process environment (the env file is authoritative)"; fi
        unset "$key"
    done
    while IFS= read -r line || [[ -n $line ]]; do
        n=$((n + 1))
        line=${line%$'\r'}
        [[ $line =~ ^[[:space:]]*(#.*)?$ ]] && continue
        # Never echo the line itself: it may hold a key.
        [[ $line =~ ^[[:space:]]*([A-Z][A-Z0-9_]*)=(.*)$ ]] || die "env file line $n is not KEY=VALUE"
        key=${BASH_REMATCH[1]}
        val=${BASH_REMATCH[2]}
        if [[ $val =~ ^\"(.*)\"$ || $val =~ ^\'(.*)\'$ ]]; then val=${BASH_REMATCH[1]}; fi
        [[ $key == RESTIC_PASSWORD ]] && die "env file line $n: inline RESTIC_PASSWORD is not allowed; use RESTIC_PASSWORD_FILE"
        local ok=0 k
        for k in "${BACKUP_ENV_KEYS[@]}"; do [[ $k == "$key" ]] && ok=1 && break; done
        ((ok)) || die "env file line $n: unknown key $key"
        # The process environment wins (manual overrides, drills).
        [[ -n ${!key:-} ]] && continue
        printf -v "$key" '%s' "$val"
    done < "$f"
}

# Defaults (after load_env_file). Production layout; the drill overrides them in its env file.
apply_defaults() {
    BACKUP_HOST=${BACKUP_HOST:-$(hostname -s)}
    COMPOSE_PROJECT=${COMPOSE_PROJECT:-platform}
    DUMP_TARGETS=${DUMP_TARGETS:-"hub waf"}
    HUB_DB_CONTAINER=${HUB_DB_CONTAINER:-${COMPOSE_PROJECT}-db-1}
    WAF_DB_CONTAINER=${WAF_DB_CONTAINER:-${COMPOSE_PROJECT}-waf-db-1}
    # D5: events (30 d) and payload excerpts/full IPs (7 d) are telemetry with short retention; keeping
    # them in 12 monthly snapshots would outlive D5. Schema is kept, data is not. Empty = dump all.
    WAF_EXCLUDE_TABLE_DATA=${WAF_EXCLUDE_TABLE_DATA-"waf.events waf.payloads"}
    # Recovery material that is not in git. NEVER the restic password / backup.env (always excluded).
    BACKUP_PATHS=${BACKUP_PATHS-"/opt/5sim-api/.env /opt/5sim-api/infra/platform.env /opt/5sim-api/infra/secrets /opt/5sim-api/infra/mgmt/tls /opt/5sim-api/waf/keys /opt/5sim-api/sessions /etc/wireguard /etc/platform/platform-status.env /etc/platform/wg-peers.map /etc/nftables.conf /etc/docker/daemon.json"}
    BACKUP_EXCLUDES=${BACKUP_EXCLUDES:-}
    ALLOW_FOREIGN_CONTAINER=${ALLOW_FOREIGN_CONTAINER:-0}
    BACKUP_ROOT=${BACKUP_ROOT:-/var/backups/platform}
    # shellcheck disable=SC2034 # read by backup.sh and restore-verify.sh after sourcing
    STAGING_DIR=$BACKUP_ROOT/staging
    # shellcheck disable=SC2034 # read by backup.sh after sourcing
    LOCAL_DIR=$BACKUP_ROOT/local
    STATE_DIR=${STATE_DIR:-/var/lib/platform/backup}
    TEXTFILE_DIR=${TEXTFILE_DIR:-/var/lib/node_exporter/textfile}
    RESTORE_TEST_STAMP=${RESTORE_TEST_STAMP:-/var/lib/platform/last_restore_test}
    RESTIC_BIN=${RESTIC_BIN:-restic}
    RESTIC_CACHE_DIR=${RESTIC_CACHE_DIR:-/var/cache/platform-backup/restic}
    LOCAL_KEEP=${LOCAL_KEEP:-3}
    KEEP_HOURLY=${KEEP_HOURLY:-24}
    KEEP_DAILY=${KEEP_DAILY:-14}
    KEEP_WEEKLY=${KEEP_WEEKLY:-8}
    KEEP_MONTHLY=${KEEP_MONTHLY:-12}
    PRUNE_HOUR=${PRUNE_HOUR:-03}
    PRUNE_EVERY_RUN=${PRUNE_EVERY_RUN:-0}
    CHECK_SUBSET=${CHECK_SUBSET:-5%}
    LOCK_WAIT=${LOCK_WAIT:-3000}
    RETRY_LOCK=${RETRY_LOCK:-10m}
    VERIFY_IMAGE=${VERIFY_IMAGE:-postgres:16-alpine}
    VERIFY_PREFIX=${VERIFY_PREFIX:-platform-restore-verify}
    VERIFY_WORK_DIR=${VERIFY_WORK_DIR:-/var/tmp/platform-restore-verify}
    VERIFY_CONFIG=${VERIFY_CONFIG:-1}
    HUB_REQUIRED_TABLES=${HUB_REQUIRED_TABLES:-"alembic_version roles users audit_events"}
    WAF_REQUIRED_TABLES=${WAF_REQUIRED_TABLES:-"waf.alembic_version infra.alembic_version waf.users"}

    local v
    for v in LOCAL_KEEP KEEP_HOURLY KEEP_DAILY KEEP_WEEKLY KEEP_MONTHLY LOCK_WAIT; do
        is_uint "${!v}" || die "$v must be a non-negative integer"
    done
    ((LOCAL_KEEP >= 1)) || die "LOCAL_KEEP must be >= 1"
    [[ $PRUNE_HOUR =~ ^([01][0-9]|2[0-3])$ ]] || die "PRUNE_HOUR must be 00-23"
    [[ $CHECK_SUBSET =~ ^[0-9]{1,2}(\.[0-9]+)?%$ ]] || die "CHECK_SUBSET must look like 5%"
    [[ $RETRY_LOCK =~ ^[0-9]+[smh]$ ]] || die "RETRY_LOCK must look like 10m"
    [[ $BACKUP_HOST =~ ^[A-Za-z0-9._-]{1,64}$ ]] || die "BACKUP_HOST is invalid"
    [[ $COMPOSE_PROJECT =~ ^[a-z0-9][a-z0-9_-]{0,62}$ ]] || die "COMPOSE_PROJECT is invalid"
    [[ $VERIFY_PREFIX =~ ^[a-z0-9][a-z0-9_.-]{0,40}$ ]] || die "VERIFY_PREFIX is invalid"
    local d
    for d in BACKUP_ROOT STATE_DIR VERIFY_WORK_DIR; do
        [[ ${!d} == /* && ${!d} != / && ${!d} != *..* ]] || die "$d must be an absolute path (not /)"
    done
    local t
    for t in $DUMP_TARGETS; do [[ $t == hub || $t == waf ]] || die "DUMP_TARGETS accepts hub and waf only"; done
}

# Repository settings and the password file; never prints them.
require_repo_config() {
    [[ -n ${RESTIC_REPOSITORY:-} ]] || die "RESTIC_REPOSITORY is not set"
    require_private_file "${RESTIC_PASSWORD_FILE:-}" "RESTIC_PASSWORD_FILE"
    [[ -s $RESTIC_PASSWORD_FILE ]] || die "RESTIC_PASSWORD_FILE is empty"
    if [[ -n ${AWS_SHARED_CREDENTIALS_FILE:-} ]]; then
        require_private_file "$AWS_SHARED_CREDENTIALS_FILE" "AWS_SHARED_CREDENTIALS_FILE"
    fi
    local k
    # shellcheck disable=SC2163 # un-export the variable named by $k (indirect on purpose)
    for k in "${SECRET_KEYS[@]}" RESTIC_PASSWORD; do export -n "$k" 2>/dev/null || true; done
    unset RESTIC_PASSWORD
}

require_cmds() {
    local c
    for c in "$@"; do command -v "$c" >/dev/null 2>&1 || die "required command not found: $c"; done
}

# restic with a minimal environment: only what restic needs is exported, nothing goes on argv.
restic_run() (
    local -A keep=()
    local v bin=$RESTIC_BIN retry=$RETRY_LOCK
    for v in RESTIC_REPOSITORY RESTIC_PASSWORD_FILE RESTIC_CACHE_DIR RESTIC_CACERT AWS_ACCESS_KEY_ID \
             AWS_SECRET_ACCESS_KEY AWS_SHARED_CREDENTIALS_FILE AWS_PROFILE AWS_DEFAULT_REGION; do
        keep[$v]=${!v:-}
    done
    for v in $(compgen -e); do
        case $v in PATH | HOME | TMPDIR | LANG | LC_ALL | TZ) ;; *) unset "$v" 2>/dev/null || true ;; esac
    done
    # `export NAME=value` is a builtin: the values never reach an argv.
    for v in "${!keep[@]}"; do [[ -z ${keep[$v]} ]] || export "$v=${keep[$v]}"; done
    export HOME=${HOME:-/root}
    exec "$bin" --retry-lock "$retry" "$@"
)

# Paths that must never be in a snapshot (the repository's own keys). Resolved, absolute.
forbidden_paths() {
    local p
    for p in "${RESTIC_PASSWORD_FILE:-}" "$BACKUP_ENV_FILE" "${AWS_SHARED_CREDENTIALS_FILE:-}"; do
        [[ -n $p && -e $p ]] && readlink -f -- "$p"
    done
    return 0
}

# One lock for backup, check, prune and restore-verify (restic locks too; this avoids lock waits).
take_lock() {
    install -d -m 0750 "$STATE_DIR"
    exec 9>"$STATE_DIR/.lock"
    flock -w "$LOCK_WAIT" 9 || die "another backup job holds $STATE_DIR/.lock for more than ${LOCK_WAIT}s"
}

# ------------------------------------------------------------------ status JSON and metrics
STATUS_FILE_NAME=status.json

# status_update <jq filter> [jq args...]: atomic read-modify-write of STATE_DIR/status.json, then
# refresh the textfile-collector metrics. Values are passed with --arg/--argjson only; `$now` (epoch)
# and `$host` are always available to the filter.
status_update() {
    local filter=$1 f="$STATE_DIR/$STATUS_FILE_NAME" tmp
    shift
    install -d -m 0750 "$STATE_DIR"
    [[ -s $f ]] && jq -e 'type == "object"' "$f" >/dev/null 2>&1 || printf '{"schema":1}\n' > "$f"
    tmp=$(mktemp "$STATE_DIR/.status.XXXXXX")
    if ! jq --argjson now "$(date +%s)" --arg host "$BACKUP_HOST" "$@" \
            "($filter) | .schema = 1 | .generated_at = \$now | .host = \$host" "$f" > "$tmp"; then
        rm -f -- "$tmp"
        warn "status update failed"
        return 1
    fi
    chmod 0640 "$tmp"
    mv -f -- "$tmp" "$f"
    write_metrics
}

# Prometheus textfile-collector file (node-exporter --collector.textfile.directory). World-readable
# (node-exporter runs unprivileged); holds timestamps, sizes and durations only.
write_metrics() {
    local f="$STATE_DIR/$STATUS_FILE_NAME" out tmp
    [[ -n $TEXTFILE_DIR ]] || return 0
    if [[ ! -d $TEXTFILE_DIR || ! -w $TEXTFILE_DIR ]]; then
        warn "textfile directory $TEXTFILE_DIR missing or not writable; metrics not written"
        return 0
    fi
    out=$(jq -r '
      def ts(x): (x // 0);
      def b(x): (if x == true then 1 else 0 end);
      [ "# HELP platform_backup_last_success_timestamp_seconds Unix time of the last successful step.",
        "# TYPE platform_backup_last_success_timestamp_seconds gauge",
        "platform_backup_last_success_timestamp_seconds{kind=\"dump\"} \(ts(.last_backup_ok))",
        "platform_backup_last_success_timestamp_seconds{kind=\"offsite\"} \(ts(.last_offsite_ok))",
        "platform_backup_last_success_timestamp_seconds{kind=\"prune\"} \(ts(.last_prune_ok))",
        "platform_backup_last_success_timestamp_seconds{kind=\"check\"} \(ts(.last_check_ok))",
        "platform_backup_last_success_timestamp_seconds{kind=\"restore_verify\"} \(ts(.last_restore_test))",
        "# HELP platform_backup_last_run_success 1 if the last run of the job succeeded, else 0.",
        "# TYPE platform_backup_last_run_success gauge",
        "platform_backup_last_run_success{kind=\"backup\"} \(b(.last_run.ok))",
        "platform_backup_last_run_success{kind=\"check\"} \(b(.last_check.ok))",
        "platform_backup_last_run_success{kind=\"restore_verify\"} \(b(.last_restore.ok))",
        "# HELP platform_backup_last_run_timestamp_seconds Unix time the last run of the job finished.",
        "# TYPE platform_backup_last_run_timestamp_seconds gauge",
        "platform_backup_last_run_timestamp_seconds{kind=\"backup\"} \(ts(.last_run.finished_at))",
        "platform_backup_last_run_timestamp_seconds{kind=\"check\"} \(ts(.last_check.finished_at))",
        "platform_backup_last_run_timestamp_seconds{kind=\"restore_verify\"} \(ts(.last_restore.finished_at))",
        "# HELP platform_backup_last_duration_seconds Duration of the last run of the job.",
        "# TYPE platform_backup_last_duration_seconds gauge",
        "platform_backup_last_duration_seconds{kind=\"backup\"} \(ts(.last_run.duration_s))",
        "platform_backup_last_duration_seconds{kind=\"check\"} \(ts(.last_check.duration_s))",
        "platform_backup_last_duration_seconds{kind=\"restore_verify\"} \(ts(.last_restore.duration_s))",
        "# HELP platform_backup_dump_size_bytes Size of the newest logical dump per database.",
        "# TYPE platform_backup_dump_size_bytes gauge"
      ] + [ (.dumps // [])[] | "platform_backup_dump_size_bytes{database=\"\(.database)\"} \(.size // 0)" ]
      | .[]' "$f") || { warn "metrics render failed"; return 0; }
    tmp=$(mktemp "$TEXTFILE_DIR/.backup.prom.XXXXXX")
    printf '%s\n' "$out" > "$tmp"
    chmod 0644 "$tmp"
    mv -f -- "$tmp" "$TEXTFILE_DIR/backup.prom"
}
