#!/bin/sh
# docker-compose.dev.yml only: create the pytest database <POSTGRES_DB>_test (tests/conftest.py) when
# the development volume is initialised. Run by the postgres image entrypoint, once, on an empty volume.
# The name goes in as a psql variable and is quoted by psql (:"name"), never pasted into SQL text.
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
    --set "test_db=${POSTGRES_DB}_test" <<'SQL'
CREATE DATABASE :"test_db";
SQL
