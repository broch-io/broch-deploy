#!/bin/sh
# Backs up the database and .env while the stack runs: sh backup.sh
# Writes broch-db-<date>.sql and broch-env-<date>.backup here, <date> being the date and time, for
# restore.sh. See "Persistence" in README.md.
# SYNC: with-postgres/backup.sh and with-postgres-byo-cert/backup.sh are the same file.
# Stops at the first command that fails (-e) and at an unset name (-u).
set -eu
umask 077                             # the backup holds secrets: readable by you only
cd "$(dirname "$0")"                  # the compose directory, wherever it is run from

# docker compose with only the variables that choose the Docker engine, so it reads the files here.
files() {
  env -i PATH="$PATH" HOME="$HOME" PWD="$PWD" DOCKER_HOST="${DOCKER_HOST-}" DOCKER_CONTEXT="${DOCKER_CONTEXT-}" \
    DOCKER_CONFIG="${DOCKER_CONFIG-}" DOCKER_TLS="${DOCKER_TLS-}" DOCKER_TLS_VERIFY="${DOCKER_TLS_VERIFY-}" \
    DOCKER_CERT_PATH="${DOCKER_CERT_PATH-}" SSH_AUTH_SOCK="${SSH_AUTH_SOCK-}" docker compose "$@"
}
value() { printf '%s\n' "$2" | sed -n "s/^$1=//p" | head -n 1; }

# 1. The project, and so the database dumped, is this directory's: no exported variable changes it.
resolved=$(docker compose config)
files_only=$(files config)
if [ "$resolved" != "$files_only" ]; then
  echo "backup: a variable exported in this shell changes the docker compose configuration; put it in .env if the stack needs it, otherwise unset it" >&2; exit 1
fi
# 2. An override file (docker-compose.override.yml or .yaml, compose.override.yaml, or one COMPOSE_FILE
#    names) is yours, like any edit to docker-compose.yml: say that the backup does not hold it, and go
#    on. The dump is of the running postgres container's POSTGRES_DB, which is Broch's database only
#    while no override points Broch elsewhere (README.md, Persistence).
stock=$(files -f docker-compose.yml config 2>/dev/null) || stock="(docker-compose.yml alone does not load)"
[ "$files_only" = "$stock" ] \
  || echo "backup: an override file is in use: this script saves the database and .env only; keep your override file and any docker-compose.yml edit yourself" >&2
# 3. .env's key and version, and the running Broch's.
current=$(files config --environment)
key=$(value BROCH_MASTER_KEY "$current")
version=$(value BROCH_VERSION "$current")
id=$(files ps -q broch)
[ -n "$id" ] || { echo "backup: Broch is not running in this compose project; start the stack first" >&2; exit 1; }
running=$(docker inspect --format '{{range .Config.Env}}{{println .}}{{end}}' "$id")
command=$(docker inspect --format '{{json .Path}} {{json .Args}}' "$id")
image=$(docker inspect --format '{{.Config.Image}}' "$id")
image=${image%%@*}
[ -n "$key" ] || { echo "backup: BROCH_MASTER_KEY in .env is empty" >&2; exit 1; }
# .env names the exact version, so the restore knows it: the one Broch runs now (do not upgrade first).
# Broch's image records its version in SERVER_VERSION; the tag says less when it floats (latest).
now=$(value SERVER_VERSION "$running")
printf '%s\n' "$now" | grep -Eqx '[0-9]+\.[0-9]+\.[0-9]+' \
  || now="the version of $image (for a candidate build, its sha-<commit> tag)"
printf '%s\n' "$version" | grep -Eqx '[0-9]+\.[0-9]+\.[0-9]+|sha-[0-9a-f]{7,40}' \
  || { echo "backup: BROCH_VERSION in .env is '$version'; set it to the exact version Broch runs now, $now (not a newer one), then run docker compose up -d and back up" >&2; exit 1; }
expected="$(value BROCH_IMAGE "$current")"
expected="${expected:-ghcr.io/broch-io/broch}:$version"
# 4. The running Broch has .env's key and no other (Broch reads its settings case-insensitively, from
#    variables and arguments), and runs that version: not a .env edited since it started, nor a
#    variable exported when it started.
if [ "$key" != "$(value BROCH_MASTER_KEY "$running")" ] || [ "$(printf '%s\n' "$running" | sed 's/=.*//' | grep -ci master_key)" != 1 ] \
  || printf '%s\n' "$command" | grep -qi master_key || [ "$image" != "$expected" ]; then
  echo "backup: the running Broch does not match .env: it runs $now ($image) where .env names $expected, or it has another BROCH_MASTER_KEY than .env's (.env or an override changed since it started, an override file gives Broch another key or image, or a variable was exported when it started); the backup's copy of .env must hold the key and version Broch runs with. If .env's BROCH_VERSION is newer than what runs, set it back to $now first, so nothing upgrades before the backup; then run docker compose up -d and back up" >&2; exit 1
fi

date=$(date +%Y%m%d-%H%M%S)
# Both files go to .partial names first and move into place only after the dump succeeded: a failed
# step leaves .partial files (delete them).
# shellcheck disable=SC2016 # the container's shell expands its own POSTGRES_USER and POSTGRES_DB
files exec -T postgres sh -c 'pg_dump -U "$POSTGRES_USER" "$POSTGRES_DB"' > "broch-db-$date.sql.partial"
tail -n 10 "broch-db-$date.sql.partial" | grep -q '^-- PostgreSQL database dump complete' \
  || { echo "backup: pg_dump's output is incomplete; broch-db-$date.sql.partial is not a backup" >&2; exit 1; }
cp .env "broch-env-$date.backup.partial"
mv "broch-env-$date.backup.partial" "broch-env-$date.backup"
mv "broch-db-$date.sql.partial" "broch-db-$date.sql"
echo "backup: wrote broch-env-$date.backup and broch-db-$date.sql"
echo "backup: together they hold your master key, database and other secrets; encrypt them wherever you copy them (README.md, Persistence)"
