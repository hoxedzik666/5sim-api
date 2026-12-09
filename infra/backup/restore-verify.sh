#!/usr/bin/env bash
# PROPOSED — not deployed; see .docs/operations/backup-and-restore.md (owner decision D10).
#
# Automated restore verification: proves the newest off-site snapshot restores, and measures how
# long it takes (RTO evidence). NEVER restores over live data: everything goes into a scratch
# directory and into throwaway PostgreSQL containers without any network, which are removed again.
#
#   restore-verify.sh [--snapshot <id>] [--targets "hub waf"]
#
# Steps:
#   1. pick the newest snapshot of this host tagged `platform` (or --snapshot)
#   2. fail if the restic password file, the backup env file or the S3 credentials file is in it
#   3. restic restore into $VERIFY_WORK_DIR/<run> (0700; whole snapshot when VERIFY_CONFIG=1,
#      otherwise only the dump staging directory)
#   4. sha256sum -c of the snapshot's MANIFEST.sha256 against the restored dumps
#   5. per dump: throwaway postgres (VERIFY_IMAGE, --network none, unique name), pg_restore
#      --exit-on-error --single-transaction, checks: required tables present and non-empty,
#      exactly one alembic revision per tree, append-only audit triggers present and enabled, and
#      a probe that the trigger really rejects an UPDATE
#   6. counts of restored configuration files per backed-up path (names and contents never shown)
#   7. status.json `last_restore` (+ `last_restore_test` on success, RESTORE_TEST_STAMP touched,
#      so infra/host/platform-status.sh reports it unchanged) and the textfile metrics
#   8. cleanup (containers with -v, scratch directory) - also on failure
set -Eeuo pipefail
umask 077

SELF_DIR=$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)
# shellcheck source=lib/common.sh
. "$SELF_DIR/lib/common.sh"
# shellcheck source=lib/pgverify.sh
. "$SELF_DIR/lib/pgverify.sh"
PB_MODE=restore-verify

SNAPSHOT=
TARGETS=
while (($#)); do
    case $1 in
        --snapshot) SNAPSHOT=${2:-}; shift 2 ;;
        --targets) TARGETS=${2:-}; shift 2 ;;
        -h | --help) sed -n '4,25p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) echo "usage: restore-verify.sh [--snapshot <id>] [--targets \"hub waf\"]" >&2; exit 2 ;;
    esac
done

load_env_file
apply_defaults
require_cmds docker jq sha256sum flock find "$RESTIC_BIN"
require_repo_config
TARGETS=${TARGETS:-$DUMP_TARGETS}
for t in $TARGETS; do [[ $t == hub || $t == waf ]] || die "--targets accepts hub and waf"; done
[[ -z $SNAPSHOT || $SNAPSHOT =~ ^[0-9a-f]{8,64}$ ]] || die "--snapshot must be a hex snapshot id"

ms_now() { date +%s%N | cut -c1-13; }
fmt_ms() { printf '%d.%03d' "$(($1 / 1000))" "$(($1 % 1000))"; }

RUN_ID=$(date -u +%Y%m%dt%H%M%Sz)
WORK=$VERIFY_WORK_DIR/$RUN_ID
STARTED_CONTAINERS=()
STAGE=init
cleanup() {
    local c
    for c in "${STARTED_CONTAINERS[@]}"; do pgv_stop "$c"; done
    # Restored files include secrets: never leave them behind.
    [[ -n $WORK && -d $WORK ]] && rm -rf --one-file-system -- "$WORK"
    return 0
}
trap cleanup EXIT

take_lock

# Stale throwaway containers of an interrupted earlier run: ours only (label AND name prefix).
while IFS= read -r stale; do
    [[ -n $stale ]] || continue
    warn "removing stale restore-verify container $stale"
    pgv_stop "$stale"
done < <(docker ps -a --filter label=platform.backup=restore-verify --filter "name=^/${VERIFY_PREFIX}-" --format '{{.Names}}')

T_START=$(ms_now)
STARTED_AT=$(date +%s)
DBS_JSON='[]'
FAILURES=()

fail_and_record() { # <error code>
    local err=$1 finished
    finished=$(date +%s)
    status_update '.last_restore = {run_id: $id, snapshot: $snap, started_at: $s, finished_at: $f, duration_s: (($f - $s)), ok: false, stage: $st, error: $e, databases: $dbs}' \
        --arg id "$RUN_ID" --arg snap "${SNAPSHOT:0:8}" --argjson s "$STARTED_AT" --argjson f "$finished" \
        --arg st "$STAGE" --arg e "$err" --argjson dbs "$DBS_JSON" || true
    alert "restore verification failed at stage=$STAGE error=$err snapshot=${SNAPSHOT:0:8}"
    exit 1
}
# Only the main shell records the failure (set -E also runs the trap inside $(...) subshells).
# shellcheck disable=SC2154 # rc is assigned inside the trap string
trap 'rc=$?; if ((BASH_SUBSHELL)); then exit "$rc"; fi; trap - ERR; fail_and_record "exit_${rc}_line_$LINENO"' ERR
pb_on_die() { trap - ERR; fail_and_record "precondition: ${1:0:160}"; }

# ---- 1. snapshot
STAGE=snapshot
if [[ -z $SNAPSHOT ]]; then
    SNAPSHOT=$(restic_run snapshots --json --host "$BACKUP_HOST" --tag platform | jq -r 'sort_by(.time) | last | .id // empty')
    [[ -n $SNAPSHOT ]] || fail_and_record no_snapshot
fi
SNAP_JSON=$(restic_run snapshots --json --host "$BACKUP_HOST" --tag platform "$SNAPSHOT" 2>/dev/null) || SNAP_JSON='[]'
SNAP_TIME=$(jq -r '.[0].time // empty' <<< "$SNAP_JSON")
SNAPSHOT_FULL=$(jq -r '.[0].id // empty' <<< "$SNAP_JSON")
[[ $SNAPSHOT_FULL =~ ^[0-9a-f]{64}$ ]] || fail_and_record snapshot_not_found
SNAPSHOT=$SNAPSHOT_FULL
log "verifying snapshot ${SNAPSHOT:0:8} taken $SNAP_TIME"

# ---- 2. the repository's own secrets must not be inside
STAGE=forbidden_paths
LISTING=$(restic_run ls --json "$SNAPSHOT" | jq -r 'select(.path != null) | .path')
while IFS= read -r fp; do
    [[ -n $fp ]] || continue
    if grep -Fxq -- "$fp" <<< "$LISTING"; then fail_and_record "repository_secret_in_snapshot"; fi
done < <(forbidden_paths)
log "no repository secret (password file, env file, credentials file) in the snapshot"

# ---- 3. restore into scratch
STAGE=restic_restore
install -d -m 0700 "$VERIFY_WORK_DIR"
install -d -m 0700 "$WORK"
include=()
[[ $VERIFY_CONFIG == 1 ]] || include=(--include "$STAGING_DIR")
T0=$(ms_now)
restic_run restore "$SNAPSHOT" --target "$WORK" "${include[@]}" >&2
RESTIC_MS=$(($(ms_now) - T0))
log "restic restore finished in $(fmt_ms "$RESTIC_MS")s"

# ---- 4. checksums of the dumps against the snapshot's manifest
STAGE=checksum
DUMP_DIR=$WORK$STAGING_DIR
[[ -f $DUMP_DIR/MANIFEST.sha256 ]] || fail_and_record manifest_missing
(cd "$DUMP_DIR" && sha256sum --check --strict --quiet MANIFEST.sha256) || fail_and_record checksum_mismatch
log "sha256 of every restored dump equals MANIFEST.sha256 recorded at backup time"

# ---- 5. each dump into a throwaway postgres
STAGE=pg_restore
PGV_RUNNER=pgv_exec_throwaway
for t in $TARGETS; do
    f=$DUMP_DIR/$t.dump
    [[ -f $f ]] || { FAILURES+=("dump_missing:$t"); continue; }
    name="$VERIFY_PREFIX-$t-$RUN_ID-$RANDOM"
    STARTED_CONTAINERS+=("$name")
    T0=$(ms_now)
    pgv_start "$name" "$VERIFY_IMAGE" || { FAILURES+=("pg_start:$t"); continue; }
    START_MS=$(($(ms_now) - T0))
    T0=$(ms_now)
    rok=true
    pgv_restore_throwaway "$name" "$f" || rok=false
    RESTORE_MS=$(($(ms_now) - T0))
    log "$t: pg_restore $([[ $rok == true ]] && echo ok || echo FAILED) in $(fmt_ms "$RESTORE_MS")s (container start $(fmt_ms "$START_MS")s)"
    PGV_CONTAINER=$name
    cok=false probe=false
    counts='{}' fails=
    if [[ $rok == true ]]; then
        if pgv_check "$t" verify; then cok=true; fi
        counts=$PGV_COUNTS_JSON
        fails=$PGV_FAILURES
        if pgv_append_only_fires "$t" verify; then probe=true; fi
    fi
    [[ $rok == true ]] || FAILURES+=("pg_restore:$t")
    [[ $cok == true || $rok == false ]] || FAILURES+=("checks:$t:${fails// /,}")
    [[ $probe == true || $rok == false ]] || FAILURES+=("append_only_probe:$t")
    sha=$(sha256sum -- "$f" | awk '{print $1}')
    DBS_JSON=$(jq -c --arg db "$t" --argjson size "$(stat -c %s -- "$f")" --arg sha "$sha" \
        --argjson restore_ok "$rok" --argjson checks_ok "$cok" --argjson probe "$probe" \
        --argjson counts "$counts" --arg fails "$fails" \
        --argjson rs "$(fmt_ms "$RESTORE_MS")" --argjson ss "$(fmt_ms "$START_MS")" \
        '. + [{database: $db, size: $size, sha256: $sha, restore_ok: $restore_ok, checks_ok: $checks_ok,
               append_only_probe_ok: $probe, row_counts: $counts, failures: ($fails | split(" ") | map(select(. != ""))),
               pg_restore_s: $rs, container_start_s: $ss}]' <<< "$DBS_JSON")
    pgv_stop "$name"
done

# ---- 6. configuration files restored (counts only)
STAGE=config
CONFIG_JSON='[]'
if [[ $VERIFY_CONFIG == 1 ]]; then
    for p in $BACKUP_PATHS; do
        grep -Fxq -- "$p" <<< "$LISTING" || continue   # path was not in this snapshot
        n=$(find "$WORK$p" \( -type f -o -type l \) 2>/dev/null | wc -l)
        CONFIG_JSON=$(jq -c --arg p "$p" --argjson n "$n" '. + [{path: $p, files: $n}]' <<< "$CONFIG_JSON")
        log "config $p: $n file(s) restored"
    done
fi

# ---- 7. result
STAGE=record
unset -f pb_on_die
TOTAL_MS=$(($(ms_now) - T_START))
FINISHED_AT=$(date +%s)
OK=true
((${#FAILURES[@]} == 0)) || OK=false
trap - ERR
status_update '.last_restore = {run_id: $id, snapshot: $snap, snapshot_time: $stime, started_at: $s, finished_at: $f,
                 duration_s: $total, restic_restore_s: $rr, ok: $ok, stage: "done",
                 error: (if $ok then null else $err end), databases: $dbs, config: $cfg}
               | if $ok then .last_restore_test = $f | .last_restore_duration_s = $total else . end' \
    --arg id "$RUN_ID" --arg snap "${SNAPSHOT:0:8}" --arg stime "$SNAP_TIME" --argjson s "$STARTED_AT" \
    --argjson f "$FINISHED_AT" --argjson total "$(fmt_ms "$TOTAL_MS")" --argjson rr "$(fmt_ms "$RESTIC_MS")" \
    --argjson ok "$OK" --arg err "${FAILURES[*]:-}" --argjson dbs "$DBS_JSON" --argjson cfg "$CONFIG_JSON"
if [[ $OK == true ]]; then
    if [[ -n $RESTORE_TEST_STAMP && -d $(dirname "$RESTORE_TEST_STAMP") ]]; then touch -- "$RESTORE_TEST_STAMP"; fi
    log "restore verification OK: snapshot ${SNAPSHOT:0:8} in $(fmt_ms "$TOTAL_MS")s total (restic restore $(fmt_ms "$RESTIC_MS")s)"
    exit 0
fi
alert "restore verification FAILED for snapshot ${SNAPSHOT:0:8}: ${FAILURES[*]}"
exit 1
