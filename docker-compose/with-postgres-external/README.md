# with-postgres-external + Caddy docker-compose

Variant of [`../with-postgres/`](../with-postgres/) that uses an **external Postgres** instead of a bundled one. You point Broch at any reachable Postgres 14+ — a managed service (DO Managed Databases, RDS, Azure Flex, CloudSQL, Neon, Supabase, …), a separately-run Postgres VM, or whatever your infrastructure already has.

Use this when:
- You need encryption-at-rest, point-in-time recovery, or automated backups — managed Postgres gives you all three out of the box.
- Your compliance posture (SOC 2, HIPAA, GDPR) forbids running an unencrypted DB on local volumes.

For the bundled-Postgres alternative (~all-in-one, simpler, less compliance-friendly), see [`../with-postgres/`](../with-postgres/).

## Architecture

```
                  ┌──────────────────────────────────────────┐
internet ──────▶  │ caddy (80/443/443udp via netns)          │
                  │   ↳ wildcard TLS via ACME DNS-01         │
                  └────────────────┬─────────────────────────┘
                                   │ HTTP to localhost:8080 (same namespace)
                  ┌────────────────▼─────────────────────────┐
                  │ broch (localhost:8080 only)              │
                  └────────────────┬─────────────────────────┘
                                   │ TCP:5432 (SSL recommended)
                                   ▼
                  ╔══════════════════════════════════════════╗
                  ║ Your external Postgres                   ║
                  ║   (managed DB / separate VM / cloud DB)  ║
                  ╚══════════════════════════════════════════╝
```

Only Caddy is reachable from outside. Caddy and Broch share one network namespace, owned by the `netns` service, which publishes ports 80 and 443 and runs nothing else. Caddy reaches Broch on `localhost:8080`, Broch listens only there, and Broch trusts the client address Caddy forwards because Caddy connects from loopback, so the template sets no trusted-proxy range. Broch reaches the external DB over the host's network — make sure firewall rules / VPC peering / connection-string SSL settings line up.

## Prerequisites

Same as [`../with-postgres/`](../with-postgres/), plus:

- An external Postgres 14+ instance reachable from this host
- A user with `CREATEDB` permission (or a pre-created database with full DDL access; Broch runs EF migrations on startup)
- A connection string in Npgsql format (see [`.env.example`](.env.example))
- The external DB's TLS settings — use `SSL Mode=VerifyFull`, which encrypts **and** authenticates the server (certificate chain + hostname). `SSL Mode=Require` only encrypts: anyone on the network path can impersonate the server and collect the credentials. If your provider signs with its own CA (RDS, DigitalOcean, Supabase, …), put its CA file in `./db-ca/` (mounted read-only into broch at `/etc/broch/db-ca`) and add `Root Certificate=/etc/broch/db-ca/<file>`. Self-managed Postgres on a network you fully trust might be on `Disable`

## Setup

```sh
# 1. Copy + fill the env template
cp .env.example .env
$EDITOR .env   # Set BROCH_MASTER_KEY, BROCH_WILDCARD_HOSTNAME, CADDY_ACME_EMAIL,
               # CLOUDFLARE_API_TOKEN, and BROCH_DB_CONNECTION_STRING.

# 2. Pull the images (broch, broch-caddy) + start
docker compose up -d

# 3. Wait for Caddy to issue certs + broch to come up
docker compose logs -f broch caddy

# 4. Verify: prints nothing when Broch answers. On error 503, `curl -sS https://broch.example.com/`
#    prints why: from Broch 2.2.0, a message that the master key does not match the database
#    means BROCH_MASTER_KEY is wrong (see below).
curl -fsS -o /dev/null https://broch.example.com/
```

If broch fails to connect to the DB at startup, the most common causes:
- Connection string typo (especially the `Host=` or password)
- TLS mismatch (`SSL Mode=VerifyFull` against a server that doesn't have TLS configured, or vice versa)
- Certificate verification failure under `VerifyFull`: the provider's CA is missing (add it to `./db-ca/` + `Root Certificate=`), or `Host=` is an IP / your own CNAME rather than the name on the server certificate
- Firewall: the DB doesn't accept connections from this host's IP
- DB doesn't exist (`Database=brochdb` but no such DB on the server)

Broch logs the actual Npgsql error on startup — `docker compose logs broch | grep -i postgres` will surface it.

A fresh install starts in sign-in setup: set up sign-in in the app with the one-time setup token (`docker compose exec broch cat /app/broch-setup-token`, then `https://broch.example.com/setup/identity`). See [Sign-in setup](../with-postgres/README.md#sign-in-setup), which applies here unchanged.

A wrong master key: from Broch 2.2.0, a `BROCH_MASTER_KEY` that does not match the database (for example a new `.env` on an existing database) leaves everything stored as it is and shows only a message saying so. See [A wrong master key](../with-postgres/README.md#a-wrong-master-key), which applies here unchanged, except that the database backup before the lost-key command, and any restore of it, uses your provider's tools (this variant has no backup script, so no saved copy of `.env`); after a restore, put the original key in `.env` and run `docker compose up -d` as there.

## A hostname under on-broch.io (optional)

Instead of a hostname in your own DNS, Broch 2.2.0 or later can use `share.<label>.on-broch.io`, a name Broch provides, with no DNS provider or DNS credential. It works exactly as in [`../with-postgres/`](../with-postgres/README.md#a-hostname-under-on-broch-io), with the same `.env` settings, except that to move the server you stop the old host's stack for good (`sudo systemctl disable --now broch-compose.service` if you installed the boot unit, then `docker compose down`), then point the new host at the same database, with the same `BROCH_MASTER_KEY` and `BROCH_PROVIDED_NAME_RETRY_SECRET` (needed until a license is activated) and the new address in `BROCH_PUBLIC_IP`. If the log says your own name is taken or reserved, Broch runs on another database than before: check `BROCH_DB_CONNECTION_STRING` first. If the database is lost, restore it with your provider's tools. Without a backup, follow "The database is lost" in [`../with-postgres/`](../with-postgres/README.md#a-hostname-under-on-broch-io): once a license has activated the name, that takes a recovery code from support.

<a id="developer-access-optional"></a>

## Access (optional)

Set `BROCH_ACCESS_DOMAIN` in `.env` and create `*.<that domain> A 127.200.0.1` (Broch creates it for a name under on-broch.io); Caddy issues the certificate and the `access-cert` service hands it to broch, exactly as in [`../with-postgres/`](../with-postgres/README.md#developer-access-optional).

## Scaling

Broch runs as a single instance and doesn't cluster: keep one `broch` replica, even against an external database. To grow, give the host more CPU and memory, or run independent stacks (for example one per region or team), each with its own database and license.

## Connection string examples

```text
DigitalOcean Managed (CA file from "Download CA certificate", saved as ./db-ca/ca-certificate.crt):
  Host=broch-db-do-user-1234.b.db.ondigitalocean.com;Port=25060;Database=brochdb;Username=broch;Password=YOUR-DB-PASSWORD;SSL Mode=VerifyFull;Root Certificate=/etc/broch/db-ca/ca-certificate.crt

AWS RDS / Aurora (CA bundle saved as ./db-ca/rds-global-bundle.pem, see below):
  Host=broch.abc123.us-east-1.rds.amazonaws.com;Port=5432;Database=brochdb;Username=broch;Password=YOUR-DB-PASSWORD;SSL Mode=VerifyFull;Root Certificate=/etc/broch/db-ca/rds-global-bundle.pem

Azure Database for PostgreSQL Flexible Server (public CA, system trust store):
  Host=broch.postgres.database.azure.com;Port=5432;Database=brochdb;Username=broch;Password=YOUR-DB-PASSWORD;SSL Mode=VerifyFull

Neon / Supabase / CloudSQL / RDS Proxy:
  Standard Npgsql format — copy from your provider's "Connection details" panel, then set
  SSL Mode=VerifyFull (plus Root Certificate= if the provider uses its own CA).
```

Fetch the Amazon RDS CA bundle (every RDS/Aurora region) into `./db-ca/`:

```sh
mkdir -p db-ca
curl -fsSL -o db-ca/rds-global-bundle.pem https://truststore.pki.rds.amazonaws.com/global/global-bundle.pem
```

The [AWS VM template](../../cloudformation/aws-vm/) ships this bundle for you (at `/opt/broch/db-ca/rds-global-bundle.pem` on the instance).

## Lifecycle

> **There is no upgrade from Broch 1.x.** Broch 2.x does not start on a database a 1.x server created, and changes nothing in it: install 2.x on a new, empty database. For another major version later, follow the upgrade steps in its release notes.

```sh
docker compose up -d               # Start
docker compose pull caddy && docker compose up -d   # Refresh the broch-caddy image (it tracks its release line)
docker compose logs -f broch caddy # Watch logs
docker compose down                # Stop. DB is external; no data is lost.
docker compose pull broch && docker compose up -d   # Roll forward to a new image
```

Caddy stays on the release line `docker-compose.yml` pins (`broch-caddy:X.Y`) until you take a newer release's files from this directory (re-applying your own edits to them); a line gets weekly security rebuilds while it is the newest released line, and stops once a newer one is released.

**Restarts:** Caddy and Broch run in the `netns` service's network namespace. A crash or restart of Caddy or Broch needs nothing from you, and nor does a host reboot on Docker Engine 29 or later (it waits a few seconds for `netns` before starting them); restart either by name (`docker compose restart broch`). Don't restart `netns` on its own or run `docker compose restart` for the whole stack: Caddy and Broch would stay in the old namespace, and the site would be down until you run `docker compose up -d --force-recreate`. That command is also the repair if the site is ever down after a reboot.

**Boot unit (optional, recommended):** even Docker Engine 29 waits only about 5 seconds for `netns`, so a slow host can miss that and leave the site down after a reboot. The boot unit [`broch-compose.service`](../broch-compose.service) runs the repair command each time Docker starts. It sits one directory above this one, so if you copied only this directory to the host, copy the unit file too and change the first command's path. The unit runs as root with none of your shell's environment, so it acts on this host's system Docker engine, whatever `DOCKER_HOST` or your `docker context` say, and reads the stack from this directory and `.env` alone. Use it only if the stack runs on that engine and needs no variable exported in your shell: otherwise it can start a second stack with empty volumes. To install it on a host with systemd, from this directory (the last command also re-creates the stack straight away, and waits for that to finish):

```sh
sudo cp ../broch-compose.service /etc/systemd/system/
sudo sed -i "s|^WorkingDirectory=.*|WorkingDirectory=$PWD|" /etc/systemd/system/broch-compose.service
sudo systemctl daemon-reload
sudo systemctl enable --now broch-compose.service
```

A start that fails is tried again five times, a minute apart, which can take over half an hour on a slow host, and then the unit fails: `systemctl status broch-compose` shows why, and once that is fixed `sudo systemctl restart broch-compose` puts it right. `sudo systemctl stop broch-compose` ends the retries, so run it first if you take the stack down or run `docker compose` yourself while it is retrying. Without systemd, have your init system run `docker compose up -d --force-recreate` in this directory after Docker starts. The stack starts again at every boot and Docker restart once the unit is enabled, so run `sudo systemctl disable --now broch-compose.service` too if you take it down for good.

Broch's log files, when you turn the log file on in the admin app, go in the `<project>_logs` volume (or the host directory `BROCH_LOG_VOLUME` names, see [`.env.example`](.env.example)), up to about 8 GB. Recovery doesn't need them.

## When to graduate from this example

When you'd rather deploy the VM, its managed Postgres and its secrets in one step → the VM templates [`../../bicep/azure-vm/`](../../bicep/azure-vm/) (Postgres Flexible Server, Key Vault) or [`../../cloudformation/aws-vm/`](../../cloudformation/aws-vm/) (RDS, Secrets Manager). Broch still runs as one replica there.
