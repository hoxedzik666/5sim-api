-- DRILL ONLY: synthetic rows for the hub schema (after `flask db upgrade`). No real data, no real secrets:
-- payload_enc / result_enc hold random-looking placeholders, hashes are md5 of counters.
BEGIN;
INSERT INTO users (email, display_name, password_hash, is_active, must_change_password, session_version)
SELECT 'drill-user-' || i || '@example.invalid', 'Drill ' || i, 'scrypt:drill$' || md5(i::text), true, false, 1
FROM generate_series(1, 25) i;
INSERT INTO products (name, kind, bundle_mode, buyer_title, buyer_instructions, default_ttl_h, default_max_views, is_active)
SELECT 'Drill product ' || i, CASE WHEN i % 3 = 0 THEN 'action_only' ELSE 'secret_bundle' END,
       CASE WHEN i % 2 = 0 THEN 'shared' ELSE 'pool' END, 'Title ' || i, 'Instructions ' || i, 24, 3, true
FROM generate_series(1, 12) i;
INSERT INTO stock_items (product_id, label, status, payload_enc, meta)
SELECT (SELECT min(id) FROM products) + (i % 12), 'item-' || i,
       (ARRAY['available','reserved','delivered','disabled'])[1 + i % 4],
       'gAAAAA-drill-' || md5('payload' || i), jsonb_build_object('n', i)
FROM generate_series(1, 3000) i;
INSERT INTO delivery_links (product_id, token_hash, claim_hash, note, status, expires_at, max_views, views, result_enc)
SELECT (SELECT min(id) FROM products) + (i % 12), md5('tok' || i), md5('claim' || i), 'drill',
       (ARRAY['active','claimed','delivered','expired','revoked'])[1 + i % 5], now() + interval '1 day', 3, i % 3, ''
FROM generate_series(1, 800) i;
INSERT INTO audit_events (actor_label, action, target_type, target_id, ip, request_id, details)
SELECT 'drill', (ARRAY['login','product.update','link.create','stock.import'])[1 + i % 4], 'drill', i::text,
       '192.0.2.' || (i % 250), md5('req' || i), jsonb_build_object('i', i)
FROM generate_series(1, 6000) i;
COMMIT;
