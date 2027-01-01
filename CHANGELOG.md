# Changelog

Customer-facing changes to the Broch server, release to release. Versions match
the published image — `ghcr.io/broch-io/broch:<version>`.

This changelog covers what changes for you as an operator: features you can use,
behavior you'll notice, and anything you need to do when upgrading. It is not a
commit log — internal refactors and engineering changes that don't surface in
deployment or use are deliberately omitted.

## 2.2.0

### Added

- **GitHub as a sign-in provider.** A team whose accounts and teams are on github.com can sign in with GitHub on the web, in the CLI and as a Share visitor. Only active members of the one organization you choose, with a verified primary email, get in, and roles come from the organization and its teams. First-run setup and Configuration → GitHub can create the GitHub App for you.
- **More sign-in providers and role claims.** Keycloak and Amazon Cognito join the Provider list, and any OpenID Connect provider can sign people in under whatever claim name it uses for roles (set under Role claims).
- **One seat for Share and Access, and free workloads during beta.** A person takes one seat the first time in a month they use either product. Workloads take no seat and are free while workload identity is in beta (limit 10,000). A new Seats page shows People and Workloads, and the license check-in now also reports a count of Share visitors who hold no seat.
- **Simpler workload setup.** One Add workload drawer covers GitHub Actions, Kubernetes pods and other machine clients. Connect a Kubernetes cluster with one command and one paste, and connect a GitHub organization or user account to admit its Actions jobs. Workload identity now lives on the Workloads page.
- **Run on a hostname Broch provides.** A server on the 2.2 `with-postgres` or `with-postgres-external` Docker Compose stack can use a `share.<label>.on-broch.io` name that Broch enrolls and keeps current for you, shown on Configuration → License in a new Provided hostname card.
- **Recovery from a lost master key.** If `BROCH_MASTER_KEY` is lost, the host command `--lost-master-key --confirm` lets the server start on the same database with a new key. Secrets stored under the lost key cannot be read again: set up sign-in and enter the license key again.

### Changed

- **Clearer Network and Access pages.** Each shows one state with a short checklist, and the reverse proxy can be trusted in one click.
- **Remove License Key is safer.** It now releases this server's place on the license itself, in one step. If you require a recent sign-in for high-impact admin actions, a refused removal no longer gives up the place.
- **Workload identity is labelled Beta.** The label notes that beta features can end and may then need a newer version and payment.

### Security

- **A Share rule on a Service registered by name now covers only that name.** See Deploy impact for what to do before you upgrade.
- **Windows sign-in is refused on Share links and Terminate-mode Access.** See Deploy impact for what to do before you upgrade.
- **A server started with the wrong master key no longer runs on secrets it cannot read.** It serves only a status saying so.
- **Stricter checks on web sign-in and workloads.** Both session cookies are size-checked, GitHub Actions jobs sign in only from a connected organization or user account, and roles are read only from text values.
- **The `broch-caddy` image is built from fixed plugin versions.**

### Fixed

- **Clearer errors and setup.** A taken `on-broch.io` name now tells you how to recover it, and an unusable `API__WILDCARDHOSTNAME` is refused at start instead of leaving nobody able to sign in.
- **Signing out works when the logout rate limit refuses the request.** When two sign-ins overlap in one browser, the later one completes.

### Deprecated

- The AWS template's `ExistingServer` database mode, to be removed in 3.0. For a new stack on your own PostgreSQL server, use `ExistingDatabase`. Existing stacks keep working; do not change their `DatabaseMode`.

### Removed in 2.x

Earlier 2.x releases removed these, and their notes did not say so:

- Google Cloud DNS, DigitalOcean and GoDaddy setups in the deployment templates (use Cloudflare, Azure DNS or Route 53).
- The ECS, Container Apps and DigitalOcean templates.
- Your own certificate on the VM appliances.
- The `AUTHENTICATION__*` variables (sign-in is set up in the app).

### Deploy impact

- Back up the database before upgrading. This release changes the database schema when it first starts, and an older server cannot run on the upgraded database, so going back depends on that backup.
- Broch 2.1 is end of life with this release and gets no more fixes, security fixes included. The problems with Share rules on Services registered by name, and with Windows sign-in through Share links and Terminate-mode Access endpoints, are fixed only here. If you run 2.1, upgrade.
- An existing Docker Compose, Azure VM or AWS VM stack that runs the `broch-caddy` image stays on `broch-caddy:2.1` until you change the tag to `2.2` for both the `caddy` and `access-cert` services. The 2.1 image gets no more security rebuilds. A stack with your own certificate that runs the stock `caddy:2` image is not affected.
- No operator config keys were added, renamed or removed in `.env.example`. The `BROCH_MASTER_KEY` comment now says to keep the key with your database backups.
- BREAKING: Applications that sign users in with Windows authentication (NTLM, Negotiate, Kerberos or CredSSP) no longer complete that sign-in through a Share link or an Access endpoint in Terminate mode; users get the application's 401. For Access, set the endpoint's TLS mode to Passthrough, which you can do before upgrading. With Passthrough, the certificate of an HTTPS application must cover the endpoint's Access name, the application gets that name as its `Host`, Kerberos needs a service principal name for it, and the access log has no entry for each request. Share has no equivalent.
- A Share rule on a Service registered by name now covers that name only. Shares that reach such a Service by another name or by its IP address are refused until an admin registers that name or address as its own Service and adds Share rules for it. A Service registered by IP address still covers every name that resolves to that address, unless the name is registered as its own Service, but no longer a name that also resolves to other addresses. Before upgrading, compare the targets your users share with the Services you have registered. Register each missing target as its own Service and decide who may share it, which you can do before you upgrade.
- Two Services registered for one internationalized name, once in Unicode and once in its `xn--` form, now count as the same name, and a share matches only one of them, so a user whose Share rule is on the other is refused. Until one is removed, neither can be saved with that target, and a backup of that server cannot be restored. Move the Share rules to one of them and delete the other.
- GitHub Actions jobs are refused after the upgrade until an admin connects their GitHub organization or user account, with its numeric ID, under Configuration → GitHub. Restoring a configuration backup from an earlier release connects none either. A GitHub enterprise that issues tokens from its own URL is not affected.
- A trusted issuer with the URL https://token.actions.githubusercontent.com and a profile other than GitHub Actions no longer admits any token. After the upgrade, under Workloads → Workload identity, remove its workloads, change it to the GitHub Actions profile, connect the organization, then add the workloads again.
- A server backup does not include the GitHub App (its IDs, client secret and private key). Create it again, or enter it, on a server you restore to. Nor does it include whether high-impact admin actions need a recent sign-in: if you use that, turn it on again there.
- High-impact admin actions no longer ask for a recent sign-in by default, on new and upgraded deployments. To keep asking, first check your identity provider as the self-hosting guide's "Step-up re-authentication" section says, then turn on "Require a recent sign-in for high-impact admin actions" under Configuration → Identity after the upgrade.
- Roles are read only from text, or lists of text. Numbers and other values that are not text used to count as roles and no longer do. When no role claims are named, Broch reads the claims `roles`, `groups`, `permissions` and `http://schemas.microsoft.com/ws/2008/06/identity/claims/role`, and a claim named `role` in the ID token, which now also counts when a Share visitor signs in. If you name role claims, only the claims you name give roles, from both the ID token and the access token. Changing the list signs everyone out once. If no admin can get in, set it with the host command `--set-identity`.
- Broch no longer asks for the `offline_access` scope when the identity provider's discovery document lists its supported scopes without it, unless an admin entered that scope under Extra scopes. Microsoft Entra ID, Okta, Auth0 and Keycloak list it, so nothing changes there. With another OpenID Connect provider that leaves it out and then issues no refresh token, people sign in again, and live tunnels end, when their Broch token expires (60 minutes by default). An open browser tab shows them signed out earlier, after about 36 minutes.
- One seat now covers both Share and Access, and a license issued for only one product covers both after the upgrade. On a license issued before 2.2, the seat limit is the larger of its Share and Access seat numbers, not their sum, counted once over everyone who uses either. People already counted this month keep their access; a new person past the limit is refused. No setting needs changing. A script that reads `licenseMaxShareSeats` and `licenseMaxAccessSeats` now gets the same seat limit in both, so do not add them: read `licenseMaxSeats`.
- Workloads take no seat, and are free while workload identity is in beta. They are counted once across Share and Access policies. After the server's next license check-in, the limit is 10,000 workloads. A server that does not check in (it is air-gapped, or its license token was imported with no key saved) has a lower limit until it gets a new token: its seat limit plus any extra workload identities, and at least 6. If its policies already name more, those workloads keep working, but no other workload can be named, and a backup that names more than the limit can't be restored to a new server.
- One identity, a person or a workload, may now have at most 32 Access sessions and 16 Share tunnels open at once, and concurrency no longer takes extra seats. A workload that relied on growing past that (up to 8 times as many Access sessions, or 4 times as many Share tunnels) is refused at the limit until an admin raises its cap: on the Seats page, under Workloads, open the workload's Actions menu, choose "Concurrency cap…", then Override. The number is a multiple of both limits, from 1 to 10,000, not a count: 2 allows 64 Access sessions and 32 Share tunnels. With the API, find the seat with `GET /api/admin/seats?kind=Workload&pageSize=100` (match `subject` and `issuerName`; read further pages with `page`), then set `capOverride` with `PUT /api/admin/seats/{id}/cap`. An existing cap override allows the same number at once as before, and no longer takes seats.
- The log events 7200 to 7204, which warned that an identity was taking extra seats, are no longer written, and neither is the `IdentityCapGrown` audit action. The `IdentityCapRefused` audit entry, for a refusal at the concurrency limit, no longer has `SeatsHeld`, `PerSeat`, `Ceiling`, `CeilingSetBy` and `Period`, nor the reasons `SeatPoolExhausted` and `NotLicensed`; it has `Limit` and `CapOverride`. The `UpdateSeats` entry has `Seats` and `Workloads` in place of `ShareSeats` and `AccessSeats`, and the `ImportLicenseToken` entry no longer has `EvictedShareSessions` and `EvictedAccessSessions`. Change any alert that reads them.
- The license check-in now also reports how many people signed in on a Share link this month and hold no seat, as a count only.
- A web sign-in is now refused when either of its two session cookies would be over 4096 bytes, and a session that grows past that ends at its next refresh. Before, only one of the two was checked, and only at sign-in. The message says the sign-in is too large for a browser cookie. If users see it, have your identity provider send fewer or shorter claims and groups.
- A server that was set up again under a new `BROCH_MASTER_KEY` on 2.1 (its database still holding the earlier key's encryption keys) shows the "master key does not match this database" status after the upgrade and serves nothing else. Run the server once with `--lost-master-key --confirm`, then restart: everything set up under the new key is kept.
- A server started with a `BROCH_MASTER_KEY` that does not match its database no longer runs without the secrets it cannot read: it runs no migration and serves only a status saying so. `/healthz` still answers 200 then, so read `/healthz/ready` (its `master-key` check), `broch status` or `broch doctor`.
- The server no longer starts when `API__WILDCARDHOSTNAME` is not a hostname with an optional port from 1 to 65535: for example, when it contains `https://`, a path, a space or another white-space or control character, `<`, `>`, `^` or `|` in the hostname, a tab or a line break anywhere, a user name with `/`, `\`, `?` or `#`, a port that is not a number, or more than one colon (outside a user name and a bracketed IPv6 address). Nobody could sign in with such a value. Run `--check-config` with the new version before you upgrade. Values that only partly work, such as one with a trailing dot or a user name, now log a warning at start. Before you change the hostname of a licensed server, deactivate it under Configuration → License and shut it down: with the new value it activates as another server. If `--check-config` refuses the value, do this before the upgrade, because the new version does not start with it.
- A hostname under `on-broch.io`, a name Broch provides, must be written exactly `share.<label>.on-broch.io`, in lower case with no trailing dot, with `API__PUBLICIP` set to an IPv4 address, or the server does not start. The server enrolls the name with Broch's licensing service and needs `API__PROVIDEDNAMERETRYSECRET`; without it the server starts and logs an error. `API__PROVIDEDNAMERECOVERYCODE` and `API__PROVIDEDNAMERECOVERYLICENSEKEY` are optional, set only to recover a name with Broch support, and removed afterwards. The 2.2 Docker Compose stacks `with-postgres` and `with-postgres-external` pass all of these from `.env`, where they are `BROCH_WILDCARD_HOSTNAME`, `BROCH_PUBLIC_IP` and `BROCH_PROVIDED_NAME_RETRY_SECRET`, `BROCH_PROVIDED_NAME_RECOVERY_CODE` and `BROCH_PROVIDED_NAME_RECOVERY_LICENSE_KEY`. The stack with your own certificate and the Azure and AWS VM templates do not support such a hostname. A server on any other hostname is not affected, except that it no longer starts with an `API__ACCESSDOMAINNAME` under `on-broch.io`.

## 2.1.3

This release carries everything in 2.1.0, 2.1.1 and 2.1.2. Only the 2.1.2 server image and CLI were published before it, and there is no `broch-caddy` 2.1.2 image. The `broch` server image, the `@broch/cli` package and the `broch-caddy` image are all published as 2.1.3.

### Added

- **A free license and workload identities.** First-run setup can start a free license (3 people and 3 workload identities for each product), and a paid seat includes a workload identity. A new Workloads page names each workload, its trusted issuer and its pinned IDs, and policies can grant access to workloads as well as people. `broch gh init` sets up a GitHub Actions workload in one command: an admin approves one scoped request, and the CLI writes the workflow. Visitors can be required to sign in on a workload's Share links, and `BROCH_SHARE_RUN_ID` lets parallel runs of one identity refuse each other's share names.
- **First-run sign-in setup.** A server with no identity provider starts in guided setup at `/setup/identity`, opened with a one-time setup token (generated by the server, supplied with `BROCH_SETUP_TOKEN`, or shown once by the Azure Marketplace form). Scripts can store a provider with `--set-identity`, and `--reset-setup` reopens setup. The identity provider is set up from its Issuer URL alone.
- **Access log.** Each request through a Share link, and each HTTP request through an Access connection the server terminates, writes one `ACCESS_LOG` entry to your log destinations.
- **Easier private-service Access.** A guided setup in the admin app, the optional `broch access setup` (shows every command before you consent), a fallback to high ports when 80/443 are denied, Access-only purchases, and Access settings for sharing cookies between Access apps and for tunnels setting parent-domain cookies. A published CLI container image supports workload sidecars.
- **Better audit and visibility.** Audit records of policy, rule, network and header-rule updates carry before and after values, signed-in refusals are audited, admin Configuration tabs that need attention are marked, and the admin session now refreshes silently instead of expiring under an open tab.

### Changed

- **Licensing is simpler and stricter.** A license serves until its end date with no grace period. Entering a key asks the licensing service first and saves nothing until it grants the key. Deactivate only releases this server's place on the license; Remove key is how a server leaves a license.
- **Logging and telemetry are configured in the admin app** (Configuration → Logging). Seq is no longer a destination, and the local log file starts a new file at 256 MB.
- **The server image is Ubuntu 24.04 on .NET 10.** It has no `curl`, `libgssapi-krb5-2` or `libldap2`.
- **Configuration backups carry the admin settings** and the full workload and authorization graph, so restoring onto a new server no longer resets them to defaults.
- **The Users page lists and counts people only.** Workloads are on the Workloads page, and Configuration's Reverse Proxy tab is now Network. Deleting a workload or its issuer, or editing its identity, frees its seat row.

### Security

- **Denial-of-service vulnerability fixed in the `broch-caddy` deploy image.** A HIGH-severity flaw in a bundled compression library, which crafted input could use to exhaust resources, is patched.
- **Sign-in and sessions are tighter.** Changing the identity provider, its client ID or the admin roles ends every session and closes live tunnels. Sign-in requires https provider endpoints, a single-tenant issuer and a checked token, cookie writes and tunnel requests require the application's Origin, and sign-in rate limits cover IPv6 /64 networks, pending CLI sign-ins and logout.
- **Admin and secret handling.** Credential and money writes require a recent sign-in, anonymous request bodies are capped at 64 KiB, and a server started with the wrong master key keeps the secrets it cannot read instead of discarding them.
- **Tunnel and Access hardening.** Share targets that reach an Access listener are refused, Access channels and relays are bounded, Access terminator connections are authenticated, and log values are escaped.

### Fixed

- **More reliable Access and Share.** Ending one Access connection no longer ends its session, a client that stops reading no longer holds a session open, aborted uploads reset the backend, and a slow backend is refused after 5 seconds. A visitor's 502 no longer names the sharer's local target.
- **Correct seats and accounts.** The identity sync no longer rewrites an erased seat, a stale workload save is refused with 412 instead of overwriting, and a logout revokes a refresh already in flight.
- **Smaller fixes.** A Host header with an undecodable `xn--` name answers 400 instead of 500, and Share host checks ignore a port in `API__WILDCARDHOSTNAME`.

### Deploy impact

- **Pull the fixed `broch-caddy` image.** Run `docker compose pull` and then `docker compose up -d` to recreate the container. The `2.1.3`, `2.1` and `latest` tags all point at the fixed image. There is no `broch-caddy` 2.1.2 image, so a deployment pinned to that tag must move to `2.1.3`. No configuration changes are needed.
- **BREAKING: not compatible with 1.x versions.** The server refuses to start on a database created by a 1.x server. There is no upgrade from 1.x; install on a new, empty database.

## 1.36.0

Broch 1.x, this release included, is withdrawn and no longer supported. 2.x has no in-place upgrade from 1.x: install it on a new, empty database.

### Changed

- **Clearer licensing and monthly active-user accounting.** The admin app describes manual-license expiry more accurately and can show optional update notifications. Refused or failed connection attempts no longer consume monthly seats.
- **More complete identity-provider grants.** Authorization combines supported grants supplied across the ID and access tokens. Renew sign-in or refresh credentials after updating to receive these additional grants.

### Fixed

- **Share traffic waits for seat establishment.** A tunnel cannot forward traffic before its authoritative seat decision succeeds. Queued monthly-usage updates check that the connection is still live before counting it.
- **More reliable forms and sign-in recovery.** Admin forms preserve input during opening animations. A bounded, process-local recovery window handles rotated refresh credentials while identity validation completes.
- **More reliable Share and Access connections.** Fixes cover half-close replies, certificate chains, encoded paths, inspector request headers and replayed bodies, admin deep links and CLI diagnostics.

### Deploy impact

- Microsoft Entra ID (`AzureAd`) configurations using `Instance` and `TenantId` now derive the tenant's v2.0 authority automatically. Replace explicit v1 overrides with the tenant v2.0 authority or remove the override. Users must sign in again; the changed issuer creates separate seat and monthly-usage identities with no automatic migration. Review existing seats and capacity before upgrading.
- Access in TLS terminate mode now rewrites a backend redirect to the Access name only when it names the backend's own host and port (no port when the backend is on its scheme's default port), and never turns an https redirect into http. A backend whose external URL leaves out a non-default port, or that sends https links through the plain-HTTP terminator, must set its external URL to match the address Access connects to, or use relative redirects.
- Behind a chain of proxies (for example a CDN in front of the ingress in front of Broch), all sign-ins arriving through the same edge address share one rate limit of 60 requests per 5 minutes.
- Behind an ingress not listed in Trusted proxy CIDRs (Azure Container Apps until its template seeds them), the 33rd and later distinct users signing in through one ingress replica within 5 minutes share one overflow limit of 60 requests. This is existing behaviour, stated here for the first time.
- Sign-in now refuses id_tokens whose `azp` names another client, that carry several audiences without `azp`, or that are signed with an algorithm other than RS*, PS* or ES*. The supported IdPs’ defaults (Entra ID, Auth0, Okta, Google, Keycloak) are unaffected; no configuration change is required, and the switch ships in the image’s runtimeconfig.
- A server with `CENTRALSERVER__VALIDATIONTIMEOUTSECONDS` outside 1–300, or `BROCHTOKEN__LIFETIMEMINUTES` outside 5–1440 (including 0, negative or non-numeric values), now fails at startup with a message naming the variable and its range, and `--check-config` reports it. Unset or in-range values, including the defaults 30 and 60, are unaffected.
- A server whose `API__ACCESSDOMAINNAME` equals `API__WILDCARDHOSTNAME` (case-insensitive) now fails at startup before anything is stored, and `--check-config` reports it. A server whose `API__WILDCARDHOSTNAME` equals the access domain already stored in its database also fails at startup, with the SQL that clears the stored value. Either pair would make Share and Access routes collide.
- A connection Broch refuses (terms not accepted, expired trial, a Share policy, a name in use, a setup failure, an Access refusal) no longer uses a monthly seat. A Share seat is used when the tunnel is set up, and an Access seat when Access opens a connection to a service, so the Seats page and the usage count can be lower than before for the same activity.
- Broch CLIs older than 1.36.0 can no longer sign in to this server; their `broch auth login` fails with "Invalid input. Please check your command parameters."
- Web app users are signed out once by the upgrade and sign in again (the auth cookies are renamed with the `__Host-` prefix).
- When proxying HTTP for Share or TLS-terminated Access, Broch removes `Forwarded`, `X-Real-IP`, `X-Original-For` and `X-Original-Proto` headers. For Share, `X-Forwarded-For` contains the client address Broch resolves, subject to its trusted-proxy configuration.
- Apps behind Access in TLS terminate mode now receive their own hostname with its port as `Host` (for example `app.internal:8080`), with `Origin` and `Referer` to match. An app that checks `Host` against a list of names without ports may need its port added.
- For TLS-terminated Access, `X-Forwarded-For` contains Broch's own bridge address, not the user's client address; a value the user sends is no longer passed to the app. TLS passthrough does not rewrite HTTP headers.
- Broch now routes on the request's own Host header and ignores X-Forwarded-Host and X-Original-Host. If a proxy in front of Broch, such as Azure Front Door or Application Gateway, rewrites the Host header, configure it to forward the original Host.
- Credential expiry closes the current Share tunnel (hourly by default), and reconnection evaluates the grants supplied by the identity provider. A removed role prevents reconnection only when the provider withdraws that grant from refreshed tokens; retained upstream SSO grants can permit reconnection, so immediate role withdrawal is not guaranteed. CLIs older than 1.21.0 stop instead of reconnecting: upgrade them.
- The SharePolicyEvictionFailed audit event's details now carry a PolicyIds list, with the resource set to the changed item. Update any parser that reads the old shape.
- Deploy the updated server and renew sign-in or refresh credentials to receive additional grants split across the two tokens. No configuration or policy migration is required.

### Deploy templates

The templates in this repository now pin 1.36.0 and carry these changes. The Docker Compose examples change only in that pin. Read the ones for your target before you upgrade:

- **AWS (CloudFormation) — the master key can now be generated.** On a new installation with a new database, leave `BrochMasterKey` blank: the stack generates a 64-character key into Secrets Manager. Save a copy after the deploy; the `MasterKeyBackupCommand` output prints the command to read it and `MasterKeySecretArn` names the secret. A new stack that reuses an existing Broch database (`ExistingDatabase`, `ExistingServer`, or a stack you deleted and recreated) must enter that database's saved key: a blank generates a new key that cannot decrypt the old data, and a `Local` restore from `DataVolumeSnapshotId` refuses a blank key. **When you update an existing stack, keep the existing `BrochMasterKey` value** (console: Use existing value; `update-stack` and change sets: `UsePreviousValue=true`). The parameter now defaults to empty, so with `update-stack`, change sets or infrastructure-as-code tools, omitting it on a stack whose key you supplied replaces the stored key: the running instance keeps working until it is rebuilt, and the next rebuilt instance cannot decrypt the database. The replaced key stays readable as the secret's `AWSPREVIOUS` version only until the secret is next written. `aws cloudformation deploy` keeps the previous value when you leave it out. The example parameters file no longer lists the key, so do not reuse it unchanged for an update.
- **AWS (CloudFormation) — deleting a stack now leaves secrets behind.** The master key secret (in every database mode), and in `Local` mode the on-box Postgres password secret, are retained on stack delete and also when a first deploy rolls back, because the final snapshots cannot be used without them. Save the values, then delete the secrets yourself once you no longer need the snapshots; the module README's Teardown section lists and deletes them. A redeploy under the same stack name is not affected.
- **AWS (CloudFormation) — bring your own certificate from your own secrets.** `TlsCertificateSecretArn` and `TlsCertificateKeySecretArn` take, with `CertMode=Byo` (they are ignored otherwise), the full ARNs (including the 6-character suffix) of Secrets Manager secrets you create, so a certificate chain or key over CloudFormation's 4,096-byte parameter limit now works. Supply each half either inline or by ARN, not both. The instance role gets read access to exactly those two of your secrets, and none of your others. If they are encrypted with a customer-managed KMS key, also set `TlsSecretsKmsKeyArn` (one key covers both secrets) to the key's ARN (not an alias); the README has the key-policy statement to add before the first deploy when your key policy does not delegate to IAM. To renew, put the new value into the same secrets: a new `broch-tls-refresh.timer` on the instance installs it within about an hour, once the key matches the chain, and reloads Caddy, with no stack update. Instances created by an earlier template have no timer, and switching an existing stack between inline values and ARNs does not reach a running instance; rebuild the instance to apply either. The new `InstanceRoleArn` output names the role for key policies.
- **Microsoft Entra ID (`AzureAd`) authority, all templates except Docker Compose.** An explicit authority override must be an HTTPS authority of the form `https://<host>/<tenant>/v2.0` with no query or fragment (`authAuthority` in Bicep, `auth_authority` in Terraform, where it also needs a DNS hostname and the default HTTPS port), or leave it blank to derive it from the instance and tenant. The deploy or plan refuses anything else. The AWS CloudFormation template is stricter: with `AuthProvider=AzureAd`, `AuthAuthority` must be blank, and the stack refuses a value. An existing deployment that sets a v1 or other override must clear or correct it before its next apply or update.
- **Azure Container Apps (Bicep and Terraform) — trusted proxies are seeded.** The templates now set `API__TRUSTEDPROXYCIDRS=100.100.0.0/17`, the part of Azure's internal `100.100.x.x` ingress range that Admin → Share Settings suggests, so Broch trusts its `X-Forwarded-For` and `X-Forwarded-Proto`. Without it, audit events record the ingress address, Share Policy network rules fail closed, and the checkout return URL comes out as http. The value is seeded into Admin → Share Settings at each start only while its trusted-proxy list is empty. If an admin has saved a list, redeploying does not change it: add `100.100.0.0/17` to the list yourself. Share Settings changes apply after a restart, and clearing the list restores the template's value at the next start. An invalid value is skipped with a warning, not a crash. In the Bicep template, the `accessCert` bundle for Access TLS terminate is now documented as the certificate first, then its intermediates (as in `fullchain.pem`), then the private key.
- **Azure (Container Apps and VM) — Postgres `SkuNotAvailable`.** Some subscriptions and regions refuse the default burstable Postgres size (`Standard_B1ms` in Bicep, `B_Standard_B1ms` in Terraform) partway through a deployment, when the template creates the Postgres server. The module READMEs now explain the fix: set another size (`postgresSkuName`, for example `Standard_D2ds_v5`; `postgres_sku`, for example `GP_Standard_D2ds_v5`; at higher cost) or choose another region. On the Azure VM template (`databaseMode=Managed`), retry into the same resource group with only that value changed, or delete the failed resource group and deploy fresh in the new region. On Terraform, if the next apply reports that the server already exists, delete the failed server in the portal first.
- **Azure VM (Bicep and Marketplace):** `brochVersion` now defaults to 1.36.0 and applies only when the VM is created or recreated; upgrade a running VM in place as before. The template never generates the master key; the parameter text and README now say to save it and enter the same key on every redeploy, never a new one for an existing installation. Once the updated Azure Marketplace listing is live, its wizard generates a key for a new installation and requires you to confirm you saved it; when you recreate an existing installation, choose Use my existing key and enter the saved key.
- **DigitalOcean (Terraform) — private registry credentials.** New `registry_server`, `registry_username` and `registry_password` variables pull a private image: set all three together, or leave all empty for a public image. `registry_server` is a bare hostname (for example `ghcr.io`) and must match the registry in `image`, or the plan is refused. The droplet receives a root-only Docker configuration (mode 0600). The credential is stored in Terraform state and the droplet's user_data, like the IdP client secret and DNS token, so use a pull-only token and protect your state backend. Upgrading to this template changes the droplet's user_data, so the next `terraform apply` recreates the droplet; the data volume is preserved, as in the module's existing image-upgrade steps.

## 1.35.0

### Added

- **Check your configuration before you deploy.** The image now has two commands that read your environment and configuration files as the server does at startup, without starting the server or touching the database or network. Because they don't read the database, they can't see settings saved in the admin UI. `--check-config` (optionally with `--json`) lists every problem and exits non-zero if there are any. `--describe-config` prints the rules the server enforces as JSON, so your deploy tooling can validate settings itself.
- **Billing and seat options match your license.** Licenses that aren't billed through Stripe no longer show a Manage Billing button, and the Configuration page explains why. Update seat counts is hidden when there is no subscription, and disabled with a reason while a subscription is trialing or paused. When the licensing service refuses a seat change, you now see its message instead of a generic error.

### Changed

- **Azure Marketplace wizard catches unsupported characters up front.** Fields that feed the VM's configuration now reject a single quote, a line break or a trailing backslash as you type, instead of failing after Review + create.
- **Lower Application Insights volume.** Four noisy HTTP client metrics are no longer sent to Application Insights, which reduces ingestion volume. Request duration, server metrics, traces, requests and dependencies are unchanged.
- **Clearer licensing-service errors.** If the server can't reach the licensing service, the admin UI says so, instead of showing "unexpected error".

### Fixed

- **Share's public link appears only when it works.** The `broch share` CLI used to print the Public link slightly before the server could serve it, so a request in that gap could get a 502. The link now appears once the tunnel is ready. A newer CLI against an older server connects as before, and older CLIs are unaffected.
- **Startup accepts sign-in settings saved in the admin UI.** Startup now checks your effective sign-in configuration: environment values plus anything saved in the admin UI. A deployment whose Auth0 audience was saved in the app but left blank in the environment no longer refuses to start, and a blank value saved in the app no longer overrides a valid environment value.
- **License state no longer carries over between keys.** Clearing or replacing the license key now also clears the cached license state, so one license's billing options can't show up under the next.

### Deploy impact

- **Configuration keys:** no operator config keys were added, renamed, or removed in this release.
- **Stricter startup validation.** The server now checks all settings up front, so some configurations that previously started and failed later now fail at startup. Run `--check-config` against your configuration before upgrading. These cases now fail at startup with a clear message:
  - an unknown `AUTHENTICATION__PROVIDER`, or a numeric or comma-separated value for any setting that takes a fixed set of names
  - a non-boolean `LICENSE__AIRGAPPED`
  - an unparseable `SHARE__PROXYACTIVITYTIMEOUT`
  - invalid values for `CENTRALSERVER__VALIDATIONTIMEOUTSECONDS`, the sign-in token settings, `BROCHTELEMETRY__PROVIDER` (including a value saved in the app), and the tunnel limit settings (`API__MAXTUNNELS`, `BROCH__MAXTUNNELS`)

  Previously, a bad `CENTRALSERVER__VALIDATIONTIMEOUTSECONDS` or sign-in token setting only failed later, at license refresh or first sign-in. Only the first error is reported at startup, in the same order `--check-config` lists them.

  Startup also checks sign-in, logging and telemetry settings saved in the admin UI, which `--check-config` can't see. Before upgrading, open Configuration and confirm the saved sign-in settings are complete for your provider (for example, an OAuth client secret where your provider needs one). A saved value that 1.34.0 tolerated can stop 1.35.0 from starting.
- **Billing portal errors changed.** For a license that isn't billed through Stripe, the billing portal request now returns a 409 "not billed through Stripe" instead of a generic 502 "temporarily unavailable". Update any scripts that depend on the old response. The system info response also now reports whether billing and seat changes are available.
- **Share link readiness needs a CLI update to take effect.** The fix for the early Public link needs both this server and the newer `broch` CLI. Upgrading the server image does not update an existing CLI install — update it separately.

### Deploy templates

The templates in this repository now pin 1.35.0 and carry these changes. Read the ones for your target before you upgrade:

- **Azure Container Apps (Terraform) — upgrading replaces the database.** The module now runs Postgres on a private network and uses the azurerm 5.x provider. Upgrading a deployment made with the earlier module **replaces the database server, and its data is lost**: run `pg_dump` against the old server first (the restore must run from a host inside the VNet), and expect to redo the custom-domain binding, because the Container Apps environment is replaced too. The database server now carries `prevent_destroy`, so the plan stops until you deliberately remove that line. Run `terraform init -upgrade`, and register the `Microsoft.ContainerService` resource provider. Details in the module README.
- **AWS ECS (Terraform):** moves to the AWS provider 6.x (run `terraform init -upgrade`). RDS deletion protection is now on by default; set `rds_deletion_protection = false` before an intentional destroy.
- **DigitalOcean (Terraform):** the data volume carries `prevent_destroy`, and `admin_roles` now defaults to `broch_admin`.
- **Azure VM (Bicep and Marketplace):** secrets are now written to the VM's `.env` exactly as supplied. Earlier versions let Docker Compose alter a value containing `$`, ` #` or leading/trailing spaces. If your master key or local database password contains one of those, redeploy with the value the running containers actually received (the module README shows how to read it). In `Local` database mode the password may no longer contain `;`, `"` or leading/trailing spaces. `authAdminRoles` now defaults to `broch_admin`.
- **Azure Container Apps (Bicep):** `authProvider` no longer defaults to `AzureAd`; set it explicitly in your parameters file.
- **AWS (CloudFormation):** `DbInstanceClass` accepts any RDS instance class name instead of a fixed list. The stack now validates `AuthProvider` and the Auth0 audience strictly, so an existing stack with a differently-cased provider name or stray whitespace in the audience needs that fixed on its next update.
- **All templates** refuse, before deploying, the settings Broch itself would refuse at startup. `scripts/config-contract.py` checks a template against a Broch image locally; see its usage notes for the tools it needs.

## 1.34.0

### Added

- **Purchases no longer get stuck during setup.** A purchase that can't be resolved right away is now kept safe in the background and checked again automatically, without blocking first-run setup or a new checkout. Setup shows a clear "Waiting for payment" state with the checkout's expiry, and Cancel checkout is always available. You can enter a license key on any setup screen, dismiss purchase notices, retry activation of a saved key, and remove a saved key. If a second purchase is made while a license is already active, the key is not applied and you're shown a notice so you can request a refund.
- **Faster bulk transfers through Share and Access.** Large transfers through tunnels now sustain higher throughput.
- **One AWS template per identity provider.** The AWS CloudFormation deploy now comes as a separate template for Azure AD, Okta, Auth0 and generic OIDC, each with its own Launch Stack link and only that provider's sign-in fields.
- **`broch access --fallback-local-port`.** In the separately installed `broch` CLI, Access can now fall back to another free local port when the preferred one is already taken, and reuses that port on reconnect.

### Changed

- **Lower memory use in the `broch` CLI.** The CLI has a smaller memory footprint, including when telemetry is configured. As with other CLI changes, upgrading the server image does not update an existing CLI install — update it separately.
- **Azure Marketplace wizard requires a Let's Encrypt email.** The email is now required in every certificate mode, and the wizard notes that a new deployment can take 3–10 minutes to become ready (when `/healthz` returns 200). The wizard also enforces the server's length limits for the Auth0 audience (500 characters) and client ID (255 characters).

### Fixed

- **Checkout cancel and retry.** Cancelling a checkout and starting over is safe even when setup is open in several tabs, and a paid purchase is no longer dropped when its key was already claimed.
- **CLI stability.** The CLI no longer errors on a tunnel channel that closes while disconnecting.
- **AWS first boot no longer hangs intermittently.** The stack now waits for the instance to be running before it attaches the Elastic IP.

### Deploy impact

- **Auth0 now requires an audience.** Deployments using Auth0 must set `AUTHENTICATION__AUDIENCE` to the identifier of an Auth0 API (with the user-access grant the API needs), or the server will refuse to start. Broch no longer falls back to the client ID, which Auth0 rejected with "Service not found" and which would not have issued role information anyway. The admin auth-configuration API returns a 400 for Auth0 without an audience, and a blank audience set in the admin UI makes sign-in fail with a configuration error naming the setting. Okta and other providers are unaffected.
- **Configuration keys:** no operator config keys were added, renamed, or removed in this release.
- **Checkout is refused while a license is active or a key is saved.** Starting a new checkout now returns a 409 in that case; use the billing portal for seat changes and renewals. A second purchase made anyway is never applied.
- **Purchase claiming now runs inside the server.** Purchases are claimed by the server itself (every few seconds while a checkout is open, and every few hours for unresolved ones), not by the browser, so the browser-driven purchase polling endpoint is gone. Claiming only runs while a replica is up, and is skipped on air-gapped deployments. Any scripts or tooling calling the old polling endpoint or relying on the old setup status values must be updated; setup status now reports purchases and notices separately.
- **Database migration on upgrade.** A new migration adds purchase tracking storage and runs automatically. The previous in-flight purchase column is kept and in-flight purchase state is not carried over, so a checkout that was open at upgrade time may need to be restarted.
- **A Let's Encrypt email is now required on every deploy template.** Supply `acmeEmail` (Azure), `AcmeEmail` (AWS) or `CADDY_ACME_EMAIL` (Docker Compose `with-postgres` and `with-postgres-external`) when you next redeploy, update the stack, or run `docker compose up`. A blank value now fails the deploy, instead of starting a server whose Caddy can't run (no HTTPS, no automatic DNS records). The Azure Marketplace wizard requires it too.
- **AWS stacks now create a Lambda function.** A small function and its IAM role wait for the instance to be running before the Elastic IP is attached. Creating or updating the stack therefore needs Lambda create rights, and a least-privilege deployer needs `iam:PassRole` for the stack's roles. The function's log group (`/aws/lambda/<stack>-…`) outlives `delete-stack`; see Teardown in the AWS README. To update an existing stack, deploy the template for your `AuthProvider` (`template-<provider>-shared-shared.yaml`).

## 1.33.0

### Added

- **Long-lived Share requests stay open.** Long-polls, Server-Sent Events with gaps, and slow uploads proxied through Share are no longer cut off after ~100 seconds of inactivity. The idle limit is now configurable via `SHARE__PROXYACTIVITYTIMEOUT` (default 15 minutes).

### Changed

- **User accounts are created at sign-in, not first tunnel use.** Anyone who signs in now shows up as an account to admins right away, even before opening a Share or Access tunnel; on broch-hosted trials, the per-user trial clock now starts at sign-up. Display names up to 256 characters (matching Microsoft Entra ID's limit) are supported.
- **Azure Marketplace database guidance strengthened.** The connection-string tooltip in the deployment wizard now recommends full certificate-and-hostname verification (`VerifyFull`) instead of encryption-only, with guidance for private CAs and IP-based connections.
- **AWS Marketplace listing paused.** New AWS deployments should use the CloudFormation template directly rather than the Marketplace listing.

### Security

- **CLI security fixes.** The next stable release of the separately installed `broch` CLI binds cached login credentials to the deployment they were issued for, closes a Windows command-injection risk in how it opens login URLs in your browser, keeps replayed requests in the request inspector on HTTPS, and narrows the scope of authenticated tunnel peer forwarding. As with past CLI security updates, upgrading the server image does not update an existing CLI install — update it separately.
- **Share access to loopback targets now requires an explicit Share Rule.** Previously a loopback (localhost) target was reachable without a dedicated rule; it now needs one with no service assigned, and the rejection message says so.
- **More reliable session and access revocation.** Refresh tokens and step-up ("recent authentication") evidence are now bound to the session that issued them. Revoking a seat, changing a Share/Access policy, expiring a trial, or an Access credential expiring now reliably and promptly disconnects affected sessions even under many concurrent connections, closing gaps where one slow or hung client could delay revocation for everyone else.
- **Go dependency vulnerabilities fixed in the `broch-caddy` deploy image.** Several HIGH-severity vulnerabilities in bundled Go networking libraries are patched.

### Fixed

- **Login right after an identity-provider signing-key rotation.** The very first login immediately following an IdP key rotation could fail once; it now recovers automatically instead of returning an error.
- **License reactivation and activation races.** Reactivating a deactivated deployment now correctly restores service; a queued activation can no longer reclaim a seat that a concurrent deactivation just freed, and changing your license key mid-deactivation now returns a clear conflict instead of a misleading error.
- **Access TLS certificates on Windows.** Certificates for Access TLS termination could fail to persist across restarts when the backend uses Windows Schannel; they are now stored and reloaded correctly.
- **`broch share --no-rewrite` Host header.** Fixed a case where the original Host header wasn't preserved when forwarding to the local service.

### Deploy impact

- **Loopback Share targets need a Share Rule.** If a Share target points at a loopback address (e.g. `localhost`) and relied on being reachable without a dedicated rule, add a Share Rule for it (with no service assigned) — otherwise it will be rejected with a 403 after upgrading.
- **A session established before this upgrade may need a one-time re-login.** Stricter binding of refresh tokens to session identity means a pre-existing session that doesn't carry the expected binding will be asked to sign in again on its next refresh; this resolves itself automatically and requires no admin action.

## 1.32.0

### Security

- **CLI HTTP transport security updates.** The separately installed `broch` CLI `1.32.0` bundles updated HTTP transport dependencies that address vulnerabilities known when this release shipped. Upgrading the server image does not update an existing CLI installation: if you use CLI `1.31.0` or earlier, upgrade it separately.

## 1.31.0

### Changed

- **Safer Azure Marketplace recovery redeploys.** The version field on the Redeploy form now tells you exactly what to enter (your current version, found in the RG Deployments history or Admin System) and only accepts a real `X.Y.Z` version or `latest` — preventing a recovery redeploy from a newer listing's wizard from silently jumping your deployment across an irreversible database-migration boundary.

### Security

- **c-ares vulnerability fixed in the `broch-caddy` deploy image.**

### Fixed

- **More reliable Azure Marketplace Key Vault recovery.** If a soft-deleted vault's name no longer matches what the current template computes (for example after a region change, a renamed vault, or an auth-mode switch), the wizard no longer hard-fails — it simply creates a fresh vault instead. The recovery notice also now correctly appears for backup-vault matches, not just primary.

## 1.30.0

### Added

- **Trusted reverse-proxy CIDR seeding on first boot.** Set `API__TRUSTEDPROXYCIDRS` to your ingress/proxy network and new deployments will trust forwarded headers from it automatically — no more manually configuring Trusted Proxy CIDRs in the admin UI just to get correct client-IP attribution in audit logs, rate limiting, and checkout redirects. An admin-configured value always takes precedence on later boots.

### Changed

- **More resilient Azure Marketplace deployments.** The wizard now checks PostgreSQL region availability before deploying (avoiding partial failures), automatically detects and recovers soft-deleted Key Vaults when you recreate a resource group under the same name, and points you at Azure's native Redeploy button as the one clear way to retry a failed deployment. The default tunnel subdomain is now `broch` (e.g. `broch.yourzone.com`) instead of `tunnels`.

### Security

- **Closed a login denial-of-service.** Behind a reverse proxy that isn't marked as trusted, an unauthenticated attacker could previously exhaust the shared login rate limit and lock out every user; the limiter now tracks real clients separately.
- **Login now fails closed on backend errors.** A transient database fault during sign-in could previously issue a degraded session token that bypassed seat revocation and consumed an extra licensed seat; it's now rejected with a retryable error instead.
- **`broch share --inspect` is hardened against DNS-rebinding attacks** that could otherwise exfiltrate captured request/response data through a malicious webpage.

### Fixed

- **More reliable tunnel reconnects.** Fixed a race that could kill an in-flight Share/Access reconnect mid-handshake, and a CLI crash under bursty multi-port forwarding load.
- **Creating a Share policy with a duplicate or over-length name now returns a clear error** instead of a generic server failure.
- **Azure Marketplace warns about delegated DNS zones.** If your domain's zone is delegated to a non-Azure DNS provider, the wizard now tells you automatic A-record management won't apply and to create the records yourself.

### Deploy impact

- **Sessions issued during a past authentication-backend fault are invalidated.** Login now always stamps an identity issuer on the token; any rare pre-existing session that lacked one (only possible from a past transient database fault during sign-in) will be signed out and asked to re-authenticate. This resolves itself on next login — no action needed.

## 1.29.0

### Added

- **Automatic DNS management for VM appliance deployments.** Self-hosted VM appliances (Azure, AWS) can now automatically create and self-heal the apex and wildcard DNS A records that Share/Access tunnels need, removing the manual post-deploy DNS step. The Azure Marketplace listing now asks for your DNS zone and tunnel subdomain (instead of a single hostname), with an Auto/Manual toggle for record management.

### Changed

- **More complete audit trail.** Purchase and billing-portal actions, and the Share-registry-removal count recorded during seat eviction, now appear in the audit trail — closing gaps for compliance-focused deployments.

### Fixed

- **Telemetry service name on VM deployments.** App Insights previously showed no application name for VM-hosted deployments; logs and traces now report a consistent name, and the admin UI shows a single Service Name field instead of two overlapping ones.

### Deploy impact

- **`CONNECTIONSTRINGS__DEFAULTCONNECTION` is no longer read.** The server now reads `CONNECTIONSTRINGS__BROCHCONNECTION` only. If your deployment sets only the legacy `DefaultConnection` variable, set `BrochConnection` before upgrading or the server will fail to start.
- **Automatic DNS record management may activate on upgrade.** If your deployment already uses automatic (DNS-01) certificate issuance, upgrading the `broch-caddy` image also enables automatic creation and maintenance of your apex and wildcard A records in that DNS zone. BYO-certificate deployments are unaffected.

## 1.28.0

### Added

- **Config-as-code for Share and Access (`broch.yaml` + `broch up`).** Declare every tunnel and access connection you run in a single manifest, then bring them all up — and tear them all down together — with one command and one sign-in, instead of managing each `broch share`/`broch access` process by hand. `broch up --check` validates the plan without connecting.

### Changed

- **Quieter, more useful logs.** Framework noise is downgraded, request logs carry a correlation ID and duration for tracing, and console/stdout logging can emit OpenTelemetry-standard attribute names for your log collector. Internal identifiers that could reveal customer counts were removed from log output.
- **Overhauled marketplace deploy experience.** Azure Marketplace now offers a single VM Appliance plan with six DNS/TLS provider choices, three database modes (including a local, eval-oriented option), and a required, strength-checked master key; an equivalent AWS Marketplace CloudFormation listing was added.

### Security

- **The CLI's trusted-host store now fails closed.** If the store can't be read, connections are refused instead of silently trusting the server's host key.
- **OpenSSL vulnerability fixed in the `broch-caddy` deploy image.**

### Fixed

- **Cold-start and delayed-start reliability.** Tunnels now ride out a scaled-to-zero server's cold start on the very first connect (not just on reconnect), and a local service that comes up after the server has idled is no longer orphaned.
- **Admin UI polish.** Access dialogs support building endpoint → group → policy without leaving the dialog, and several validation mismatches between the app and server were fixed.

### Deploy impact

- **`BrochToken:SigningKey` (if set) must be at least 32 bytes.** A previously-accepted weaker signing key now blocks server startup, matching the `BROCH_MASTER_KEY` floor introduced in 1.26.0.
- **`CentralServer:ApiUrl` has been removed.** The licensing API endpoint is now fixed per release channel; if you had this set, it's now silently ignored — review this config change.

## 1.27.0

### Security

- **CLI vulnerability fixes.** The `broch` CLI patches three HIGH-severity vulnerabilities in its HTTP transport layer: denial of service via WebSocket and a potential man-in-the-middle attack via SOCKS5 TLS. Update your CLI installation to receive these fixes.

## 1.26.0

### Added

- **Free trial.** New deployments are offered a card-upfront free trial in the first-run setup — "Start your free trial" alongside "Buy now". The trial runs until the 1st of the following month (at least 15 days); a live countdown banner appears once the trial is active.
- **Wildcard DNS diagnostics.** The admin status panel, `broch status`, and `broch doctor` now detect and report when the wildcard DNS required for Share or Access tunnels is not resolving correctly, with remediation guidance.
- **`broch share --no-rewrite`.** Opt-in flag to forward requests to your local service without Broch rewriting Host, Referer, Location, or cookies — for apps that do their own host-based routing or expect the public hostname.
- **`broch access` accepts group names.** `broch access <group-name>` now connects to every endpoint in that group at once. Short names shown by `broch services` also work directly as targets.
- **Break-glass for IdP lockout.** Set `BROCH_AUTH_CONFIG_RESET=true` to clear a stuck persisted auth configuration at boot — the recovery path when an expired IdP client secret locks you out of your own deployment. Also: `curl` is now included in the server image so container healthchecks work without a custom base.

### Changed

- **License enforcement is now immediate.** Deactivating a license or clearing the license key now terminates all live Share and Access sessions right away, not on their next reconnect.
- **License auto-recovers after renewal.** A deployment parked on a rejected or expired license now re-probes the licensing server once per day. A renewed or restored license heals automatically without requiring a manual Refresh.
- **Share policy changes take effect immediately.** Editing or deleting a Share policy now invalidates the server's authorization cache instantly; the previous window where a deleted policy could still authorize reconnects is closed.
- **Admins can remove their own seat assignment.** The 403 on deleting or anonymizing your own seat is lifted — admin access is governed by your IdP role claim, not by the seat row.
- **Anonymized seats no longer count against your seat limit.**

### Security

- **CLI requires HTTPS.** The `broch` CLI now rejects `http://` server URLs outright. `BROCH_CA_CERT_PATH` custom CA certificates are also now correctly applied to all TLS and WebSocket connections (previously ignored).
- **Rate limiting on auth and tunnel endpoints.** Login, callback, and session-token endpoints are now rate-limited per client IP (60 requests / 5 minutes). Share tunnel URLs have default-on flood protection (~100 req/s per tunnel).
- **Observability secrets encrypted at rest.** DataDog API key, OTLP headers, AppInsights connection string, and Seq server URL are now wrapped with AES-256-GCM in the database; existing plaintext values self-heal on next write.
- **`BROCH_MASTER_KEY` entropy enforced at startup.** Keys shorter than 32 bytes are rejected with an actionable error message naming the remedy.
- **Access HTTPS backends require valid certificates.** A self-signed or untrusted backend certificate now returns 502 instead of silently accepting the connection.

### Fixed

- **Admin save dialogs no longer reopen after saving.** A loading-state race caused the empty Add dialog to reappear after every successful save or delete in the admin tabs.
- **Server boots correctly with an empty `AUTHENTICATION__PROVIDER`.** Docker Compose templates that pass unset IdP variables as empty strings no longer crash on startup.
- **OIDC login failures on clean deployments.** A custom `AUTHENTICATION__SCOPES` that omitted `openid` — or used Entra's `.default` — prevented login. Required OIDC scopes are now always included regardless of the operator-supplied value.
- **Dead Share tunnels after setup failures.** A transient error during tunnel setup (database blip, invalid claims) previously left the SSH session open, so the CLI showed "connected" while every request 502'd. The session is now closed with a reconnect signal.
- **Connectivity and session reliability.** `broch share` and `broch access` running concurrently no longer force a re-login (token refreshes now coalesce server-side). `broch share` exits non-zero when reconnection is permanently abandoned. SSH keepalive now actually closes wedged connections. Reverse-proxy 502/503s during server restarts are retried indefinitely. Cold-start wake budget raised to 120 seconds for scale-to-zero deployments. `broch share` on macOS no longer incorrectly reports a service as down when it binds IPv4 only.

### Deploy impact

- **CLI requires HTTPS.** Any `BROCH_SERVER_URL` or saved server URL using `http://` must be changed to `https://` before upgrading the CLI. There is no insecure override; the `--insecure` flag and `BROCH_INSECURE` environment variable have been removed.
- **CLI requires Node.js ≥ 22.19.0.** Node.js 22.0–22.18 will crash at runtime with the updated `@broch/cli`. Upgrade Node.js before upgrading the CLI.
- **Access HTTPS backends.** Endpoints that target `https://` backends using self-signed or otherwise invalid certificates will return 502 after this upgrade. Ensure the backend presents a certificate trusted by the system CA store, or configure the endpoint to use `http://` if TLS is terminated elsewhere.
- **`BROCH_MASTER_KEY` entropy floor.** If you manually set `BROCH_MASTER_KEY` to a value shorter than 32 bytes, the server will refuse to start. Keys generated by the deploy template are unaffected.
- **Database migrations.** Two additive, non-breaking migrations run automatically on first boot. You cannot downgrade to a prior image after upgrading.

## 1.24.0

### Changed

- The manual air-gapped license-token import has been removed from License
  settings. Licenses activate in-app after sign-in.

## 1.23.0

### Changed

- License checkout now runs through Broch's branded payment domain,
  `payment.broch.io`.
- Subscription-agreement acceptance now distinguishes onboarding, grace-period,
  and renewal-notice states.

### Security

- Access TLS termination now **fails closed** when no certificate is configured,
  preventing accidental plaintext exposure.

### Fixed

- Resolved a cold-start deadlock affecting deployments that use Access TLS
  termination.

### Deploy impact

- If you restrict outbound traffic, allow `payment.broch.io` so in-app license
  checkout can reach Stripe.
- If you use Access TLS termination, confirm a certificate is configured — the
  server now refuses to start that mode without one.
