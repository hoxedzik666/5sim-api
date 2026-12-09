-- PROPOSED — not deployed (D9). One-time setup of the read-only monitoring role on WAF-DB (owner
-- step; re-runnable; run AFTER panels-migrate has created schema `waf`). The overlay mounts
-- waf_db_monitor_password into `waf-db`. Run as the superuser `waf`:
--
--   docker compose --env-file infra/platform.env -f infra/compose.yml -f infra/compose.monitoring.yml \
--     exec -T waf-db sh -c 'psql -v ON_ERROR_STOP=1 -X -q -U waf -d waf' \
--     < infra/monitoring/integration/waf-monitor-role.sql
--
-- Column-level SELECT only on what infra/monitoring/postgres-exporter/waf-queries.yml reads:
-- waf.events (ts, received_at, app, mode, action, would, rule_ids) and waf.published_snapshots
-- (serial, expires_at). client_ip, path, host, request_id, matches, payload ids, payloads,
-- ip_reputation, users and audit stay unreadable. Follow-up for the panels stream: add the same
-- grants to panels/waf_panel/grants.py (role waf_monitor) so a schema rebuild re-applies them.
\set VERBOSITY terse
\set SHOW_CONTEXT never
SET log_statement = 'none';
SET log_min_error_statement = 'panic';
SET log_error_verbosity = 'terse';
DO $monitor$
DECLARE
    pw text;
BEGIN
    pw := rtrim(pg_read_file('/run/secrets/waf_db_monitor_password'), E'\r\n');
    IF pw IS NULL OR length(pw) < 16 THEN
        RAISE EXCEPTION 'secret waf_db_monitor_password is empty or shorter than 16 characters';
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'waf_monitor') THEN
        EXECUTE format('ALTER ROLE waf_monitor WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L', pw);
    ELSE
        EXECUTE format('CREATE ROLE waf_monitor WITH LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS PASSWORD %L', pw);
    END IF;
    pw := NULL;
END
$monitor$;
ALTER ROLE waf_monitor CONNECTION LIMIT 3;
ALTER ROLE waf_monitor SET default_transaction_read_only = on;
ALTER ROLE waf_monitor SET statement_timeout = '5s';
ALTER ROLE waf_monitor SET lock_timeout = '1s';
GRANT pg_monitor TO waf_monitor;
GRANT CONNECT ON DATABASE waf TO waf_monitor;
GRANT USAGE ON SCHEMA waf TO waf_monitor;
GRANT SELECT (ts, received_at, app, mode, action, would, rule_ids) ON waf.events TO waf_monitor;
GRANT SELECT (serial, expires_at) ON waf.published_snapshots TO waf_monitor;
