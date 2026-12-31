# AWS VM — CloudFormation template

Broch on a single **EC2 instance**, deployed with CloudFormation. The AWS analog of [`bicep/azure-vm`](../../bicep/azure-vm/) — it runs the canonical [`with-postgres-external` + Caddy compose stack](../../docker-compose/with-postgres-external/) **verbatim** (UserData base64-embeds it at build time, so the box runs the same bytes as a docker-direct deploy).

With Route 53 (the default), Caddy obtains a wildcard HTTPS certificate using the **instance's IAM role**. The stack creates the zone-scoped role, so you enter no DNS token and make no post-deploy role grant. Cloudflare is also supported with an API token. Certificates are always managed by Caddy; to use a certificate of your own, deploy [Docker Compose `with-postgres-byo-cert`](../../docker-compose/with-postgres-byo-cert/) instead.

Bring a domain you control and an identity provider app; you set up sign-in in the app after the deploy ([Sign-in setup](#sign-in-setup)). The AWS console guides you through the database, DNS, and network choices.

## What this provisions

```text
                          ┌────────────────────────────────────┐
internet ─ 80/443/443udp ─▶ EC2 instance — Elastic IP, SG       │
                          │   caddy — wildcard TLS, ACME DNS-01 │
                          │     ↳ instance IAM role → Route 53  │
                          │     ↳ HTTP ─▶ broch (localhost:8080)│
                          └──────────────────┬──────────────────┘
                                             │ TCP:5432 (SSL)
                                             ▼
                          ╔════════════════════════════════════╗
                          ║ RDS Postgres (NewServer) or your    ║
                          ║ existing DB (ExistingDatabase)      ║
                          ╚════════════════════════════════════╝
```

Caddy and broch share the network namespace of a do-nothing `netns` container, so broch listens only on localhost. To restart the whole stack, run `sudo systemctl restart broch`; never `docker compose restart` or a restart of `netns` alone, which leaves Caddy and broch in the old namespace and the site down until `sudo systemctl restart broch`. Restarting `broch` or `caddy` by name is fine. If the site doesn't answer a few minutes after a reboot, for example because the database was unreachable while the instance started, run `sudo systemctl restart broch`: Caddy waits for a healthy broch only so long, and nothing starts it after that.

- An Ubuntu 24.04 EC2 instance (default `t4g.small`, ARM64; the broch image is multi-arch). The AMI comes from Canonical's SSM path for one pinned release, so there's no per-region AMI table and a stack update never swaps the image (and replaces the instance) on its own. The instance patches itself with Ubuntu's unattended upgrades.
- An **Elastic IP** — the stable address the A records point at, kept across instance replacement. First boot waits for CloudFormation to attach it before it talks to any database. To use an address you already allocated (and allow-listed), set `ElasticIpAllocationId` and `ElasticIpAddress`.
- A security group: HTTP (80) + HTTPS/HTTP-3 (443 tcp+udp) from the internet. SSH (22) is **closed by default**; set `SshAllowedCidr` for break-glass, or use **SSM Session Manager** (no SSH).
- An **instance IAM role**: Route 53 (scoped to your zone) for DNS-01, read-only on the secrets this stack creates (in `ExistingServer` mode it also deletes the database admin password's secret, once), and `AmazonSSMManagedInstanceCore` for break-glass.
- Two small **Lambda functions** sharing one IAM role (describe-instances plus their own logs): one waits for the instance to be running before CloudFormation attaches the Elastic IP; the other refuses a stack update that would replace the data volume (see [Updating the stack](#updating-the-stack)). Their log groups (under `/aws/lambda/<stack>-…`) are created by Lambda and outlive the stack — see [Teardown](#teardown).
- An encrypted **EBS data volume** in `DataVolumeAz`, mounted at `/var/lib/docker/volumes`, which holds Docker's named volumes: Caddy's certificates and ACME account in every database mode, and Postgres's data in `Local` mode. So a replaced instance keeps its certificates, and serves them until they expire even while issuance is unavailable (see [Recovering](#recovering-an-existing-installation)). It is 4 GiB except in `Local` mode.
- `NewServer`: a private, encrypted **RDS Postgres** reachable only from the instance SG; its master password and the password of `broch_app`, the role Broch runs as, are generated into Secrets Manager.
- Your **`BROCH_MASTER_KEY`**, Broch's at-rest encryption root, in Secrets Manager so the instance can read it at boot. The stack generates it unless you supply `BrochMasterKey`. It is born in your account and Broch never sees it, so **save a copy** after the deploy (see [The master key](#the-master-key)).
- A generated **setup token** in Secrets Manager, which the instance reads at first boot and you read with your own AWS credentials to set sign-in up in the app (see [Sign-in setup](#sign-in-setup)).
- With `DnsAutoRecords=Auto` (the default): apex + wildcard **A records** pointing at the Elastic IP, created for you — natively on `Route53` (created with the stack, deleted with it), or via `caddy-dynamicdns` on Cloudflare. With `DnsAutoRecords=Manual`, point the apex + wildcard A records at the `PublicIp` output yourself.

License and telemetry are configured **in-app** (Admin UI) after first sign-in — not at deploy.

**Log files.** When you turn the log file on in the admin app, Broch writes it to `/var/log/broch` on the instance's **30 GB root volume** (`.env` sets `BROCH_LOG_VOLUME=/var/log/broch`), never to the data volume, so logs never take the database's or Caddy's space. Broch starts a new file each day and at 256 MB, and keeps at most 31 files and none older than 31 days: about 8 GB. The log files share the root volume with the OS, Docker's images and containers and the swapfile. A server that logs more than 256 MB a day starts more than one file a day, so its files cover fewer than 31 days: to keep a longer history, ship logs to a collector (Datadog, OTLP or Application Insights, also set in the app). The directory is on the instance, so an instance replacement starts it empty.

## Prerequisites

- AWS credentials that can create EC2 / IAM / RDS / Route 53 / Secrets Manager / EIP / Lambda (a least-privilege deployer also needs `iam:PassRole` for the stack's roles). For the CLI deploy, also an **S3 bucket** in the target region for staging the template (the built template is over CloudFormation's 51,200-byte inline limit); [Launch Stack](#launch-stack-one-click) needs none.
- A **public subnet** for `InstanceSubnetId`: a route to an internet gateway **and** auto-assign public IPv4 enabled (the default VPC's subnets qualify; custom public subnets often have auto-assign off), and its Availability Zone for `DataVolumeAz` (`aws ec2 describe-subnets --subnet-ids <id> --query 'Subnets[0].AvailabilityZone'`). First boot installs packages and calls the EC2 API from the auto-assigned address before CloudFormation attaches the Elastic IP, and a NAT-routed subnet can't serve the Elastic IP inbound.
- With `DatabaseMode=ExistingDatabase` or `ExistingServer`: the database must accept Postgres from the instance **before** you deploy, or the stack rolls back (broch can't reach healthy without it).
  - **Same (or a peered) VPC:** allow the `InstanceSubnetId` CIDR, or the instance's security group. `ExistingServer` requires this: it opens Postgres on your `DbServerSecurityGroupId` to the instance's security group, which only works within a VPC or across a peering.
  - **Outside the VPC** (`ExistingDatabase`): allocate an Elastic IP first (`aws ec2 allocate-address --domain vpc`), allow-list that address on the database, and pass it as `ElasticIpAllocationId` + `ElasticIpAddress`. First boot waits for CloudFormation to attach it before any database traffic, so the allow-list covers the whole deploy. It fails fast if the address doesn't match the allocation, or if the address is attached to something else. (A stack-allocated EIP can't be allow-listed in advance, since it doesn't exist until the deploy starts.)
- A DNS zone for your `DnsZone`, on Route 53 or Cloudflare. With the default `DnsProvider=Route53`, enter its hosted zone ID; with Cloudflare, an API token for the zone. Caddy uses it to issue and renew every certificate. The zone must hold the Access names as well as the Broch host, because Access is part of every install (see [Access](#access-chosen-at-install)).
- A **Let's Encrypt contact email** for `AcmeEmail`. **Required** — a blank value fails stack creation instead of booting an instance whose Caddy can't start.
- An **identity provider** app (Auth0, Entra ID, Okta, or any OIDC) — Broch has no local login. Register it as a **confidential (web) client with a client secret**: Broch exchanges the sign-in code server-side, so a public/SPA app won't work. The sign-in setup page shows the redirect URI to register. Auth0 also needs an **API** (its Identifier is the audience you enter in the app), with the Broch application authorized for **User Access** on the API's **Application Access** tab — an API that requires that grant rejects every sign-in without it. See the [identity-provider guides](https://broch.io/docs/identity-providers/).
- A Broch license — activated in-app after first sign-in. Buy at [broch.io/pricing](https://broch.io/pricing).

## Launch Stack (one click)

The released template is built from this repository's `template.yaml` and defaults
to a new RDS database (`NewServer`) and Route 53 DNS. Other database and DNS modes
remain available as CloudFormation parameters. You set up sign-in in the app after
deployment, with a setup token the stack generates into Secrets Manager ([Sign-in setup](#sign-in-setup)).
To make your own template changes, [build and deploy it](#build--deploy) from this repository.

CloudFormation shows every parameter section even after you choose a database or DNS
provider. Start with the domain (leave the master key blank for a new installation: the
stack generates it), then choose the DNS and database modes.
Fill in only the sections named for your choices, and `DataVolumeAz`, which every stack needs; leave the other provider and database
sections at their defaults. For Route 53, enter your hosted zone ID in the dedicated
Route 53 section.

[Launch Stack (us-east-1)](https://us-east-1.console.aws.amazon.com/cloudformation/home?region=us-east-1#/stacks/create/review?templateURL=https%3A%2F%2Fbroch-deploy-templates.s3.us-east-1.amazonaws.com%2Faws-vm%2Fsetup%2Fshared%2Fshared%2Flatest%2Ftemplate.yaml&stackName=broch)

The link reads the latest released template from S3. In AWS, choose your target region before creating the stack. Leave the S3 template URL as it is: the template is read from us-east-1 wherever the stack goes. Fill in the domain, DNS, database, data volume and network parameters (the [prerequisites](#prerequisites) apply, except the S3 staging bucket), tick the IAM acknowledgement (the stack creates IAM roles: the instance role and the role its two Lambda functions share), and create the stack. When it completes, save the master key: the stack's **Outputs** tab shows the command that prints it (`MasterKeyBackupCommand`), or open the `MasterKeySecretArn` secret in the Secrets Manager console and choose **Retrieve secret value**.

## Build & deploy

To deploy from the CLI, or from your own checkout: the committed `template.yaml` carries `__*_B64__` placeholders (both compose files, the Caddyfile, the per-provider TLS fragments, and the Amazon RDS CA bundle `db-ca/rds-global-bundle.pem`, whose SHA-256 `build.sh` checks before embedding). `build.sh` embeds the canonical assets and writes `dist/template.yaml`, plus a copy under the published name listed in `published_variants.yaml` (`dist/template-setup-shared-shared.yaml`, the file Launch Stack reads):

```sh
./build.sh

# The built template is over CloudFormation's 51,200-byte inline limit, so deploy stages it
# in an S3 bucket you own, in the same region. Create one once:
export STAGING_BUCKET="my-broch-cfn-staging"   # any globally unique name
aws s3 mb "s3://$STAGING_BUCKET"

# DbSubnetIds (NewServer, the default mode) takes a plain comma list of two subnets in
# different AZs -- `deploy --parameter-overrides` does not use create-stack's `\,` escape.
# BrochMasterKey is left out: the stack generates the master key into Secrets Manager.
aws cloudformation deploy \
  --template-file dist/template.yaml \
  --stack-name broch \
  --s3-bucket "$STAGING_BUCKET" \
  --capabilities CAPABILITY_IAM \
  --parameter-overrides \
      DnsZone=example.com \
      ShareSubdomain=broch \
      HostedZoneId=Z0123456789ABCDEFGHIJ \
      AcmeEmail=ops@example.com \
      DbSubnetIds=subnet-aaaa,subnet-bbbb \
      VpcId=vpc-0123456789abcdef0 \
      InstanceSubnetId=subnet-aaaa \
      DataVolumeAz=us-east-1a

# URL, the sign-in setup page and token, the master key's secret, and the command that prints the key:
aws cloudformation describe-stacks --stack-name broch \
  --query "Stacks[0].Outputs" --output table

# Save the master key once, in your own password manager or secret store (see "The master key"):
aws secretsmanager get-secret-value --secret-id "$(aws cloudformation describe-stacks --stack-name broch \
  --query "Stacks[0].Outputs[?OutputKey=='MasterKeySecretArn'].OutputValue" --output text)" \
  --query SecretString --output text
```

`broch.example.params.json` is a ready-to-edit parameter file (it leaves out `BrochMasterKey`, so a new stack generates the key and a `deploy` update keeps it; add it only for a new stack that reuses a database, and see [The master key](#the-master-key) before using it with `update-stack`): pass it as `--parameter-overrides file://broch.example.params.json` to the `deploy` above, or as `--parameters file://...` to `create-stack`. `create-stack` hits the same size limit, so upload the template first (`aws s3 cp dist/template.yaml "s3://$STAGING_BUCKET/template.yaml"`) and pass `--template-url https://<bucket>.s3.<region>.amazonaws.com/template.yaml` rather than `--template-body`, plus `--capabilities CAPABILITY_IAM` (the stack creates IAM roles). (For a console-based deploy of the released template, use [Launch Stack](#launch-stack-one-click); for your own build, create the stack from that same S3 URL.)

> **First boot takes ~3-10 minutes** — instance provisioning, container pulls, DNS propagation, and Let's Encrypt TLS issuance. `https://<ShareSubdomain>.<DnsZone>` will not load until this finishes; that is **expected, not a failed deploy**. `aws cloudformation deploy` blocks until the Broch container reports healthy, and the stack **rolls back** rather than reporting a false success if boot never goes healthy. Broch is ready when `https://<ShareSubdomain>.<DnsZone>` opens. A message that the master key does not match the database means the key is wrong (see [Correct a wrong master key](#correct-a-wrong-master-key)): Broch still reports healthy then, so the deploy completes. The `Readiness` and `DnsHint` stack outputs restate this and the exact A records to create.

### The master key

`BROCH_MASTER_KEY` is Broch's at-rest encryption root: it protects the sign-in tokens, the activated license and the secrets Broch keeps in its database. Leave `BrochMasterKey` blank and the stack generates it (64 letters and digits) into Secrets Manager as `<stack>-<id>/broch-master-key`, where the instance reads it at boot. The `<id>` is this stack instance's unique CloudFormation id, so a deleted stack's secrets can never block a redeploy under the same name. The key is born in your account; Broch never sees it and cannot recover it.

**Save a copy after the first deploy**, outside this stack: in a password manager or your own secret store. Run the command in the `MasterKeyBackupCommand` output (or the one above), or open the `MasterKeySecretArn` secret in the Secrets Manager console and choose **Retrieve secret value**.

> **Read first: a blank key is only right for a brand-new database.** On a new stack, a blank `BrochMasterKey` generates a new key, and the template cannot tell whether the database it connects to already holds data (a `Local` snapshot restore is the exception: stack creation fails without the key). Two ways to replace the key by accident:
>
> 1. **New stack on an existing database** (`ExistingDatabase`, `ExistingServer`, a `Local` snapshot restore, or a stack you deleted and recreated): enter the saved key as `BrochMasterKey`. With a blank, the new instance boots with a different key and cannot decrypt the old data from its first start: from Broch 2.2.0, Broch changes nothing and shows only a message that the master key does not match the database (see [Correct a wrong master key](#correct-a-wrong-master-key)).
> 2. **Updating a stack whose key you supplied:** keep the existing value. In the console choose **Use existing value**; with `update-stack`, change sets or infrastructure-as-code tools pass `ParameterKey=BrochMasterKey,UsePreviousValue=true`, and do not reuse `broch.example.params.json` unchanged, because it leaves the key out. (A stack whose key the template generated keeps it through an update, but follow the same habit.) On an update nothing breaks at the time: the running instance keeps the key it booted with, and the mistake shows up at the next instance rebuild.
>
> A replaced key is recoverable for a while, not lost: a deleted stack's secret is retained, and a replaced value stays readable as `AWSPREVIOUS` until the secret is next written (below).

- **Stack updates and instance rebuilds keep the key.** The secret outlives both, and a rebuilt instance reads it again, so a database that survives the rebuild (RDS, `ExistingDatabase`, `ExistingServer`) keeps working. On an update, keep `BrochMasterKey` at its existing value: the console's **Use existing value**; `aws cloudformation deploy` keeps it when you leave it out of `--parameter-overrides`. **`update-stack`, change sets and infrastructure-as-code tools are different:** pass `ParameterKey=BrochMasterKey,UsePreviousValue=true` explicitly. Leaving it out there sends the empty default, so a stack whose key you supplied gets a newly generated key instead.
- **A changed key is recoverable only briefly.** Entering a different value, or clearing one you supplied, changes the stored key. The key it replaced stays readable as the secret's previous version only until the secret is next written, so save it now: `aws secretsmanager get-secret-value --secret-id <MasterKeySecretArn> --version-stage AWSPREVIOUS --query SecretString --output text`. The running instance keeps the key it booted with; the next rebuilt instance gets the new one.
- **A new stack gets a new key.** Deleting the stack keeps the secret (see [Teardown](#teardown)), so the key of a deleted stack stays readable until you delete it. A new stack that reuses the old database (`ExistingDatabase`, `ExistingServer`, or `Local` with `DataVolumeSnapshotId`) needs the saved key as `BrochMasterKey`; for a `Local` snapshot restore, stack creation fails at once without it. With a different key, Broch cannot decrypt what the old key protected. From Broch 2.2.0 it then changes nothing and shows only a message that the master key does not match the database; start it with the right key and it uses the data again (see [Correct a wrong master key](#correct-a-wrong-master-key); for an earlier version, see this README at its release tag).
- **To supply your own key** instead (for example to store it in your own secret store before the deploy), generate one with `openssl rand -base64 48` and pass it as `BrochMasterKey`. It needs at least 32 characters, with no single quote or line break, and must not end with a backslash. Stacks deployed before the stack could generate the key keep the key they were given.

### Correct a wrong master key

This applies to Broch 2.2.0 and later; for an earlier version, follow this README at the release you run (for example the `v2.1.3` tag). At every start, before it changes anything, Broch checks the master key against the database. When the key does not match, Broch runs no migration, writes nothing and keeps everything stored as it is. Every page then shows only this message, and `broch status` prints it as a failed `master-key` check:

```text
The master key (BROCH_MASTER_KEY) does not match this database. Start Broch with the key the database was first started with. If that key is lost, or Broch was set up again under the current key since, run the server once with --lost-master-key.
```

Broch asks for no setup token meanwhile, and retries nothing: fix the key, then restart, in one of the two ways below. Don't move `BrochVersion` back to get rid of the message: a version before 2.2.0 does not check the key, so it starts under the wrong one and stores what it writes under it, which is lost once the right key is back. A database whose oldest encryption key is damaged shows the same message: restore a database backup, or use the lost-key command.

A server that was set up again under a new key on Broch 2.1 (it was started with another key, then given a new sign-in or license) shows this message once it is upgraded to 2.2.0. The lost-key command (below) keeps everything the new key can read, its sign-in and license included; going back to the original key instead loses what was set up since.

**Put the right key back.** Everything stored under it works again:

1. **Correct the stored key**, so a rebuilt instance gets it too. If the right key is only left as the secret's previous version (see **A changed key is recoverable only briefly** above), read it first: this update makes the current value the previous one. In the console, update the stack with **Use existing template**, enter the right key as `BrochMasterKey` and leave every other parameter at **Use existing value**. Use the console or a parameters file, so the key stays out of your shell history. Then run the command in the `MasterKeyBackupCommand` output: it must print the right key. The update does not change the running instance.
2. **Correct the running instance**, once step 1 has finished, in one of two ways:
   - Change it in place. In a Session Manager shell that does not record output (the editor shows the key on screen), open `/opt/broch/.env` (`sudo nano /opt/broch/.env`) and replace the key between the single quotes on the `BROCH_MASTER_KEY=` line with the right key. Keep the quotes, and no single quote, line break or trailing backslash may be in the key, which needs at least 32 characters. Then run `sudo systemctl restart broch`, which recreates the container, so Broch is down for a moment. Don't type the key on a command line: the shell keeps it in its history.
   - Or rebuild the instance, as [Recovering an existing installation](#recovering-an-existing-installation) describes, with `BrochVersion` at the version you run: a newer one migrates the database for good. The new instance reads the corrected secret when it first boots.
3. **Check.** Once Broch has restarted or the instance is rebuilt, open the site: it shows the sign-in page (or, on a server never set up, the setup page), not the message. If the message is still there, compare the key in `/opt/broch/.env` and in the secret with the key you saved, in a session that does not record output, and restart again: a mistyped key gives the same message.

**The original key is lost.** The lost-key command removes the database's encryption keys the current master key cannot read, and with them every secret stored under them, for good. A mistyped key, or this instance's key while another server uses the database with the right one, looks the same as a lost one, so check the key first (the instance's `.env`, the stack's secret and its previous version, a deleted stack's secret), and take a database backup (`Local`: a snapshot of the data volume; RDS: a snapshot; otherwise your database's own backup): together with the original key, should it turn up, it is the only way back. Then, in a Session Manager shell (`SsmCommand` output):

1. Take the old setup token off the instance, since whoever holds it could set sign-in up once the keys are gone. Delete the `BROCH_SETUP_TOKEN` line and recreate the container, which still runs with it; while the keys are still there, Broch has the wrong key and changes nothing. The recreate also starts Broch with the settings now in `/opt/broch/.env`, its key included: the key the next steps check against the database and keep, so don't change it until step 4 is done. Do this step even if an earlier run already removed the keys: it is safe to repeat.

   ```sh
   sudo sed -i '/^BROCH_SETUP_TOKEN=/d' /opt/broch/.env && sudo systemctl restart broch && echo restarted
   ```

   It must print `restarted`; if it does not, read the error, fix it and run it again before step 2, which needs the container running. The `<stack>-<id>/broch-setup-token` secret still holds the old token, and a rebuilt instance reads it again: until sign-in is set up again, give the secret a new value before any rebuild, as plaintext in the Secrets Manager console (at least 32 letters and digits, for example from `openssl rand -hex 32`, with no line break after it).
2. See what it would remove. It changes nothing, prints how many encryption keys the current key cannot read, and, when there is something to remove, exits with code 2 on purpose. If it says there is nothing to remove, skip step 3. Any other output is an error: fix what it names and run step 2 again.

   ```sh
   sudo docker exec broch-broch-1 dotnet Broch.Api.dll --lost-master-key
   ```

3. Remove the keys. It prints how many it removed and kept, and exits 0; a second run finds nothing to remove and exits 0 too. If it fails, run step 2 again and go on from its answer:

   ```sh
   sudo docker exec broch-broch-1 dotnet Broch.Api.dll --lost-master-key --confirm
   ```

4. Restart Broch with step 1's command, which also takes off a token line put back since (by hand or a rebuild); it must print `restarted` too: `sudo sed -i '/^BROCH_SETUP_TOKEN=/d' /opt/broch/.env && sudo systemctl restart broch && echo restarted`. Open the site: it shows the setup page, or the sign-in page if sign-in was set up under the current key, not the message. If it shows the setup page, Broch has written a one-time setup token to a file in its container, valid 60 minutes and replaced when it expires or Broch restarts (if the page refuses the token, read the file again). The token in Secrets Manager does not work on this instance any more. Read the file in a Session Manager session that does not record output: `sudo docker exec broch-broch-1 cat /app/broch-setup-token`. If the site still shows the message, start again at step 1. If step 2 then finds keys to remove again, either this instance now runs another key than step 3 used (a rebuild read the stack's secret, or `/opt/broch/.env` was edited), or another server with another key is using this database: stop that server. Don't run step 3 again until you have settled which key the database keeps: what step 3 removed comes back only from the backup you took before it. If step 2 finds nothing and the message stays, the site's address is not answered by this instance.

Every secret stored under a removed key is lost: if sign-in was set up under one, it reopens [Sign-in setup](#sign-in-setup); if the license was, the License page asks for the license key from its email (support helps if the email is gone or the key no longer works); and a log destination's secret stored under one must be entered again. The key the instance runs with is the database's key from now on: keep a copy, and make sure the stack's secret holds it too, or a rebuilt instance starts with the secret's. A stack update writes the key you enter to the secret, not to the running instance, so the secret may hold another one (a key tried while the original was lost, or the original itself). Run the command in the `MasterKeyBackupCommand` output and compare what it prints with the instance's key, read from `/opt/broch/.env` in a session that does not record output. If they differ, save the secret's current value and its previous one, if there is one, first (`--version-stage AWSPREVIOUS`, above): either may be the original, and the update keeps only one of them. Then update the stack as step 1 under **Put the right key back** says, entering the instance's key, and keep it at **Use existing value** on later updates.

## Database modes

- **`NewServer`** (default) — provisions the private RDS above. Broch connects to a `brochdb` database as `broch_app`, not as the RDS master: at first boot the instance uses the master `broch` to create `broch_app` and give it the database. `broch_app` owns `brochdb`, so it can migrate, read and write it, but it cannot administer other roles or databases. The master password is not written to the instance's `.env`. It stays in Secrets Manager, where the instance role can read it, because a replaced instance runs the same step, so this separates Broch's database connection from the master, not the instance from the master: code running on the instance, in a container included, can reach the instance role and read that secret.

  **If stack creation fails on `BrochDB` with "no Availability Zones with sufficient capacity"**, RDS has run out of that instance size in the Availability Zones your `DbSubnetIds` cover. It fails before the instance is created, and the stack rolls back on its own, so nothing is left running (unless you chose to preserve successfully provisioned resources, or deployed with `--disable-rollback`: then delete the stack to remove what it created). Delete the failed stack (it stays in `ROLLBACK_COMPLETE` and blocks its name), then deploy again with another `DbInstanceClass` (for example `db.t4g.small` or `db.t3.micro`), or with `DbSubnetIds` covering more Availability Zones. Waiting and retrying also works; AWS reports the shortage as temporary.
- **`ExistingDatabase`** — set `DatabaseConnectionString` to a ready Npgsql string; the stack creates no database, so create it and its role first: the role needs `LOGIN` and must own the database and that database's `public` schema (PostgreSQL 15 and later need this), and the server must accept the instance before you deploy (see [Prerequisites](#prerequisites)). Use `SSL Mode=VerifyFull` so the server is authenticated, not just encrypted. For RDS/Aurora, add `Root Certificate=/etc/broch/db-ca/rds-global-bundle.pem` — the Amazon RDS CA bundle this stack ships (see [Database TLS](#database-tls)); for a server with a publicly trusted certificate, `SSL Mode=VerifyFull` alone uses the system trust store.
- **`ExistingServer`** (**deprecated** in Broch 2.2.0, to be removed in 3.0; for a new stack on your own server, create the database and role yourself and use `ExistingDatabase`; an existing `ExistingServer` stack stays on this mode, so do not change `DatabaseMode` on a stack update: that removes the stack's rule on your database security group and its `broch-role-password` secret) — reuse a Postgres server you already run. Supply `DbServerHost`, `DbServerPort` (default 5432), `DbAdminUsername`, `DbAdminPassword`, and `DbServerSecurityGroupId`. The stack opens exactly `DbServerPort` on that SG to this instance and, at boot, uses the admin creds **once** to carve a `brochdb` database + a least-privilege `broch` role (generated password in Secrets Manager, PG15+ `public`-schema owner grant); it never touches the server's other databases. The admin password is fetched only for the carve and is not written to the instance's `.env`. Right after the carve, the instance **deletes the admin password's secret** (`<stack>-<id>/broch-db-admin-password`, with no recovery window): every container on the instance can reach the instance role, so the secret would otherwise stay readable from Broch or Caddy. The carve therefore runs only at the first boot, and the server, its `broch` role and `brochdb` must outlive it: a rebuilt instance (see [Recovering](#recovering-an-existing-installation)) does not carve, only checks that `broch` can sign in to `brochdb`, and stops its boot if it cannot. Moving to another server is a new stack, not a rebuild. If the role's password was changed, set it back, as the server's administrator, to the value of the `<stack>-<id>/broch-role-password` secret, then rebuild again. If the role or `brochdb` is gone (a restore from before the first boot, say), rebuild again, and re-create the admin password's secret under its old name only once step 2 of that rebuild has stopped the old instance, just before step 3 (`aws secretsmanager create-secret --name <stack>-<id>/broch-db-admin-password --secret-string file://<file holding the password>`, then delete that file): a running instance's containers could read it. The new instance's boot carves and deletes the secret again. If that rebuild's update fails, or its boot stops before the delete, delete the secret again (`aws secretsmanager delete-secret --secret-id <stack>-<id>/broch-db-admin-password --force-delete-without-recovery`) before you start the old instance. CloudFormation still lists the deleted secret, so a stack update that changes `DbAdminPassword` or the stack's tags is expected to fail on it and roll back (not verified): keep both as they are (`DbAdminPassword` is not used after the first boot). With `aws cloudformation deploy`, pass the stack's tags again, since leaving them out may count as a tag change. If such an update stops in `UPDATE_ROLLBACK_FAILED`, `aws cloudformation continue-update-rollback --stack-name <stack> --resources-to-skip DbAdminPasswordSecret` is the usual way out (not verified either). Deleting the stack works: the CI lane for this mode deletes its stack that way. **Limits in this release:** if the first boot's delete of that secret goes through but its answer is lost, the retry can be refused (the role's delete permission may not match the name of a secret that is already gone; not verified) and stop the boot, with the message "the carve is done, but the instance could not delete the secret". The stack create then rolls back and leaves a `ROLLBACK_COMPLETE` stack: delete that stack and create it again (the database setup is repeatable). Re-creating the admin password's secret by name soon after it was deleted can be refused while Amazon finishes the deletion: wait a few minutes and try again. **Prerequisites:** the instance must be able to reach the server (same VPC or peered/routable); `DbAdminUsername` must be a role that can `CREATE ROLE`/`CREATE DATABASE` (e.g. the RDS master / `rds_superuser`); and no service control policy or permissions boundary may deny the instance role `secretsmanager:DeleteSecret` on that one secret (the first boot stops without the delete). `DbSslMode` (default `VerifyFull`) sets the TLS check for both the admin carve and broch's connection — `VerifyFull` needs an RDS/Aurora server and `DbServerHost` set to its endpoint name exactly as AWS shows it; `VerifyFullSystemCa` covers a publicly trusted certificate (including RDS Proxy); see [Database TLS](#database-tls) for when `Require` is the right escape hatch.
- **`Local`** — runs Postgres **on this instance** (the bundled `with-postgres` compose) on a dedicated, encrypted **EBS gp3 data volume** — zero DB prerequisites, deploy → sign-in setup. The volume is mounted at `/var/lib/docker/volumes` before Docker installs, so Postgres's data lives on it. Optionally set `DataVolumeSize` (GiB, default 20) and `LocalDbAdminPassword` (leave empty for a generated password — a supplied one must be letters/digits/`._~-` only, since it is spliced into the DB connection string). **No automated backups / PITR — you own the backups via EBS snapshots** (use `NewServer` for managed backups). The data volume is a separate resource with a `Snapshot` deletion policy, so it survives an instance **stop/start**, an instance **replacement** (see [Recovering](#recovering-an-existing-installation)) and a stack **delete** (as a snapshot). To bring the data to a new stack, set `DataVolumeSnapshotId` to the final snapshot (see [Teardown](#teardown)), supply the **same** `LocalDbAdminPassword` the data was first initialised with, and the old stack's master key as `BrochMasterKey` (see [The master key](#the-master-key)). Postgres keeps the password from first data-dir init, so a redeploy that *generates* a fresh one cannot open the old data — if you never set `LocalDbAdminPassword` (generated password), **save the current value before deleting** (its secret also stays after the delete, see [Teardown](#teardown), but the instance holding the authoritative copy does not): `POSTGRES_PASSWORD` in `/opt/broch/.env` on the instance (via SSM) is always authoritative — it is the password the data directory was initialised with. In Secrets Manager it is the stack's `<stack>-<id>/broch-local-db-password` entry (search by the `broch-local-db-password` suffix). Pass the recovered value explicitly on the redeploy.

**Every mode** needs **`DataVolumeAz`**, the AZ of `InstanceSubnetId`: the stack's data volume attaches only within its own AZ, and a template resource can't read a subnet's AZ. A value that doesn't match the subnet is refused before anything is built.

### Database TLS

By default, database connections the stack builds are **encrypted and authenticated**: Npgsql's `SSL Mode=VerifyFull` checks that the server's certificate chains to a trusted CA **and** names the host broch connects to. (`SSL Mode=Require` would only encrypt — anyone on the network path could impersonate the server and collect the database credentials.) The exceptions are the ones you choose: `ExistingServer` with `DbSslMode=Require`, and an `ExistingDatabase` string that does not use `VerifyFull`. `Local` runs Postgres on the instance itself, over the private Docker network.

- The stack ships the **Amazon RDS CA bundle** (every RDS/Aurora root CA, commercial AWS regions), pinned by SHA-256 in `build.sh`. It lands at `/opt/broch/db-ca/rds-global-bundle.pem` on the instance and is mounted read-only into broch at `/etc/broch/db-ca/rds-global-bundle.pem`.
- **`NewServer`** — always `VerifyFull` against that bundle; the host is the RDS endpoint, so the name matches.
- **`ExistingServer`** — `DbSslMode` applies to both the one-time admin carve (`psql`) and broch's own connection:
  - `VerifyFull` (default) — verify against the RDS bundle. For RDS and Aurora endpoints, with `DbServerHost` exactly as AWS shows it.
  - `VerifyFullSystemCa` — the same full check against the OS trust store. For a server whose certificate comes from a public CA, **including RDS Proxy** (its certificates come from ACM and chain to Amazon Root CA, which the RDS bundle does not contain). It changes **which CA** is trusted, not the hostname check, so it does **not** help when `DbServerHost` is an IP or an alias.
  - `Require` — encrypts but does **not** authenticate the server. An explicit, unauthenticated fallback for a confirmed limitation you accept: a host name no certificate covers, or a private CA. The carve never falls back to plaintext in any mode.

  An **IP or your own CNAME/alias** as `DbServerHost` fails verification in both verify modes, because the certificate names the endpoint, not your alias. Fix it by using a host name the certificate covers (the endpoint name exactly as AWS shows it), or a server certificate that covers your host name. Only if neither is possible, choose `Require` knowingly.

  If the carve cannot connect, boot stops at once with a `FATAL` line naming `DbSslMode` and the likely cause, and the stack rolls back without waiting out the health timeout. The rollback **terminates the instance**, and a terminated instance's console output stays readable only briefly, so to keep the evidence deploy with `--disable-rollback` (`aws cloudformation deploy`) or `--on-failure DO_NOTHING` (`create-stack`). Then read the line with `aws ec2 get-console-output --instance-id <id> --latest`, and delete the failed stack yourself afterwards.
- **`ExistingDatabase`** — your connection string decides; see the mode description above.
- **AWS GovCloud (US) and China** use RDS CAs that the bundle does not contain. There, `NewServer` and `ExistingServer` + `VerifyFull` stop at boot with a `FATAL` explaining this (the stack rolls back); use `ExistingDatabase` with `SSL Mode=VerifyFull` for a publicly trusted server, or `SSL Mode=Require` (encrypt only). On an existing `ExistingServer` stack, the same choices are `DbSslMode=VerifyFullSystemCa` and `Require`.

### Updating the stack

On first boot, the instance waits until CloudFormation attaches the Elastic IP before it
configures the database. If the address is attached elsewhere or never arrives, boot fails and
the stack rolls back instead of connecting from an unapproved source address.

- **`BrochVersion` applies in place** — see [Upgrading Broch](#upgrading-broch).
- **Everything else the instance reads is set at its first boot.** `.env` values (the setup token, `BrochImage`, the Elastic IP, DNS and TLS settings, `DbServer*`), the compose file, Caddyfile and TLS fragments are written once, when the instance first boots. A stack update that changes them doesn't reach the running instance: a UserData change stops and starts it but doesn't rewrite anything. A newer template release is the same. To apply such changes, rebuild the instance (see [Recovering](#recovering-an-existing-installation)). `ExistingServer` is the exception for its server: a rebuild does not carve again, so it can change `DbServerHost` only to another name for the same server (see [Database modes](#database-modes)).
- **Keep `BrochMasterKey` at its existing value** — see [The master key](#the-master-key).
- **`ExistingServer`: keep `DbAdminPassword` and the stack's tags.** The first boot deletes the admin password's secret, so an update that changes either is expected to fail and roll back (see [Database modes](#database-modes)).
- **The instance is kept.** `UbuntuAmi` is pinned to one Canonical release, so an update replaces the instance only when you change `UbuntuAmi` or `InstanceSubnetId`, or a template release changes the instance's root disk. The new instance boots the stack's `BrochVersion` unchecked, so that must first be the version the box runs (see [Upgrading Broch](#upgrading-broch)). Each of those changes also needs step 2 of the rebuild first, which stops the instance and frees the data volume and the Elastic IP (see [Recovering](#recovering-an-existing-installation)), or the update fails and rolls back, which can take about 15 minutes, and after an earlier recovery can stop in `UPDATE_ROLLBACK_FAILED`. Keep `UbuntuAmi`'s previous value when you update to a newer template: `aws cloudformation deploy` reuses previous values by default, and the console's "Use existing value" does the same. If that path ever stops resolving, CloudFormation refuses every update until `UbuntuAmi` moves to another release, which is a rebuild.
- **`ElasticIpAllocationId` / `ElasticIpAddress`, `DataVolumeSnapshotId` and `DataVolumeAz` are create-only.** Changing the EIP leaves the old address in `.env` (and in caddy-dynamicdns's records). On a stack created from this template, a stack update that changes `DataVolumeSnapshotId` or `DataVolumeAz` fails before the data volume is touched, and the stack rolls back: either change would replace the live data volume with a new one, keeping the old one only as a snapshot. To move to another AZ, restore from a snapshot on a new stack (see [Teardown](#teardown)). `DataVolumeAz` is also refused unless it is the subnet's AZ.

### Upgrading Broch

Upgrade by **updating the stack's `BrochVersion` parameter** to the new release (a published version number newer than the one you're running, of the same major version), keeping every other parameter's previous value and the template you deployed.

> **There is no upgrade from Broch 1.x.** Broch 2.x does not start on a database a 1.x server created, and changes nothing in it: install 2.x on a new, empty database.

1. **Back up first.** Broch migrates the database forward on start, and there is no going back. `Local`: snapshot the data volume (`aws ec2 create-snapshot --volume-id <the <stack>-data volume>`). `NewServer`: take an RDS snapshot.
2. **Update the parameter.** In the console: **Update** → *Use existing template* → change only `BrochVersion`. From the CLI, deploy the **same** built template you deployed before (a newer build is also a template update):

   ```sh
   # Set this to the retained, original built template that created this stack:
   # dist/template.yaml (or its published copy, dist/template-setup-shared-shared.yaml).
   ORIGINAL_TEMPLATE="/path/to/the-original-built-template.yaml"
   aws cloudformation deploy --template-file "$ORIGINAL_TEMPLATE" --stack-name broch \
     --s3-bucket "$STAGING_BUCKET" --capabilities CAPABILITY_IAM \
     --parameter-overrides BrochVersion=<new-version>
   ```

3. **Wait a few minutes, then check** that `https://<ShareSubdomain>.<DnsZone>` opens, and **System status** in the top bar. A message that the master key does not match the database means the key the instance runs with does not match the database: see [Correct a wrong master key](#correct-a-wrong-master-key).

The update changes only the instance's metadata: no stop/start, no replacement. Within a minute `cfn-hup` on the instance picks it up. It waits until the whole stack update has completed. It then pulls the new image **before** touching the running container, and recreates only broch (Caddy keeps serving).

- **A tag it can't pull** (a typo, a registry problem) leaves the old version running, and it retries every minute. Fix `BrochVersion` with another update.
- **A downgrade between release numbers** (say `2.2.0` → `2.1.0`) is refused: the box stays on the newer version and writes the reason to `/opt/broch/version-mismatch`. Set `BrochVersion` back to the running version. (`latest` has no release number, so a move to or from `latest` can't be checked.)
- **Another major version** (say `2.2.0` → `3.0.0`) is refused in the same way: the box stays on the version it runs. Set `BrochVersion` back to that version, and follow the upgrade steps in the new version's release notes.
- **Set `BrochVersion` back straight after a refusal.** Until you do, the stack names a version the box does not run, and a rebuilt, replaced or re-created instance boots whatever version the stack names, with no check. A newer one migrates the database for good; an older one starts on a database already migrated for a newer version.
- **If the new version hasn't appeared after five minutes**, read `sudo journalctl -t broch-version` over SSM.

Caddy runs the release line of the template the instance was built from (`broch-caddy:X.Y` in `/opt/broch/docker-compose.yml`). The update moves Broch only; an instance built from a newer release's template takes that release's line. A line gets weekly security rebuilds while it is the newest released line, and stops once a newer one is released.

Don't upgrade by editing `.env` by hand. `broch.service` resets `BROCH_VERSION` to the stack's value every time it starts. If the hand-edited version is **newer** than the stack's, broch refuses to start rather than run an older release on a database already migrated for the newer one. Update the stack's `BrochVersion` to match.

## What the containers can read

Broch and Caddy run in containers on the instance, and every container can reach the instance role, whichever DNS provider you use (the instance's metadata service answers containers too, and Caddy's Route 53 certificate step needs it). The role can read every `<stack>-<id>/broch-*` secret of the stack, so code running in a container can read them too: among them the master key, the setup token, the database passwords (and, with `ExistingDatabase`, the connection string), the Cloudflare token if you use one, and the container registry token if you supplied one. This is a known limit of this template. The one secret the template removes from the role's reach is `ExistingServer`'s admin password, which the first boot deletes (see [Database modes](#database-modes)); for that one secret the role can also delete it.

For a private Broch image, give the stack a short-lived, read-only registry token (`RegistryPassword`), and revoke it at the registry once the deploy has finished. The secret stays readable from the containers for as long as the stack exists, so a token that is still valid stays exposed. A rebuilt instance and an upgrade need a valid token again, since a rebuild logs in at its first boot and an upgrade pulls the new image with that login: before a rebuild, give the stack a fresh token (update `RegistryPassword`), and before an upgrade run `sudo docker login <RegistryServer> -u <RegistryUsername>` on the instance, which asks for the token without leaving it in your shell history. Revoke the token again afterwards.

## TLS

Certificates are managed: Caddy issues and renews the wildcard for your Broch host by ACME DNS-01, and with [Access](#access-chosen-at-install) the `*.<Access domain>` certificate too, with the same DNS credential. Pick a `DnsProvider`:

- **`Route53`** (default) — needs **no secret**; Caddy's `route53` module authenticates with the instance role (the `.env` sets no AWS keys, so it falls through to instance-metadata credentials).
- **`Cloudflare`** — set `CloudflareApiToken` (Zone:Read + DNS:Edit).

With Cloudflare the stack creates no native Route 53 records, but `DnsAutoRecords=Auto` (the default) still creates the apex + wildcard A records for you via `caddy-dynamicdns` (see [DNS records](#dns-records--automatic-by-default) below); set `DnsAutoRecords=Manual` to point them at the `PublicIp` output yourself (DNS-only / grey-cloud on Cloudflare). Issuance itself doesn't wait on them: DNS-01 is TXT-based, so the cert is typically ready before you cut DNS over.

To use a certificate of your own (your own CA, or a certificate you renew yourself), deploy [Docker Compose `with-postgres-byo-cert`](../../docker-compose/with-postgres-byo-cert/) instead; this template has no bring-your-own-certificate mode.

Every credential above is stashed in Secrets Manager and fetched at first boot via the instance role — none ride in UserData. Mis-set combinations (Cloudflare without a token, Route53 without a hosted zone ID, a blank `AccessSubdomain`, NewServer without subnets, a `Local` snapshot restore without `BrochMasterKey`, a `DataVolumeAz` that isn't `InstanceSubnetId`'s) **fail fast** at stack create via template `Rules`, before any resource is built.

### DNS records — automatic by default

- **`Route53`** — with `DnsAutoRecords=Auto` (the default) the stack **creates the apex + wildcard A records natively** (`AWS::Route53::RecordSet` → Elastic IP). Nothing to do.
- **`Cloudflare`** — with `DnsAutoRecords=Auto` (the default) the VM **creates and maintains** the apex + wildcard A records for you, pointing them at the Elastic IP via the same `DnsProvider` credential — deploy, then set up sign-in (`SetupUrl`). It manages `<ShareSubdomain>` + `*.<ShareSubdomain>` inside `DnsZone` — the labels come straight from the zone + subdomain you supplied, no derivation (unless your zone is an ancestor of `DnsZone`, below). The records are **DNS-only / grey-cloud**. They live in **your** zone, so they **outlive teardown** — remove them by hand.
- **A zone that is not `DnsZone` itself** — if your Cloudflare zone is an ancestor of `DnsZone` (e.g. `DnsZone=corp.example.com`, but the zone is `example.com`), set **`DnsZoneName`** to that zone. It must hold both the Share host and the Access domain: a zone delegated for the Share subdomain alone stops first boot (see [Access](#access-chosen-at-install)). Auto-DNS then writes the A records into it and derives the record labels relative to it — the same zone the ACME/cert path resolves, so a valid cert can't coexist with an A-record write that 404s. A `DnsZoneName` that is neither the host nor a parent of it is **refused** at first boot rather than writing a broken record. Leave it **empty** (the default) for the common case where `DnsZone` is itself the zone. Route 53's native records ignore it (they resolve the zone from `HostedZoneId`).
- Set **`DnsAutoRecords=Manual`** when a load balancer, reverse proxy, or corporate NAT/egress sits **in front of** the instance (its IP, not the instance's, is what clients resolve), or you manage DNS yourself — then point the apex + wildcard at the `PublicIp` output. Honored for both providers, **including Route53** (the native RecordSets are skipped, so you own the records).

After deploy, watch issuance over SSM:

```sh
aws ssm start-session --target <instance-id>
sudo docker compose -f /opt/broch/docker-compose.yml logs -f caddy
```

Then set up sign-in: open the `SetupUrl` output ([Sign-in setup](#sign-in-setup)).

## Recovering an existing installation

Recovering a broken box means **rebuilding the instance of your existing stack — not a fresh deploy**. The state that matters is the database and the data volume, which hold everything the instance needs; the instance itself is rebuildable. The one hazard is the **version**: Broch runs EF migrations on boot, so coming back at a *newer* `BrochVersion` than the database silently migrates it **irreversibly** — recovery must return at the version you were running, and upgrades stay a separate, deliberate step.

**First, check the version.** If the box is alive, compare the version under **System status** in the top bar (or `/opt/broch/stack-version` over SSM, and `/opt/broch/version-mismatch` if it exists) with the stack's `BrochVersion`. They differ after a refused update (a downgrade, or another major version), while a tag can't be pulled, and while an update is still being applied. Use the version the box **runs**, not the stack's: the database is migrated for it.

**Rebuild the instance with a stack update that replaces it.** First free the data volume, since the new instance cannot attach it while the old one holds it, and the Elastic IP, since CloudFormation can refuse an address left on an association it did not make, as it has after a recovery:

1. Choose another Canonical release for `UbuntuAmi`, as a dated path. Never use `.../stable/current/...`: CloudFormation resolves it again at every stack update, so once Canonical publishes a new image any later update replaces the instance while the old one holds the volume, and fails. List recent releases for your architecture (`arm64` here, `amd64` on x86). The last part of each name is its date:

   ```sh
   aws ec2 describe-images \
     --filters 'Name=name,Values=ubuntu/images/hvm-ssd-gp3/ubuntu-noble-24.04-arm64-server-*' \
     --query 'sort_by(Images,&CreationDate)[-5:].Name' --output text \
     --owners 099720109477  # Canonical public account (public-surface-allow)
   ```

   The path is `/aws/service/canonical/ubuntu/server/24.04/stable/<date>/arm64/hvm/ebs-gp3/ami-id`. Check it before you stop anything, because an update CloudFormation refuses leaves the site down until you undo step 2. The command must print an image ID other than the one the stack's **Parameters** tab shows under Resolved value:

   ```sh
   aws ssm get-parameter --name <path> --query Parameter.Value --output text
   ```

2. Stop the old instance, detach the data volume (find it by its `<stack>-data` Name tag) and take the Elastic IP off the instance. `<public-ip>` is the stack's `PublicIp` output. Broch is down from here until the new instance is up. If the box is hung and doesn't stop, add `--force` to `stop-instances`:

   ```sh
   aws ec2 stop-instances --instance-ids <instance-id>
   aws ec2 wait instance-stopped --instance-ids <instance-id>
   aws ec2 detach-volume --volume-id <volume-id>
   aws ec2 wait volume-available --volume-ids <volume-id>
   assoc=$(aws ec2 describe-addresses --public-ips <public-ip> --query 'Addresses[0].AssociationId' --output text)
   [ "$assoc" = None ] || aws ec2 disassociate-address --association-id "$assoc"
   ```

   The last two commands must finish without an error before step 3. An address that is already free is not an error: `assoc` is `None`, and nothing runs.

3. Update the stack: set `UbuntuAmi` to that path, set `BrochVersion` to the version you just checked, and leave every other parameter at **Use previous value**. (An update that doesn't change `UbuntuAmi` keeps the broken instance; see [Updating the stack](#updating-the-stack).)

The new instance attaches the same volume and runs first boot from scratch, at the version the stack records. It keeps Caddy's certificates and ACME account, so it serves the certificates it has, until they expire, even while issuance is unavailable, and in `Local` mode it keeps the database.

**If the update fails,** CloudFormation rolls back and keeps the old instance, stopped. Wait for the stack to reach `UPDATE_ROLLBACK_COMPLETE`, since the failed instance holds the volume until then, and for a refused update, which has no rollback, go straight on. On an `ExistingServer` stack where you re-created the admin password's secret for this rebuild (see [Database modes](#database-modes)), delete it again first, so the old instance's containers cannot read it: `aws secretsmanager delete-secret --secret-id <stack>-<id>/broch-db-admin-password --force-delete-without-recovery`. Attach the volume again, give the old instance its Elastic IP back and start it. Do not count on the rollback to return the address: the site does not answer until the old instance holds it, and `associate-address` is safe if it already does. `<public-ip>` is the stack's `PublicIp` output:

```sh
aws ec2 attach-volume --volume-id <volume-id> --instance-id <instance-id> --device /dev/sdf
aws ec2 wait volume-in-use --volume-ids <volume-id>
aws ec2 associate-address --instance-id <instance-id> --allocation-id \
  "$(aws ec2 describe-addresses --public-ips <public-ip> --query 'Addresses[0].AllocationId' --output text)"
aws ec2 start-instances --instance-ids <instance-id>
```

If an update that replaces the instance fails and you never stopped the old one, it still holds the volume, so run only the `associate-address` command: the failed update may have moved the address.

**If the stack stops in `UPDATE_ROLLBACK_FAILED` on `ElasticIpAssociation`,** the address was still on at the update. This has been seen after a recovery, whose association CloudFormation did not make: the update refused the address, and so did its rollback. Run the two address commands from step 2, then `aws cloudformation continue-update-rollback --stack-name <stack>`. When the stack reaches `UPDATE_ROLLBACK_COMPLETE`, recover as above.

**A stack re-create is the risky path**: a fresh launch from a newer copy of the template defaults `BrochVersion` to the *latest* release — newer than your database if you have not upgraded since. It also generates a new master key unless you enter one. Before deleting the old stack, note its **Parameters** tab. In the new one, enter the version you were running (below) as `BrochVersion`, and the master key you saved (see [The master key](#the-master-key)) as `BrochMasterKey`.

Where to find the version you were running: the (old) stack's **Parameters** tab when the box is dead (after an update that was refused or never applied, it names that update's version, lower or higher than what ran; if you know that happened, use the version from before that update). When the box is alive, **System status** in the top bar is authoritative; while the site shows the master-key message, `https://<ShareSubdomain>.<DnsZone>/healthz/ready` (`version`, in its JSON) shows the version that runs, with a 503; `/opt/broch/stack-version`, over SSM, holds the version the instance was last set to run.

## Teardown

Note the stack's id before you delete it: the two secrets the delete keeps (below) carry it in their names.

```sh
STACK=broch
STACK_ID=$(aws cloudformation describe-stacks --stack-name "$STACK" --query 'Stacks[0].StackId' --output text)
ID=${STACK_ID##*/}    # the last "/" field of the StackId; keep it with your notes
aws cloudformation delete-stack --stack-name "$STACK"
```

The RDS instance is created with a `Snapshot` deletion policy — a final snapshot is taken on delete (`ExistingDatabase` deployments leave your DB untouched). In `Local` mode the on-box Postgres data volume likewise has a `Snapshot` deletion policy — a final EBS snapshot is taken on delete; to reuse that data, create the new stack with `DataVolumeSnapshotId` set to that snapshot (find it by its `<stack>-data` Name tag), `DataVolumeAz` set to the new subnet's AZ, `DataVolumeSize` at least the snapshot's size, the same `LocalDbAdminPassword` and `BrochVersion`, and the old stack's master key as `BrochMasterKey`. In the other modes the data volume leaves a final snapshot too, holding Caddy's certificates, their private keys and its ACME account. A new stack can reuse them the same way (`DataVolumeSnapshotId` and `DataVolumeAz`), if the snapshot fits its 4 GiB volume: a `Local` stack's snapshot does not. Delete the snapshot when you no longer need it: it costs a little storage each month, and it holds those private keys.

**Two secrets stay.** Those final snapshots are useless without what decrypts and opens them, so `delete-stack` keeps:

- `<stack>-<id>/broch-master-key`, the master key (every database mode);
- `<stack>-<id>/broch-local-db-password`, the on-box Postgres password (`Local` mode only).

`<id>` is the `$ID` noted above. A first deploy that rolled back after creating them leaves them too (CloudFormation skips their delete), and so does deleting the rolled-back stack. Save both values before deleting: the master key with the `MasterKeyBackupCommand` output (see [The master key](#the-master-key)), the `Local` password as the [`Local` mode](#database-modes) description says. Delete the secrets yourself once you no longer need the snapshots, or once you have saved the values elsewhere. List exactly this stack's. The filter value includes the stack's unique id, so it already selects this stack only; the query repeats the check exactly (`starts_with` compares case-sensitively, where the name filter may not), as belt and braces before you delete anything:

```sh
aws secretsmanager list-secrets --filters Key=name,Values="$STACK-$ID/" \
  --query "SecretList[?starts_with(Name, '$STACK-$ID/')].[Name,ARN]" --output table
aws secretsmanager delete-secret --secret-id <each ARN from the list above> --recovery-window-in-days 7
```

`--recovery-window-in-days 7` (7 to 30) leaves a window in which `aws secretsmanager restore-secret` brings a secret back; `--force-delete-without-recovery` deletes it at once.

**Cleaning up later, without the id.** Each retained secret is named `<stack>-<id>/...`, with the id of the stack that made it (the 36 characters before the `/`). A secret is safe to delete only when no existing stack has that id, and only once you have saved what it holds or no longer need that stack's snapshots. Compare the two lists, region by region:

```sh
# The ids of every stack that still exists in this region (describe-stacks lists no deleted stack):
aws cloudformation describe-stacks --query 'Stacks[].StackId' --output text | tr '\t' '\n' | sed 's|.*/||'
# Every retained Broch secret in this region:
aws secretsmanager list-secrets \
  --query "SecretList[?ends_with(Name, '/broch-master-key') || ends_with(Name, '/broch-local-db-password')].[Name,ARN]" \
  --output table
```

The stack's other Secrets Manager entries are **deleted at once**: CloudFormation deletes them with no recovery window, on a stack delete and when an update removes one (for example switching a certificate from inline to a secret ARN). Neither a **redeploy under the same stack name** nor a retry after a rolled-back first deploy collides with the retained secrets: every secret name carries the stack instance's unique id, so the new stack gets fresh names. The deleted ones hold nothing a later deploy needs: the RDS master and `broch_app` passwords belonged to the RDS instance the delete removed (a database restored from its final snapshot keeps them, so set a new master password with `aws rds modify-db-instance --master-user-password` before you use it, then a new `broch_app` password with `ALTER ROLE`, and connect Broch as `broch_app` with `ExistingDatabase`), and with `ExistingServer` the `brochdb` database stays on your server, where the next stack's first boot sets the `broch` role's password again.

The two Lambda functions' CloudWatch log groups (under `/aws/lambda/<stack>-…`) are created by Lambda, not the stack, so `delete-stack` leaves them behind. To remove them, find their names and delete each:

```sh
aws logs describe-log-groups --log-group-name-prefix /aws/lambda/broch- --query 'logGroups[].logGroupName'
aws logs delete-log-group --log-group-name <name from the list above>
```

## Status

The template is lint-validated (`cfn-lint`) and the VM's boot path is exercised end-to-end
(create → boot-to-healthy → teardown). Before relying on it in production, validate the specific
configuration you intend to run in a non-production account — in particular the automatic-certificate
path for your `DnsProvider` (including the default Route 53 instance-role DNS-01) and the
`ExistingDatabase` database mode. `NewServer`, `Local` (including the EBS
data-volume mount and device resolution) and `ExistingServer` are live-deployed in CI on the stock Ubuntu AMI, on a
placeholder domain where no certificate is issued (the lanes check broch's health on the instance);
`NewServer` and `ExistingServer` with a supplied master key, `Local` with a generated one. `ExistingServer`
runs against a private RDS PostgreSQL with `DbSslMode=VerifyFull`, and checks from broch's own network
namespace, with the instance role, that the admin password's secret is gone after the carve. That lane
deletes its Broch stack and its database server stack when it ends, and a scheduled cleanup removes any a cut-off run
leaves behind. The lanes
also check that the Elastic IP is on the instance before its database traffic, upgrade in place by a `BrochVersion` stack
update (metadata-only, same instance, healthy on the new version), reboot once (broch healthy and Caddy reaching
it afterwards; not `ExistingServer`), and rebuild the instance by the steps under
[Recovering](#recovering-an-existing-installation). A `DbServerPort` other than 5432 is not deployed in CI. Restoring `Local` from
`DataVolumeSnapshotId`, bringing your own Elastic IP, leaving `UPDATE_ROLLBACK_FAILED`, the refusal of a
`DataVolumeAz` or `DataVolumeSnapshotId` change, the downgrade and bad-tag guards, and an `ExistingServer` update that changes `DbAdminPassword` or the stack's tags are not exercised in CI.

<a id="first-run-identity-setup"></a>

## Sign-in setup

A fresh install starts in sign-in setup (Broch 2.1.0 and later): Broch has no identity provider until you set one up in the app.

> **The site shows only a message that the master key does not match the database?** Don't create a stack again with a new key: see [Correct a wrong master key](#correct-a-wrong-master-key).

After boot, open the `SetupUrl` output. The stack generates a setup token (44 letters and digits) into Secrets Manager as `<stack>-<id>/broch-setup-token`, and the instance reads it at first boot as `BROCH_SETUP_TOKEN`. Read it with your own AWS credentials, which need `secretsmanager:GetSecretValue` on that secret: run the command in the `SetupTokenCommand` output, or open the `SetupTokenSecretArn` secret in the Secrets Manager console and choose **Retrieve secret value**. While that line is in `/opt/broch/.env`, unchanged, nothing on the instance prints the token, so no Session Manager session is needed (with the line removed, Broch uses a token file instead, below); it appears only where you read it, so make sure your own terminal or session recording won't capture it.

Enter it on the setup page, enter and test your company identity provider, then sign in as a company administrator. Broch saves the provider only when that test sign-in succeeds, and setup then closes. The setup token grants no license and no right to use Share or Access.

The token does not expire, but Broch accepts it **once per server start**, and only while no identity provider is in force. If a setup session ends before the provider is saved (you closed it, it timed out, or the test sign-in failed), restart Broch to accept the token again: `sudo systemctl restart broch` in a Session Manager shell (`SsmCommand` output). Setup also reopens later if you clear the provider with `--reset-setup --clear-identity` (below), and then the same token works again after a restart.

Keep it as private as the master key, and once sign-in works, take it off the instance: delete the `BROCH_SETUP_TOKEN` line from `/opt/broch/.env` and run `sudo systemctl restart broch`. Should setup ever reopen after that, Broch writes a one-time token file instead (`sudo docker exec broch-broch-1 cat /app/broch-setup-token`, valid 60 minutes; read it only in a session that does not record output). The instance reads the secret at first boot only: changing it in Secrets Manager does not reach a running instance (edit the `.env` line, keeping at least 32 characters, and restart broch, or replace the instance), and a replaced instance reads it again, so don't delete the secret: the stack owns it and deletes it with the stack, and an instance replacement without it fails its first boot.

To start sign-in setup again (for example, locked out by a broken provider), run `sudo docker exec broch-broch-1 dotnet Broch.Api.dll --reset-setup --clear-identity` in a Session Manager shell. With the `BROCH_SETUP_TOKEN` line still in `.env`, the reset does not re-arm that token: run `sudo systemctl restart broch`, then use it as above. With the line taken off, use the token file instead.

<a id="developer-access-chosen-at-install"></a>

## Access (chosen at install)

`AccessSubdomain` is required and defaults to `access`; it must be distinct from `ShareSubdomain`. The template derives `access.<DnsZone>`; the domains must neither overlap nor sit above/below one another. It is chosen at install and cannot be changed afterwards from the app (Broch reads it from the deployment when it starts and never stores it), so choose it now. It is never blank: the stack refuses an empty value, and there is no install mode without Access.

The record `*.access.<DnsZone> A 127.200.0.1` makes Access names resolve to each developer's computer, never to the VM. With `DnsProvider=Route53` and `DnsAutoRecords=Auto` the stack creates it in the hosted zone `HostedZoneId` names, which must hold the Share host and the Access name (a Share-only zone makes Route 53 refuse it with an "InvalidChangeBatch" error and the stack rolls back). The stack owns the record: creating the stack fails if `*.access.<DnsZone>` already exists in that zone (delete it, or give each stack in one zone its own `AccessSubdomain`), deleting the stack removes it, and changing `AccessSubdomain` in a stack update replaces it, which does not change the domain a running instance serves (see "For a later domain change" below). With Cloudflare or `DnsAutoRecords=Manual`, create it yourself, without a DNS proxy (grey cloud on Cloudflare); nothing then refuses a second stack with the same `AccessSubdomain`, so give each stack its own. The `AccessDnsHint` output says which applies.

Caddy issues the `*.access.<DnsZone>` certificate by DNS-01 with the same credential as the Broch host, so that credential's zone must contain the Access domain as well. A delegated Share-only zone cannot issue that wildcard, and first boot stops with a message saying so: use a zone that holds both names, or deploy [Docker Compose `with-postgres-byo-cert`](../../docker-compose/with-postgres-byo-cert/) with your own Access certificate. With Cloudflare, `DnsZoneName` (when set) must contain the Share host and the Access domain; base and ancestor zones are accepted case-insensitively. Route53 ignores `DnsZoneName` and checks the actual `HostedZoneId` authority during deployment, with read permission scoped to that zone; if that read keeps failing, first boot logs a warning and continues, and Caddy still tries the order. DNS write permissions are unchanged.

A separate `access-cert` service copies the certificate and key Caddy issued to a volume Broch mounts read-only, with a group-readable private key, and copies each renewal; Broch checks renewed files while in use and never stores the key.

Set `AccessSubdomain` when you create the stack. The instance applies it at first boot only: a stack update that changes it stops and starts the instance (Share is down meanwhile) without applying anything.

For a later domain change, create the new wildcard loopback DNS record first. (With `DnsProvider=Route53` and `DnsAutoRecords=Auto` the stack owns the record, so a stack update that changes `AccessSubdomain` creates the new record and deletes the old one while the running instance still serves the old domain: change `/opt/broch/.env` as below straight after that update, or change it on the instance first.) On the VM, update `BROCH_ACCESS_DOMAIN` in `/opt/broch/.env` and, from `/opt/broch`, run `sudo docker compose up -d --force-recreate caddy access-cert broch`; Caddy issues the new certificate and Broch takes the new domain: it reads the Access domain only from the deployment, never from the app. Inspect certificate health in Configuration → Access before moving endpoints. Keep the new domain inside the credential's zone. Broch does not start with an Access domain it refuses (for example one equal to, under or above the Share host, of one label, or ending in a numeric label), and Share stops with it: if it does not come back, read `sudo docker logs broch-broch-1`, correct the line and run the command again. A replaced instance writes `.env` from the stack's `AccessSubdomain`, not from this hand-edited line: when an update replaces the instance, set `AccessSubdomain` to the new subdomain in that update.

Configure groups, endpoints and policies. From Broch 2.2.0 there is no separate Access seat to assign: one seat covers Share and Access, and a person takes it on first use (for an earlier version, see this README at its release tag). Access uses the existing HTTPS endpoint, with no extra public ingress port.
