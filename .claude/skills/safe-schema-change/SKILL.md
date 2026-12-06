---
name: safe-schema-change
description: Procedure for any PostgreSQL change in 5sim-api - new columns, indexes, constraints, data fixes, dump restore and rollback. Use before changing init_db or touching the database.
---
# Safe schema change

There are no migrations: `init_db` in `app.py` runs `CREATE TABLE IF NOT EXISTS tgacc`, which never
changes an existing table.

1. **Inventory (read-only):** `init_db`, every query on `tgacc` in `app.py`, and the live table:
   `docker exec five_sim_api_db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "\d tgacc"'`.
   Never select `session_string`, `two_fa_code`, `two_fa_email`, `buyer_api_hash` or `phone`.
2. **Design:** additive first - `ALTER TABLE tgacc ADD COLUMN IF NOT EXISTS ...` and
   `CREATE INDEX IF NOT EXISTS ...` in `init_db`, after the `CREATE TABLE`, so new and existing
   databases end up the same. Update the `CREATE TABLE` too and `.docs/instructions.md`.
3. **Backup before any change to live data:**
   `docker exec five_sim_api_db sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > appdb_dump_$(date +%Y%m%d_%H%M%S).sql`
   (never open or print the dump).
4. **Apply:** restart the app (`bash run_local.sh`) so `init_db` runs; check `\d tgacc`.
5. **Destructive steps** (drop, column removal, mass update or delete, `bash repair.sh --force`)
   need the owner's explicit approval and the backup from step 3.
6. **Report:** what changed, evidence, how to roll back.
