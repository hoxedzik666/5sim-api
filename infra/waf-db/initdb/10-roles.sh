#!/usr/bin/env bash
# PROPOSED — not deployed; see .docs/architecture/INFRA_V2_CONTRACTS.md section 3.
# waf-db init script, mounted read-only at /docker-entrypoint-initdb.d/ (infra/compose.yml). The
# postgres image runs it ONCE, as uid 70, while initialising an EMPTY data volume (temporary server
# on the unix socket only). It is never run again on a volume that already has data.
#
# Creates the LOGIN roles waf_panel, waf_publisher, event_sink and infra_admin with passwords from
# their Compose secret files and nothing else: no superuser/createdb/createrole/replication/bypassrls,
# no grants, no schemas. Schemas and grants are panels-migrate's job (run as the owner `waf`).
#
# How the passwords stay out of argv, the environment and logs:
#  - the server itself reads each file with pg_read_file() (the superuser `waf` may read absolute
#    paths; the server runs as uid 70 like this script), so the value never passes through psql,
#    bash variables, argv or the environment;
#  - CREATE ROLE is built with format('%I ... %L') inside a DO block (identifier and literal
#    quoting, so any character in a password is safe) and run with EXECUTE;
#  - the session turns statement logging off and error statements/context out of the server log,
#    and psql runs with VERBOSITY terse / SHOW_CONTEXT never, so even a failing statement is not
#    echoed. Error messages name the role or secret file, never the value.
#
# Works whether the entrypoint executes this file (mode 0755) or sources it (mode lost on checkout):
# all work happens in a subshell function, so `set` options never leak into the entrypoint.
#
# If this script fails, the entrypoint stops, but the data directory already exists and the next
# start SKIPS init scripts. Recovery (owner): fix the secret file, then either run this script by hand
# in the container (`docker compose exec waf-db bash /docker-entrypoint-initdb.d/10-roles.sh`; roles
# that already exist are skipped) or - only while waf-db holds no data - recreate the empty volume.

waf_db_create_roles() (
    set -Eeuo pipefail

    local secret_dir=/run/secrets
    local s
    for s in waf_panel_db_password waf_publisher_db_password event_sink_db_password infra_admin_db_password; do
        if [[ ! -f "$secret_dir/$s" || ! -r "$secret_dir/$s" || ! -s "$secret_dir/$s" ]]; then
            echo "10-roles.sh: secret $s is missing, unreadable or empty" >&2
            return 1
        fi
    done

    # Same connection as the image's docker_process_sql: unix socket, superuser, target database.
    PGHOST='' PGHOSTADDR='' psql -v ON_ERROR_STOP=1 -X -q \
        --username "${POSTGRES_USER:?}" --dbname "${POSTGRES_DB:?}" --no-password <<'SQL'
\set VERBOSITY terse
\set SHOW_CONTEXT never
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
SET log_error_verbosity = 'terse';
DO $roles$
DECLARE
    r record;
    pw text;
BEGIN
    FOR r IN
        SELECT * FROM (VALUES
            ('waf_panel',     'waf_panel_db_password'),
            ('waf_publisher', 'waf_publisher_db_password'),
            ('event_sink',    'event_sink_db_password'),
            ('infra_admin',   'infra_admin_db_password')
        ) AS t(role_name, secret_name)
    LOOP
        IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r.role_name) THEN
            RAISE NOTICE 'role % already exists, left unchanged', r.role_name;
            CONTINUE;
        END IF;
        pw := rtrim(pg_read_file('/run/secrets/' || r.secret_name), E'\r\n');
        IF pw IS NULL OR length(pw) < 16 THEN
            RAISE EXCEPTION 'secret % is empty or shorter than 16 characters', r.secret_name;
        END IF;
        EXECUTE format(
            'CREATE ROLE %I WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L',
            r.role_name, pw);
        pw := NULL;
        RAISE NOTICE 'role % created', r.role_name;
    END LOOP;
END
$roles$;
SQL
)

waf_db_create_roles
