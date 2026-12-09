#!/bin/sh
# Runs once, when the db service starts with an empty data volume (PostgreSQL's
# image runs every script in /docker-entrypoint-initdb.d then, as the administrator
# POSTGRES_USER).
#
# Creates the role Savannah connects as, without superuser or any other special
# right, and the database, owned by that role. The administrator is used only by
# the backup service.
set -eu

: "${SAVANNAH_DB_NAME:?}" "${SAVANNAH_DB_USER:?}" "${SAVANNAH_DB_PASSWORD:?}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname postgres \
    -v app_db="$SAVANNAH_DB_NAME" \
    -v app_user="$SAVANNAH_DB_USER" \
    -v app_password="$SAVANNAH_DB_PASSWORD" <<'SQL'
CREATE ROLE :"app_user" LOGIN PASSWORD :'app_password'
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
CREATE DATABASE :"app_db" OWNER :"app_user";
REVOKE ALL ON DATABASE :"app_db" FROM PUBLIC;
GRANT CONNECT, TEMPORARY ON DATABASE :"app_db" TO :"app_user";
SQL

echo "Created role ${SAVANNAH_DB_USER} and database ${SAVANNAH_DB_NAME}, owned by it."
