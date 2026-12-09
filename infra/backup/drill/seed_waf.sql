-- DRILL ONLY: synthetic rows for waf-db schemas waf + infra (after `python -m panels.migrate`).
-- Documentation-range IPs (192.0.2.0/24, 198.51.100.0/24), placeholder hashes, no real data.
BEGIN;
INSERT INTO waf.users (email, password_hash, role) VALUES
  ('owner@example.invalid', 'scrypt:drill$' || md5('o'), 'owner'),
  ('ops@example.invalid', 'scrypt:drill$' || md5('p'), 'operator');
INSERT INTO infra.users (email, password_hash, role) VALUES ('owner@example.invalid', 'scrypt:drill$' || md5('i'), 'owner');
INSERT INTO waf.audit_events (actor_label, action, target) SELECT 'drill', 'config.save', 'cfg-' || i FROM generate_series(1, 400) i;
INSERT INTO infra.audit_events (actor_label, action, target) SELECT 'drill', 'restart', 'svc-' || i FROM generate_series(1, 50) i;
INSERT INTO waf.config_versions (created_by_label, apps, settings, weakening, changes)
SELECT 'drill', jsonb_build_object('hub', jsonb_build_object('mode', 'monitor')), jsonb_build_object('tarpit', true), false, '[]'::jsonb
FROM generate_series(1, 30) i;
INSERT INTO waf.publish_requests (requested_by_label, config_version_id, weakening, stepup, changes, status)
SELECT 'drill', (SELECT min(id) FROM waf.config_versions) + i - 1, false, false, '[]'::jsonb, 'published' FROM generate_series(1, 30) i;
INSERT INTO waf.published_snapshots (serial, config_version_id, reason, key_id, issued_at, expires_at, sha256)
SELECT i, (SELECT min(id) FROM waf.config_versions) + i - 1, 'publish', 'kdrill', now(), now() + interval '72 hours', md5('s' || i) || md5('t' || i)
FROM generate_series(1, 30) i;
INSERT INTO waf.ip_reputation (ip, first_seen, last_seen) SELECT ('198.51.100.' || i)::inet, now(), now() FROM generate_series(1, 200) i;
INSERT INTO waf.events (stream_id, ts, schema, mode, action)
SELECT i || '-0', now() - (i || ' seconds')::interval, 2, 'monitor', 'log' FROM generate_series(1, 20000) i;
INSERT INTO waf.payloads (id, rule, category, target, stage, first_seen, last_seen, count)
SELECT left(md5('p' || i), 16), 'WAF-1001', 'sqli', 'args', 'experimental', now(), now(), i FROM generate_series(1, 500) i;
INSERT INTO infra.onboarding_requests (created_by_label, app_id, image, port, health_path, hosts, public_paths, needs_egress, needs_database, cpu_milli, memory_mb, pids, subnet_slot)
VALUES ('drill', 'demo', 'demo:1', 8000, '/healthz', '[]', '[]', false, false, 500, 256, 128, 1);
COMMIT;
