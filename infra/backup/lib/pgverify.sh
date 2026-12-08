# shellcheck shell=bash
# PROPOSED — not deployed; see .docs/operations/backup-and-restore.md.
# Restore checks for a logical dump, shared by infra/backup/restore-verify.sh and
# scripts/restore_test.sh. Sourced, never run. Needs: docker. Prints table names and row counts
# only (never row contents).
#
# Two ways to run the SQL, chosen by the caller through PGV_RUNNER (a function name):
#   pgv_exec_throwaway  - a throwaway postgres container (no network) started by pgv_start
#   anything else       - caller-defined, e.g. psql inside the live container for scratch databases

# Expected key tables (schema-qualified for waf-db) and append-only triggers per target. Tables in
# *_REQUIRED_TABLES must exist and hold at least one row; the INFO tables are only reported.
PGV_HUB_INFO_TABLES="users roles products stock_items delivery_links audit_events alembic_version"
PGV_WAF_INFO_TABLES="waf.users waf.audit_events waf.config_versions waf.publish_requests waf.published_snapshots waf.events waf.payloads waf.ip_reputation waf.alembic_version infra.users infra.audit_events infra.onboarding_requests infra.alembic_version"
# schema.table:trigger
PGV_HUB_TRIGGERS="public.audit_events:audit_events_append_only"
PGV_WAF_TRIGGERS="waf.audit_events:audit_events_append_only waf.config_versions:config_versions_append_only waf.published_snapshots:published_snapshots_append_only infra.audit_events:audit_events_append_only"

PGV_IDENT_RE='^[a-z_][a-z0-9_]{0,62}$'

pgv_log() { printf '%s\n' "$*" >&2; }

# Split "schema.table" (or "table" -> public) into PGV_S / PGV_T, validated identifiers.
pgv_split() {
    local name=$1
    if [[ $name == *.* ]]; then PGV_S=${name%%.*}; PGV_T=${name#*.}; else PGV_S=public; PGV_T=$name; fi
    [[ $PGV_S =~ $PGV_IDENT_RE && $PGV_T =~ $PGV_IDENT_RE ]] || { pgv_log "invalid table name: $name"; return 1; }
}

# ---------------------------------------------------------------- throwaway container
# pgv_start <container-name> <image>: postgres with NO network (loopback only), trust auth inside
# the container, labelled so a stale one can be found. Waits until the final server accepts TCP on
# 127.0.0.1 (the image's init-time server listens on the socket only).
pgv_start() {
    local name=$1 image=$2 i
    docker run -d --name "$name" --network none \
        --label platform.backup=restore-verify \
        --security-opt no-new-privileges:true \
        --memory 1g --pids-limit 256 \
        -e POSTGRES_HOST_AUTH_METHOD=trust -e POSTGRES_DB=verify \
        "$image" >/dev/null
    for i in $(seq 1 120); do
        if docker exec "$name" pg_isready -q -h 127.0.0.1 -U postgres -d verify 2>/dev/null; then return 0; fi
        sleep 0.5
    done
    pgv_log "throwaway postgres $name did not become ready"
    return 1
}

pgv_stop() { docker rm -f -v "$1" >/dev/null 2>&1 || true; }

PGV_CONTAINER=
pgv_exec_throwaway() { # <db> <sql>
    docker exec -i "$PGV_CONTAINER" psql -X -q -v ON_ERROR_STOP=1 -U postgres -d "$1" -At -c "$2"
}

# pgv_restore_throwaway <container> <dump file>: whole dump in one transaction, stop at the first
# error, no owners/ACLs (the roles do not exist in the throwaway server).
pgv_restore_throwaway() {
    docker exec -i "$1" pg_restore --exit-on-error --single-transaction --no-owner --no-acl \
        -U postgres -d verify < "$2"
}

# ---------------------------------------------------------------- checks
# pgv_check <target hub|waf> <db>: uses $PGV_RUNNER <db> <sql>. Returns 0 when every check passes.
# Sets PGV_COUNTS_JSON (object table -> count, -1 = missing) and PGV_FAILURES (space-separated).
pgv_check() {
    local target=$1 db=$2 info required triggers name count ok=0
    PGV_COUNTS_JSON='{}'
    PGV_FAILURES=
    case $target in
        hub) info=$PGV_HUB_INFO_TABLES; required=${HUB_REQUIRED_TABLES:-"alembic_version roles users audit_events"}; triggers=$PGV_HUB_TRIGGERS ;;
        waf) info=$PGV_WAF_INFO_TABLES; required=${WAF_REQUIRED_TABLES:-"waf.alembic_version infra.alembic_version waf.users"}; triggers=$PGV_WAF_TRIGGERS ;;
        *) pgv_log "unknown target $target"; return 2 ;;
    esac
    local -A seen=()
    for name in $required $info; do
        [[ -n ${seen[$name]:-} ]] && continue
        seen[$name]=1
        pgv_split "$name" || return 2
        if [[ $($PGV_RUNNER "$db" "SELECT to_regclass('\"$PGV_S\".\"$PGV_T\"') IS NOT NULL") == t ]]; then
            count=$($PGV_RUNNER "$db" "SELECT count(*) FROM \"$PGV_S\".\"$PGV_T\"") || count=-2
        else
            count=-1
        fi
        [[ $count =~ ^-?[0-9]+$ ]] || count=-2   # -2 = query failed
        PGV_COUNTS_JSON=$(jq -c --arg k "$name" --argjson v "$count" '. + {($k): $v}' <<< "$PGV_COUNTS_JSON")
        case $count in -1) printf '  %-28s missing\n' "$name" >&2 ;; -2) printf '  %-28s query failed\n' "$name" >&2 ;; *) printf '  %-28s %s\n' "$name" "$count" >&2 ;; esac
    done
    for name in $required; do
        count=$(jq -r --arg k "$name" '.[$k]' <<< "$PGV_COUNTS_JSON")
        if ((count < 0)); then PGV_FAILURES+=" missing:$name"; ok=1
        elif ((count < 1)); then PGV_FAILURES+=" empty:$name"; ok=1; fi
    done
    # alembic_version must hold exactly one revision per migration tree.
    local av
    for av in $required; do
        [[ $av == alembic_version || $av == *.alembic_version ]] || continue
        count=$(jq -r --arg k "$av" '.[$k]' <<< "$PGV_COUNTS_JSON")
        [[ $count == 1 ]] || { PGV_FAILURES+=" alembic_rows:$av=$count"; ok=1; }
    done
    # Append-only triggers: present and enabled (pg_trigger.tgenabled 'D' = disabled).
    local spec tbl trg
    for spec in $triggers; do
        tbl=${spec%%:*}
        trg=${spec#*:}
        pgv_split "$tbl" || return 2
        [[ $trg =~ $PGV_IDENT_RE ]] || return 2
        count=$($PGV_RUNNER "$db" "SELECT count(*) FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = '$PGV_S' AND c.relname = '$PGV_T' AND t.tgname = '$trg' AND NOT t.tgisinternal AND t.tgenabled <> 'D'")
        if [[ $count == 1 ]]; then
            printf '  trigger %-50s present\n' "$tbl.$trg" >&2
        else
            printf '  trigger %-50s MISSING\n' "$tbl.$trg" >&2
            PGV_FAILURES+=" trigger:$tbl.$trg"
            ok=1
        fi
    done
    PGV_FAILURES=${PGV_FAILURES# }
    return "$ok"
}

# pgv_append_only_fires <target> <db>: in a throwaway database only - tries a no-op UPDATE of one
# audit row inside a rolled-back block and requires the append-only trigger to reject it. Skipped
# (returns 0) for an empty table: a row trigger cannot fire on zero rows.
pgv_append_only_fires() {
    local target=$1 db=$2 tbl
    case $target in hub) tbl=public.audit_events ;; waf) tbl=waf.audit_events ;; *) return 2 ;; esac
    pgv_split "$tbl" || return 2
    local n
    n=$($PGV_RUNNER "$db" "SELECT count(*) FROM \"$PGV_S\".\"$PGV_T\"")
    ((n > 0)) || { printf '  append-only probe on %s skipped (empty table)\n' "$tbl" >&2; return 0; }
    if $PGV_RUNNER "$db" "DO \$pgv\$ BEGIN
          BEGIN
            UPDATE \"$PGV_S\".\"$PGV_T\" SET id = id WHERE id = (SELECT min(id) FROM \"$PGV_S\".\"$PGV_T\");
          EXCEPTION WHEN OTHERS THEN
            IF SQLERRM LIKE '%append-only%' THEN RETURN; END IF;
            RAISE;
          END;
          RAISE EXCEPTION 'pgv: append-only trigger did not fire';
        END \$pgv\$;" >/dev/null; then
        printf '  append-only probe on %s: UPDATE rejected by the trigger\n' "$tbl" >&2
        return 0
    fi
    printf '  append-only probe on %s FAILED\n' "$tbl" >&2
    return 1
}
