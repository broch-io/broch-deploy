# Azure VM — Bicep template

Broch on a single Azure VM, deployed with Bicep. **This is the same template Broch, LLC runs for its own production deployment** — what you deploy here is what we run.

The VM runs the canonical [`with-postgres-external` + Caddy compose stack](../../docker-compose/with-postgres-external/) **verbatim** (cloud-init embeds it at deploy time, so the box runs the same bytes as a docker-direct deploy). You choose:

- **Database** — `databaseMode=Existing` (bring your own reachable PostgreSQL 14+ via a connection string), `databaseMode=Managed` (the template provisions a **private** Azure Database for PostgreSQL Flexible Server — VNet-injected, no public endpoint), or `databaseMode=Local` (PostgreSQL runs **on the VM** on a small dedicated data disk — zero DB prerequisites, but **you manage backups**; see [Local database](#local-database)).
- **DNS provider** — Caddy issues and auto-renews the certificates via ACME DNS-01 on Cloudflare, Azure DNS (the VM's managed identity — **no secret** — or a service principal) or Route 53; see [TLS](#tls--certificate--dns). The template does not take a certificate of your own: for that, use the Docker Compose [`with-postgres-byo-cert`](../../docker-compose/with-postgres-byo-cert/) variant.

**Bring your own domain.**

## What this provisions

```text
                                  ┌─────────────────────────────────────┐
internet ─ 80/443/443udp ───────▶ │ Azure VM — static public IP, NSG    │
                                  │   caddy  — wildcard TLS, ACME DNS-01 │
                                  │     ↳ HTTP ─▶ broch (localhost:8080) │
                                  └──────────────────┬──────────────────┘
                                                     │ TCP:5432 (SSL)
                                                     ▼
                                  ╔═════════════════════════════════════╗
                                  ║ Your external PostgreSQL            ║
                                  ║   (Azure Flexible Server, RDS, …)   ║
                                  ╚═════════════════════════════════════╝

  The VM is disposable: broch + caddy from the canonical with-postgres-external
  compose, started by systemd. Application state lives in the external DB; a small
  dedicated data disk persists Caddy's TLS cert store (and the Local-mode database)
  across recreation. SSH is closed by default — manage via `az vm run-command` /
  Azure Serial Console.
```

Caddy and broch share the network namespace of a do-nothing `netns` container, so broch listens only on localhost. To restart the whole stack, run `sudo systemctl restart broch`; never `docker compose restart` or a restart of `netns` alone, which leaves Caddy and broch in the old namespace and the site down until `sudo systemctl restart broch`. Restarting `broch` or `caddy` by name is fine. If the site doesn't answer a few minutes after a reboot, for example because the database was unreachable while the VM started, run `sudo systemctl restart broch`: Caddy waits for a healthy broch only so long, and nothing starts it after that.

- An Ubuntu 24.04 VM (default x86 `Standard_B2s`; ARM64 is an opt-in through two params, `vmSize` and `imageSku`, where Ampere capacity exists).
- A **static** Standard public IP — the address your DNS points at.
- An NSG: HTTP (80) + HTTPS/HTTP-3 (443 tcp+udp) from the internet. SSH (22) is **closed by default**; set `sshAllowedCidr` to a CIDR for break-glass SSH.
- A small **dedicated data disk** (`dataDiskSizeGb`, default 4 GiB Standard SSD) attached in **every** database mode. It backs `/var/lib/docker/volumes`, so Caddy's TLS certificate/ACME store survives VM recreation — a recreate re-uses the issued certificate instead of re-requesting it from Let's Encrypt (see [TLS](#tls--certificate--dns)) — and in `databaseMode=Local` it also holds the PostgreSQL data.
- cloud-init that drops in the canonical compose + Caddyfile + Caddy.Dockerfile, writes the **non-secret** `.env`, **fetches the master key, DB credential, DNS-01 credential and setup token from Key Vault at boot** (a registry token you supply travels in `customData` instead; see [Secrets & break-glass](#secrets--break-glass)), mounts the data disk at `/var/lib/docker/volumes`, installs Docker, and starts the stack via systemd. With `databaseMode=Local` it also runs Postgres on that disk (see [Local database](#local-database)).

Telemetry, logging, and the license are configured **in-app** (Configuration → …) after first sign-in — not in the deploy.

**Log files.** When you turn the log file on in the admin app, Broch writes it to `/var/log/broch` on the VM's **OS disk** (`.env` sets `BROCH_LOG_VOLUME=/var/log/broch`), never to the data disk, so logs never take the space of the certificate store or a Local database. Broch starts a new file each day and at 256 MB, and keeps at most 31 files and none older than 31 days: about 8 GB. The log files share the OS disk, the Ubuntu image's default size (30 GB), with the OS, Docker's images and containers and the swapfile. A server that logs more than 256 MB a day starts more than one file a day, so its files cover fewer than 31 days: to keep a longer history, ship logs to a collector (Datadog, OTLP or Application Insights, also set in the app). The directory is on the OS disk, so a VM recreate starts it empty. A VM deployed from an earlier version of this template keeps the compose file and `.env` it got at first boot, because the in-place upgrade (below) changes only `BROCH_VERSION`: it has no log directory until the VM is recreated from this one (a redeploy over the live VM cannot change its first-boot files; see [Recovering an existing installation](#recovering-an-existing-installation), and with `databaseMode=Local` keep the data disk), and log files turned on before that stay inside the container and go with it.

## Sizing

At **idle** (Local mode), the three containers total **~700 MB** resident — Caddy ~68 MB, broch/.NET ~205 MB, Postgres ~25–60 MB; the rest is the OS. cloud-init also provisions a **2 GB swapfile** for headroom on small/burstable sizes.

| `vmSize` | vCPU / RAM | Notes |
| --- | --- | --- |
| `Standard_B1ms` | 1 / 2 GiB | **Floor** — comfortable at idle (~1.2 GiB free, swap untouched). The single vCPU is the limiter under concurrency. |
| `Standard_B2s` | 2 / 4 GiB | **Recommended default** — the 2nd vCPU noticeably speeds boot convergence (ACME issuance, .NET JIT). |

> **The real workload is SSH tunnels.** Broch's load is long-lived tunnel connections, so the operative cost is `~700 MB baseline + (concurrent tunnels × per-tunnel cost)`. Per-tunnel cost is **small** — on the order of **1–2 MB RAM and a small fraction of a vCPU per concurrent tunnel** at idle, scaling modestly with relayed throughput. At these sizes the **single vCPU is the binding constraint** (connection count + keepalive), not RAM — memory has comfortable headroom on `B1ms` and the swapfile is a further cushion. `B1ms` is the **floor** and `B2s` the recommended **default**; do not size below `B1ms` for a production deployment.

## Prerequisites

- Azure CLI logged in (`az login`), Contributor on the target resource group. The right to create role assignments (**Owner, or User Access Administrator as well as Contributor**) is needed only for `dnsProvider=AzureDns` (on the DNS zone's resource group: the template grants the VM identity a DNS role there) or `adminObjectId` in no-SSH-key mode (the template grants it read on the break-glass vault) — both create role assignments.
- A database — **one of**: an existing **PostgreSQL 14+** reachable from the VM with a least-privilege role that owns its own database (`databaseMode=Existing`; see [Database setup](#database-setup)); let the template provision one (`databaseMode=Managed` — you set `postgresAdminPassword`); or run it **on the VM** with nothing to pre-arrange (`databaseMode=Local` — you manage backups; see [Local database](#local-database)).
- DNS for your wildcard hostname on a supported provider — Cloudflare, Azure DNS or Route 53 — and access to it (see [TLS](#tls--certificate--dns)). An Azure DNS zone must be in this subscription, and `dnsZoneResourceGroup` is required. With the VM's managed identity (`AzureDns`, no secret) the template **grants it *DNS Zone Contributor* on that resource group automatically**, which needs Owner, or Contributor plus User Access Administrator, there; with only Contributor, use a service principal (`AzureDnsServicePrincipal`). The credential's zone must hold the Share host and the [Developer Access](#developer-access-chosen-at-install) names (with an Azure DNS provider and automatic records, the deployer also needs permission to write record sets in that resource group).
- An identity provider app (Auth0, Entra ID / Azure AD, Okta, or any OIDC). Broch has no built-in local login; you set up sign-in in the app after the deploy ([Sign-in setup](#sign-in-setup)), and the setup page shows the redirect URI to register. See the [identity-provider guides](https://broch.io/docs/identity-providers/). Auth0 also needs an **API** (its Identifier is the audience you enter in the app), with the Broch application authorized for **User Access** on the API's **Application Access** tab — an API that requires that grant rejects every sign-in without it.
- **A master key** — **required** (≥32 chars), and you must **save it in your own secret store**: you supply the same value on every (re)deploy. Broch never sees it and cannot recover it, and the copy in the deployment's Key Vault is deleted with the resource group (soft-deleted, then purged after 7 days). On the **Azure Marketplace** wizard, a new installation gets a generated key: the wizard shows it and blocks Create until you paste it back and confirm you saved it. For a direct template deploy (CLI), generate it yourself with `openssl rand -base64 48`. For an existing Broch database it must be that database's key.
- **A setup token** (`setupToken`) — **required** (≥32 chars) on every deploy. It is the one-time token you enter to set sign-in up in the app. The Azure Marketplace wizard generates it and shows it once; for a direct template deploy, generate it with `openssl rand -hex 32`. Keep it until sign-in is set up (see [Sign-in setup](#sign-in-setup)).
- **A Let's Encrypt contact email** (`acmeEmail`). **Required** — a blank value fails validation instead of deploying a VM whose Caddy can't start.
- **No SSH key to prepare** — SSH is closed by default and the VM gets a generated break-glass password (`adminSshPublicKey` is an optional advanced override; the password lands in a Key Vault — see [Secrets & break-glass](#secrets--break-glass)).
- A Broch license — activated in-app after first sign-in (Configuration → License). Buy at [broch.io/pricing](https://broch.io/pricing).

## Database setup

*Only for `databaseMode=Existing`. `Managed` (provisions a private Flex Server) and `Local` (runs Postgres on the VM — see [Local database](#local-database)) need no pre-setup — skip this section.*

The VM connects as a least-privilege role that owns **only its own database** — never the server admin (which would expose every database on the server). As the server admin, from a host allowed through the DB firewall:

```sql
-- connected to the default 'postgres' database:
CREATE ROLE broch LOGIN PASSWORD '<generated>';
ALTER DATABASE brochdb OWNER TO broch;

-- then connected to 'brochdb' — REQUIRED on PG15+: the database owner does NOT
-- automatically get CREATE on the public schema, so migrations otherwise fail with
-- "42501: permission denied for schema public":
ALTER SCHEMA public OWNER TO broch;
```

After the VM deploys, add its public IP (a deployment output) to the database server's firewall.

**Connection string TLS.** Use `SSL Mode=VerifyFull`, e.g. `Host=<server>.postgres.database.azure.com;Database=brochdb;Username=broch;Password=<pw>;SSL Mode=VerifyFull`. It encrypts the connection **and** checks that the server's certificate chains to a trusted CA and names the `Host=` you connect to. `SSL Mode=Require` only encrypts, so an attacker on the network path could impersonate the server.

- **Azure Database for PostgreSQL** works as-is: its certificates chain to public roots already in the broch image. Use the server's real FQDN; an IP address or your own alias is not on the certificate and fails verification.
- **Private CA** (a server whose certificate is not publicly trusted): add `Root Certificate=/etc/broch/db-ca/<file>` to the string, and after the VM deploys copy that CA file to `/opt/broch/db-ca/<file>` on the VM. The compose file mounts it read-only into broch. Then run `cd /opt/broch && docker compose up -d broch` (over `az vm run-command`).
- **IP address or alias only**: switch to a host name the certificate covers, or have the certificate cover your host name. `SSL Mode=Require` is the explicit, unauthenticated fallback. Use it only for a confirmed limitation you accept.

## Local database

`databaseMode=Local` runs PostgreSQL **on the VM** (the bundled [`with-postgres`](../../docker-compose/with-postgres/) compose) — **nothing to set up first**. The template generates the Postgres password, and the database lives on the **dedicated data disk** the template attaches in every mode (`dataDiskSizeGb`, default **4 GiB** Standard SSD — Broch's database is tiny; size up only if you retain large audit/request-log history). cloud-init mounts that disk at `/var/lib/docker/volumes`, so the database **survives reboots and VM recreation** — the disk is a *separate* resource, so a from-scratch reprovision (or `az vm delete` + redeploy) reattaches it with data intact. The generated Postgres password is **derived** (from the resource group + VM name), so it stays the same across a recreate and still matches the surviving database. You can override it with **`localDbAdminPassword`** (re-supply the same value on every redeploy; no `;` or `"` and no leading or trailing space, since the bundled compose puts it unquoted into Broch's connection string). The password value is stored in **Key Vault** and fetched at boot — it is **not** in `customData`, so a plain subscription **Reader** can't read it (reading it needs an access policy on the vault; see [Secrets & break-glass](#secrets--break-glass)). The one residual note: the *derived default* is computable from the (public) resource names, so set an explicit `localDbAdminPassword` if you don't want it formula-derivable. Either way Postgres has **no host port** — the blast radius is in-container code execution, not the network.

> **If you script recreation/reprovisioning of a Local-mode VM,** that automation must (a) **not delete** the `<vmName>-data` disk and (b) re-pass `databaseMode=Local` — otherwise the new VM boots in the default mode with the disk attached but the database on it **ignored** (a deploy that "succeeds" but runs against the wrong/empty database). The disk itself is safe either way: it is declared in **every** database mode, so a redeploy in a different mode — even with `--mode Complete` — keeps it attached rather than deleting or detaching it. The hazard is running against the wrong database, not losing the disk.

**Sizing.** Choose `dataDiskSizeGb` at first deploy. Increasing it on a later redeploy resizes the Azure disk but does **not** auto-grow the ext4 filesystem — after the redeploy, run `sudo resize2fs /dev/disk/azure/scsi1/lun0` on the VM to use the new space (and note some disk tiers require a VM deallocate to resize). Shrinking is not supported.

**Upgrades and recreates have a brief outage in every database mode.** Broch runs as one instance and doesn't cluster, so there is no blue-green swap: an upgrade recreates the container in place (see [Pulling a new Broch image](#pulling-a-new-broch-image)), and a Local-mode recreate reattaches the same `<vmName>-data` disk to the new VM, which is down while it boots.

**Backups are yours.** Local has **no automated backups or point-in-time restore** — choose `Managed` or `Existing` if you need those. Back the Local database up yourself.

**Azure disk snapshot** (simplest) — snapshot the `<vmName>-data` disk on a schedule:

```sh
az snapshot create -g <rg> -n broch-data-$(date +%Y%m%d) \
  --source "$(az disk show -g <rg> -n <vmName>-data --query id -o tsv)"
```

**Logical dump** — `pg_dump` from the VM (no SSH needed):

```sh
az vm run-command invoke -g <rg> -n <vmName> --command-id RunShellScript --scripts '
set -eu; umask 077
cd /opt/broch || { echo "backup: /opt/broch is missing; no backup was written" >&2; exit 1; }
f=backup-$(date +%F-%H%M%S).sql.gz; p=backup-$$.sql.partial
clean() { rm -f "$p" "$p.gz"; }; trap clean EXIT
trap "echo backup: interrupted, no backup was written >&2; exit 1" HUP INT TERM
[ ! -e "$f" ] || { echo "backup: $f already exists; run it again" >&2; exit 1; }
docker exec broch-postgres-1 pg_dump -U broch brochdb > "$p" \
  || { echo "backup: pg_dump failed; no backup was written" >&2; exit 1; }
tail -n 10 "$p" | grep -q "^-- PostgreSQL database dump complete" \
  || { echo "backup: pg_dump output is incomplete; no backup was written" >&2; exit 1; }
{ gzip -n "$p" && ln "$p.gz" "$f"; } \
  || { echo "backup: compressing or saving the dump failed; no backup was written" >&2; exit 1; }
echo "backup: wrote /opt/broch/$f"'
```

The dump goes to a `.partial` file and becomes `/opt/broch/backup-<date>-<time>.sql.gz` only once `pg_dump` has finished and its output ends with PostgreSQL's completion line, so a failed run writes no backup and leaves your earlier ones as they were. Read the `message` that `az vm run-command invoke` prints, whatever status the command itself reports: a backup was written only when it shows `backup: wrote`, and a `backup:` line under `[stderr]` says why none was. A run cut off without warning (the VM losing power) can leave `backup-<number>.sql.partial` or `.sql.partial.gz` files: delete them. While it runs, the dump needs free space in `/opt/broch` for the uncompressed dump plus its compressed copy. `/opt/broch` is on the VM's OS disk, which a rebuilt VM does not keep, so copy each backup off the VM.

## Setup

```sh
# 1. Authenticate
az login
az account set --subscription <subscription-id>

# 2. Resource group
az group create --name broch-rg --location eastus

# 3. Fill in parameters
cp main.example.bicepparam main.bicepparam
$EDITOR main.bicepparam   # gitignored — non-secret values; pass secrets on the CLI below

# 4. Deploy (secrets via --parameters, never committed)
# brochMasterKey is REQUIRED — generate with `openssl rand -base64 48`, store it, and pass the
# SAME value on every (re)deploy. For an existing DB, use that database's key. No SSH key needed.
# setupToken is REQUIRED too — generate with `openssl rand -hex 32` and keep it until sign-in is set
# up (see "Sign-in setup").
az deployment group create \
  --resource-group broch-rg \
  --template-file main.bicep \
  --parameters main.bicepparam \
  --parameters \
      brochMasterKey='<openssl-rand-base64-48>' \
      setupToken='<openssl-rand-hex-32>' \
      databaseConnectionString='Host=broch.postgres.database.azure.com;Database=brochdb;Username=broch;Password=<pw>;SSL Mode=VerifyFull' \
      cloudflareApiToken='<token>'

# 5. Read the public IP
az deployment group show -g broch-rg -n main \
  --query properties.outputs.publicIpAddress.value -o tsv
```

> **The master key is yours to keep — save it.** `brochMasterKey` is the at-rest encryption root — Broch, LLC never sees it and cannot recover it. It is **required**: generate it with `openssl rand -base64 48` (the Marketplace wizard generates it for you), store it in your own secret store, and supply the **same** value on every (re)deploy (the template requires ≥32 chars; the server rejects values under 32 bytes at boot). For an **Existing** database it must be that database's key — a different key cannot decrypt what that key protects. From Broch 2.2.0, Broch then changes nothing and shows only a message that the master key does not match the database, until it starts with the right key (see [Correct a wrong master key](#correct-a-wrong-master-key); for an earlier version, see this README at its release tag). The key cannot be rotated: a new key on the same database is a wrong key.

### Correct a wrong master key

This applies to Broch 2.2.0 and later; for an earlier version, follow this README at the release you run (for example the `v2.1.3` tag). At every start, before it changes anything, Broch checks the master key against the database. When the key does not match, Broch runs no migration, writes nothing and keeps everything stored as it is. Every page then shows only this message, and `broch status` prints it as a failed `master-key` check:

```text
The master key (BROCH_MASTER_KEY) does not match this database. Start Broch with the key the database was first started with. If that key is lost, or Broch was set up again under the current key since, run the server once with --lost-master-key.
```

Broch asks for no setup token meanwhile, and retries nothing: fix the key, then restart, in one of the two ways below. Don't deploy an earlier Broch version to get rid of the message: a version before 2.2.0 does not check the key, so it starts under the wrong one and stores what it writes under it, which is lost once the right key is back. A database whose oldest encryption key is damaged shows the same message: restore a database backup, or use the lost-key command.

A server that was set up again under a new key on Broch 2.1 (it was started with another key, then given a new sign-in or license) shows this message once it is upgraded to 2.2.0. The lost-key command (below) keeps everything the new key can read, its sign-in and license included; going back to the original key instead loses what was set up since.

**Put the right key back.** Everything stored under it works again. The VM reads the key from Key Vault at its first boot only, so a redeploy over the VM you already have does not change the key it runs with. Either:

- **Delete the VM and redeploy with the right key** (the simpler way). Follow [Recovering an existing installation](#recovering-an-existing-installation): delete the VM, then redeploy with `brochMasterKey` set to the key you saved, the `setupToken` it asks for and `brochVersion` at the version you were running (a newer one migrates the database for good; that section says how to find it). The data disk and the Key Vault survive, the redeploy writes the right key to the vault, and the new VM reads it at its first boot.
- **Or correct the VM you have**, in two steps:
  1. Correct the VM in the Serial Console or over SSH (see **VM access** under [Secrets & break-glass](#secrets--break-glass)), or use the first way. Open `/opt/broch/.env` (`sudo nano /opt/broch/.env`) and replace the key between the single quotes on the `BROCH_MASTER_KEY=` line with the right key. Keep the quotes, and no single quote, line break or trailing backslash may be in the key, which needs at least 32 characters. Then run `sudo systemctl restart broch`, which recreates the container, so Broch is down for a moment. The editor shows the key on screen, and the Serial Console's output can reach the boot diagnostics log: if that matters, use SSH or the first way. Don't type the key on a command line: the shell keeps it in its history.
  2. Redeploy with `brochMasterKey` set to the right key, your `setupToken` and every other parameter as before (see [Retrying a failed deployment](#retrying-a-failed-deployment)), so the vault holds the key and a rebuilt VM gets it. If you open SSH for step 1 with a redeploy, that redeploy is this step. Pass the right key on every later redeploy too.

Once Broch has restarted, open the site: it shows the sign-in page (or, on a server never set up, the setup page), not the message. If the message is still there, compare the VM's key (`sudo grep '^BROCH_MASTER_KEY=' /opt/broch/.env`, in the Serial Console or over SSH as above, never over Run Command, whose output a Reader can read) and the Key Vault secret `broch-master-key` (from your own machine, with the access policy under [Secrets & break-glass](#secrets--break-glass)) with the key you saved, and restart again: a mistyped key gives the same message.

**The original key is lost.** The lost-key command removes the database's encryption keys the current master key cannot read, and with them every secret stored under them, for good. A mistyped key, or this VM's key while another server uses the database with the right one, looks the same as a lost one, so check the key first: the VM's (`sudo grep '^BROCH_MASTER_KEY=' /opt/broch/.env`, over SSH or in the Serial Console, never over Run Command), and the Key Vault secret `broch-master-key` and its older versions (from your own machine, with the access policy under [Secrets & break-glass](#secrets--break-glass): `az keyvault secret list-versions`, then `az keyvault secret show --version`). Then take a database backup (with `databaseMode=Local`, see [Local database](#local-database); otherwise your database's own backup or snapshot): together with the original key, should it turn up, it is the only way back. Then run these steps over Run Command (use your resource group and VM name):

1. Take the old setup token off the VM, since whoever holds it could set sign-in up once the keys are gone. Delete the `BROCH_SETUP_TOKEN` line and recreate the container, which still runs with it; while the keys are still there, Broch has the wrong key and changes nothing. The recreate also starts Broch with the settings now in `/opt/broch/.env`, its key included: the key the next steps check against the database and keep, so don't change it until step 4 is done. Do this step even if an earlier run already removed the keys: it is safe to repeat.

   ```sh
   az vm run-command invoke --resource-group <resourceGroup> --name <vmName> --command-id RunShellScript \
     --scripts "sed -i '/^BROCH_SETUP_TOKEN=/d' /opt/broch/.env && systemctl restart broch && echo restarted"
   ```

   The `[stdout]` part of its `message` must end with `restarted`; if it does not, read the error in `[stderr]`, fix it and run it again before step 2, which needs the container running. Every deploy, a rebuild included, writes the `setupToken` it is given to the Key Vault secret `broch-setup-token`, which a rebuilt VM reads: until sign-in is set up again, give every deploy a new one (at least 32 characters, for example from `openssl rand -hex 32`), never the one you saved. This is the exception to the parameter's own advice to enter the saved token on a retry.
2. See what it would remove. It changes nothing, prints how many encryption keys the current key cannot read, and, when there is something to remove, exits with code 2 on purpose, so Run Command may report the script as failed: read the `[stdout]` part of its `message`. If it says there is nothing to remove, skip step 3. Any other output is an error: fix what it names and run step 2 again.

   ```sh
   az vm run-command invoke --resource-group <resourceGroup> --name <vmName> --command-id RunShellScript \
     --scripts 'docker exec broch-broch-1 dotnet Broch.Api.dll --lost-master-key'
   ```

3. Remove the keys. It prints how many it removed and kept, and exits 0; a second run finds nothing to remove and exits 0 too. If it fails, run step 2 again and go on from its answer.

   ```sh
   az vm run-command invoke --resource-group <resourceGroup> --name <vmName> --command-id RunShellScript \
     --scripts 'docker exec broch-broch-1 dotnet Broch.Api.dll --lost-master-key --confirm'
   ```

4. Restart the stack with step 1's command, which also takes off a token line put back since (by hand or a rebuild); it must end with `restarted` too:

   ```sh
   az vm run-command invoke --resource-group <resourceGroup> --name <vmName> --command-id RunShellScript \
     --scripts "sed -i '/^BROCH_SETUP_TOKEN=/d' /opt/broch/.env && systemctl restart broch && echo restarted"
   ```

   Open the site: it shows the setup page, or the sign-in page if sign-in was set up under the current key, not the message. If it shows the setup page, Broch has written a one-time setup token to a file in its container, valid 60 minutes and replaced when it expires or Broch restarts (if the page refuses the token, read the file again); the token in Key Vault does not work on this VM any more. Read the file over SSH or in the Serial Console (see **VM access** under [Secrets & break-glass](#secrets--break-glass)), never over Run Command, whose output a Reader can read: `sudo docker exec broch-broch-1 cat /app/broch-setup-token`. If the site still shows the message, start again at step 1. If step 2 then finds keys to remove again, either this VM now runs another key than step 3 used (a rebuild read the vault's, or `/opt/broch/.env` was edited), or another server with another key is using this database: stop that server. Don't run step 3 again until you have settled which key the database keeps: what step 3 removed comes back only from the backup you took before it. If step 2 finds nothing and the message stays, the site's address is not answered by this VM.

Every secret stored under a removed key is lost: if sign-in was set up under one, it reopens [Sign-in setup](#sign-in-setup); if the license was, the License page asks for the license key from its email (support helps if the email is gone or the key no longer works); and a log destination's secret stored under one must be entered again. The key the VM runs with is the database's key from now on: keep it, and pass it as `brochMasterKey` on every redeploy, or a rebuilt VM starts with whatever the vault holds. A redeploy writes the key you pass to the vault, not to the running VM, so if you redeployed with another key while the original was lost, or changed `/opt/broch/.env` by hand, the vault holds another one now: redeploy once with the VM's key (`sudo grep '^BROCH_MASTER_KEY=' /opt/broch/.env`, over SSH or in the Serial Console, see **VM access** under [Secrets & break-glass](#secrets--break-glass)), a new `setupToken` as in step 1 and every other parameter as before (see [Retrying a failed deployment](#retrying-a-failed-deployment)). The vault keeps the values it held as older versions of the secret.

## TLS — certificate & DNS

You give the domain as two parts — `dnsZone` (a zone you own, e.g. `example.com`) and `shareSubdomain` (the label that hosts tunnels, default `broch`) — and Broch composes the public host `<shareSubdomain>.<dnsZone>` (e.g. `broch.example.com`), serving that host and `*.<shareSubdomain>.<dnsZone>`. Capturing them separately means the tunnel host is **always within the zone** by construction. `shareSubdomain` is required: Broch does not start with its host at the zone apex (a registrable domain such as `example.com`), so the template refuses a blank `shareSubdomain`, and a `dnsZone` of one label, at preflight. Broch needs a **wildcard** cert covering both; `dnsProvider` decides how Caddy gets it.

**Let's Encrypt, auto-renewing.** Caddy issues + renews the apex + wildcard via ACME DNS-01 (the only ACME challenge that issues wildcards), minting the cert against the DNS provider's API *before* any DNS points at the VM — so you validate first, cut DNS over last.

All provider modules are compiled into the broch-caddy image, so the choice is pure config:

- `dnsProvider=AzureDns` — Azure DNS via the VM's **managed identity** (no secret). Set `dnsZoneResourceGroup` (required); the template **grants the identity *DNS Zone Contributor* on that resource group automatically** (no manual step). The role assignment needs the deployer to have **Owner, or Contributor plus User Access Administrator**, on the zone's RG (User Access Administrator alone can't deploy there or write DNS records); with only Contributor, use `AzureDnsServicePrincipal` instead. RBAC propagation is eventual — Caddy retries until it lands. The grant is **RG-scoped** (Caddy's Azure module resolves the zone from the hostname, which may be any ancestor of it, so the template can't name one zone) — if that RG holds multiple DNS zones, consider putting the Broch zone in its own resource group so the VM gets contributor on only the one zone.
- `dnsProvider=AzureDnsServicePrincipal` — Azure DNS via a **service principal** you supply (`azureTenantId` + `azureClientId` + `azureClientSecret`), pre-granted DNS Zone Contributor on the zone. No deploy-time role assignment, so **Contributor is enough to deploy**, on the target resource group and, with `dnsAutoRecords=Auto`, on the zone's resource group too (the template writes the Developer Access record there). Also set `dnsZoneResourceGroup` (required).
- `dnsProvider=Cloudflare` — set `cloudflareApiToken` (Zone:Read + DNS:Edit).
- `dnsProvider=Route53` — set `awsAccessKeyId` + `awsSecretAccessKey` (Route 53 list+change rights on the zone).

**The issued certificate survives VM recreation — in every mode.** Caddy's cert/ACME store (the `caddy_data` volume) lives on the dedicated data disk, which is a separate resource that a VM delete + redeploy reattaches. A recreated VM therefore re-uses the already-issued certificate instead of re-requesting it — which matters because Let's Encrypt's production rate limits allow only ~5 duplicate certificates per week; repeated recreates without this persistence would lock TLS issuance out for up to a week.

**Your own certificate.** The template has no way to take one: Caddy is the only source of the VM's certificates. If you must use a certificate from your own CA, or your DNS is on a provider not listed above, run the Docker Compose [`with-postgres-byo-cert`](../../docker-compose/with-postgres-byo-cert/) variant, where you supply and renew the certificate files.

Watch issuance:

```sh
az vm run-command invoke -g broch-rg -n <vmName> --command-id RunShellScript \
  --scripts 'cd /opt/broch && docker compose logs --tail 50 caddy'
```

**DNS records — automatic by default.** With `dnsAutoRecords=Auto` (the default) the appliance
**creates and maintains the apex + wildcard A records for you**, pointing them at the VM's public IP
via the same `dnsProvider` credential Caddy uses for the cert — so a deploy goes straight to sign-in,
no records to create, and a changed IP self-heals. It manages `<shareSubdomain>` + `*.<shareSubdomain>`
inside the **DNS zone that owns the host**. Normally
that is `dnsZone`; the records are written there and the labels are the host relative to it. On Cloudflare the records are created
**DNS-only / grey-cloud** (proxying can't carry tunnel traffic). The records live in **your** zone, so
they **outlive teardown** — delete them by hand if you tear the VM down.

**A zone that is not `dnsZone` itself — `dnsZoneName`.** Auto-DNS writes into the zone that actually
**owns** the host. Normally that is `dnsZone`, so leave `dnsZoneName` **empty** (default). If the
Azure DNS zone is an **ancestor** of `dnsZone` (e.g. `dnsZone=corp.example.com`, but the Azure zone
is `example.com`), you must set **`dnsZoneName`** to that zone: the appliance then writes the records there and
derives the labels as the host relative to it. Left empty with `dnsAutoRecords=Auto`, the deployment fails at the Access record, after the VM
exists; a redeploy can't change the VM's boot configuration, so delete the VM before you deploy again with it set. This is the same zone Caddy resolves for the cert, so a
valid cert can no longer coexist with A-record writes that 404. A `dnsZoneName` that is neither the host
nor a parent of it is **refused** at preflight rather than writing a broken record. The Azure Marketplace wizard fills this from the DNS zone you pick. Developer
Access is required, so the zone must hold **both** the Share host (`<shareSubdomain>.<dnsZone>`) and the
Access names (`<accessSubdomain>.<dnsZone>`): when `dnsZoneName` names a zone that holds only one of them (a zone
delegated for the Share subdomain alone, say), the template refuses it at preflight. The template cannot see an
Azure zone you leave `dnsZoneName` empty for, so there a mismatch shows up as a failed record write or a failed
Access certificate. With an Azure DNS provider and `dnsAutoRecords=Auto`, the zone named by `dnsZoneName` (or, when
that is empty, `dnsZone`) must exist as an Azure DNS zone in `dnsZoneResourceGroup`, because the template
writes the Access record there.

Set **`dnsAutoRecords=Manual`** when something sits **in front of** the VM (a load balancer, reverse
proxy, or corporate NAT/egress) — its IP, not the VM's, is what clients must resolve — or when you
manage DNS out-of-band. In Manual mode, point DNS at
the public IP yourself, **DNS-only / grey-cloud**:

```text
A   broch.example.com    → <public-ip>
A   *.broch.example.com  → <public-ip>
```

Once the stack is up, set up sign-in, as below.

<a id="first-run-sign-in-setup"></a>

## Sign-in setup

A fresh install starts in sign-in setup (Broch 2.1.0 and later): Broch has no identity provider until you set one up in the app, and it asks for the one-time setup token you supplied as `setupToken`. It is required on every deploy, like `brochMasterKey`: the Azure Marketplace form generates it and shows it once, and for a direct deploy you generate it yourself (`openssl rand -hex 32`, at least 32 characters) and save it. The deployment stores it in the app Key Vault as `broch-setup-token`, and the VM reads it at first boot as `BROCH_SETUP_TOKEN`, like the master key. While that line is in `/opt/broch/.env`, unchanged, you never have to read a token back from the VM.

Open the `setupUrl` output (`https://<shareSubdomain>.<dnsZone>/setup/identity`), enter the token, enter your identity provider, register the redirect URI the page shows with it, and run the test sign-in as a user who holds one of its admin roles. Broch saves the provider only when that sign-in succeeds, and setup then closes.

> **The site shows only a message that the master key does not match the database?** Don't deploy again with a new key: see [Correct a wrong master key](#correct-a-wrong-master-key).

- The token does not expire, and works once per server start: if a setup session ends without saving a provider, restart Broch (`az vm run-command invoke --resource-group $RG --name $VM --command-id RunShellScript --scripts "docker restart broch-broch-1"`) to use it again.
- Keep it as private as the master key, and once sign-in works, take it off the VM, so a later restart into first-run setup cannot re-arm it: remove the `BROCH_SETUP_TOKEN` line from `/opt/broch/.env` and restart the stack (`--scripts "sed -i '/^BROCH_SETUP_TOKEN=/d' /opt/broch/.env && systemctl restart broch"`). To replace the token on a running VM, edit that line instead (at least 32 characters) and restart the stack the same way: the VM reads the vault secret at first boot only, so changing it in Key Vault does not reach a running VM.
- Lost the token before setup? Read the copy in the app Key Vault: add the access policy under [Secrets & break-glass](#secrets--break-glass) (each deploy resets it), then `az keyvault secret show --vault-name <keyVaultName> --name broch-setup-token --query value --output tsv`. That is the token your last deploy supplied; if the VM's `.env` line was changed since, the VM uses that value instead, and with the line removed it uses the token file below.
- The vault keeps `broch-setup-token` after setup, and every deploy, a recreate included (see [Recovering an existing installation](#recovering-an-existing-installation)), writes the token you supply there and the new VM reads it into `.env`. Broch ignores it while an identity provider is in force. So the token matters only if the installation returns to sign-in setup; take it off the VM again after a recreate. Once sign-in works, a retry or recreate can take a fresh `openssl rand -hex 32` value: keep the token only if you may need to run sign-in setup again. Leave the vault secret in place: every deploy writes it, so a deploy fails while it is soft-deleted. To recover it, add the access policy with `--secret-permissions get list set recover` (after the failed deploy, which resets the policies), run `az keyvault secret recover --vault-name <keyVaultName> --name broch-setup-token`, then deploy again.
- To start sign-in setup again (for example, locked out by a broken provider), run `docker exec broch-broch-1 dotnet Broch.Api.dll --reset-setup --clear-identity` over Run Command. With the `BROCH_SETUP_TOKEN` line still in `.env`, the reset does not re-arm that token: restart the stack (`--scripts "systemctl restart broch"`), then use it again; with the line removed, Broch writes a one-time token, valid 60 minutes, to `/app/broch-setup-token` in its container, and its log names the file and the command that reads it. Read it over SSH or in the Serial Console (see **VM access** under [Secrets & break-glass](#secrets--break-glass)) with `sudo docker exec broch-broch-1 cat /app/broch-setup-token`, never over Run Command, whose output a Reader can read.

## Developer Access (chosen at install)

Developer Access names endpoints under its own domain, which resolves to `127.200.0.1` on each developer's machine, where the `broch` CLI listens. `accessSubdomain` is required and defaults to `access`, so the Access domain is `access.<dnsZone>`. It is fixed when the VM is installed and cannot be changed from the app afterwards (Broch reads it from the deployment when it starts and never stores it), so choose it now. There is no install without it:

- It must differ from `shareSubdomain` and sit neither under nor above it, and `<accessSubdomain>.<dnsZone>` must be a DNS name (letters, digits and hyphens in each label, so no `_` in `dnsZone`); the template refuses these at preflight.
- The `*.access.<dnsZone>  A  127.200.0.1` record: with `dnsProvider=AzureDns` or `AzureDnsServicePrincipal`, and `dnsAutoRecords=Auto`, the deployment creates it in the DNS zone's own resource group (`dnsZoneResourceGroup`); on `AzureDnsServicePrincipal` the deployer needs permission to write record sets there. With Cloudflare, Route 53 or `dnsAutoRecords=Manual`, create it yourself (the `accessDnsHint` output prints it; use DNS-only, grey cloud, on Cloudflare). The VM's own automatic records never create it, since it does not point at the VM. A record the template created stays in your zone when you delete the resource group, and a redeploy writes the same record again (replacing a record set of that name that holds other values), so delete it by hand when you remove the installation, and give two installs in one zone different `accessSubdomain` values.
- Caddy issues the `*.access.<dnsZone>` certificate with the same `dnsProvider` credential and renews it; the `access-cert` container copies it to Broch after each renewal.
- That credential must control a zone that contains the Access names, not only a delegated Share zone. If `dnsZoneName` does not hold both the Share host and the Access domain, the template refuses the deployment at preflight; base and ancestor zones are accepted case-insensitively. Use a zone that holds both names, or, if your Access names must stay out of that zone, run the Docker Compose [`with-postgres-byo-cert`](../../docker-compose/with-postgres-byo-cert/) variant with your own Access certificate. This also applies when moving Access on a running VM.

Broch never stores the Access certificate or its key. It reads the Access domain only from the deployment (`BROCH_ACCESS_DOMAIN` in `/opt/broch/.env`), never from the app.

`accessSubdomain` is part of the VM's boot configuration, which a redeploy cannot change on a running VM. To move Access on a running VM, first create the new `*.<domain>  A  127.200.0.1` record, then set the domain in `/opt/broch/.env` and restart the stack; Caddy then issues the certificate for it:

```sh
az vm run-command invoke --resource-group $RG --name $VM --command-id RunShellScript --scripts \
  "sed -i '/^BROCH_ACCESS_DOMAIN=/d' /opt/broch/.env && echo \"BROCH_ACCESS_DOMAIN='access.example.com'\" >> /opt/broch/.env && systemctl restart broch"
```

Then check the certificate's health in Configuration → Access before moving endpoints. Broch does not start with an Access domain it refuses (for example one equal to, under or above the Share host, of one label, or ending in a numeric label), and Share stops with it: if it does not come back, read `docker logs broch-broch-1` over Run Command, correct the line and restart. A recreate builds a new VM whose `.env` comes from the deployment, so pass the new `accessSubdomain` on the next recreate; only a redeploy over the existing VM must keep it unchanged.

## Secrets & break-glass

**Key Vault (app secrets).** The deployment **always** creates a Key Vault (**access-policy mode**, name in the `keyVaultName` output) holding the deploy-time **app** secrets, which the VM's **user-assigned managed identity** reads at boot (a `get`-only access policy) and writes into `/opt/broch/.env` — so these secret **values never enter the VM's `customData`** (which a subscription Reader can decode; the secrets that do are listed under "Still in `customData`" below):

- `broch-master-key` — the at-rest encryption root (customer-supplied: generated by you or by the Marketplace wizard in your browser, never by the template). It is still born in your tenant and never transits Broch — Key Vault is just where the VM reads it from at boot.
- `db-connection-string` (Existing/Managed) **or** `postgres-password` (Local) — the database credential
- `broch-setup-token` — the one-time setup token (`setupToken`; see [Sign-in setup](#sign-in-setup))
- `cloudflare-api-token` / `azure-dns-client-secret` / `aws-access-key-id` / `aws-secret-access-key` — Caddy's DNS-01 credential (only the one your provider needs)

The deployment writes these via the control plane and grants the VM identity read via a vault **access policy** — both covered by **Contributor** on the resource group, so the **whole secrets path deploys as a plain Contributor** (no Owner / User Access Administrator). The one exception is `dnsProvider=AzureDns` managed-identity mode, which still creates a DNS-Zone-Contributor *role assignment* (needs Owner, or Contributor plus User Access Administrator, on the zone RG); every other path is Contributor-only (with an Azure DNS provider and `dnsAutoRecords=Auto`, on the zone's resource group as well, for the Developer Access record). Access policies also take effect immediately — no AAD-RBAC replication lag — so the boot-fetch isn't racing grant propagation (its retry loop stays as belt-and-suspenders). To read the secrets yourself, add an access policy for your principal on this vault (`az keyvault set-policy -n <keyVaultName> --upn <you> --secret-permissions get list set`, where `set` lets you rotate them as below; each redeploy resets the vault's access policies). Azure RBAC roles such as *Key Vault Secrets User* have no effect on an access-policy vault.

> **Tradeoff of access-policy mode:** adding access policies is itself a Contributor-level action, so anyone with **Contributor on this resource group** can grant themselves secret-read and read the app secrets. This is **not a new exposure** — a Contributor already has VM-level access (`az vm run-command` → `cat /opt/broch/.env`), so the vault is not a boundary against RG Contributors either way. The win over `customData` is against a subscription **Reader** (who could base64-decode `customData` but cannot read the vault), plus the break-glass password staying in the RBAC vault below that a Contributor **cannot** self-grant. Restrict resource-group Contributor membership accordingly.

**Break-glass password — a SECOND, isolated vault.** When no SSH key is supplied, the generated `vm-admin-password` is stored in its **own** Key Vault (name in the `breakGlassKeyVaultName` output, `<vmName>-bg-<id>`) that the **VM identity has no access to** — so a compromise of broch can't use the VM identity to read the host break-glass password. Set `adminObjectId` at deploy time and the template grants *you* *Key Vault Secrets User* on that vault, which holds **only that one secret** (or grant yourself that role on the vault manually).

> ⚠️ **The break-glass password rotates on every redeploy.** `vmPasswordSeed` defaults to a fresh value each `az deployment group create`, so the `vm-admin-password` secret is overwritten on every deployment run, a retry included. Any out-of-band copy of the old password stops working; re-read it from the break-glass vault after each deploy. To keep a stable password across redeploys, pass an explicit `vmPasswordSeed` (and store it yourself). Note the vault copy tracks the **latest deployment**, while an existing VM keeps its original password (Azure ignores `adminPassword` changes on a re-PUT) — after a retry over a live VM, reset with `az vm user update` if Serial Console is ever needed.

**VM access.** Inbound SSH is closed by default. The box is managed via `az vm run-command` (Azure RBAC — no SSH) and **Azure Serial Console**. Read a secret (a key, a token, a password) off the VM only over SSH or in the Serial Console, never over Run Command, whose output a resource-group Reader can read.

Both sign in as `broch`. Without an SSH key, both take the break-glass password. With `adminSshPublicKey`, SSH takes your key, and the VM has no password, so the Serial Console has no login until you set one as below. Set a new password first, with `az vm user update -g <rg> -n <vmName> -u broch -p <new>` (Contributor is enough), if the VM has none, if you cannot read the break-glass password from the break-glass vault (`adminObjectId` was not set, and a Contributor cannot grant it), or if the vault's copy no longer matches (every redeploy over this VM gives the vault a new value).

- **Serial Console:** its output can reach the VM's boot diagnostics log, which VM Contributors can read.
- **SSH:** open `sshAllowedCidr` with a redeploy over this VM, every parameter as before (see [Retrying a failed deployment](#retrying-a-failed-deployment)), then set the password as above if you use it. Like every redeploy, it writes the `brochMasterKey` and `setupToken` you pass to the vault: while you correct a wrong master key, pass the ones [that section](#correct-a-wrong-master-key) names. Supply `adminSshPublicKey` at the first deploy only if you want key-based SSH; on a VM you already have, leave it as it was.

**Runtime config.** `/opt/broch/.env` (mode `0600`) holds the config the compose reads. cloud-init writes the **non-secret** keys (hostname, DNS provider settings, etc.) from the deploy parameters; at boot the VM's identity **fetches the secrets from Key Vault and appends them** to the same file:

- `BROCH_MASTER_KEY` → broch's at-rest encryption root
- `BROCH_DB_CONNECTION_STRING` → `ConnectionStrings__BrochConnection` (mapped in compose)
- `BROCH_SETUP_TOKEN` → the one-time setup token
- `CLOUDFLARE_API_TOKEN` → Caddy's DNS-01 credential (Cloudflare mode)
- `AZURE_DNS_SUBSCRIPTION_ID` / `AZURE_DNS_RESOURCE_GROUP` / `AZURE_DNS_TENANT_ID` / `AZURE_DNS_CLIENT_ID` → Caddy's DNS-01 config for **Azure DNS** (cert issuance only — *not* sign-in, which is set up in the app; managed-identity mode uses only subscription + resource group; service-principal mode adds `AZURE_DNS_CLIENT_SECRET`, fetched from Key Vault)

Rotate a secret by editing `/opt/broch/.env` and running `docker compose up -d` (a **recreate** — `env_file` is only read at container create time, so a plain `docker restart` silently keeps the old values). Then update the stored copy, so a rebuilt VM's boot-fetch gets it: set it in **Key Vault** (with the access policy above) and pass the same value on your next redeploy, which writes what you enter (`brochMasterKey` and `setupToken` always). The database passwords are the exception, because Postgres keeps the password it has: for `Local`, change it in Postgres first (`sudo docker compose exec postgres psql -U broch -d brochdb -c "ALTER ROLE broch PASSWORD '<new-password>'"` in `/opt/broch`), then `POSTGRES_PASSWORD` in `.env`, then pass it as `localDbAdminPassword` on every redeploy (left blank, a redeploy writes the derived default); for `Managed`, redeploy with the new `postgresAdminPassword` first, then update `BROCH_DB_CONNECTION_STRING` in `.env`.

> **If the first-boot secret fetch fails** (e.g. the VM's managed-identity token isn't yet mintable via IMDS within the ~10-minute retry window, or the vault is unreachable — the app vault's access policy is immediate, so it is not a grant-propagation race), cloud-init aborts before enabling `broch.service`, so broch won't start — and because the fetch runs only on first boot, a plain reboot won't fix it. **Recover by deleting the VM and redeploying** (see [Recovering an existing installation](#recovering-an-existing-installation)): the data disk and the Key Vault secrets survive, and the new VM's first boot runs the fetch again. Re-enter the master key, the setup token (after the lost-key steps, until sign-in is set up again, a new one) and the inputs the vault doesn't hold, as that section lists. A redeploy over the existing VM doesn't help: it can't change the VM's boot configuration (`customData`), so it leaves the broken VM as it is.
>
> **Still in `customData`:** the non-secret config, and — for now — the private-registry token (`registryPassword`; it is also substituted into a runcmd, so it additionally appears in the VM's boot-diagnostics serial log, readable by VM Contributor — only relevant for private pre-release/beta image pulls, since it's empty for the public image). Moving it to Key Vault too is a follow-up; the master key, setup token, DB credential and the DNS-01 credentials (Cloudflare, Route 53, Azure service principal) are already Key Vault-only and absent from `customData`. No certificate or private key is in `customData` either: Caddy issues them on the VM, and they stay on its data disk.

## Retrying a failed deployment

A deployment that fails partway (quota, capacity, a permissions error on the DNS role assignment) leaves the already-created resources in the resource group. **Do not start over in a new resource group.** Fix the cause (e.g. request the quota increase the error links), then retry the **same deployment into the same resource group**:

- **Portal — Azure's Redeploy button on the failed deployment (the intended path).** The form comes back with every **non-secret** parameter prefilled from the failed attempt. **Re-enter the master key and the setup token** (after the lost-key steps, until sign-in is set up again, a new one) — plus `localDbAdminPassword` if you set one, and the registry token below if you used it. Every other vault-backed secret may be left blank: blank never overwrites, the boot-fetch list derives from your selections, and the values the failed attempt stored in the Key Vault are reused (the Managed admin password included — the pg module reads it back via `getSecret()`). `brochMasterKey` and `setupToken` are ARM-required, so an accidental empty submission is rejected at validation, before anything deploys.
- **CLI** — the same `az deployment group create`, re-supplying `brochMasterKey`, `setupToken` and the same exceptions.
- If the attempt being retried was a **recovery deployment** (`softDeletedVaultNames` populated — see [Key Vault soft-delete under Teardown](#teardown)), the prefilled names are safe to leave as-is: the recover pre-pass is a no-op over the now-live vaults.

**`SkuNotAvailable` on the Postgres server (`databaseMode=Managed`).** Some subscriptions and regions refuse the default burstable `Standard_B1ms` mid-deployment ("Specified SKU is not supported in this region"). `az postgres flexible-server list-skus -l <region>` lists the region's catalog but not subscription-level restrictions, so only a deployment confirms a SKU. Two routes:

- **Same region:** retry into the **same resource group** with a different `postgresSkuName` (`Standard_D2ds_v5` is general purpose and costs more). It is the one non-secret value you may change on a retry, because it is not part of the VM's `customData`. The rules below still apply, including re-entering the master key.
- **Another region:** treat it as a fresh first deployment. Delete the failed resource group (see [Key Vault soft-delete under Teardown](#teardown)) and deploy again in the new region. No data exists yet, so the master key can be a new one.

Every resource re-PUTs idempotently, including the VM: the boot-fetch list baked into its `customData` derives from the **selections** (database mode, DNS provider), not from which params were supplied, so a retry produces byte-identical `customData` no matter which vault-backed secret fields were filled (the registry token below is the exception) — which matters because Azure **rejects** a `customData` change on an existing VM (`PropertyChangeNotAllowed`).

Rules of the retry:

- **Same non-secret selections** (region, modes, provider, names) as the failed attempt — the retry resumes that deployment; it is not a chance to change shape. The prefilled form gives you this for free.
- **The master key must be the SAME value** as the failed attempt (stored-key contract). The setup token is required too: enter the one you saved (after the lost-key steps, until sign-in is set up again, a new one: see [Correct a wrong master key](#correct-a-wrong-master-key)), since a VM the failed attempt already booted keeps the token it read (a different value still lands in the vault, and a later recreated VM reads that one). Supplying a value in any other secret field **overwrites** the stored one — that is how you deliberately rotate a secret on a retry.
- The blank-reuse contract holds only for secrets the failed attempt actually **stored**. If the failure hit the Key Vault itself (nothing stored), re-enter the values; a blank whose secret was never stored fails **closed** — the boot-fetch halts on the missing vault secret and `broch.service` is never enabled (a Managed retry fails even earlier and louder: `getSecret` on the missing admin password is an ARM deployment error). Recover a VM bricked this way by deleting it and redeploying with the missing value.
- `localDbAdminPassword` is not reused either: left blank, the derived default replaces the stored Local password. Re-enter it if you set one.
- The registry token (`registryPassword`) is the exception to blank-reuse: it is in `customData`, not the vault. Re-enter it unchanged on every retry if you used it, and keep `accessSubdomain` unchanged too. Over an existing VM, a blank or different value changes its `customData`, so Azure rejects the VM update (`PropertyChangeNotAllowed`); if the failure predated the VM, a blank token leaves the box with no private image to pull.
- The break-glass `vm-admin-password` rotates on every run (see the warning above); on a retry over an existing VM the vault copy diverges from the VM's real password — reset with `az vm user update -g <rg> -n <vmName> -u broch -p <new>` if Serial Console is ever needed there.

The Azure Marketplace wizard is deliberately **first-deployments-only** (conditional required/visible fields, which the raw form cannot do); the Redeploy button is the one retry surface.

## Recovering an existing installation

Recovering a broken or dead box (VM corrupted, region incident, accidental delete) is a **redeploy of the prior deployment — not a fresh deploy**. The state that matters is the database; the VM is stateless and rebuildable. The one hazard is the **version**: Broch runs EF migrations on boot, so a redeploy at a *newer* version than the database silently migrates it **irreversibly** — recovery must come back at the version you were running, and upgrades stay a separate, deliberate step.

**If the VM still exists, delete it first** (`az vm delete -g <rg> -n <vmName> --yes`). A redeploy over a live VM can't change its boot configuration (`customData`), so it would leave the broken VM as it is. The data disk and the Key Vaults are separate resources and survive; so does the OS disk, which you can delete once the new VM is up.

The recovery path brings back the version that deployment used:

- **Azure portal** — resource group → **Deployments** → select the prior successful deployment → **Redeploy**. Every non-secret parameter — `brochVersion` included — comes back prefilled, and every secret field comes back blank. Re-enter the master key (same value), the setup token (the new VM reads it into `.env`; see [Sign-in setup](#sign-in-setup); after the lost-key steps, until sign-in is set up again, a new one), `localDbAdminPassword` if you set one, and the registry token (`registryPassword`) if you used it: it lives only in the VM's `customData`, not the Key Vault. `accessSubdomain` is part of `customData` too: keep the prefilled value, or, if you moved the Access domain in the VM's `.env` since that deployment, enter the subdomain of `dnsZone` the VM ran with; otherwise the new VM goes back to the old domain. Other secrets left blank keep their Key Vault values (see [Retrying a failed deployment](#retrying-a-failed-deployment)).
- **CLI** — re-run `az deployment group create` with your original parameter file and the same secrets (the setup token as above), with `accessSubdomain` set as above.

If you've upgraded in place since (see [Pulling a new Broch image](#pulling-a-new-broch-image)), change `brochVersion` to the version you're running: an in-place upgrade edits only the VM's `.env`, so the deployment record still holds the version you deployed.

**Do not recover through a fresh marketplace wizard run.** The listing republishes with each Broch release, so a fresh wizard defaults `brochVersion` to the *latest* release — newer than your database if you have not upgraded since. It also defaults to generating a new master key, which can't decrypt the secrets your existing database holds. If the wizard is your only option, overwrite the version default with the version you were running, and choose **Use my existing key** with the key you saved.

Where to find the version you were running:

- **Box dead**: resource group → **Deployments** → the prior deployment → **Inputs** shows the `brochVersion` it deployed. An in-place upgrade doesn't change that record, so if you've upgraded since, use the version you upgraded to.
- **Box alive**: **System status** in the top bar shows the server version, and so does `https://<shareSubdomain>.<dnsZone>/healthz/ready` (`version`, in its JSON), which also answers, with a 503, while the site shows the master-key message; or read the line with `grep '^BROCH_VERSION=' /opt/broch/.env` via `az vm run-command` (never print the whole file: it holds the master key).

## Pulling a new Broch image

> **There is no upgrade from Broch 1.x.** Broch 2.x does not start on a database a 1.x server created, and changes nothing in it: install 2.x on a new, empty database.

The documented upgrade is the same in-place flow for everyone — edit one line + recreate:

```sh
az vm run-command invoke -g broch-rg -n <vmName> --command-id RunShellScript --scripts '
  cd /opt/broch || exit 1
  new="<version>"
  old=$(sed -n "s/^BROCH_VERSION=//p" .env)
  case "$old" in
    "${new%%.*}".*) ;;
    *) echo "upgrade: refused, nothing changed: this VM is set to $old, and $new is not the same major version" >&2; exit 1 ;;
  esac
  BROCH_VERSION="$new" docker compose pull broch || { echo "upgrade: could not pull $new, nothing changed" >&2; exit 1; }
  sed -i "s|^BROCH_VERSION=.*|BROCH_VERSION=$new|" .env
  docker compose up -d broch'
```

Read the `message` it prints: Run Command can report success whatever the script did. The command refuses another major version (say `2.2.0` → `3.0.0`), which has upgrade steps of its own in its release notes. It also refuses when the VM is set to a tag with no version number, such as `latest`: set `BROCH_VERSION` in `/opt/broch/.env` to the version the VM runs first. `<version>` must be a version number too: `latest` is refused.

Caddy keeps serving across the broch restart. Broch migrates the database on boot, and a migration can't be undone, so back up the database first and set an exact version. Never set an older version than the VM runs: the database is already migrated for the newer one, and the command does not check that. Run one Broch instance per database: it doesn't cluster. If the site then shows only a message that the master key does not match the database, see [Correct a wrong master key](#correct-a-wrong-master-key).

Caddy runs the release line of the template the VM was built from (`broch-caddy:X.Y` in `/opt/broch/docker-compose.yml`). The upgrade above moves Broch only; a VM built from a newer release's template takes that release's line. A line gets weekly security rebuilds while it is the newest released line, and stops once a newer one is released.

**Private / pre-release images.** The image defaults to the public `ghcr.io/broch-io/broch` — a normal deploy needs nothing. To run a private pre-release/beta image you've been granted, set `brochImage` and `registryPassword` (the `registryServer`/`registryUsername` default to GHCR, so the token is usually all you supply); the template logs in on the VM before pulling.

## Taking over an existing database

Pointing this VM at a database another Broch instance already uses is a **migration, not a test**:

- **One instance per database.** Broch does not cluster — don't run two instances against the same DB at once. Stop the other first.
- **Version match.** A different image version migrates the schema on boot; pin `brochVersion` to the version the other instance runs.
- **Master key must match** — a fresh key cannot decrypt stored state.
- **Back up** the database + master key, and validate against a restored copy first.

## Teardown

In **Existing/Managed** mode the database is separate, so the box is disposable (back up the DB + master key, not the VM) — the `<vmName>-data` disk holds only the TLS certificate store, which is re-issuable, so deleting it costs at most a fresh ACME issuance on the next deploy (avoid churning it repeatedly — see the rate-limit note under [TLS](#tls--certificate--dns)). **In `databaseMode=Local`, that same `<vmName>-data` disk holds your entire database** — a separate resource that deliberately survives VM deletion, so teardown must treat it as the thing to preserve (and the disk-cleanup step below deliberately excludes it).

If you deployed into a **dedicated resource group** and have **no Local database to keep** — Existing/Managed mode, or you have already snapshotted/moved the `<vmName>-data` disk out of the group — teardown is one line:

```sh
az group delete --name <dedicated-rg> --yes
```

> ⚠️ **In `databaseMode=Local`, `az group delete` DESTROYS your database.** It removes *every* resource in the group, **including the `<vmName>-data` disk** — `deleteOption: Detach` only protects the disk when the *VM* is deleted via the VM API, **not** when the enclosing group is deleted. To keep a Local database, do **not** use `az group delete`: first snapshot or move the `<vmName>-data` disk out of the group (see [Local database](#local-database)), or delete resources individually with the `-data`-excluding filter below.
>
> **Redeploying that database into a resource group with another name, or in another subscription?** Read `POSTGRES_PASSWORD` from `/opt/broch/.env` (without its quotes) **before** teardown, and pass it as `localDbAdminPassword` when you redeploy. Read it on the VM, over SSH or in the Serial Console (see **VM access** under [Secrets & break-glass](#secrets--break-glass)), never over Run Command, whose output a Reader can read. The generated password is derived from the resource group (its name and subscription) and the VM name, so the new deployment would derive a different one, and Postgres keeps the password the database was created with. Keep `vmName` the same too: the disk is `<vmName>-data`.
>
> ```sh
> sudo grep '^POSTGRES_PASSWORD=' /opt/broch/.env
> ```

**If the VM shares a resource group with your database** (or anything else you want to keep), do **not** delete the group — it takes the DB with it. Delete only this deployment's resources (default `vmName` is `broch`):

```sh
RG=broch-rg VM=broch
az vm delete         -g $RG -n $VM --yes
az network nic delete        -g $RG -n $VM-nic
az network public-ip delete  -g $RG -n $VM-pip
az network vnet delete       -g $RG -n $VM-vnet
az network nsg delete        -g $RG -n $VM-nsg
# az vm delete leaves the OS disk — remove it too. The `!ends_with(...,'-data')` filter EXCLUDES the
# dedicated data disk so a teardown never silently destroys your Local-mode database (starts_with(
# 'broch-data', 'broch') would otherwise match it). Delete it explicitly only when you truly want it
# gone — in Existing/Managed it holds only the re-issuable TLS cert store, in Local your DATABASE:
#   az disk delete -g $RG -n $VM-data --yes
# Build the query in a variable with `!` SINGLE-quoted: in an interactive shell (history-expansion on by
# default) a double-quoted `!ends_with` is taken as a history event -> `bash: !ends_with: event not found`
# and the filter never runs. Single quotes around the `!` segment suppress that; $VM still expands.
Q='[?starts_with(name, '"'$VM'"') && !ends_with(name, '"'-data'"')].id'
az disk list -g $RG --query "$Q" -o tsv | xargs -r az disk delete --yes --ids
```

> **Key Vault soft-delete.** The deployment creates a Key Vault for the app secrets (`<vmName>-app-<id>`), **plus a second one for the break-glass password** (`<vmName>-bg-<id>`) in no-SSH-key mode — both deterministic (the `keyVaultName` / `breakGlassKeyVaultName` outputs). After a teardown that removes a vault, it stays **soft-deleted for 7 days**, and a fresh deployment into a recreated **same-name, same-region** resource group derives the same vault names and would otherwise fail with *"A vault with the same name already exists in deleted state"*. To handle this, pass the exact soft-deleted vault name(s) in **`softDeletedVaultNames`**: the deployment recovers each vault whose name it is about to reuse, then proceeds (you supply exactly the same fields either way; supplied values overwrite the recovered secrets). The **marketplace wizard fills this automatically** from a live probe of the subscription's soft-deleted vaults matching this group + region; **raw-form / Redeploy** deployers read the exact name from the error and list it. Recovery is matched on the **exact name**, which makes it robust to template-version drift: a ghost left by an **older template version** (different salt/scheme) simply is not matched — it expires on its own while this deployment creates a fresh, differently-named vault, never a hard failure. The same exact-name match makes an **auth-mode switch safe**: recreating an old SSH-key deployment in password mode finds no break-glass ghost of the new name, so it just creates one fresh (no loud failure). Recreating the group in a **different region** likewise derives fresh names — nothing to recover, leave `softDeletedVaultNames` empty. The recover pass is idempotent — over a live vault of the same name it is a no-op — so a Redeploy retry that carries the names over is safe. Why the pre-pass exists at all: Azure silently auto-recovers a soft-deleted vault on a plain PUT **only when the request matches the vault's state at deletion** — the break-glass vault (RBAC, constant properties) usually passes, but the app vault's access policy names the PREVIOUS deployment's VM identity, and every deployment mints a fresh one, so it can never match without an explicit `createMode: recover` pre-pass. Purge protection is deliberately **off** so the names stay reclaimable (`az keyvault purge` remains available if you ever need a name freed early).
