# Compose installer

Installs Broch on one Linux host with a single command: Docker if it is missing, a filled-in `.env`, and the [`with-postgres`](../with-postgres/) stack, started. It asks for a hostname and an email address, and with a hostname of your own for an [Access](../with-postgres/README.md#developer-access-optional) domain, then prints the link and the token for [sign-in setup](../with-postgres/README.md#sign-in-setup).

It supports Ubuntu 22.04, Ubuntu 24.04 and Debian 12, and needs `curl` (`sudo apt-get install curl` where it is missing), a terminal, root through `sudo`, ports 80 and 443 free and open to the internet, and one of:

- **A name Broch provides**, `share.<label>.on-broch.io`: a fixed public IPv4 address, and nothing else. Requires Broch 2.2.0 or later. See [A hostname under on-broch.io](../with-postgres/README.md#a-hostname-under-on-broch-io).
- **A hostname in your own DNS**: a zone at Cloudflare, Route 53 or Azure DNS, and a credential that can edit it.

## Run it

```sh
curl -fsSL https://raw.githubusercontent.com/broch-io/broch-deploy/main/docker-compose/installer/install.sh | sudo sh
```

This [script](install.sh) downloads the newest release of the installer, checks its checksum, unpacks it to `/opt/broch-installer` and runs it. It installs Python 3 first where it is missing. The directory stays: you run the installer again from there, with `sudo python3 /opt/broch-installer/install.py`. Running the script again replaces it with the newest release. The options below work with the script too, after `sudo sh -s --`.

Before it changes anything, the installer shows every command and every file it will write, and asks. With `--print` it stops there and leaves the steps to you. For a new install that needs no root, and the installer is then unpacked to `broch-installer` in the current directory:

```sh
curl -fsSL https://raw.githubusercontent.com/broch-io/broch-deploy/main/docker-compose/installer/install.sh | sh -s -- --print
```

### Download it by hand

The installer has its own version and its own [releases](https://github.com/broch-io/broch-deploy/releases), tagged `installer-vX.Y.Z`. Each has the bundle `broch-installer-X.Y.Z.tar`, its checksum, the Broch version it was tested with, and this command with the checksum filled in. It needs Python 3:

```sh
curl -fsSLO https://github.com/broch-io/broch-deploy/releases/download/installer-vX.Y.Z/broch-installer-X.Y.Z.tar \
  && echo '<sha256>  broch-installer-X.Y.Z.tar' | sha256sum -c \
  && tar xf broch-installer-X.Y.Z.tar \
  && sudo python3 broch-installer-X.Y.Z/install.py
```

Keep the unpacked directory, and use its path below in place of `/opt/broch-installer`.

The checksum catches a broken download, not a tampered release: it comes from the same place as the bundle. The bundle holds the installer and every file it installs. To check it against the source, run [`scripts/build-installer.py`](../../scripts/build-installer.py) at the release's tag: it gives the same checksum.

## Broch version

A new install gets the release's tested Broch version. To install another, add `--broch-version`:

```sh
curl -fsSL https://raw.githubusercontent.com/broch-io/broch-deploy/main/docker-compose/installer/install.sh | sudo sh -s -- --broch-version <Broch version>
```

The installer accepts any Broch release version, such as 2.2.0, but only the default was tested with this bundle's installer and files. `--broch-version` changes the Broch image only: Caddy and the stack's files stay those of the default's release line. If the version does not exist, the image pull fails: set `BROCH_VERSION` in `/opt/broch/with-postgres/.env` to one that does, and run the installer again.

## What it does

1. Installs Docker from Docker's own repository when there is no `docker` command. Docker's signing key comes with the bundle, so nothing is trusted on download. A Docker that is already there is left as it is; it needs Compose 2.27.2 or later, and can't be the Ubuntu snap, which can't read `/opt`.
2. Creates `/opt/broch` and copies the stack there. It works only in that directory, and only if it created it.
3. Writes `/opt/broch/with-postgres/.env`, readable by root only, with a new master key and database password. **Keep a copy**: without its `BROCH_MASTER_KEY` a backup of the database can't be read.
4. Starts the stack and waits until Broch runs. With a name Broch provides, it then waits about 10 minutes at most for Broch to confirm that your host answers for it; with your own hostname, for the certificate. It prints the setup link and token either way, with what the server reported.

To find your public address when the host's own network address is private, it asks `checkip.amazonaws.com`, then `api.ipify.org`, and tells you which one answered. To check that a label is free it asks `api.broch.io`.

## After that

- **Run it again** at any time: it keeps every setting, starts the stack and prints where it stands. It never changes the Broch version. To upgrade, follow [Upgrading](../with-postgres/README.md#upgrading) in `/opt/broch/with-postgres`.
- **Everything else** is in [the stack's README](../with-postgres/README.md): backups, the optional boot unit, Access. Use `sudo` with its `docker compose` commands, since only root can read `.env`.
- **Another name, until a license activates this one.** `sudo python3 /opt/broch-installer/install.py --change-label` replaces a name that was refused, or that you lost (an hour without an answer at your address, or 7 days without a license): it asks for another label and the address. `sudo python3 /opt/broch-installer/install.py --use-own-domain` moves to a hostname in your own DNS, whether or not the name was lost; it asks for the Access domain too, and leaving that blank turns Access off. If Broch can't take the new name, the old settings go back. If sign-in was already set up, update the redirect URI at your identity provider. Once a license has activated the name, neither works. After the database is lost, the installer can't tell that a license did, so don't use either: the name is still yours, and "The database is lost" in [the stack's README](../with-postgres/README.md#a-hostname-under-on-broch-io) says how to get it back.
- **Moving to another server**: don't install a new Broch there. Restore a backup with `restore.sh` ([Persistence](../with-postgres/README.md#persistence)), and copy `/opt/broch/with-postgres/tls.caddy` too: it holds the choice of your DNS provider, and the backup does not. Without a backup, a name Broch provides that a license has activated is still yours: see "The database is lost" under [A hostname under on-broch.io](../with-postgres/README.md#a-hostname-under-on-broch-io).
- **To remove it**, database included: if you may want a name Broch provides back later, first run `sudo sh backup.sh` in `/opt/broch/with-postgres` and move the two files it writes out of `/opt/broch` with `sudo mv`. Then run `cd /opt/broch/with-postgres && sudo docker compose down -v`, and `sudo rm -r /opt/broch /opt/broch-installer`. Removing Broch doesn't free the name: the installer goes on refusing its label for months. Restoring the backup ([Persistence](../with-postgres/README.md#persistence)) brings the name back, with the new address in `BROCH_PUBLIC_IP` if it changed, unless it was given up by then: without a license, that is 7 days after it was set up.
