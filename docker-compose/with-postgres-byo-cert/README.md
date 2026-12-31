# with-postgres-byo-cert docker-compose

Variant of [`../with-postgres/`](../with-postgres/) that uses a **bring-your-own (BYO) wildcard certificate** instead of Caddy's automatic ACME issuance. Same broch + Postgres + Caddy shape, but you provide the cert files and own the renewal cadence.

Use this when:
- Your DNS provider isn't [supported by Caddy's DNS modules](https://github.com/caddy-dns) and you can't (or don't want to) compile a custom build
- Your team has central cert management — purchased from a commercial CA, issued from internal PKI, rotated by your security team's automation
- You're in an air-gapped or restricted-egress network where Caddy can't reach Let's Encrypt during issuance
- You already have a wildcard cert from certbot (or any other source) and just want Caddy to serve it

For ACME automation with a supported DNS provider, use [`../with-postgres/`](../with-postgres/) instead.

## Architecture

Same as [`../with-postgres/`](../with-postgres/) — only the cert source changes:

```
                  ┌──────────────────────────────────────────┐
internet ──────▶  │ caddy (80/443/443udp via netns)          │
                  │   ↳ serves ./certs/fullchain.pem + key   │
                  │   ↳ NO ACME, NO renewal — that's on you  │
                  └────────────────┬─────────────────────────┘
                                   │ HTTP to localhost:8080 (same namespace)
                  ┌────────────────▼─────────────────────────┐
                  │ broch (localhost:8080 only)              │
                  └────────────────┬─────────────────────────┘
                                   │
                  ┌────────────────▼─────────────────────────┐
                  │ postgres:17-alpine                        │
                  └──────────────────────────────────────────┘
```

Caddy and Broch share one network namespace, owned by the `netns` service, which publishes ports 80 and 443 and runs nothing else. Caddy reaches Broch on `localhost:8080`, Broch listens only there, and Broch trusts the client address Caddy forwards because Caddy connects from loopback, so the template sets no trusted-proxy range.

## Prerequisites

- Docker Engine 29 or later (use the latest stable release) with `docker compose` v2 (an earlier engine may leave Caddy or Broch stopped after a reboot; see **Restarts** under [Lifecycle](#lifecycle))
- A wildcard cert + key pair in PEM format covering BOTH:
  - The Broch hostname itself (e.g. `broch.example.com`; a subdomain, not your domain `example.com`)
  - The wildcard (`*.broch.example.com`)
  - One cert with both as SANs is typical; two separate certs also works but requires Caddyfile edits
- Routine to refresh those files before expiry (see [Renewal](#renewal))
- An identity provider (Auth0, Entra ID, Okta, or any OIDC). Broch has no built-in local login; you set up sign-in in the app after the first start (see [Sign-in setup](../with-postgres/README.md#sign-in-setup), which applies here unchanged). See the [identity-provider guides](https://broch.io/docs/identity-providers/). Auth0 also needs an **API** (its Identifier is the audience you enter in the app), with the Broch application authorized for **User Access** on the API's **Application Access** tab — an API that requires that grant rejects every sign-in without it.
- DNS A/AAAA records for the hostname **and** its wildcard (`broch.example.com` and `*.broch.example.com`; every Share URL is `<name>.broch.example.com`) pointing at this host's public IP
- Optional: a Broch license — activated in-app after first sign-in (Configuration → License). Buy at [broch.io/pricing](https://broch.io/pricing).

## Setup

```sh
# 1. Drop your cert files (PEM format)
mkdir -p certs
cp /path/to/your/fullchain.pem  ./certs/fullchain.pem
cp /path/to/your/privkey.pem    ./certs/privkey.pem
chmod 644 ./certs/fullchain.pem
chmod 600 ./certs/privkey.pem

# 2. Copy + fill the env template
cp .env.example .env
$EDITOR .env   # BROCH_MASTER_KEY, BROCH_WILDCARD_HOSTNAME, POSTGRES_PASSWORD

# 3. Start
docker compose up -d

# 4. Verify (give Postgres a minute on first run): curl prints nothing when Broch answers.
#    On error 503, `curl -sS https://broch.example.com/` prints why: from Broch 2.2.0, a
#    message that the master key does not match the database means BROCH_MASTER_KEY is
#    wrong (see "A wrong master key" below).
docker compose ps
curl -fsS -o /dev/null https://broch.example.com/

# 5. Set up sign-in: read the one-time setup token, then open https://broch.example.com/setup/identity
docker compose exec broch cat /app/broch-setup-token
```

A wrong master key: from Broch 2.2.0, a `BROCH_MASTER_KEY` that does not match the database (for example a new `.env` on an existing database) leaves everything stored as it is and shows only a message saying so. See [A wrong master key](../with-postgres/README.md#a-wrong-master-key), which applies here unchanged; this variant's backup is under [Persistence](#persistence).

<a id="developer-access-optional"></a>

## Access (optional)

Access names endpoints under its own domain, such as `db.access.example.com`, which resolves to `127.200.0.1` on the developer's machine. To turn it on, set `BROCH_ACCESS_DOMAIN` in `.env` (it must differ from `BROCH_WILDCARD_HOSTNAME` and sit neither under it nor above it), create the record `*.access.example.com  A  127.200.0.1` yourself, and put a certificate for `*.access.example.com` in `./certs/access/`: `fullchain.pem` (the certificate, then its intermediates) and `privkey.pem`, with the key readable to group `10443` (`sudo chgrp 10443 certs/access/privkey.pem && sudo chmod 0640 certs/access/privkey.pem`). Broch reads them from there, rechecks them while used (renew them in place, without a restart), and never stores them. Broch reads the Access domain only from `.env`, never from the app: to move it, put the new name's certificate in `./certs/access/` first, then change `BROCH_ACCESS_DOMAIN` and run `docker compose up -d`. Broch does not start with an Access domain it refuses, and Share stops with it: if it does not come back, read `docker compose logs broch`.

## Renewal

**Caddy does NOT renew these certs.** It serves whatever is at `./certs/fullchain.pem` and `./certs/privkey.pem`.

Set up your own renewal pipeline:

```sh
# certbot example. Issue once, with a deploy hook that copies each renewed pair into this
# directory and reloads Caddy. The hook runs from cron or certbot's timer, not from here,
# so give it absolute paths (replace /path/to/with-postgres-byo-cert with this directory).
certbot certonly --dns-<your-provider> \
  -d 'broch.example.com' -d '*.broch.example.com' \
  --deploy-hook 'cp /etc/letsencrypt/live/broch.example.com/fullchain.pem /path/to/with-postgres-byo-cert/certs/fullchain.pem &&
    cp /etc/letsencrypt/live/broch.example.com/privkey.pem /path/to/with-postgres-byo-cert/certs/privkey.pem &&
    docker compose --project-directory /path/to/with-postgres-byo-cert exec -T caddy caddy reload --config /etc/caddy/Caddyfile --force'

# Renewal: schedule this, e.g. from cron twice a day (a packaged certbot already runs it
# from a timer). It reuses the saved deploy hook for each certificate it renews.
certbot renew
```

The `caddy reload --force` step is what makes Caddy pick up the new files without restarting (in-place reload, no dropped connections). Without `--force`, Caddy sees an unchanged config and skips the reload, so it keeps serving the old certificate.

The two files are mounted one by one, so overwrite them in place (`cp` or `cat >`, as above). A tool that replaces a file by renaming it (`mv`, `install`, Ansible's `copy`) leaves the container on the old file, and the reload picks up the old certificate again. After one of those, recreate Caddy instead: `docker compose up -d --force-recreate caddy`.

**Calendar reminder:** even with automation, set a calendar reminder for cert expiry minus 14 days. If the renewal pipeline silently fails, you want to know before traffic breaks.

## Why `auto_https off` in the Caddyfile?

By default, Caddy tries to auto-issue certs via ACME for any hostname it sees in the Caddyfile. With `auto_https off`, that's disabled and Caddy serves only the cert files you point it at. The Caddyfile also adds an explicit `:80 → :443` redirect block, since `auto_https off` disables that automatic behaviour too.

## Lifecycle

```sh
docker compose up -d                              # Start
docker compose logs -f broch caddy                # Watch logs
docker compose exec caddy caddy reload --config /etc/caddy/Caddyfile --force
                                                  # Pick up new cert files
docker compose down                               # Stop, keep DB volume
docker compose down -v                            # Stop, destroy the volumes (database, logs)
```

**Upgrading:** as in [`../with-postgres/`](../with-postgres/README.md#upgrading), with this variant's backup ([Persistence](#persistence)). **There is no upgrade from Broch 1.x.** Broch 2.x does not start on a database a 1.x server created, and changes nothing in it: install 2.x on a new, empty database.

**Restarts:** Caddy and Broch run in the `netns` service's network namespace. A crash or restart of Caddy or Broch needs nothing from you, and nor does a host reboot on Docker Engine 29 or later (it waits a few seconds for `netns` before starting them); restart either by name (`docker compose restart broch`). Don't restart `netns` on its own or run `docker compose restart` for the whole stack: Caddy and Broch would stay in the old namespace, and the site would be down until you run `docker compose up -d --force-recreate`. That command is also the repair if the site is ever down after a reboot.

**Boot unit (optional, recommended):** even Docker Engine 29 waits only about 5 seconds for `netns`, so a slow host can miss that and leave the site down after a reboot. The boot unit [`broch-compose.service`](../broch-compose.service) runs the repair command each time Docker starts. It sits one directory above this one, so if you copied only this directory to the host, copy the unit file too and change the first command's path. The unit runs as root with none of your shell's environment, so it acts on this host's system Docker engine, whatever `DOCKER_HOST` or your `docker context` say, and reads the stack from this directory and `.env` alone. Use it only if the stack runs on that engine and needs no variable exported in your shell: otherwise it can start a second stack with empty volumes. To install it on a host with systemd, from this directory (the last command also re-creates the stack straight away, and waits for that to finish):

```sh
sudo cp ../broch-compose.service /etc/systemd/system/
sudo sed -i "s|^WorkingDirectory=.*|WorkingDirectory=$PWD|" /etc/systemd/system/broch-compose.service
sudo systemctl daemon-reload
sudo systemctl enable --now broch-compose.service
```

A start that fails is tried again five times, a minute apart, which can take over half an hour on a slow host, and then the unit fails: `systemctl status broch-compose` shows why, and once that is fixed `sudo systemctl restart broch-compose` puts it right. `sudo systemctl stop broch-compose` ends the retries, so run it first if you take the stack down or run `docker compose` yourself while it is retrying. Without systemd, have your init system run `docker compose up -d --force-recreate` in this directory after Docker starts. The stack starts again at every boot and Docker restart once the unit is enabled, so run `sudo systemctl disable --now broch-compose.service` too if you take it down for good.

## Persistence

Recovery-critical state is the Postgres data + `BROCH_MASTER_KEY`: the DataProtection keys stored in Postgres are encrypted under your master key, so a restored database is only readable together with the key from your `.env`. Back up:

- **your `.env`** — holds `BROCH_MASTER_KEY` and `POSTGRES_PASSWORD` (and the rest of your configuration). Keep Broch's settings there, the master key above all: the backup script below saves the database and `.env` only, and both scripts check `.env`. A setting `docker-compose.yml` does not pass needs an override file or an edit to `docker-compose.yml`. Both are yours to keep: the scripts report an override file in use and never refuse merely because one is in use (the backup's check that Broch runs with `.env`'s key and version still applies), but the backup holds neither, so keep a copy of your override file and of an edited `docker-compose.yml` with it.
- **the database** — your broch state (users, Share and Access settings, licenses, …), as a `pg_dump`
- **`./certs/`** — your cert + key pair (re-issuable from your CA, but a copy speeds recovery)

Broch's log files, when you turn the log file on in the admin app, go in the `<project>_logs` volume (or the host directory `BROCH_LOG_VOLUME` names, see [`.env.example`](.env.example)), up to about 8 GB. Recovery doesn't need them.

To back up, run [`backup.sh`](backup.sh) in this directory while the stack runs:

```sh
sh backup.sh
```

It writes a `pg_dump` and a copy of `.env` here, as `broch-db-<date>.sql` and `broch-env-<date>.backup` (`<date>` is the date and time), readable by you only. Keep a copy of `./certs/` with them: the backup does not hold it.

**Treat these files as a secret.** The copy of `.env` holds `BROCH_MASTER_KEY`, `POSTGRES_PASSWORD` and any `BROCH_SETUP_TOKEN` you set, and `./certs/` holds your certificates' private keys. Anyone who gets the two backup files can read your whole database, decrypt the sign-in tokens, license and secrets the master key protects, and run a copy of your Broch. The private keys let them impersonate your site, and the identity provider's client secret lets them act as your Broch application there. The backup is complete so that it can restore on its own, which is why it holds all of this. The script does not encrypt it: encrypt the pair and `./certs/` wherever you copy them (for example with `age` or `gpg`), and keep what decrypts them somewhere else.

Before it writes anything, the script checks that:

- no variable exported in your shell changes what `docker compose` resolves here (an exported `COMPOSE_PROJECT_NAME` would dump another project's database): put such a value in `.env` if the stack needs it, otherwise unset it, or run the script under the `env -i` line given for the restore below, ending it in `sh backup.sh`;
- `.env` names `BROCH_MASTER_KEY` and an exact `BROCH_VERSION` (a release such as `2.1.0`, or `sha-<commit>` for a candidate build), so the restore knows both. If `.env` has none, or a floating one (`latest`, `2.1`), set it to the version Broch runs now (the message names it), not to the one you are about to upgrade to;
- the running Broch has that key and no other, and runs that version: after editing `.env`, run `docker compose up -d` before backing up, unless the edit was a newer `BROCH_VERSION` (set it back to the version that runs first, or the upgrade happens before the backup). The copy of `.env` must hold what Broch runs with, so this check also fails when an override file gives Broch another key or image.

The Postgres commands take the user and database names from the container's own `POSTGRES_USER` and `POSTGRES_DB`, so they follow your `.env` and any override file: the dump is of the database the running `postgres` container names, as it was last started (run `docker compose up -d` after changing your files). With an override that points Broch at another database (another `POSTGRES_DB` for the `postgres` service only, or a connection string to an external server), that is not Broch's database, and the backup does not hold Broch's data: back that database up yourself. A failed step leaves `.partial` files (delete them), never a dump without its `.env` under the final names.

To restore, for example to roll back an upgrade or to move to a new host, run [`restore.sh`](restore.sh). Broch migrates whatever database it finds when it starts, so it must not start until the import has succeeded: on an empty database it would come up as a new installation, and on a half-imported one it would migrate what is there. The script checks everything before it stops or drops anything, and starts Broch only after the import succeeded:

1. First, before anything else: if the boot unit is installed, run `sudo systemctl disable --now broch-compose.service`. Stopping it is not enough: an enabled unit starts the stack whenever Docker restarts, and during a restore that would start Broch on an empty or half-imported database. On a new host, install the boot unit only once the restore has succeeded; on this host, run `sudo systemctl enable --now broch-compose.service` then.
2. If a stack in this directory holds data you need, save it now, while its own `.env` is still in place (step 3, and the restore itself, delete its database): run `backup.sh` while that stack runs (it saves the database and `.env`), or copy the volume as shown below, leaving out the final `docker compose up -d` (that copy saves the volume and a copy of `.env`: keep both, since this step goes on to replace `.env`). Go on only once that backup has succeeded (for the volume copy, the archive and the copy of `.env` both, with no error printed). Whether or not you saved anything, then stop any stack running here while its own `.env` is still in place: `docker compose down` (without `-v`, which would delete its volumes). Under another `.env` the restore may name another Compose project; a stack left running keeps ports 80 and 443, and the restore's final `docker compose up -d` then fails after the database has been replaced. Then set this directory up (on a new host, as in [Setup](#setup), without starting the stack), put your `./certs/` back before anything starts (otherwise Docker creates directories at the certificate paths), put back your own override file and any edit to `docker-compose.yml` (the restore runs with the compose files it finds here, and the backup holds neither; name extra files in `COMPOSE_FILE` in `.env`, since the scripts do not see `-f` options you pass by hand), and copy the `.env` saved with the backup you are restoring to `.env`.
3. If the stack here was first started with another `.env` (for example a new host where it was started before the restore), remove the Postgres data volume: `docker compose down`, then `docker volume rm <project>_postgres_data`. Postgres sets `POSTGRES_PASSWORD` only when it creates its data volume, so Broch could not sign in to the restored database otherwise. This deletes the database in that volume before the script has checked anything: on a host whose stack has only been started for this restore it is empty, and data you need was saved in step 2.
4. Set `BROCH_VERSION` in `.env` to the version the backup was taken with (after a failed upgrade, the version before it). The script refuses a version other than the saved `.env`'s.
5. Run it with the two backup files, where you run the stack. It acts on the Docker engine your shell uses (`DOCKER_HOST` or the current `docker context`):

   ```sh
   sh restore.sh broch-db-<date>.sql broch-env-<date>.backup
   ```

It refuses, before it touches anything, when:

- a variable exported in your shell changes what `docker compose` resolves here (an exported `POSTGRES_DB` or `COMPOSE_PROJECT_NAME`, for example). If the stack needs that value, put it in `.env`; otherwise unset it, or run the script with only the variables that choose the engine and this directory, the way it runs its own checks (this works for `backup.sh` too): `env -i PATH="$PATH" HOME="$HOME" PWD="$PWD" DOCKER_HOST="${DOCKER_HOST-}" DOCKER_CONTEXT="${DOCKER_CONTEXT-}" DOCKER_CONFIG="${DOCKER_CONFIG-}" DOCKER_TLS="${DOCKER_TLS-}" DOCKER_TLS_VERIFY="${DOCKER_TLS_VERIFY-}" DOCKER_CERT_PATH="${DOCKER_CERT_PATH-}" SSH_AUTH_SOCK="${SSH_AUTH_SOCK-}" sh restore.sh broch-db-<date>.sql broch-env-<date>.backup`;
- `docker compose` cannot read the saved `.env` (it names what is missing; you may add such a setting to that file, but never `BROCH_MASTER_KEY`: a saved `.env` without the key is not the one the backup was taken with);
- the dump is not a file (give the path of the dump itself, not a pipe), is empty or is not a complete `pg_dump`;
- `awk` on the host cannot run the completeness check the import repeats on the dump (the script needs a POSIX `awk`);
- `BROCH_MASTER_KEY` in `.env` is empty or differs from the saved `.env`'s;
- `BROCH_VERSION` in `.env` is not an exact version (`latest`, `2.1`) or differs from the saved `.env`'s, unless that names none or `latest`.

Keep the `.env` saved with the backup together with the dump: the script restores only with it, and only with `.env`'s `BROCH_MASTER_KEY` equal to its key, the key the backup's protected settings were encrypted with.

It reads both `.env` files through `docker compose config`, so an exported value never stands in for either; a Compose too old for `config --environment` stops it before it touches anything. Then it pulls every image the stack runs, stops Broch, waits until Postgres answers, drops and recreates the database, imports the dump in one transaction (`ON_ERROR_STOP`) that is committed only once the whole dump has arrived with `pg_dump`'s closing line among its last lines, as the checks above require, and starts Broch. An import that fails, or is cut short before the whole dump has reached Postgres (Ctrl-C, a dropped SSH session), commits nothing: the new database is left empty, not half-filled, and Broch is not started. So does a dump changed after the checks above (cut short, emptied or extended past that line; on macOS, a `/dev/stdin` the checks have read to its end leaves the import nothing), though by then the old database has been dropped. Broch starts only when Postgres confirms the commit. If the script is cut short after the whole dump reached Postgres, or the connection drops just after the commit, the import may still finish and commit without the script: the script says it could not confirm the commit, or stops without a word, and in both cases Broch is not started. Do not start it yourself: run the script again, which imports again. A dump that ends the transaction itself part-way (its own `COMMIT` or `ROLLBACK`, or the `BEGIN` and `COMMIT` that `pg_dump` writes around large objects, which Broch's database holds none of) is caught the same way: Broch is not started, and what that dump committed stays in the new database until the script runs again.

The database it replaces is the one the `postgres` service's `POSTGRES_DB` names, as your compose files define it, override files included: an override file in use is reported, never refused. If your override points Broch at another database, the restore replaces the `postgres` service's database and Broch starts on its own database, unchanged: restore that database yourself. If your override moves Postgres's data or gives Broch another key, keep it consistent yourself: the restore checks `.env`'s key against the saved `.env`, not what an override gives Broch.

The script always drops and recreates the database before the import. That pair is required whenever Broch has already started against this database once (for example a new host where the stack was started before the restore): the database then holds Broch's empty tables and a plain import fails on the first one. If a step fails after Broch is stopped and before the import has succeeded, Broch stays stopped: fix the error shown above and run the script again. From the drop on, the database it replaced is gone, so the backup you are restoring is then the only copy.

A copy of the `with-postgres-byo-cert_postgres_data` volume also works, but only with the stack stopped: a copy of a running Postgres data directory may not restore. The name is `<project>_postgres_data`, where `<project>` is this directory's name, or `COMPOSE_PROJECT_NAME` if your `.env` sets it. Check it with `docker volume ls` first and adjust the command: given a name that doesn't exist, `docker run -v` creates an empty volume and archives that. The commands also save a copy of `.env` beside the archive, with the same date and time in its name: the copied Postgres data opens only with that `.env`'s `POSTGRES_PASSWORD`, and Broch reads it only with its `BROCH_MASTER_KEY`. Unlike `backup.sh`, the commands do not check that `.env` holds the key and version the stack runs with, so use them only when `.env` has not changed since the stack last started; otherwise use `backup.sh`, which checks it. The copy of `.env` is made only once the archive has succeeded and `gzip -t` has found it complete: if any command prints an error, you have no usable copy (delete what it left). The archive holds the database, so treat the pair as you would `backup.sh`'s files. The archive is streamed out of the container (with no container log, which would otherwise hold a copy of it), so both files are written here, on the machine where you run the commands, whichever Docker engine your shell uses (`DOCKER_HOST` or the current `docker context`), and both are readable by you only.

```sh
docker compose down
stamp=$(date +%Y%m%d-%H%M%S)
(umask 077 &&
  docker run --rm --log-driver none \
    -v with-postgres-byo-cert_postgres_data:/data/postgres \
    alpine tar czf - -C /data . > "broch-volumes-$stamp.tar.gz" &&
  gzip -t "broch-volumes-$stamp.tar.gz" &&
  cp .env "broch-volumes-$stamp.env")
docker compose up -d
```

## When to graduate from this example

If your DNS is on Cloudflare, Azure DNS or Route 53, switch to [`../with-postgres/`](../with-postgres/) — its broch-caddy image issues and renews the wildcard in-stack, no cron jobs to maintain. Another [caddy-dns](https://github.com/caddy-dns) provider works there too, with a custom build from its `Caddy.Dockerfile`.

If you also want managed Postgres, the VM templates ([`../../bicep/azure-vm/`](../../bicep/azure-vm/), [`../../cloudformation/aws-vm/`](../../cloudformation/aws-vm/)) provision it.
