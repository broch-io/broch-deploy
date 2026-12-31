# with-postgres + Caddy docker-compose

Production-shape Broch on a single VM: server + bundled Postgres + Caddy as a reverse proxy with automatic Let's Encrypt TLS, including the wildcard cert for Share URLs. This is what most self-hosters want.

## Architecture

```
                  ┌──────────────────────────────────────────┐
internet ──────▶  │ caddy (80/443/443udp via netns)          │
                  │   ↳ TLS for broch.example.com (apex)     │
                  │   ↳ TLS for *.broch.example.com (wild)   │
                  │   ↳ ACME DNS-01 via Cloudflare           │
                  └────────────────┬─────────────────────────┘
                                   │ HTTP to localhost:8080 (same namespace)
                  ┌────────────────▼─────────────────────────┐
                  │ broch (localhost:8080 only)              │
                  └────────────────┬─────────────────────────┘
                                   │
                  ┌────────────────▼─────────────────────────┐
                  │ postgres (5432, internal only)           │
                  │   ↳ named volume: postgres_data          │
                  └──────────────────────────────────────────┘
```

Only Caddy is reachable from outside the host. Caddy and Broch share one network namespace, owned by the `netns` service, which publishes ports 80 and 443 and runs nothing else. Caddy reaches Broch on `localhost:8080`, Broch listens only there, and Broch trusts the client address Caddy forwards because Caddy connects from loopback, so the template sets no trusted-proxy range. Postgres is on the stack's private Docker network.

## Prerequisites

- Docker Engine 29 or later (use the latest stable release) with the `docker compose` v2 plugin (an earlier engine may leave Caddy or Broch stopped after a reboot; see **Restarts** under [Lifecycle](#lifecycle))
- A VM with public IPs (v4 and ideally v6) and ports 80 / 443 open
- A registered domain on **Cloudflare** (Azure DNS and Route 53 work too — see [Using a different DNS provider](#using-a-different-dns-provider)). [A hostname under on-broch.io](#a-hostname-under-on-broch-io) needs neither this nor the token below
- A Cloudflare API token scoped to that zone with **Zone:Read + DNS:Edit** — create one at <https://dash.cloudflare.com/profile/api-tokens> using the "Edit zone DNS" template
- An identity provider (Auth0, Entra ID, Okta, or any OIDC). Broch has no built-in local login; you set up sign-in in the app after the first start (see [Sign-in setup](#sign-in-setup)). See the [identity-provider guides](https://broch.io/docs/identity-providers/). Auth0 also needs an **API** (its Identifier is the audience you enter in the app), with the Broch application authorized for **User Access** on the API's **Application Access** tab — an API that requires that grant rejects every sign-in without it.
- Optional: a Broch license — activated in-app after first sign-in (Configuration → License). Buy at <https://broch.io/pricing>

## DNS records

(Not for [a hostname under on-broch.io](#a-hostname-under-on-broch-io): Broch creates its records.)

In your Cloudflare zone, create records for the hostname **and** its wildcard. Every Share URL is `<name>.broch.example.com`, and a wildcard record doesn't cover its own bare name:

```text
A     broch.example.com      →  <your-VM-public-IPv4>
A     *.broch.example.com    →  <your-VM-public-IPv4>
AAAA  broch.example.com      →  <your-VM-public-IPv6>    (if available)
AAAA  *.broch.example.com    →  <your-VM-public-IPv6>    (if available)
```

These records are for resolution only; you create none for the certificate. Caddy uses DNS-01 to prove zone control and Let's Encrypt issues the wildcard from there. To have Caddy create and maintain the A records with the same token, see [`dynamic-dns.caddy`](dynamic-dns.caddy).

> **Cloudflare proxy ("orange cloud"):** turn it **OFF** for these records. Caddy needs to receive the real client IPs, and the DNS-01 challenge needs to reach Cloudflare's DNS API not the proxy edge. The orange cloud also re-encrypts with its own cert, which conflicts with Caddy's TLS.

## Setup

On Ubuntu 22.04, Ubuntu 24.04 or Debian 12, the [installer](../installer/README.md) does all of this with one command. By hand:

```sh
# 1. Copy + fill the env template
cp .env.example .env
$EDITOR .env

# 2. Pull broch, postgres and broch-caddy (Caddy with the DNS-01 modules) + start
docker compose up -d

# 3. Watch the logs while Caddy provisions certs (first run takes ~30-60s)
docker compose logs -f caddy

# 4. Once you see "certificate obtained successfully", verify the endpoint: it prints nothing
#    when Broch answers. On error 503, `curl -sS https://broch.example.com/` prints why: from
#    Broch 2.2.0, a message that the master key does not match the database means
#    BROCH_MASTER_KEY is wrong ("A wrong master key" below).
curl -fsS -o /dev/null https://broch.example.com/
```

<a id="first-run-sign-in-setup"></a>

## Sign-in setup

Requires Broch 2.1.0 or later.

A fresh install starts in sign-in setup: Broch has no identity provider until you set one up in the app, and it asks for a one-time setup token:

```sh
# Read the token (valid 60 minutes; a new one is written when it expires)
docker compose exec broch cat /app/broch-setup-token
```

Open `https://broch.example.com/setup/identity`, enter the token, enter your identity provider, register the redirect URI the page shows with it, and run the test sign-in as a user who holds one of its admin roles. Broch saves the provider only when that sign-in succeeds, and then setup closes.

- **No file, or the token stopped working:** run `docker compose restart broch`. With no `BROCH_SETUP_TOKEN` in `.env`, a restart always writes a new token while sign-in is not set up.
- **Your own token instead:** set `BROCH_SETUP_TOKEN` in `.env` (at least 32 bytes, `openssl rand -base64 32`) and `docker compose up -d`. It does not expire and works once per server start; once sign-in is set up, remove it from `.env` and run `docker compose up -d` again (a restart keeps the old environment). Starting sign-in setup again (below) does not re-arm it until the next start.
- **Once sign-in is set up**, Broch removes the file and arms no new token. To start sign-in setup again (for example, locked out by a broken provider), run `docker compose exec broch dotnet Broch.Api.dll --reset-setup --clear-identity`, then read the new token with the command above. To store a provider from the host without the setup page, pipe its JSON to `docker compose exec -T broch dotnet Broch.Api.dll --set-identity -`; the JSON holds the provider's client secret, so delete any file you kept it in afterwards.

## A wrong master key

This applies to Broch 2.2.0 and later. At every start, before it changes anything, Broch checks `BROCH_MASTER_KEY` against the database. When the key does not match, Broch runs no migration, writes nothing and keeps everything stored as it is. Every request but `/healthz` (which still answers 200, so the container counts as healthy) then gets a 503 with this message, and `broch status` prints it as a failed `master-key` check:

```text
The master key (BROCH_MASTER_KEY) does not match this database. Start Broch with the key the database was first started with. If that key is lost, or Broch was set up again under the current key since, run the server once with --lost-master-key.
```

Broch asks for no setup token meanwhile, and retries nothing. Don't set `BROCH_VERSION` back to get rid of the message: a version before 2.2.0 does not check the key, so it starts under the wrong one and stores what it writes under it, which is lost once the right key is back. A database whose oldest encryption key is damaged shows the same message: restore a backup, or use the lost-key command.

Docker Compose takes a key exported in your shell over the one in `.env`, so before either fix run `printenv BROCH_MASTER_KEY` in the shell you use. If it prints a key, save it first: it may be the one the database was first started with. Then run `unset BROCH_MASTER_KEY`, again in every new shell, or remove it where it is set (a shell profile, for example). While a wrong key is exported, `docker compose up` starts Broch under it whatever `.env` says, and the lost-key command with `--confirm` then deletes the encryption keys only the right key can read. Then fix it in one of two ways:

- **Put the right key back:** set `BROCH_MASTER_KEY` in `.env` to the key the database was first started with and run `docker compose up -d` (a restart keeps the old environment). Everything stored under it works again: the site shows the sign-in page (or, on a server never set up, the setup page), not the message. A mistyped key gives the same message.
- **The original key is lost:** the lost-key command removes the database's encryption keys the current key cannot read, and with them every secret stored under them, for good. A mistyped key, or this server's key while another server uses the database with the right one, looks the same as a lost one, so check the key first (your saved copies of `.env`, the backups' included, and any key your shell exported), and back up the database ([Persistence](#persistence)): together with the original key, should it turn up, the backup is the only way back (its saved `.env` holds the current key, so restore it as it is, then put the original key in `.env` and run `docker compose up -d`). Then:
  1. Check that your shell exports no key: `printenv BROCH_MASTER_KEY` must print nothing. No override file may set the key either. If `.env` sets `BROCH_SETUP_TOKEN` (or an override file or your shell does), remove it or give it a new value of at least 32 bytes (`openssl rand -base64 32`): whoever holds the old one could set sign-in up once the keys are gone. Then, either way, run `docker compose up -d --force-recreate broch`: the running container may still have the old value, and the recreate starts Broch with the settings now in `.env`, its key included: the key the next steps check against the database and keep, so don't change it until step 4 is done. While the keys are still there, Broch has the wrong key and changes nothing. If the command ends with an error, fix it and run it again before step 2. Do this step even if an earlier run already removed the keys: it is safe to repeat.
  2. `docker compose exec broch dotnet Broch.Api.dll --lost-master-key` changes nothing: it prints how many encryption keys the current key cannot read, and, when there is something to remove, exits with code 2 on purpose. If it says there is nothing to remove, skip step 3. Any other output is an error: fix what it names and run step 2 again.
  3. `docker compose exec broch dotnet Broch.Api.dll --lost-master-key --confirm` deletes those encryption keys and nothing else, prints how many it removed and kept, and exits 0 (a second run finds nothing to remove). If it fails, run step 2 again and go on from its answer.
  4. Check that no old `BROCH_SETUP_TOKEN` is back in `.env`, an override file or your shell, and that `printenv BROCH_MASTER_KEY` still prints nothing, then restart Broch: `docker compose up -d --force-recreate broch`; if it ends with an error, fix it and run it again. The site shows the setup page, or the sign-in page if sign-in was set up under the current key, not the message. On the setup page: if you gave `BROCH_SETUP_TOKEN` a new value, enter it; if you removed it, read the one-time token as [Sign-in setup](#sign-in-setup) says (`docker compose exec broch cat /app/broch-setup-token`). If the site still shows the message, start again at step 1. If step 2 then finds keys to remove again, either this server now runs another key than step 3 used (`.env` was edited), or another server with another key is using this database: stop that server. Don't run step 3 again until you have settled which key the database keeps: what step 3 removed comes back only from the backup you took before it. If step 2 finds nothing and the message stays, the site's address is not answered by this server.

  Every secret stored under a removed key is lost: if sign-in was set up under one, it reopens [Sign-in setup](#sign-in-setup); if the license was, the License page asks for the license key from its email (support helps if the email is gone or the key no longer works); a log destination's secret stored under one must be entered again; and [a hostname under on-broch.io](#a-hostname-under-on-broch-io) loses its credential: before a license was activated the server enrolls it again with the retry secret, and after that you need a recovery code from support. The key in `.env` is the database's key from now on: keep it with your backups.

A server that was set up again under a new key on Broch 2.1 (it was started with another key, then given a new sign-in or license) shows this message once it is upgraded to 2.2.0. The lost-key command keeps everything the new key can read, its sign-in and license included; going back to the original key instead loses what was set up since.

## What's required in `.env`

| Variable                  | What it is                                                        |
| ------------------------- | ----------------------------------------------------------------- |
| `BROCH_MASTER_KEY`        | At-rest encryption root. Server won't start without it — `openssl rand -base64 48`. |
| `BROCH_WILDCARD_HOSTNAME` | Your real DNS name: a subdomain such as `broch.example.com`, not your domain `example.com` itself, which Broch refuses at start. It and its wildcard (`*.broch.example.com`) must resolve to this host's public IP (see [DNS records](#dns-records)). Or [a hostname under on-broch.io](#a-hostname-under-on-broch-io), which Broch provides. |
| `CADDY_ACME_EMAIL`        | Let's Encrypt account contact. Compose won't start while blank.   |
| `CLOUDFLARE_API_TOKEN`    | For the default Cloudflare provider: a Zone:Read + DNS:Edit token for the zone hosting your hostname. Another provider uses its own variables instead (see [Using a different DNS provider](#using-a-different-dns-provider)). |
| `POSTGRES_PASSWORD`       | Strong password for the bundled Postgres. No `;` or `"`, and no leading or trailing space (it goes unquoted into Broch's connection string). |

A Broch license is activated in-app on first sign-in (Configuration → License) — there's no env var for it.

<a id="a-hostname-under-on-broch-io"></a>

## A hostname under on-broch.io (optional)

Requires Broch 2.2.0 or later, with the `broch-caddy` image of the same release line.

Instead of a hostname in your own DNS, Broch can provide one. You choose a label, `acme` for example, and the server runs at `share.acme.on-broch.io`, with Access at `access.acme.on-broch.io`. Broch creates the DNS records and answers the certificate challenges, so you need no DNS provider and no DNS credential. Caddy still gets the certificates itself, and their keys stay on this host.

You need a fixed public IPv4 address, with ports 80 and 443 open to the internet, and outbound HTTPS to `api.broch.io`. In `.env`:

| Variable | Value |
| --- | --- |
| `BROCH_WILDCARD_HOSTNAME` | `share.<label>.on-broch.io`, in lower case. The label is 3 to 40 letters, digits and hyphens, with no hyphen at either end. Use your company's name: the full name appears in public certificate logs, and once it is set up you can't change it. Only a name that was lost before any license was activated can be replaced. Until a license activates it, the installer can also move an install that it made to a hostname in your own DNS. |
| `BROCH_ACCESS_DOMAIN` | `access.<label>.on-broch.io`, with the same label, or empty for no Access. Broch creates its DNS record too. |
| `BROCH_PUBLIC_IP` | This host's fixed public IPv4 address. Broch never detects it. |
| `BROCH_PROVIDED_NAME_RETRY_SECRET` | The output of `openssl rand -hex 32`. |
| `CADDY_ACME_EMAIL` | As for any hostname. |

Leave the DNS provider's credentials empty: `tls.caddy` is not used. If you turned on automatic records in `dynamic-dns.caddy`, comment that block out again: Caddy still reads the file, and does not start on a block with an empty token. Then run `docker compose up -d`, and look at `docker compose logs broch caddy`. The log uses the server's own setting names: `API__WILDCARDHOSTNAME`, `API__ACCESSDOMAINNAME` and `API__PUBLICIP` are `BROCH_WILDCARD_HOSTNAME`, `BROCH_ACCESS_DOMAIN` and `BROCH_PUBLIC_IP` in `.env`, and `API__PROVIDEDNAME...` is `BROCH_PROVIDED_NAME_...`.

- **The name is refused:** Broch's log gives the reason. If the reason is the label (it is taken, for example), set another one in both names and run `docker compose up -d` (not `docker compose restart`, which keeps the old settings). But if the name is yours and a license has activated it, keep it: see **The database is lost** below. For any other reason another label does not help: do what the log says.
- **On the first setup, Broch's log says the address did not answer:** check `BROCH_PUBLIC_IP` and that port 443 is open. After correcting the address, run `docker compose up -d`; once the port is open, nothing more is needed. You have an hour from the first start. After that the records are deleted and nobody can use that label for 90 days, so choose another one.
- **Activate a license within 7 days** (Configuration → License), or the name is given up. After that the name lasts as long as the license, and 90 days more.

To move the server to another host, stop the old host's stack for good once you have its backup, or the two servers can take the name from each other: run `sudo systemctl disable --now broch-compose.service` there if you installed the boot unit, then `docker compose down`. Then restore the backup on the new host ([Persistence](#persistence)) with the new address in `BROCH_PUBLIC_IP`: the DNS records follow once the new address answers. If it does not answer within an hour, the name stays at the old address and is not lost: open port 443 and run `docker compose restart broch`, or correct `BROCH_PUBLIC_IP` and run `docker compose up -d`. A recovery, below, is tried again the same way.

If a license has activated the name, and the log says Broch no longer accepts this server's credential for the name and it does not recover by itself, contact support, which emails a recovery code to the license contact. The code works for 7 days, and only for the address the email names: for another address, ask support for a new code. Set `BROCH_PROVIDED_NAME_RECOVERY_CODE` to the code, `BROCH_PROVIDED_NAME_RECOVERY_LICENSE_KEY` to your license key and `BROCH_PUBLIC_IP` to the address the email names, and run `docker compose up -d`. Once the log says the name is recovered, remove the code and the key and run it again.

**The database is lost:** the name's credential was in it. If a license had activated the name, Broch now answers this server as it answers a stranger, and the log says the name is taken or reserved. It is still yours, so don't choose another label. If you have a backup, restore it ([Persistence](#persistence)). If not, ask support for a recovery code, tell them the address the server will have, and set the code as above, with the same `BROCH_WILDCARD_HOSTNAME`. If the host is lost too, set up this stack by hand on the new one ([Setup](#setup)) with the code in `.env` from the first start: the [installer](../installer/) refuses a label that is in use. Then set up sign-in and the license again, and everything else that was in the database. If no license had activated the name, the server gets it back by itself with the same `BROCH_PROVIDED_NAME_RETRY_SECRET`, unless the name was already given up: then choose another label.

<a id="developer-access-optional"></a>

## Access (optional)

Access gives each endpoint a name under its own domain, such as `db.access.example.com`, which resolves to `127.200.0.1` on the developer's machine; the `broch` CLI listens there and carries the connection to Broch. To turn it on:

1. Set `BROCH_ACCESS_DOMAIN` in `.env`, for example `access.example.com`. It must differ from `BROCH_WILDCARD_HOSTNAME` and sit neither under it nor above it.
2. Create the DNS record `*.access.example.com  A  127.200.0.1` yourself (not for `access.<label>.on-broch.io`, whose record Broch creates). It never points at this host, and Caddy's automatic records don't create it.
3. `docker compose up -d`. Caddy issues the `*.access.example.com` certificate the same way as the main one, so a domain of your own must be in a zone the DNS credential can edit. The `access-cert` service copies the certificate into the `access_cert` volume, readable to broch only (group `10443`), and again after each renewal; Broch rechecks the files while used and never stores them. `docker compose logs access-cert` shows each install.

To use certificates of your own for Share and Access instead, run [`../with-postgres-byo-cert/`](../with-postgres-byo-cert/README.md). Broch does not start with a `BROCH_ACCESS_DOMAIN` that equals `BROCH_WILDCARD_HOSTNAME` or sits under or above it, and its log names the reason (Caddy ignores such a domain). Broch reads the domain only from `.env`, never from the app: to change it, edit it and run `docker compose up -d`.

## Lifecycle

```sh
# Start
docker compose up -d

# Refresh the broch-caddy image (it tracks its release line, broch-caddy:X.Y, which gets
# weekly security rebuilds while it is the newest line; `up -d` alone keeps the copy you have)
docker compose pull caddy
docker compose up -d

# Logs
docker compose logs -f broch caddy

# Stop, keeping data
docker compose down

# Apply an edit to Caddyfile or tls.caddy. Recreate rather than reload: each is a single-file
# mount, so an editor that saves by renaming leaves the running container on the old file.
docker compose up -d --force-recreate caddy
```

**Restarts:** Caddy and Broch run in the `netns` service's network namespace. A crash or restart of Caddy or Broch needs nothing from you, and nor does a host reboot on Docker Engine 29 or later (it waits a few seconds for `netns` before starting them); restart either by name (`docker compose restart broch`). Don't restart `netns` on its own or run `docker compose restart` for the whole stack: Caddy and Broch would stay in the old namespace, and the site would be down until you run `docker compose up -d --force-recreate`. That command is also the repair if the site is ever down after a reboot.

**Boot unit (optional, recommended):** even Docker Engine 29 waits only about 5 seconds for `netns`, so a slow host can miss that and leave the site down after a reboot. The boot unit [`broch-compose.service`](../broch-compose.service) runs the repair command each time Docker starts. It sits one directory above this one, so if you copied only this directory to the host, copy the unit file too and change the first command's path. The unit runs as root with none of your shell's environment, so it acts on this host's system Docker engine, whatever `DOCKER_HOST` or your `docker context` say, and reads the stack from this directory and `.env` alone. Use it only if the stack runs on that engine and needs no variable exported in your shell: otherwise it can start a second stack with empty volumes. To install it on a host with systemd, from this directory (the last command also re-creates the stack straight away, and waits for that to finish):

```sh
sudo cp ../broch-compose.service /etc/systemd/system/
sudo sed -i "s|^WorkingDirectory=.*|WorkingDirectory=$PWD|" /etc/systemd/system/broch-compose.service
sudo systemctl daemon-reload
sudo systemctl enable --now broch-compose.service
```

A start that fails is tried again five times, a minute apart, which can take over half an hour on a slow host, and then the unit fails: `systemctl status broch-compose` shows why, and once that is fixed `sudo systemctl restart broch-compose` puts it right. `sudo systemctl stop broch-compose` ends the retries, so run it first if you take the stack down or run `docker compose` yourself while it is retrying. Without systemd, have your init system run `docker compose up -d --force-recreate` in this directory after Docker starts. The stack starts again at every boot and Docker restart once the unit is enabled, so run `sudo systemctl disable --now broch-compose.service` too if you take it down for good.

## Upgrading

> **There is no upgrade from Broch 1.x.** Broch 2.x does not start on a database a 1.x server created, and changes nothing in it: install 2.x on a new, empty database.

These steps are for a newer version of the same major version. For another major version, follow the upgrade steps in its release notes.

1. Back up first — Postgres data plus your `.env` (see [Persistence](#persistence)). If `.env` has no `BROCH_VERSION` yet, or a floating one (`latest`, `2.1`), the backup asks you to set it to the exact version Broch runs now and names it: do that before you change anything else.
2. Set an explicit `BROCH_VERSION` in `.env` so the version you run is the version you chose. Upgrades migrate the database forward, so going back to an older version means restoring the backup from step 1, not just changing this line:

   ```sh
   BROCH_VERSION=<version>
   ```

   Caddy stays on the release line `docker-compose.yml` pins (`broch-caddy:X.Y`) until you take a newer release's files from this directory (re-applying your own edits to them); a line stops getting security rebuilds once a newer one is released.

3. Pull and restart:

   ```sh
   docker compose pull broch
   docker compose up -d
   ```

If the site then shows only a message that the master key does not match the database, see [A wrong master key](#a-wrong-master-key).

Release notes and version-specific steps: <https://broch.io/docs/self-hosting/upgrading/>

## Persistence

Recovery-critical state is the Postgres data + `BROCH_MASTER_KEY`: the DataProtection keys stored in Postgres are encrypted under your master key, so a restored database is only readable together with the key from your `.env`. Back up:

- **your `.env`** — holds `BROCH_MASTER_KEY`, `POSTGRES_PASSWORD` and your DNS provider credentials, or the retry secret of a hostname under on-broch.io (and the rest of your configuration). Keep Broch's settings there, the master key above all: the backup script below saves the database and `.env` only, and both scripts check `.env`. A setting `docker-compose.yml` does not pass needs an override file or an edit to `docker-compose.yml`. Both are yours to keep: the scripts report an override file in use and never refuse merely because one is in use (the backup's check that Broch runs with `.env`'s key and version still applies), but the backup holds neither, so keep a copy of your override file and of an edited `docker-compose.yml` with it, and of `tls.caddy` and `dynamic-dns.caddy`, which hold your DNS provider and automatic records.
- **the database** — your broch state (users, Share and Access settings, licenses, …), as a `pg_dump`
- **`with-postgres_caddy_data`** — Caddy's ACME account + issued certs. If you lose this, Let's Encrypt rate-limits new issuance to 5/week per hostname; you don't want to hit that during recovery.

Broch's log files, when you turn the log file on in the admin app, go in the `<project>_logs` volume (or the host directory `BROCH_LOG_VOLUME` names, see [`.env.example`](.env.example)), up to about 8 GB. Recovery doesn't need them.

To back up, run [`backup.sh`](backup.sh) in this directory while the stack runs:

```sh
sh backup.sh
```

It writes a `pg_dump` and a copy of `.env` here, as `broch-db-<date>.sql` and `broch-env-<date>.backup` (`<date>` is the date and time), readable by you only.

**Treat the two files as a secret.** The copy of `.env` holds `BROCH_MASTER_KEY`, `POSTGRES_PASSWORD`, your DNS provider credentials, any `BROCH_SETUP_TOKEN` you set and, for a hostname under on-broch.io, the retry secret and any recovery code and license key. Anyone who gets both files can read your whole database, decrypt the sign-in tokens, license and secrets the master key protects, and run a copy of your Broch. The DNS credentials alone let them change your DNS records and obtain certificates for your domain, and the identity provider's client secret lets them act as your Broch application there. The backup is complete so that it can restore on its own, which is why it holds all of this. The script does not encrypt it: encrypt the pair wherever you copy it (for example with `age` or `gpg`), and keep what decrypts it somewhere else.

Before it writes anything, the script checks that:

- no variable exported in your shell changes what `docker compose` resolves here (an exported `COMPOSE_PROJECT_NAME` would dump another project's database): put such a value in `.env` if the stack needs it, otherwise unset it, or run the script under the `env -i` line given for the restore below, ending it in `sh backup.sh`;
- `.env` names `BROCH_MASTER_KEY` and an exact `BROCH_VERSION` (a release such as `2.1.0`, or `sha-<commit>` for a candidate build), so the restore knows both. If `.env` has none, or a floating one (`latest`, `2.1`), set it to the version Broch runs now (the message names it), not to the one you are about to upgrade to;
- the running Broch has that key and no other, and runs that version: after editing `.env`, run `docker compose up -d` before backing up, unless the edit was a newer `BROCH_VERSION` (set it back to the version that runs first, or the upgrade happens before the backup). The copy of `.env` must hold what Broch runs with, so this check also fails when an override file gives Broch another key or image.

The Postgres commands take the user and database names from the container's own `POSTGRES_USER` and `POSTGRES_DB`, so they follow your `.env` and any override file: the dump is of the database the running `postgres` container names, as it was last started (run `docker compose up -d` after changing your files). With an override that points Broch at another database (another `POSTGRES_DB` for the `postgres` service only, or a connection string to an external server), that is not Broch's database, and the backup does not hold Broch's data: back that database up yourself. A failed step leaves `.partial` files (delete them), never a dump without its `.env` under the final names.

To restore, for example to roll back an upgrade or to move to a new host, run [`restore.sh`](restore.sh). Broch migrates whatever database it finds when it starts, so it must not start until the import has succeeded: on an empty database it would come up as a new installation, and on a half-imported one it would migrate what is there. The script checks everything before it stops or drops anything, and starts Broch only after the import succeeded:

1. First, before anything else: if the boot unit is installed, run `sudo systemctl disable --now broch-compose.service`. Stopping it is not enough: an enabled unit starts the stack whenever Docker restarts, and during a restore that would start Broch on an empty or half-imported database. On a new host, install the boot unit only once the restore has succeeded; on this host, run `sudo systemctl enable --now broch-compose.service` then.
2. If a stack in this directory holds data you need, save it now, while its own `.env` is still in place (step 3, and the restore itself, delete its database): run `backup.sh` while that stack runs (it saves the database and `.env`), or copy the volumes as shown below, leaving out the final `docker compose up -d` (that copy saves the volumes and a copy of `.env`: keep both, since this step goes on to replace `.env`). Go on only once that backup has succeeded (for the volume copy, the archive and the copy of `.env` both, with no error printed). Whether or not you saved anything, then stop any stack running here while its own `.env` is still in place: `docker compose down` (without `-v`, which would delete its volumes). Under another `.env` the restore may name another Compose project; a stack left running keeps ports 80 and 443, and the restore's final `docker compose up -d` then fails after the database has been replaced. Then set this directory up (on a new host, as in [Setup](#setup), without starting the stack), put back your own override file, any edit to `docker-compose.yml`, and your `tls.caddy` and `dynamic-dns.caddy` (the restore runs with the files it finds here, and the backup holds none of them; name extra files in `COMPOSE_FILE` in `.env`, since the scripts do not see `-f` options you pass by hand), and copy the `.env` saved with the backup you are restoring to `.env`.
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

It reads both `.env` files through `docker compose config`, so an exported value never stands in for either; a Compose too old for `config --environment` stops it before it touches anything. Then it pulls every image the stack runs (a service you build yourself is skipped), stops Broch, waits until Postgres answers, drops and recreates the database, imports the dump in one transaction (`ON_ERROR_STOP`) that is committed only once the whole dump has arrived with `pg_dump`'s closing line among its last lines, as the checks above require, and starts Broch. An import that fails, or is cut short before the whole dump has reached Postgres (Ctrl-C, a dropped SSH session), commits nothing: the new database is left empty, not half-filled, and Broch is not started. So does a dump changed after the checks above (cut short, emptied or extended past that line; on macOS, a `/dev/stdin` the checks have read to its end leaves the import nothing), though by then the old database has been dropped. Broch starts only when Postgres confirms the commit. If the script is cut short after the whole dump reached Postgres, or the connection drops just after the commit, the import may still finish and commit without the script: the script says it could not confirm the commit, or stops without a word, and in both cases Broch is not started. Do not start it yourself: run the script again, which imports again. A dump that ends the transaction itself part-way (its own `COMMIT` or `ROLLBACK`, or the `BEGIN` and `COMMIT` that `pg_dump` writes around large objects, which Broch's database holds none of) is caught the same way: Broch is not started, and what that dump committed stays in the new database until the script runs again.

The database it replaces is the one the `postgres` service's `POSTGRES_DB` names, as your compose files define it, override files included: an override file in use is reported, never refused. If your override points Broch at another database, the restore replaces the `postgres` service's database and Broch starts on its own database, unchanged: restore that database yourself. If your override moves Postgres's data or gives Broch another key, keep it consistent yourself: the restore checks `.env`'s key against the saved `.env`, not what an override gives Broch.

The script always drops and recreates the database before the import. That pair is required whenever Broch has already started against this database once (for example a new host where the stack was started before the restore): the database then holds Broch's empty tables and a plain import fails on the first one. If a step fails after Broch is stopped and before the import has succeeded, Broch stays stopped: fix the error shown above and run the script again. From the drop on, the database it replaced is gone, so the backup you are restoring is then the only copy.

A copy of the volumes (`with-postgres_postgres_data`, `with-postgres_caddy_data`) also works, but only with the stack stopped: a copy of a running Postgres data directory may not restore. The names are `<project>_postgres_data` and `<project>_caddy_data`, where `<project>` is this directory's name, or `COMPOSE_PROJECT_NAME` if your `.env` sets it. Check them with `docker volume ls` first and adjust the commands: given a name that doesn't exist, `docker run -v` creates an empty volume and archives that. The commands also save a copy of `.env` beside the archive, with the same date and time in its name: the copied Postgres data opens only with that `.env`'s `POSTGRES_PASSWORD`, and Broch reads it only with its `BROCH_MASTER_KEY`. Unlike `backup.sh`, the commands do not check that `.env` holds the key and version the stack runs with, so use them only when `.env` has not changed since the stack last started; otherwise use `backup.sh`, which checks it. The copy of `.env` is made only once the archive has succeeded and `gzip -t` has found it complete: if any command prints an error, you have no usable copy (delete what it left). The archive holds the database and Caddy's certificate private keys, so treat the pair as you would `backup.sh`'s files. The archive is streamed out of the container (with no container log, which would otherwise hold a copy of it), so both files are written here, on the machine where you run the commands, whichever Docker engine your shell uses (`DOCKER_HOST` or the current `docker context`), and both are readable by you only.

```sh
docker compose down
stamp=$(date +%Y%m%d-%H%M%S)
(umask 077 &&
  docker run --rm --log-driver none \
    -v with-postgres_postgres_data:/data/postgres \
    -v with-postgres_caddy_data:/data/caddy \
    alpine tar czf - -C /data . > "broch-volumes-$stamp.tar.gz" &&
  gzip -t "broch-volumes-$stamp.tar.gz" &&
  cp .env "broch-volumes-$stamp.env")
docker compose up -d
```

## Using a different DNS provider

The broch-caddy image has the Cloudflare, Azure DNS and Route 53 modules compiled in, and `docker-compose.yml` already passes each one's credentials through to Caddy, so switching is an edit, not a rebuild. To swap from Cloudflare to, say, AWS Route 53:

1. Edit [`tls.caddy`](tls.caddy): replace the active `tls { dns cloudflare … }` block with the provider's block from [`../caddy-tls/`](../caddy-tls/) (here [`route53.caddy`](../caddy-tls/route53.caddy)). `tls.caddy` also carries each one as a commented example.
2. Set that provider's credentials in `.env` (here `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`; [`.env.example`](.env.example) lists each provider's) and leave the others empty.
3. `docker compose up -d --force-recreate caddy` — the new container reads both the new `.env` values and `tls.caddy`.

Your DNS is somewhere else? Delegate a subdomain (say `broch.example.com`) to a zone at Cloudflare, Azure DNS or Route 53 and use that provider. For a provider the image lacks, comment out `image:` and uncomment `build:` under `caddy` in `docker-compose.yml`, add the module to [`Caddy.Dockerfile`](Caddy.Dockerfile), pass its variables through in `caddy.environment:`, then `docker compose up -d --build`.

## When to graduate from this example

Move to a VM template ([`../../bicep/azure-vm/`](../../bicep/azure-vm/) or [`../../cloudformation/aws-vm/`](../../cloudformation/aws-vm/)) when you need:

- Managed Postgres with automated backups
- Secrets in a key vault instead of a `.env` file on disk

The VM templates don't add availability on their own: Broch still runs as one replica, and the database is single-zone by default.

This single-VM compose handles real production workloads up to the point where Postgres-on-the-same-VM becomes your bottleneck, which is further out than most self-hosters need to worry about.
