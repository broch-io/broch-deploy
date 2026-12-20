#!/bin/sh
# Restores a backup taken with backup.sh: sh restore.sh broch-db-<date>.sql broch-env-<date>.backup
# Every check runs before anything is stopped or dropped (the import checks the dump once more as it
# reads it), and Broch starts only after the import succeeded. See "Persistence" in README.md.
# SYNC: with-postgres/restore.sh and with-postgres-byo-cert/restore.sh are the same file.
# Stops at the first command that fails (-e) and at an unset name (-u).
set -eu
usage="usage: sh restore.sh <database backup> <.env saved with it>"
[ "$#" -eq 2 ] || { echo "$usage" >&2; exit 2; }
# The two files as given, before the cd below (a relative name is relative to where it is run from).
absolute() { case $1 in /*) printf '%s\n' "$1" ;; *) printf '%s\n' "$PWD/$1" ;; esac; }
BACKUP=$(absolute "$1")
ENV_BACKUP=$(absolute "$2")
cd "$(dirname "$0")"                  # the compose directory, wherever it is run from

# docker compose with only the variables that choose the Docker engine, so it reads the files here.
# PWD keeps this directory's path as this shell sees it (through a symlink, too): compose names the
# project and resolves the files' paths from it.
files() {
  env -i PATH="$PATH" HOME="$HOME" PWD="$PWD" DOCKER_HOST="${DOCKER_HOST-}" DOCKER_CONTEXT="${DOCKER_CONTEXT-}" \
    DOCKER_CONFIG="${DOCKER_CONFIG-}" DOCKER_TLS="${DOCKER_TLS-}" DOCKER_TLS_VERIFY="${DOCKER_TLS_VERIFY-}" \
    DOCKER_CERT_PATH="${DOCKER_CERT_PATH-}" SSH_AUTH_SOCK="${SSH_AUTH_SOCK-}" docker compose "$@"
}
value() { printf '%s\n' "$2" | sed -n "s/^$1=//p" | head -n 1; }

# 1. The commands below run in this shell, so it must resolve the same configuration as the files
#    here: an exported variable wins over .env, and COMPOSE_* variables choose the project, its
#    volumes and the database.
resolved=$(docker compose config)
files_only=$(files config)
if [ "$resolved" != "$files_only" ]; then
  echo "restore: a variable exported in this shell changes the docker compose configuration; put it in .env if the stack needs it, otherwise unset it" >&2; exit 1
fi
# 2. An override file (docker-compose.override.yml or .yaml, compose.override.yaml, or one COMPOSE_FILE
#    names) is yours, like any edit to docker-compose.yml: say that a backup does not hold it, and go
#    on. The steps below act on this project's postgres service, and the database its POSTGRES_DB
#    names, as your files define them: Broch's only while no override points Broch elsewhere.
stock=$(files -f docker-compose.yml config 2>/dev/null) || stock="(docker-compose.yml alone does not load)"
[ "$files_only" = "$stock" ] \
  || echo "restore: an override file is in use: a backup holds the database and .env only; keep your override file and any docker-compose.yml edit yourself" >&2
# 3. The values as docker compose reads them from .env and from the .env saved with the backup.
current=$(files config --environment)
saved_env=$(files --env-file "$ENV_BACKUP" config --environment) \
  || { echo "restore: docker compose cannot read $ENV_BACKUP (above); a setting it names as missing may be added to that file, but never BROCH_MASTER_KEY: a saved .env without the key is not the one the backup was taken with" >&2; exit 1; }
# 4. The dump is a file (it is read twice: checked here and imported below, which a pipe cannot do),
#    and complete: pg_dump writes the line below at its end. The file can change between the two
#    reads, so the import checks the same on what it reads: `complete` forwards the dump and exits
#    non-zero unless that line is among its last 10 lines. This host's awk must run it: it is tried on
#    a complete sample, which must pass, and an incomplete one, which must fail.
if [ ! -f "$BACKUP" ] || [ ! -s "$BACKUP" ]; then
  echo "restore: $BACKUP is not a file with a database backup in it" >&2; exit 1
fi
tail -n 10 "$BACKUP" | grep -q '^-- PostgreSQL database dump complete' \
  || { echo "restore: $BACKUP is not a complete pg_dump" >&2; exit 1; }
complete='{ print } /^-- PostgreSQL database dump complete/ { at = NR } END { exit !(at && NR - at < 10) }'
no_awk="restore: awk on this host cannot run the import's completeness check (see above); install a POSIX awk"
printf '%s\n' 'select 1;' '-- PostgreSQL database dump complete' | LC_ALL=C awk "$complete" >/dev/null \
  || { echo "$no_awk" >&2; exit 1; }
! printf '%s\n' 'select 1;' | LC_ALL=C awk "$complete" >/dev/null 2>&1 \
  || { echo "$no_awk" >&2; exit 1; }
# 5. .env has the master key the backup was taken with; without it Broch cannot read the restored data.
key=$(value BROCH_MASTER_KEY "$current")
if [ -z "$key" ] || [ "$key" != "$(value BROCH_MASTER_KEY "$saved_env")" ]; then
  echo "restore: BROCH_MASTER_KEY in .env is empty or differs from $ENV_BACKUP" >&2; exit 1
fi
# 6. .env names an exact version (a release, 2.1.0, or a candidate build, sha-<commit>; not latest
#    or 2.1), the same one as the .env saved with the backup unless that names none or latest.
version=$(value BROCH_VERSION "$current")
saved=$(value BROCH_VERSION "$saved_env")
printf '%s\n' "$version" | grep -Eqx '[0-9]+\.[0-9]+\.[0-9]+|sha-[0-9a-f]{7,40}' \
  || { echo "restore: BROCH_VERSION in .env is '$version'; set it to the exact version the backup was taken with" >&2; exit 1; }
if [ -n "$saved" ] && [ "$saved" != latest ] && [ "$saved" != "$version" ]; then
  echo "restore: BROCH_VERSION in .env is $version, but $ENV_BACKUP was saved with $saved" >&2; exit 1
fi
# 7. Every image the stack runs can be pulled (a newer pg_dump's output needs a postgres image at
#    least as new), so a missing one fails here and not at the final start. A service you build
#    yourself (a `build:` block) is skipped, so its build can still fail at the final start.
docker compose pull --ignore-buildable

# Replace the database with broch stopped (on a new host it has not started yet).
docker compose stop broch
docker compose up -d --wait postgres
# On a new data directory Postgres runs a temporary, socket-only server while it initialises, which
# the healthcheck can see: wait until it answers over TCP.
tries=0
until docker compose exec -T postgres sh -c 'psql -h 127.0.0.1 -U "$POSTGRES_USER" -d postgres -Atc "select 1"' >/dev/null 2>&1; do
  tries=$((tries + 1)); [ "$tries" -lt 30 ] || { echo "restore: Postgres is not answering" >&2; exit 1; }
  sleep 2
done
# The user and database names are the postgres service's own POSTGRES_USER and POSTGRES_DB, as your
# compose files define them (the ones Broch uses unless an override points it elsewhere).
# --force ends any other session on the database (Postgres 13 and later).
docker compose exec -T postgres sh -c 'dropdb -U "$POSTGRES_USER" --force --if-exists "$POSTGRES_DB"'
docker compose exec -T postgres sh -c 'createdb -U "$POSTGRES_USER" -O "$POSTGRES_USER" "$POSTGRES_DB"'
# One transaction, committed only once the whole dump has arrived: the dump goes to psql between
# BEGIN and COMMIT, and COMMIT is sent only after awk forwarded the file to its end and saw pg_dump's
# closing line among the last lines it forwarded (step 4's `complete`). Step 4 read the file earlier,
# so a dump changed since then (cut short, emptied or extended) fails here, after the drop: the new
# database stays empty and Broch stopped. Where awk is mawk (Debian's and Ubuntu's), the time to
# forward a single line grows with the square of its length, so a line of tens of megabytes is slow;
# Broch's rows are configuration, far below that. An import that fails or is cut short before the
# whole dump reached psql (Ctrl-C, a dropped SSH session, a read error) never reaches COMMIT, so
# Postgres rolls it back and the new database stays empty, not half-filled. (psql's
# --single-transaction would not do: it sends COMMIT at the end of its input, wherever that input
# stopped.) Query output goes to /dev/null, so the one line psql prints is the one after COMMIT: the
# proof it committed. Without it, Broch is not started. psql notes the transaction after BEGIN, and
# sends COMMIT and that line only if the session is still in it after the dump: a dump that ended it
# early (its own COMMIT or ROLLBACK, or the BEGIN and COMMIT pg_dump writes around large objects,
# which Broch's database holds none of) gets neither. awk ends every line it forwards with a
# newline, so the check starts on a line of its own whatever the dump's last line (a comment with no
# newline after it would swallow it), and reads the dump as bytes (LC_ALL=C), whatever its encoding.
committed=$({ printf '%s\n' 'BEGIN;' 'SELECT pg_current_xact_id() AS restore_xact \gset' \
    && LC_ALL=C awk "$complete" "$BACKUP" \
    && printf '%s\n' "SELECT pg_current_xact_id() = :'restore_xact' AS restore_same \\gset" \
      '\if :restore_same' 'COMMIT;' '\echo restore-import-committed' '\endif'; } \
  | docker compose exec -T postgres sh -c 'psql -X -q -o /dev/null -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"') \
  || committed=
[ "$committed" = restore-import-committed ] \
  || { echo "restore: the import failed, did not finish or did not confirm its commit (see above; with no error above, the dump was changed since it was checked (cut short, emptied or extended), the connection dropped, or the dump ended the import's transaction itself and what it committed stays until the script runs again); Broch was not started, and must not be started by hand: fix the error, or use a dump backup.sh wrote, and run the script again" >&2; exit 1; }

# Start broch only now, after the import succeeded.
docker compose up -d
echo "restore: database restored and Broch started; check 'docker compose ps' and that https://<your hostname> opens"
