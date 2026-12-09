-- PROPOSED — not deployed (D9). One-time setup of the read-only monitoring role on the HUB database
-- (owner step; re-runnable). Needs the overlay (infra/compose.monitoring.yml mounts the secret
-- hub_db_monitor_password into `db`). Run as the hub superuser over the container's unix socket:
--
--   docker compose --env-file infra/platform.env -f infra/compose.yml -f infra/compose.monitoring.yml \
--     exec -T db sh -c 'psql -v ON_ERROR_STOP=1 -X -q -U "$POSTGRES_USER" -d "$POSTGRES_DB"' \
--     < infra/monitoring/integration/hub-monitor-role.sql
--
-- The password never passes through psql, argv, Env or logs: the server reads the secret file itself
-- (pg_read_file, superuser) inside a DO block with statement logging off (same pattern as
-- infra/waf-db/initdb/10-roles.sh). Grants: pg_monitor (server statistics) + column-level SELECT on
-- exactly the columns the custom queries read (infra/monitoring/postgres-exporter/hub-queries.yml).
-- jobs.params / result / error, stock payloads, tokens and every other table stay unreadable.
\set VERBOSITY terse
\set SHOW_CONTEXT never
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
SET log_error_verbosity = 'terse';
DO $monitor$
DECLARE
    pw text;
BEGIN
    pw := rtrim(pg_read_file('/run/secrets/hub_db_monitor_password'), E'\r\n');
    IF pw IS NULL OR length(pw) < 16 THEN
        RAISE EXCEPTION 'secret hub_db_monitor_password is empty or shorter than 16 characters';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'hub_monitor') THEN
        EXECUTE format('ALTER ROLE hub_monitor WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L', pw);
    ELSE
        EXECUTE format('CREATE ROLE hub_monitor WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L', pw);
    END IF;
    pw := NULL;
END
$monitor$;
ALTER ROLE hub_monitor CONNECTION LIMIT 3;
ALTER ROLE hub_monitor SET default_transaction_read_only = on;
ALTER ROLE hub_monitor SET statement_timeout = '5s';
ALTER ROLE hub_monitor SET lock_timeout = '1s';
GRANT pg_monitor TO hub_monitor;
SELECT format('GRANT CONNECT ON DATABASE %I TO hub_monitor', current_database()) \gexec
GRANT USAGE ON SCHEMA public TO hub_monitor;
GRANT SELECT (type, status, queued_at, finished_at) ON public.jobs TO hub_monitor;
GRANT SELECT (enabled, next_run_at) ON public.schedules TO hub_monitor;
