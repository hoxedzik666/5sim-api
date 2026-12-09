#!/usr/bin/env bash
# PROPOSED — not deployed; see .docs/operations/backup-and-restore.md (owner decision D10).
#
# Off-site backup of infrastructure v2 with restic (client-side encryption) to an S3-compatible
# bucket. Runs on the VPS host as root from systemd (infra/backup/systemd/), or by hand.
#
#   backup.sh run [--dry-run]   dumps + restic backup + forget (+ prune once a day) + status/metrics
#   backup.sh init [--dry-run]  create the restic repository if it does not exist (idempotent)
#   backup.sh check             restic check --read-data-subset=$CHECK_SUBSET (weekly timer)
#   backup.sh prune [--dry-run] forget + prune now
#   backup.sh snapshots         list this host's snapshots (ids, times, tags; no file contents)
#
# What one `run` puts into ONE snapshot (so the set is consistent and restorable together):
#   - $BACKUP_ROOT/staging/{hub,waf}.dump - `pg_dump -Fc -Z0` through `docker exec` into the v2
#     containers (default platform-db-1 / platform-waf-db-1). -Z0: restic compresses (zstd) and
#     deduplicates; a pg_dump-compressed file would defeat deduplication between hourly runs.
#     Each pg_dump is one consistent MVCC snapshot of its database.
#   - $BACKUP_ROOT/staging/MANIFEST.sha256 + manifest.json - checksums, sizes, server versions.
#   - BACKUP_PATHS - recovery material that is not in git (secrets, mgmt TLS, WireGuard, waf/keys,
#     encrypted Telegram sessions (ADR-011), the hub .env). Encrypted by restic before it leaves the
#     host; never stored off-host in clear.
#   NEVER: the restic password file, the backup env file or the S3 credentials file (always
#   --exclude'd; restore-verify.sh fails if one ever shows up in a snapshot).
#
# Local copies: $BACKUP_ROOT/local/<db>_<run>.dump (hard links, 0600), newest LOCAL_KEEP per db.
# Status: $STATE_DIR/status.json (read by infra/host/platform-status.sh) and the node-exporter
# textfile $TEXTFILE_DIR/backup.prom. Failures: exit != 0, an `ALERT` line in the journal, metrics.
# Configuration: infra/backup/backup.env.example (installed as /etc/platform/backup.env, 0600).
set -Eeuo pipefail
umask 077

SELF_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
# shellcheck source=lib/common.sh
. "$SELF_DIR/lib/common.sh"

usage() { sed -n '4,11p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; }

MODE=${1:-}
shift || true
DRY_RUN=0
for a in "$@"; do
    case $a in
        --dry-run) DRY_RUN=1 ;;
        -h | --help) usage; exit 0 ;;
        *) usage >&2; exit 2 ;;
    esac
done
case $MODE in
    run | init | check | prune | snapshots) ;;
    -h | --help) usage; exit 0 ;;
    *) usage >&2; exit 2 ;;
esac
PB_MODE=$MODE

load_env_file
apply_defaults
require_cmds jq sha256sum flock stat install "$RESTIC_BIN"
[[ $MODE == run ]] && require_cmds docker
require_repo_config

# infra/deploy/deploy.sh passes PLATFORM_DEPLOY_TAG: the snapshot gets `deploy:<tag>` (the restore
# point taken right before that release's migrations) and trigger `deploy`.
DEPLOY_TAG=${PLATFORM_DEPLOY_TAG:-}
[[ -z $DEPLOY_TAG || $DEPLOY_TAG =~ ^v[0-9A-Za-z.-]{1,40}$ ]] || die "PLATFORM_DEPLOY_TAG is invalid"
TRIGGER=${PB_TRIGGER:-$([[ -n $DEPLOY_TAG ]] && echo deploy || echo manual)}   # systemd: PB_TRIGGER=timer
[[ $TRIGGER =~ ^[a-z]{1,16}$ ]] || die "PB_TRIGGER is invalid"

# Exit codes of restic (0.17+): 1 fatal, 3 incomplete snapshot, 10 no repository, 11 lock, 12 password.
restic_error() {
    case $1 in
        3) echo incomplete ;; 10) echo repo_missing ;; 11) echo locked ;; 12) echo wrong_password ;;
        130) echo interrupted ;; *) echo "restic_exit_$1" ;;
    esac
}

dry() { log "dry-run: $*"; }
fmt_ms() { printf '%d.%03d' "$(($1 / 1000))" "$(($1 % 1000))"; }

# ------------------------------------------------------------------ init
# First line of restic's stderr with the repository location removed (it names the bucket).
restic_reason() { head -n1 <<< "${1//"$RESTIC_REPOSITORY"/<repository>}" | cut -c1-200; }

cmd_init() {
    local rc=0 err
    err=$(restic_run cat config 2>&1 >/dev/null) || rc=$?
    if ((rc == 0)); then log "repository already initialised"; return 0; fi
    # 10 = no repository; an S3 bucket that does not exist yet is reported as a plain fatal error.
    if ((rc != 10)) && ! grep -qiE 'bucket does not exist|NoSuchBucket' <<< "$err"; then
        die "repository check failed ($(restic_error "$rc"): $(restic_reason "$err")); not initialising"
    fi
    if ((DRY_RUN)); then dry "would run restic init"; return 0; fi
    restic_run init --repository-version 2 >/dev/null
    log "repository initialised (format 2, compression on); store RESTIC_PASSWORD_FILE's content in the password manager NOW"
}

# ------------------------------------------------------------------ snapshots
cmd_snapshots() {
    restic_run snapshots --host "$BACKUP_HOST" --tag platform --compact
}

# ------------------------------------------------------------------ check
cmd_check() {
    take_lock
    local started rc=0 finished
    started=$(date +%s)
    pb_on_die() { status_update '.last_check = {started_at: $s, finished_at: $now, ok: false, subset: $sub, duration_s: ($now - $s), error: $e}' \
        --argjson s "$started" --arg sub "$CHECK_SUBSET" --arg e "precondition: ${1:0:160}"; alert "restic check could not run"; }
    log "restic check --read-data-subset=$CHECK_SUBSET started"
    restic_run check --read-data-subset="$CHECK_SUBSET" >&2 || rc=$?
    finished=$(date +%s)
    if ((rc == 0)); then
        status_update '.last_check_ok = $f | .last_check = {started_at: $s, finished_at: $f, ok: true, subset: $sub, duration_s: ($f - $s), error: null}' \
            --argjson s "$started" --argjson f "$finished" --arg sub "$CHECK_SUBSET"
        log "check ok in $((finished - started))s"
        return 0
    fi
    status_update '.last_check = {started_at: $s, finished_at: $f, ok: false, subset: $sub, duration_s: ($f - $s), error: $e}' \
        --argjson s "$started" --argjson f "$finished" --arg sub "$CHECK_SUBSET" --arg e "$(restic_error "$rc")"
    alert "restic check failed ($(restic_error "$rc")); repository integrity unproven - see journalctl -u platform-backup-check"
    return 1
}

# ------------------------------------------------------------------ forget/prune
retention_args() {
    printf '%s\n' --host "$BACKUP_HOST" --tag platform --group-by host \
        --keep-hourly "$KEEP_HOURLY" --keep-daily "$KEEP_DAILY" \
        --keep-weekly "$KEEP_WEEKLY" --keep-monthly "$KEEP_MONTHLY"
}

do_forget() { # <prune 0|1>
    local -a args
    mapfile -t args < <(retention_args)
    if (($1)); then args+=(--prune); fi
    if ((DRY_RUN)); then
        restic_run forget --dry-run "${args[@]}" >&2
        return 0
    fi
    restic_run forget --quiet "${args[@]}" >&2
}

cmd_prune() {
    take_lock
    local rc=0
    do_forget 1 || rc=$?
    ((DRY_RUN)) && return "$rc"
    if ((rc == 0)); then
        status_update '.last_forget_ok = $now | .last_prune_ok = $now'
        log "forget + prune ok"
        return 0
    fi
    alert "restic forget/prune failed ($(restic_error "$rc"))"
    return 1
}

# ------------------------------------------------------------------ run
container_of() { case $1 in hub) echo "$HUB_DB_CONTAINER" ;; waf) echo "$WAF_DB_CONTAINER" ;; esac; }

check_container() { # <container>: running and (unless allowed) part of COMPOSE_PROJECT
    local c=$1 state project
    [[ $c =~ ^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$ ]] || die "invalid container name"
    # Only two fields are read from inspect (never Env).
    state=$(docker inspect -f '{{.State.Running}}|{{index .Config.Labels "com.docker.compose.project"}}' "$c" 2>/dev/null) \
        || die "container $c not found"
    project=${state#*|}
    [[ ${state%%|*} == true ]] || die "container $c is not running"
    if [[ $project != "$COMPOSE_PROJECT" && $ALLOW_FOREIGN_CONTAINER != 1 ]]; then
        die "container $c is not in compose project $COMPOSE_PROJECT (set ALLOW_FOREIGN_CONTAINER=1 to override)"
    fi
}

STAGE=init
RUN_ID=
RUN_STARTED=
on_run_error() {
    local rc=$1 line=$2
    # set -E runs the trap inside $(...) subshells too; only the main shell records the failure.
    if ((BASH_SUBSHELL)); then exit "$rc"; fi
    trap - ERR
    ((DRY_RUN)) && exit "$rc"
    local finished
    finished=$(date +%s)
    status_update '.last_run = {run_id: $id, trigger: $tr, started_at: $s, finished_at: $f, duration_s: ($f - $s), ok: false, stage: $st, error: $e}' \
        --arg id "$RUN_ID" --arg tr "$TRIGGER" --argjson s "${RUN_STARTED:-$finished}" --argjson f "$finished" \
        --arg st "$STAGE" --arg e "${RUN_ERROR:-exit_${rc}_line_$line}" || true
    alert "backup run $RUN_ID failed at stage=$STAGE error=${RUN_ERROR:-exit_${rc}_line_$line}"
    exit "$rc"
}

dump_one() { # <target> -> appends a JSON object to DUMPS_JSON
    local t=$1 c extra=() t0 t1 size sha ver dbname
    c=$(container_of "$t")
    check_container "$c"
    if [[ $t == waf ]]; then
        local x
        for x in $WAF_EXCLUDE_TABLE_DATA; do
            [[ $x =~ ^[a-z_][a-z0-9_]*\.[a-z_][a-z0-9_]*$ ]] || die "WAF_EXCLUDE_TABLE_DATA entries must be schema.table"
            extra+=("--exclude-table-data=$x")
        done
    fi
    ver=$(docker exec "$c" postgres --version | awk '{print $NF}')
    dbname=$(docker exec "$c" sh -c 'printf %s "$POSTGRES_DB"')
    [[ $dbname =~ ^[A-Za-z0-9_]{1,63}$ ]] || die "container $c: unexpected POSTGRES_DB"
    if ((DRY_RUN)); then
        dry "would dump $t from $c (database $dbname, PostgreSQL $ver${extra:+, ${extra[*]}})"
        return 0
    fi
    t0=$(date +%s%N)
    # User and database come from the container's own POSTGRES_USER / POSTGRES_DB (local socket).
    docker exec "$c" sh -c 'exec pg_dump --format=custom --compress=0 --no-password -U "$POSTGRES_USER" -d "$POSTGRES_DB" "$@"' \
        pg_dump "${extra[@]}" > "$STAGING_DIR/.$t.dump.partial"
    # Second opinion: the archive's table of contents must be readable.
    docker exec -i "$c" pg_restore --list < "$STAGING_DIR/.$t.dump.partial" >/dev/null
    mv -f -- "$STAGING_DIR/.$t.dump.partial" "$STAGING_DIR/$t.dump"
    t1=$(date +%s%N)
    size=$(stat -c %s -- "$STAGING_DIR/$t.dump")
    ((size > 0)) || die "dump of $t is empty"
    sha=$(sha256sum -- "$STAGING_DIR/$t.dump" | awk '{print $1}')
    local ms=$(((t1 - t0) / 1000000))
    log "dumped $t: $size bytes in $(fmt_ms "$ms")s"
    DUMPS_JSON=$(jq -c --arg db "$t" --arg file "${t}_${RUN_ID}.dump" --argjson size "$size" --arg sha "$sha" \
        --arg ver "$ver" --arg name "$dbname" --argjson mtime "$(date +%s)" \
        --argjson d "$(fmt_ms "$ms")" \
        '. + [{database: $db, file: $file, size: $size, mtime: $mtime, sha256: $sha, server_version: $ver, db_name: $name, duration_s: $d}]' \
        <<< "$DUMPS_JSON")
}

local_retention() {
    local t f n
    for t in $DUMP_TARGETS; do
        ln -f -- "$STAGING_DIR/$t.dump" "$LOCAL_DIR/${t}_${RUN_ID}.dump"
        chmod 0600 "$LOCAL_DIR/${t}_${RUN_ID}.dump"
        n=0
        while IFS= read -r f; do
            n=$((n + 1))
            if ((n > LOCAL_KEEP)); then rm -f -- "$f"; fi
        done < <(find "$LOCAL_DIR" -maxdepth 1 -type f -name "${t}_*.dump" -printf '%T@ %p\n' | sort -rn | cut -d' ' -f2-)
    done
}

cmd_run() {
    require_cmds find awk ln
    RUN_ID=$(date -u +%Y%m%dT%H%M%SZ)
    RUN_STARTED=$(date +%s)
    trap 'on_run_error $? $LINENO' ERR
    # die() during a real run (missing container, bad setting, ...) is recorded like any failure.
    if ((!DRY_RUN)); then
        pb_on_die() { RUN_ERROR="precondition: ${1:0:160}"; on_run_error 2 0; }
    fi
    if ((DRY_RUN)); then
        log "dry-run: nothing is written, dumped or uploaded"
    else
        take_lock
        install -d -m 0700 "$BACKUP_ROOT" "$STAGING_DIR" "$LOCAL_DIR"
        install -d -m 0700 "$RESTIC_CACHE_DIR"
    fi

    # ---- stage: dump
    STAGE=dump
    DUMPS_JSON='[]'
    if ((!DRY_RUN)); then
        # Nothing stale may ride along into the snapshot (e.g. a target removed from DUMP_TARGETS).
        find "$STAGING_DIR" -mindepth 1 -maxdepth 1 -exec rm -rf -- {} +
    fi
    local t
    for t in $DUMP_TARGETS; do dump_one "$t"; done
    if ((!DRY_RUN)); then
        (cd "$STAGING_DIR" && sha256sum -- *.dump > MANIFEST.sha256)
        jq -n --arg id "$RUN_ID" --arg host "$BACKUP_HOST" --argjson at "$RUN_STARTED" --argjson dumps "$DUMPS_JSON" \
            '{schema: 1, run_id: $id, host: $host, created_at: $at, dumps: $dumps}' > "$STAGING_DIR/manifest.json"
        local_retention
        status_update '.last_backup_ok = $now | .dumps = $d' --argjson d "$DUMPS_JSON"
    fi

    # ---- stage: offsite (one snapshot: staging + config paths)
    STAGE=offsite
    local -a paths=("$STAGING_DIR") excludes=() p
    local missing=0
    for p in $BACKUP_PATHS; do
        [[ $p == /* ]] || die "BACKUP_PATHS entries must be absolute"
        if [[ -e $p ]]; then paths+=("$p"); else warn "backup path $p does not exist; skipped"; missing=$((missing + 1)); fi
    done
    while IFS= read -r p; do excludes+=(--exclude "$p"); done < <(forbidden_paths)
    for p in $BACKUP_EXCLUDES; do excludes+=(--exclude "$p"); done
    # Refuse if a forbidden file sits inside a backed-up directory and resolves elsewhere than the
    # exclude pattern can see (symlinked directories): restic stores the path as given.
    local fp bp
    while IFS= read -r fp; do
        for bp in "${paths[@]}"; do
            [[ $(readlink -f -- "$bp") == "$fp" ]] && die "a backup path IS a repository secret ($bp); remove it from BACKUP_PATHS"
        done
    done < <(forbidden_paths)
    local -a tags=(--tag platform --tag "run:$RUN_ID" --tag "trigger:$TRIGGER")
    [[ -z $DEPLOY_TAG ]] || tags+=(--tag "deploy:$DEPLOY_TAG")
    if ((DRY_RUN)); then
        dry "would back up ${#paths[@]} paths with ${#excludes[@]} exclude args, tags platform run:$RUN_ID trigger:$TRIGGER, host $BACKUP_HOST"
        restic_run backup --dry-run --host "$BACKUP_HOST" "${tags[@]}" "${excludes[@]}" "${paths[@]}" >&2
        STAGE=forget
        do_forget 0
        trap - ERR
        log "dry-run finished"
        return 0
    fi
    local o0 o1 rc=0 out snap
    o0=$(date +%s)
    out=$(restic_run backup --json --host "$BACKUP_HOST" "${tags[@]}" "${excludes[@]}" "${paths[@]}") || rc=$?
    o1=$(date +%s)
    snap=$(jq -r 'select(.message_type == "summary") | .snapshot_id // empty' <<< "$out" 2>/dev/null | tail -n1)
    local added packed total_files
    added=$(jq -r 'select(.message_type == "summary") | .data_added // 0' <<< "$out" 2>/dev/null | tail -n1)
    packed=$(jq -r 'select(.message_type == "summary") | .data_added_packed // .data_added // 0' <<< "$out" 2>/dev/null | tail -n1)
    total_files=$(jq -r 'select(.message_type == "summary") | .total_files_processed // 0' <<< "$out" 2>/dev/null | tail -n1)
    if ((rc != 0)); then
        RUN_ERROR=$(restic_error "$rc")
        false
    fi
    [[ $snap =~ ^[0-9a-f]{64}$ ]] || { RUN_ERROR=no_snapshot_id; false; }
    log "offsite snapshot ${snap:0:8}: $total_files files, ${added:-0} bytes new (${packed:-0} bytes uploaded after compression), $((o1 - o0))s"
    status_update '.last_offsite_ok = $now | .last_offsite_snapshot = $snap | .last_offsite_duration_s = $d | .last_offsite_bytes_added = $add | .last_offsite_bytes_uploaded = $up | .missing_paths = $miss' \
        --arg snap "${snap:0:8}" --argjson d "$((o1 - o0))" --argjson add "${added:-0}" --argjson up "${packed:-0}" --argjson miss "$missing"

    # ---- stage: forget (+ prune in the daily slot)
    STAGE=forget
    local prune=0
    if [[ $PRUNE_EVERY_RUN == 1 || $(date +%H) == "$PRUNE_HOUR" ]]; then prune=1; fi
    rc=0
    do_forget "$prune" || rc=$?
    if ((rc != 0)); then RUN_ERROR=$(restic_error "$rc"); false; fi
    if ((prune)); then
        status_update '.last_forget_ok = $now | .last_prune_ok = $now'
    else
        status_update '.last_forget_ok = $now'
    fi

    STAGE="done"
    trap - ERR
    unset -f pb_on_die
    local finished
    finished=$(date +%s)
    status_update '.last_run = {run_id: $id, trigger: $tr, started_at: $s, finished_at: $f, duration_s: ($f - $s), ok: true, stage: "done", error: null, missing_paths: $miss}
                   | .retention = {hourly: $h, daily: $dd, weekly: $w, monthly: $m, local_keep: $lk}' \
        --arg id "$RUN_ID" --arg tr "$TRIGGER" --argjson s "$RUN_STARTED" --argjson f "$finished" --argjson miss "$missing" \
        --argjson h "$KEEP_HOURLY" --argjson dd "$KEEP_DAILY" --argjson w "$KEEP_WEEKLY" --argjson m "$KEEP_MONTHLY" --argjson lk "$LOCAL_KEEP"
    log "run $RUN_ID ok in $((finished - RUN_STARTED))s (snapshot ${snap:0:8}, prune=$prune)"
}

case $MODE in
    init) cmd_init ;;
    snapshots) cmd_snapshots ;;
    check) cmd_check ;;
    prune) cmd_prune ;;
    run) cmd_run ;;
esac
