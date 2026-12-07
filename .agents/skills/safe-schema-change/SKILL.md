---
name: safe-schema-change
description: Procedure for any PostgreSQL change in the Delivery Hub - model changes, Alembic migrations (Flask-Migrate), indexes, constraints, data fixes, backup, restore check and rollback. Use before changing app/models.py, writing a migration or touching the database.
---
<!-- Generated from ai-engineering/canonical by `aie sync`; edit the canonical source, not this file. -->
# Safe schema change

The schema is owned by Alembic (Flask-Migrate): `app/models.py` plus `migrations/versions/`
(`0001`-`0011`; `flask db heads` shows the newest). Never edit an applied migration; add a new one.
Flask CLI from the venv: `POSTGRES_HOST=localhost FLASK_APP=wsgi .venv/bin/flask ...`.

1. **Inventory (read-only):** the models and every query on the tables involved; `flask db current`
   and `flask db heads` (must match); the live table:
   `docker exec five_sim_api_db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "\d <table>"'`.
   Never select password hashes, MFA secrets, `secret_refs.ciphertext` or personal data.
2. **Design:** additive first (new nullable column or with a server default, `CREATE INDEX`,
   constraint added after a data check). Keep the `audit_events` append-only trigger.
3. **Generate:** change `app/models.py`, then `flask db migrate -m "<what>"`. Review and hand-edit
   the file: correct `down_revision`, a working `downgrade()`, server defaults, data steps, nothing
   autogenerate invented (triggers, enum or index noise).
4. **Test:** `POSTGRES_HOST=localhost .venv/bin/python -m pytest -q` (the test database
   `<POSTGRES_DB>_test` is reset and migrated); include `tests/test_i18n_and_migrations.py`.
5. **Backup before any change to live data:** `bash scripts/backup.sh` (writes `backups/hub_*.dump`,
   never open or print it), then `bash scripts/restore_test.sh` to prove it restores.
6. **Apply:** `flask db upgrade` (development) or `docker compose up -d --build` (the `migrate`
   service runs it in production); check `flask db current` and `\d <table>`.
7. **Destructive steps** (drop, column removal, type narrowing, NOT NULL on a filled table, mass
   update or delete, `flask db downgrade` on live data, restoring over the live database) need the
   owner's explicit approval and the backup from step 5.
8. **Report:** what changed, the migration revision, evidence, how to roll back (`flask db downgrade
   <previous>` or restore of the backup).
