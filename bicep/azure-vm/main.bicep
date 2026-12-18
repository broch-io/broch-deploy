// Broch — Azure VM (Bicep). Boots the canonical with-postgres-external + Caddy compose
// stack on an Ubuntu 24.04 VM. The Azure deploy path, for both
// self-hosting (databaseMode=Existing, bring your own PostgreSQL) and the marketplace
// one-click offer (databaseMode=Managed, provisions a PostgreSQL Flexible Server here).
// See README.md.
// Copyright (c) 2026 Broch, LLC. All rights reserved.

@description('Azure region. Defaults to the resource group location.')
param location string = resourceGroup().location

@description('Base name for the VM and its resources.')
param vmName string = 'broch'

// --- SECRETS FIRST. Parameter order here IS the field order in the portal's Custom-deployment /
// Redeploy form (the raw form renders template params top-to-bottom, shows ALL of them, and has no
// conditional show/hide or conditional-required — the only levers are order, no-default requiredness,
// and description text). A retry of a failed deployment happens through Azure's Redeploy button, whose
// form prefills every NON-secret from the failed attempt and blanks these — so the fields a customer
// must actually act on are grouped at the top instead of buried among thirty prefilled ones. Keep any
// new secret param in this block. ---

@description('REQUIRED — on every deploy AND every retry of a failed deployment (no default, so the portal Redeploy form and ARM validation both refuse an empty submission; that fail-fast is deliberate). The at-rest encryption root (BROCH_MASTER_KEY) — customer-owned, Broch never sees it. Redeploying? Enter the key you saved: the one the Azure Marketplace form generated, or the one you generated yourself. Never generate a new one for an existing installation. For a first direct deploy, generate a strong value with `openssl rand -base64 48` and store it in your own secret store; the SAME value must be supplied on every (re)deploy. For an Existing database this MUST be the key that database was encrypted with — a different key cannot decrypt what it protects: Broch keeps that data and starts unconfigured, in sign-in setup with no active license, until it starts with the right key again. Fix the key rather than setting Broch up again: a change an admin makes under the wrong key replaces what it kept. The server also rejects values under 32 bytes at boot.')
@minLength(32)
@secure()
param brochMasterKey string
// @minLength counts spaces; Broch also refuses a key that is only whitespace. Checked at preflight,
// and the vault secret reads the key through it.
var checkedMasterKey = empty(trim(brochMasterKey)) ? fail('brochMasterKey must not be only spaces.') : brochMasterKey

@description('REQUIRED — on every deploy AND every retry of a failed deployment (no default, like brochMasterKey). The one-time setup token you enter on the setupUrl page to set sign-in up in the app (BROCH_SETUP_TOKEN; Broch uses it only while no identity provider is set up). The Azure Marketplace form generates it and shows it once. For a direct deploy, generate it yourself with `openssl rand -hex 32` (at least 32 characters) and save it until sign-in is set up. On a Redeploy retry before sign-in is set up, enter the same token you saved; once sign-in works, a fresh value is fine. The VM reads it at first boot only, so a new value reaches only a VM that has not booted yet or is recreated.')
@minLength(32)
@secure()
param setupToken string
// @minLength counts characters and spaces; Broch requires 32 bytes (setup-token.min-bytes) and treats a
// token of only whitespace as unset, so refuse that at preflight too. The vault secret reads the token
// through this. Characters stand in for bytes (the generated token is hex). The template is stricter
// than Broch on a blank, whitespace-only or short non-ASCII token (scripts/config-contract-targets.json).
var checkedSetupToken = empty(trim(setupToken)) ? fail('setupToken must not be only spaces.') : setupToken

@description('REQUIRED when dnsProvider=Cloudflare — on a FIRST deployment (the form cannot enforce this; leaving it empty then makes the appliance halt at the boot-time secret fetch, fail-closed). Cloudflare API token (Zone:Read + DNS:Edit). On a Redeploy retry it may be left blank: the stored value is reused.')
@secure()
param cloudflareApiToken string = ''

@description('REQUIRED when dnsProvider=AzureDnsServicePrincipal — on a FIRST deployment (fail-closed at the boot-time fetch if omitted). Service-principal client secret. On a Redeploy retry it may be left blank: the stored value is reused.')
@secure()
param azureClientSecret string = ''

@description('REQUIRED when dnsProvider=Route53 — on a FIRST deployment (fail-closed at the boot-time fetch if omitted). AWS access key ID for a principal with Route 53 list+change rights on the zone. On a Redeploy retry it may be left blank: the stored value is reused.')
@secure()
param awsAccessKeyId string = ''

@description('REQUIRED when dnsProvider=Route53 (same behaviour as awsAccessKeyId). AWS secret access key. On a Redeploy retry it may be left blank: the stored value is reused.')
@secure()
param awsSecretAccessKey string = ''

@description('REQUIRED when databaseMode=Managed — on a FIRST deployment. Admin password for the provisioned PostgreSQL (8-128 chars; at least 3 of lower/upper/digit/symbol; no single quote, and no trailing backslash). On a Redeploy retry it may be left blank: the deployment reads the value the failed attempt stored in the Key Vault and applies it to the database server. Supply a value only to set or rotate the password.')
@secure()
param postgresAdminPassword string = ''

@description('REQUIRED when databaseMode=Existing — on a FIRST deployment. Npgsql connection string for your existing PostgreSQL. Use SSL Mode=VerifyFull, which authenticates the server (certificate chain + hostname) as well as encrypting; SSL Mode=Require only encrypts. No single quote anywhere in it: quote a password with double quotes (Password="a;b"). On a Redeploy retry it may be left blank: the stored value is reused. Ignored when databaseMode=Managed/Local.')
@secure()
param databaseConnectionString string = ''

@description('Optional password for the bundled Local PostgreSQL (databaseMode=Local). Leave empty for a zero-config default DERIVED from the resource group + VM name. That default is computable by anyone with Reader on the subscription, so SET an explicit value for any deployment where the VM identity could be compromised (Postgres has no host port, so the practical blast radius is limited to in-container code execution). If you set one (no ; or " in it, no leading or trailing space), STORE IT and re-supply the SAME value on every (re)deploy of the VM (Postgres keeps the password from when its data dir was first initialised). Ignored for Existing/Managed.')
@secure()
param localDbAdminPassword string = ''

@description('Registry token/password. Empty (default) = the image is public, no login. Set this (only this) to pull a private pre-release/beta image — the server/username already default to GHCR. Re-enter on a Redeploy retry if set.')
@secure()
param registryPassword string = ''

@description('Exact names of soft-deleted Key Vaults present in the subscription — supplied so this deployment can RECOVER any whose name collides with a vault it is about to create. Only relevant when redeploying into a RECREATED resource group (same name + region as a deleted Broch deployment): deleting a group soft-deletes its Key Vaults for 7 days, and the recreated group re-derives the SAME vault names, so a plain create fails with "A vault with the same name already exists in deleted state". This template recovers a vault ONLY when its exact computed name appears in this list — a supplied name that does not match any vault this deployment creates is ignored (no-op), and a name created by an OLDER template version (different salt/scheme) simply is not matched, so the fresh differently-named vault is created clean instead of the deploy hard-failing. The marketplace wizard fills this automatically from a live probe of the subscription\'s soft-deleted vaults matching this group + region; raw-form deployers read the exact name(s) from the "already exists in deleted state" error and list them here. Leave empty (the default) for every first-time deploy and for a group that never hosted Broch. Recovery is same-region only — cross-region recreation derives fresh names and needs no entry here.')
param softDeletedVaultNames array = []

@description('VM size. Default is x86 burstable (widely available). For ARM64 (cheaper, where capacity exists) pick an Ampere size (e.g. Standard_D2ps_v6) AND set imageSku to the arm64 SKU — the broch image is multi-arch.')
param vmSize string = 'Standard_B2s'

@description('Ubuntu image SKU — must match the VM architecture: "server" for x86 sizes, "server-arm64" for ARM (Ampere) sizes.')
param imageSku string = 'server'

@description('Admin username for the VM.')
param adminUsername string = 'broch'

@description('Optional, advanced. BYO SSH public key for break-glass access. Leave empty (default) and the VM is provisioned with a generated password instead — Broch is managed via `az vm run-command` / Azure Serial Console and needs no SSH. Setting a key switches the VM to key-only auth.')
param adminSshPublicKey string = ''

@description('Optional. AAD object ID of a user/group to grant read access to the generated break-glass VM password (Key Vault Secrets User on the break-glass vault, which holds ONLY that secret) so you can retrieve it without a manual role grant. Only applies when no SSH key is supplied (otherwise there is no break-glass password). It deliberately does NOT grant the app secrets (master key, setup token, DB credential, DNS tokens) — those are read only by the VM managed identity; grant yourself vault-level access manually if you need to inspect them. Empty (default) grants nothing.')
param adminObjectId string = ''

@description('Principal type of adminObjectId — set Group if it is an AAD group, or ServicePrincipal for a CI/CD managed identity / service principal. Lets ARM skip a type lookup that can race AAD replication and fail the role assignment.')
@allowed([
  'User'
  'Group'
  'ServicePrincipal'
])
param adminObjectType string = 'User'

@description('DNS zone you own, e.g. example.com — the parent domain Broch builds tunnel URLs under. This is the ZONE ONLY, not the full tunnel host: put the tunnel label in shareSubdomain below (dnsZone=example.com + shareSubdomain=broch), NOT dnsZone=broch.example.com. You must control this zone at a supported DNS provider (see README). Combined with shareSubdomain, it fixes the public hostname: Broch serves <shareSubdomain>.<dnsZone> and *.<shareSubdomain>.<dnsZone>.')
@minLength(1)
param dnsZone string

// Broch refuses a hostname of only spaces at startup, and a registrable one such as broch.com (the
// Share hostname must be a subdomain): refuse a blank or one-label zone at preflight instead.
var checkedDnsZone = empty(trim(dnsZone))
  ? fail('dnsZone must not be only spaces.')
  : length(filter(split(trim(dnsZone), '.'), l => !empty(l))) < 2
  ? fail('dnsZone must be a domain of at least two labels, such as example.com.')
  : dnsZone

@description('Must not be blank. Subdomain of dnsZone that hosts the public tunnel URLs. Default "broch" → Broch serves broch.<dnsZone> and *.broch.<dnsZone>. Broch does not run at the zone apex. Usually a single label; a dotted value (e.g. "a.b") is accepted for a deeper subdomain.')
@minLength(1)
param shareSubdomain string = 'broch'

// Broch refuses a Share hostname that is a registrable domain (the zone apex), so a blank one is refused here.
var checkedShareSubdomain = empty(trim(shareSubdomain)) ? fail('shareSubdomain is required and must not be only spaces: Broch does not run at the zone apex.') : shareSubdomain

@description('Optional, Developer Access. Subdomain of dnsZone that Developer Access names endpoints under: "access" gives db.access.<dnsZone> and so on. Empty (default) leaves Access off. It must differ from shareSubdomain and sit neither under nor above it. Create the record *.<accessSubdomain>.<dnsZone> A 127.200.0.1 yourself: it resolves to each developer\'s own machine, never to this VM. Caddy issues the *.<accessSubdomain>.<dnsZone> certificate with the dnsProvider credential, so that credential must reach a zone that holds the Access names (see dnsZoneName). Broch reads the domain only from the deployment, never from the app; the README says how to change it on a running VM.')
param accessSubdomain string = ''

@description('Advanced. The DNS zone that actually OWNS the records, when it differs from dnsZone — i.e. the tunnel host lives on a DELEGATED subdomain that is its own DNS zone (e.g. dnsZone=example.com for the URLs, but the delegated zone is share.example.com). Leave EMPTY (default) for the common case where dnsZone IS the DNS zone. When set, auto-DNS writes the A records into THIS zone and derives the record labels as the host relative to it — the same zone the ACME/cert path already resolves, so a valid cert can no longer coexist with an A-record write that 404s. The Azure Marketplace wizard fills this from the DNS zone you pick; direct-Bicep users set it only for a delegated zone.')
param dnsZoneName string = ''

// --- TLS. Caddy issues and renews every certificate (the Share host + wildcard, and the Access
// wildcard when accessSubdomain is set) by ACME DNS-01 with the one dnsProvider credential. A
// customer who needs their own certificate runs Docker Compose with-postgres-byo-cert instead. ---
@allowed([
  'Cloudflare'
  'AzureDns'
  'AzureDnsServicePrincipal'
  'Route53'
])
@description('DNS-01 provider Caddy issues the certificates with. AzureDns uses the VM\'s managed identity and the template auto-grants it DNS Zone Contributor (needs Owner/UAA on the zone RG). Every other provider authenticates with a credential you supply — no role assignment, so Contributor is enough to deploy.')
param dnsProvider string = 'Cloudflare'

// --- Automatic DNS records. Auto = the appliance creates + maintains the apex + wildcard
// A records itself; Manual = you own the records (required if anything fronts this VM). ---
@allowed([
  'Auto'
  'Manual'
])
@description('Auto (default): the appliance auto-creates and maintains the apex + wildcard A records pointing at this VM\'s public IP (deploy, then set sign-in up), reusing the dnsProvider credential. Manual: you create the A records yourself — required when a load balancer, reverse proxy, or NAT gateway sits IN FRONT of this VM (its public IP is then not what clients should resolve to), or when you manage DNS out-of-band.')
param dnsAutoRecords string = 'Auto'

// --- Subzone delegation. Create: this deployment creates a public Azure DNS zone for the Broch host
// (<shareSubdomain>.<dnsZone>) in its own resource group, grants the VM's managed identity DNS Zone
// Contributor on that zone only, and outputs the zone's name servers for the customer to add as NS
// records at their parent zone. No token or access to the parent zone is needed. Existing (default)
// is the behaviour before this option. ---
@allowed([
  'Existing'
  'Create'
])
@description('Existing (default): use a DNS zone you already have. Create: this deployment creates a public Azure DNS zone for the Broch subdomain only (<shareSubdomain>.<dnsZone>, for example broch.example.com) in this resource group, grants the VM\'s managed identity DNS Zone Contributor on that zone alone, and outputs its name servers (subzoneNameServers); add them as NS records for that subdomain at your domain\'s DNS provider. Broch then needs no token or access to your domain\'s zone. Needs dnsProvider=AzureDns, dnsZoneResourceGroup set to this resource group, dnsZoneName empty, and Developer Access off. Choose it on the first deployment: switching it changes the VM\'s boot configuration, so a redeploy over a running VM is refused; delete the VM first (README). Deleting this resource group deletes the zone; remove the NS records first.')
param dnsSubzone string = 'Existing'

@description('REQUIRED — contact email for the Let\'s Encrypt account Caddy registers. No default on purpose: Caddy refuses to start with an empty email (no TLS, no auto-DNS records), and the shared compose file refuses to start while it is blank. So a blank value must fail the deploy here, not produce an unreachable VM.')
@minLength(3)
param acmeEmail string

@description('Resource group of the Azure DNS zone — required for dnsProvider=AzureDns or AzureDnsServicePrincipal (zone in this deployment\'s subscription). With dnsSubzone=Create, set it to this deployment\'s resource group: the zone is created there.')
param dnsZoneResourceGroup string = ''

@description('Azure AD tenant ID of the service principal — dnsProvider=AzureDnsServicePrincipal.')
param azureTenantId string = ''

@description('Service-principal (app registration) client ID, pre-granted DNS Zone Contributor on the zone — dnsProvider=AzureDnsServicePrincipal.')
param azureClientId string = ''

@description('Broch server image tag the VM is created with. Defaults to a concrete pinned version (NOT latest) so a recreated VM never silently rolls the database across an EF-migration boundary; new releases of this template bump this default. It takes effect only when the VM is created or recreated: it is part of the VM\'s boot configuration (customData), which Azure will not change on an existing VM, so a redeploy over a live VM that changes it is rejected (PropertyChangeNotAllowed). Upgrade a running VM in place instead (README, "Pulling a new Broch image"). Recreating an existing installation? Enter the version it currently runs, because a newer version migrates the database irreversibly. The Redeploy button on the prior deployment pre-fills the version that deployment used; if you have upgraded in place since, enter the version you upgraded to. 2.1.0 or later is required: sign-in is set up in the app.')
param brochVersion string = '2.1.3'

@description('Broch server image repository (no tag). Default is the public image. Override for a private mirror or a pre-release/beta image you have been granted access to — set the registry* params below for the pull credential.')
param brochImage string = 'ghcr.io/broch-io/broch'

@description('Container registry host — defaults to ghcr.io (where Broch images live). Only used when registryPassword is set.')
param registryServer string = 'ghcr.io'

@description('Registry login username — defaults to a value GHCR accepts with a valid token. Only used when registryPassword is set.')
param registryUsername string = 'broch'

@description('CIDR allowed to reach SSH (port 22). Empty (default) creates NO inbound SSH rule — the box is managed via `az vm run-command` / Azure Serial Console, the secure default. Set a CIDR (e.g. your admin network) to allow SSH break-glass.')
param sshAllowedCidr string = ''

@description('Internal — do not set. Entropy for the generated break-glass VM password (used only when no SSH key is supplied).')
@secure()
param vmPasswordSeed string = newGuid()

// --- Database. Existing = connect to your own PostgreSQL; Managed = provision an Azure
// Database for PostgreSQL Flexible Server in this deployment (the marketplace one-click). ---
@allowed([
  'Existing'
  'Managed'
  'Local'
])
@description('Existing: connect to the PostgreSQL you supply in databaseConnectionString. Managed: provision an Azure PostgreSQL Flexible Server in this deployment. Local: run PostgreSQL on this VM (the bundled with-postgres compose) on a small dedicated data disk — zero DB prerequisites, but YOU manage backups (no automated backups/PITR; see README).')
param databaseMode string = 'Existing'

@description('Size (GiB) of the dedicated data disk attached in every database mode. It persists Docker volume state across VM reboots and recreation: the TLS certificate store always (so a recreate re-uses the issued certificate instead of burning Let\'s Encrypt\'s issuance rate limit), and the Local PostgreSQL data when databaseMode=Local. Broch\'s database is tiny; the default suits typical use — size up only if you retain large audit/request-log history. Pick the size at first deploy: INCREASING it on a later redeploy resizes the Azure disk but does NOT auto-grow the ext4 filesystem — run `sudo resize2fs /dev/disk/azure/scsi1/lun0` on the VM afterward (and note some disk tiers require a VM deallocate to resize). Shrinking is not supported.')
@minValue(4)
@maxValue(1024)
param dataDiskSizeGb int = 4

@allowed([
  'Standard_B1ms'
  'Standard_B2s'
  'Standard_D2ds_v5'
  'Standard_D4ds_v5'
])
@description('Compute size for the provisioned PostgreSQL (Managed mode).')
param postgresSkuName string = 'Standard_B1ms'

// Every parameter whose value lands in /opt/broch/.env: the settings cloud-init writes, and the
// secrets the boot-fetch appends from Key Vault. Both write them single-quoted, which docker compose
// takes literally (unquoted, it would trim them, cut them at " #" and expand any $VAR in them). A
// single quote, a line break or a trailing backslash can't be written that way, so they are refused
// here, at preflight, naming the parameters. cloudInit reads through this, which keeps it wired in.
// registryPassword is here too: cloud-init single-quotes it into the `docker login` shell line.
var envFileParameters = {
  dnsZone: dnsZone
  shareSubdomain: shareSubdomain
  accessSubdomain: accessSubdomain
  acmeEmail: acmeEmail
  dnsZoneResourceGroup: dnsZoneResourceGroup
  azureTenantId: azureTenantId
  azureClientId: azureClientId
  brochMasterKey: brochMasterKey
  setupToken: setupToken
  cloudflareApiToken: cloudflareApiToken
  azureClientSecret: azureClientSecret
  awsAccessKeyId: awsAccessKeyId
  awsSecretAccessKey: awsSecretAccessKey
  postgresAdminPassword: postgresAdminPassword
  databaseConnectionString: databaseConnectionString
  localDbAdminPassword: localDbAdminPassword
  registryPassword: registryPassword
}
var envFileUnsafe = map(filter(items(envFileParameters), p => contains(p.value, '\'') || contains(p.value, '\n') || contains(p.value, '\r') || endsWith(p.value, '\\')), p => p.key)
var checkedEnvFileParameters = empty(envFileUnsafe)
  ? true
  : fail('These parameters can\'t contain a single quote or a line break, or end with a backslash (the VM\'s /opt/broch/.env and cloud-init single-quote them): ${join(envFileUnsafe, ', ')}')
// The bundled compose splices the Local password unquoted into its connection string
// (...;Password=<value>): a ; ends the value, a " can start a quoted one, and the parser trims
// leading/trailing spaces that Postgres itself keeps.
var checkedLocalDbAdminPassword = databaseMode == 'Local' && (contains(localDbAdminPassword, ';') || contains(localDbAdminPassword, '"') || trim(localDbAdminPassword) != localDbAdminPassword)
  ? fail('localDbAdminPassword can\'t contain a ; or a ", or start or end with whitespace (the bundled PostgreSQL\'s connection string carries it unquoted).')
  : true

// Managed mode provisions a PRIVATE Flex Server below; its connection string is built from
// the server's deterministic FQDN (no resource reference, so it stays valid when Managed is
// off).
// The name carries the SAME deterministic salt as the Key Vaults (kvId, below): flexible-server
// names are GLOBAL — the server owns <name>.postgres.database.azure.com even in private-access
// mode (the private DNS zone only changes how it resolves inside the VNet, not the reservation).
// A bare '<vmName>-pg' means the first Managed-mode deployment anywhere claims the name and every
// later one dies late with ServerNameAlreadyExists; the salt keeps redeploys of the SAME
// RG+region converging on the same server while making every other deployment distinct.
var pgServerName = '${vmName}-pg-${kvId}'
var pgAdminUser = 'brochadmin'
var pgDatabaseName = 'brochdb'
// The private DNS zone is required for VNet injection but must NOT be used to build the
// connection Host: Azure registers the zone's A record under an instance-specific label, not
// under <serverName>, so '<serverName>.<zone>' does not resolve. The name that resolves inside
// the VNet is the server's real FQDN, <serverName>.postgres.database.azure.com — Azure DNS
// aliases it to the zone record.
var pgDnsZone = '${vmName}-db.private.postgres.database.azure.com'
var pgHost = '${pgServerName}.postgres.database.azure.com'
// The Managed-mode connection string is NOT composed here: pg.bicep writes db-connection-string from
// the SAME getSecret-resolved password that configures the server (one source — the pair cannot be
// written from different values; see the module header). The parent writes it only for Existing mode.

// Local mode: PostgreSQL runs ON the VM (the bundled with-postgres compose). cloud-init injects
// this password; the compose builds its own connection string from it. The path passed to
// loadTextContent must be a compile-time literal, so we load BOTH composes and pick at deploy.
// The password is DERIVED (not random) so it is STABLE across a from-scratch reprovision — same
// subscription + RG + vmName => same password (uniqueString hashes resourceGroup().id, which includes
// the subscription GUID, so MOVING the RG to another subscription changes it — pin localDbAdminPassword
// before such a migration). That stability is essential: PostgreSQL ignores POSTGRES_PASSWORD after the
// data dir is initialised, so a recreated VM must present the SAME password to the surviving disk's
// database (a fresh newGuid() would lock broch out of its own surviving data). The bundled
// PostgreSQL is not network-exposed (no host port, docker-internal only), so the derived default is
// safe; an operator who wants a credential NOT derivable from ARM metadata (or one stable across a
// subscription move) can supply localDbAdminPassword (re-supply the same value on recreate).
var localDbPassword = empty(localDbAdminPassword) ? '${uniqueString(resourceGroup().id, vmName, 'broch-local-db')}X9' : localDbAdminPassword
var composeExternal = loadTextContent('../../docker-compose/with-postgres-external/docker-compose.yml')
var composeLocal = loadTextContent('../../docker-compose/with-postgres/docker-compose.yml')
var selectedCompose = databaseMode == 'Local' ? composeLocal : composeExternal

// The master key is always customer-supplied (required + @minLength) — never generated — so a
// (re)deploy can't mint a different key that fails to decrypt an existing database, and a retry
// re-supplies it (same value, per the stored-key contract).
// No SSH key supplied => provision a generated break-glass password (Serial Console).
// Azure complexity needs >=3 of upper/lower/digit/special. The GUID seed always supplies
// lowercase/digit plus hyphens (which Azure counts as special); appending an uppercase letter
// and a digit guarantees the third class — without a password-shaped literal that trips
// secret scanners (the entropy is the GUID, not the suffix).
var usePassword = empty(adminSshPublicKey)
var generatedVmPassword = '${vmPasswordSeed}X9'
// The Key Vault is now ALWAYS created: it holds the high-value deploy-time secrets (master key, DB
// credential, setup token, DNS-01 tokens) that the VM's user-assigned managed identity reads at boot,
// instead of those values living in customData (base64, ARM-Reader-readable). The generated break-glass
// password (no-SSH-key mode) lives in a SECOND vault the VM identity can't read (see bgKeyVault). (The
// registry token is NOT yet migrated -- it remains in customData; see the README follow-up note.) So every deploy creates a Key Vault -- two in no-SSH-key mode -- each with
// the 7-day soft-delete-on-teardown behaviour (see README).

// --- TLS config selection ---
// Build the tls.caddy fragment the Caddyfile imports, per DNS provider. All provider modules are
// compiled into the broch-caddy image (see Caddy.Dockerfile), so this is just config. Caddyfiles come
// from broch-deploy (single source).
// Azure managed identity = omit tenant/client/secret; service principal = include them.
// The per-provider tls fragments (with DNS-01 propagation tuning baked in) come from the CANONICAL
// single source docker-compose/caddy-tls/<provider>.caddy -- one definition, consumed by every deploy
// target; scripts/check-caddy-dns-sync.py fails CI if any target drifts from it. loadTextContent needs
// a compile-time-literal path, so load all variants and ternary-select (like selectedCompose below).
// Azure VM uses the explicit-keys route53 fragment (no instance role here, unlike the AWS appliance).
var tlsCloudflare = loadTextContent('../../docker-compose/caddy-tls/cloudflare.caddy')
var tlsAzureMi = loadTextContent('../../docker-compose/caddy-tls/azure-mi.caddy')
var tlsAzureSpn = loadTextContent('../../docker-compose/caddy-tls/azure-spn.caddy')
var tlsRoute53 = loadTextContent('../../docker-compose/caddy-tls/route53.caddy')
var autoTlsCaddy = dnsProvider == 'Cloudflare' ? tlsCloudflare : (dnsProvider == 'AzureDns' ? tlsAzureMi : (dnsProvider == 'AzureDnsServicePrincipal' ? tlsAzureSpn : tlsRoute53))
// The ONE public hostname, composed from the zone + share subdomain — a single structural
// definition, so there is no separate full-hostname param that could disagree with the zone. Always a
// subdomain: Broch refuses a Share hostname at the zone apex. Fanned out to both Caddy and broch in the
// compose (via BROCH_WILDCARD_HOSTNAME); the auto-DNS runcmd derives the record labels from the
// zone + subdomain directly.
var shareHost = '${checkedShareSubdomain}.${checkedDnsZone}'
// The template applies Broch's Access-domain cap (253 less a 63-character name and its dot) to this
// host too, so every share name under it is a DNS name (and a created subzone's name fits).
var wildcardHostname = length(shareHost) >= 190
  ? fail('The Broch host (<shareSubdomain>.<dnsZone>) is longer than 189 characters, so some share names under it would not be valid DNS names.')
  : shareHost
// Developer Access domain, composed in dnsZone. Caddy issues its wildcard with the dnsProvider
// credential, so a credential restricted to a delegated Share-only zone cannot issue it (refused below).
// Broch refuses to start when it equals the Share host,
// and an Access domain under or above the Share host shares names with it, so all of those fail here,
// at preflight (they depend only on parameters). Cloud-init reads the domain through this variable.
var accessSub = toLower(accessSubdomain)
var shareSub = toLower(trim(shareSubdomain))
var accessHost = '${accessSub}.${toLower(trim(dnsZone))}'
var accessAuthorityZone = toLower(trim(dnsZoneName))
// Bicep has no regex: strip every allowed character and expect nothing left, then check each label.
// Over the whole Access domain, so a dnsZone Broch would refuse in it (my_corp.com, .example.com, a
// 64-character label) fails here too, not at Broch's start after a deployment that reported success.
var dnsNameChars = split('a,b,c,d,e,f,g,h,i,j,k,l,m,n,o,p,q,r,s,t,u,v,w,x,y,z,0,1,2,3,4,5,6,7,8,9,-,.', ',')
var accessHostBadChars = reduce(dnsNameChars, accessHost, (cur, c) => replace(string(cur), c, ''))
var accessHostBadLabels = filter(split(accessHost, '.'), l => empty(l) || startsWith(l, '-') || endsWith(l, '-') || length(l) >= 64)
// Broch refuses an Access domain ending in an all-digit label, which no DNS zone has.
var accessHostNumericEnd = empty(string(reduce(split('0,1,2,3,4,5,6,7,8,9', ','), last(split(accessHost, '.')), (cur, c) => replace(string(cur), c, ''))))
var checkedAccessDomain = empty(accessSub)
  ? ''
  : endsWith(trim(dnsZone), '.')
  ? fail('dnsZone must not end in a dot when accessSubdomain is set: enter example.com, not example.com. (the Access domain is <accessSubdomain>.<dnsZone>).')
  : length(accessHost) >= 190
  ? fail('<accessSubdomain>.<dnsZone> is longer than 189 characters, so some Access names under it would not be valid DNS names.')
  : !empty(string(accessHostBadChars)) || !empty(accessHostBadLabels) || accessHostNumericEnd
  ? fail('accessSubdomain and dnsZone must make a DNS name (<accessSubdomain>.<dnsZone>): labels of letters, digits and hyphens, separated by dots, none empty, none starting or ending with a hyphen, each at most 63 characters; the Access domain\'s last label must not be all digits.')
  : accessSub == shareSub || endsWith(accessSub, '.${shareSub}') || endsWith(shareSub, '.${accessSub}')
  ? fail('accessSubdomain must differ from shareSubdomain and sit neither under nor above it (Share and Access would claim the same names).')
  : !empty(accessAuthorityZone) && accessHost != accessAuthorityZone && !endsWith(accessHost, '.${accessAuthorityZone}')
  ? fail('dnsZoneName does not contain the Access domain, so the DNS credential cannot issue the Access certificate. Use a DNS zone that holds both the Share and the Access names, leave accessSubdomain empty, or run Docker Compose with-postgres-byo-cert with your own certificates.')
  // The value the checks above measured, trimmed and in lower case (as Broch stores it), so no
  // stray whitespace or unchecked spelling reaches BROCH_ACCESS_DOMAIN.
  : accessHost
// Mirror selectedCompose's mode branch so a Local-mode VM loads the Caddyfile from the same template
// dir as its compose. The two Caddyfiles are byte-identical today, so this is drift-insurance, not a
// behaviour change.
var caddyfileContent = databaseMode == 'Local' ? loadTextContent('../../docker-compose/with-postgres/Caddyfile') : loadTextContent('../../docker-compose/with-postgres-external/Caddyfile')

// Both Azure DNS modes need the subscription id. Only the managed-identity mode gets a VM
// identity + the auto role grant; the service-principal mode (and every non-Azure provider)
// authenticates with the supplied credential, so no identity and no role assignment.
var usesAzureDns = dnsProvider == 'AzureDns' || dnsProvider == 'AzureDnsServicePrincipal'
var azureDnsManagedIdentity = dnsProvider == 'AzureDns'
// Caddy's Azure DNS provider reads the zone's resource group from AZURE_DNS_RESOURCE_GROUP in both
// modes, for the certificate and the A records alike; blank, it can't issue the certificate. This
// depends only on parameters, so the fail() stops the deployment at preflight. Cloud-init reads the
// resource group through this variable, which keeps the check wired in.
var checkedDnsZoneResourceGroup = usesAzureDns && empty(trim(dnsZoneResourceGroup))
  ? fail('dnsZoneResourceGroup is required when dnsProvider is AzureDns or AzureDnsServicePrincipal: set it to the resource group of your Azure DNS zone.')
  : dnsZoneResourceGroup
var azureSubscriptionId = usesAzureDns ? subscription().subscriptionId : ''

// Subzone delegation (dnsSubzone=Create). The zone is the Broch host itself, so Caddy's certificate
// and the A records (@ and * in it) both land there, with the system-assigned identity's zone-scoped
// grant below. The Access domain, <accessSubdomain>.<dnsZone>, is outside it, so Access is refused.
// Every check depends only on parameters, so each fail() stops the deployment at preflight; the
// zone's name reads this variable, which keeps them wired in. Off, the name is a placeholder that no
// resource is created with.
var createsSubzone = dnsSubzone == 'Create'
var subzoneName = toLower(wildcardHostname)
var subzoneBadChars = reduce(dnsNameChars, subzoneName, (cur, c) => replace(string(cur), c, ''))
var subzoneBadLabels = filter(split(subzoneName, '.'), l => empty(l) || startsWith(l, '-') || endsWith(l, '-') || length(l) >= 64)
var checkedSubzoneName = !createsSubzone
  ? 'subzone-off.invalid'
  : dnsProvider != 'AzureDns'
  ? fail('dnsSubzone=Create needs dnsProvider=AzureDns: the deployment creates an Azure DNS zone, and the VM\'s managed identity issues the certificate in it.')
  : !empty(trim(dnsZoneName))
  ? fail('Leave dnsZoneName empty with dnsSubzone=Create: the appliance writes its records into the zone the deployment creates.')
  // Not trimmed: Caddy receives dnsZoneResourceGroup as given, so a padded name must be refused here.
  : toLower(dnsZoneResourceGroup) != toLower(resourceGroup().name)
  ? fail('With dnsSubzone=Create, set dnsZoneResourceGroup to this deployment\'s resource group: the deployment creates the zone there.')
  : !empty(accessSub)
  ? fail('Leave accessSubdomain empty with dnsSubzone=Create: the Access domain is outside the created zone, so its certificate cannot be issued there. Use dnsSubzone=Existing with a DNS zone that holds both the Share and the Access names.')
  // Its length is already held to 189 by wildcardHostname.
  : !empty(string(subzoneBadChars)) || !empty(subzoneBadLabels)
  ? fail('With dnsSubzone=Create, <shareSubdomain>.<dnsZone> must be a DNS name: labels of letters, digits and hyphens, separated by dots, none empty, none starting or ending with a hyphen, each at most 63 characters (no trailing dot on dnsZone).')
  : subzoneName
// The zone the A records go into: with dnsSubzone=Create, the Broch host itself, so the cloud-init
// render writes @ and * at the zone apex. (Caddy's resource group stays checkedDnsZoneResourceGroup,
// which the check above holds to this resource group.)
var dnsRecordsZoneName = createsSubzone ? wildcardHostname : dnsZoneName

// cloud-init.yaml carries __TOKEN__ placeholders; substitute them before base64.
// Token→value table folded over the file with reduce(). The base64 blobs are pure
// base64 (no underscores), so they never collide with a __TOKEN__ placeholder.
var cloudInitTokens = [
  // Canonical compose stack, embedded VERBATIM (base64) from the shared docker-compose template
  // — single source of truth, so the VM runs the same bytes as a docker-direct customer and the
  // two cannot drift. with-postgres-external normally; with-postgres (bundled DB) for Local mode.
  ['__COMPOSE_B64__', base64(selectedCompose)]
  ['__CADDYFILE_B64__', base64(caddyfileContent)]
  ['__TLS_CADDY_B64__', base64(autoTlsCaddy)]
  // .env values — the template's .env.example surface (friendly names; the compose
  // fans BROCH_WILDCARD_HOSTNAME out to both Caddy and broch's API__WILDCARDHOSTNAME).
  ['__BROCH_VERSION__', brochVersion]
  ['__BROCH_IMAGE__', brochImage]
  ['__REGISTRY_SERVER__', registryServer]
  ['__REGISTRY_USERNAME__', registryUsername]
  ['__REGISTRY_PASSWORD__', registryPassword]
  ['__WILDCARD_HOSTNAME__', wildcardHostname]
  // Developer Access: the domain (empty = off) lands in .env, where the compose fans it out to Caddy
  // (which issues its wildcard with the dnsProvider credential) and broch; the access-cert service
  // copies that certificate to the volume Broch reads.
  ['__ACCESS_DOMAIN__', checkedAccessDomain]
  // Seed for broch's own public-IP setting (Api:PublicIp): the Static public IP this template
  // allocated, known here at deploy time. broch serves it to caddy-dynamicdns (which writes the
  // apex+wildcard A records) -- so auto-DNS points at the IP we KNOW rather than one caddy has
  // to discover -- and to no one else. Always populated (unconditional); inert in
  // Manual, where the dynamic-dns.caddy stub has no dynamic_dns block so nothing fetches it.
  // Non-secret (it's published in DNS anyway), so plain in .env is fine.
  ['__PUBLIC_IP__', publicIp.properties.ipAddress]
  ['__CADDY_ACME_EMAIL__', acmeEmail]
  // Automatic A-record management: cloud-init renders /opt/broch/dynamic-dns.caddy from these.
  ['__DNS_AUTO_RECORDS__', dnsAutoRecords]
  ['__DNS_PROVIDER__', dnsProvider]
  // dnsZone + shareSubdomain are free-text (bicep can't AllowedPattern-validate a string param like
  // CFn does), and the auto-DNS runcmd EXECUTES them, so pass them base64-encoded and decode at
  // runtime — base64 is [A-Za-z0-9+/=] only, so a `$(...)`/backtick/quote in the value can't break
  // out of the shell. (The raw __WILDCARD_HOSTNAME__ above stays — it's the composed host, and it
  // only lands in the non-executed .env content, where it's inert.)
  ['__DNS_ZONE_B64__', base64(dnsZone)]
  ['__SHARE_SUBDOMAIN_B64__', base64(shareSubdomain)]
  // The zone auto-DNS actually writes into — dnsZone unless a delegated subzone was supplied. Empty
  // in the common case; the render falls back to dnsZone then, so existing deploys are unchanged.
  // With dnsSubzone=Create it is the created zone, which is the Broch host itself.
  ['__DNS_ZONE_NAME_B64__', base64(dnsRecordsZoneName)]
  // The __AZURE_*__ token names are intentionally NOT renamed — they are internal
  // substitution placeholders. The .env var NAMES they populate were renamed to
  // AZURE_DNS_* in cloud-init.yaml; "correcting" this apparent mismatch breaks substitution.
  ['__AZURE_SUBSCRIPTION_ID__', azureSubscriptionId]
  ['__AZURE_DNS_RESOURCE_GROUP__', checkedDnsZoneResourceGroup]
  ['__AZURE_TENANT_ID__', azureTenantId]
  ['__AZURE_CLIENT_ID__', azureClientId]
  // Drives the cloud-init DB-connection-string gate: Local skips the connstring requirement (the
  // bundled Postgres needs none). The data-disk mount is UNCONDITIONAL in cloud-init (the disk is
  // attached in every mode) and no longer reads this token.
  ['__LOCAL_DB__', databaseMode == 'Local' ? 'true' : 'false']
  // Key Vault boot-fetch (replaces the secret values that used to be substituted into .env here, so
  // they never enter customData). cloud-init reads each named secret with the VM's user-assigned
  // identity and appends it to .env. __KV_SECRETS__ lists ENVKEY=secret-name pairs for the secrets the
  // selections need (assembled in kvSecretMap below), ';'-joined.
  ['__KV_NAME__', kvName]
  // Vault DNS suffix from environment() (leading dot included, e.g. sovereign clouds differ) —
  // substituted so the compiled template carries no literal vault host (arm-ttk: DeploymentTemplate
  // Must Not Contain Hardcoded Uri; Partner Center certification enforces it).
  ['__KV_DNS_SUFFIX__', environment().suffixes.keyvaultDns]
  ['__UAI_CLIENT_ID__', vmIdentity.properties.clientId]
  ['__KV_SECRETS__', kvSecretMap]
]
// Keep comments in the maintained source, but omit comment-only lines from customData so the
// embedded compose stack keeps clear of Azure's 64-KiB limit. Preserve cloud-init's
// format marker and every script shebang; embedded canonical Compose bytes are unchanged.
var cloudInitSkeleton = join(filter(split(loadTextContent('cloud-init.yaml'), '\n'), line => !startsWith(trim(line), '#') || startsWith(trim(line), '#!') || trim(line) == '#cloud-config'), '\n')
var cloudInit = checkedEnvFileParameters && checkedLocalDbAdminPassword ? reduce(
  cloudInitTokens,
  cloudInitSkeleton,
  (cur, t) => replace(string(cur), t[0], t[1])) : ''
// Base64 counts UTF-8 bytes, unlike ARM string length. 65,535 decoded bytes encode to 87,380
// characters; the next byte crosses this limit even when an input contains non-ASCII text.
var checkedCloudInit = length(base64(cloudInit)) >= 87381
  ? fail('VM customData exceeds 65535 UTF-8 bytes. Shorten the longest parameter values (the e-mail and host-name values land in it).')
  : cloudInit

// SSH is opt-in: only when sshAllowedCidr is set. Empty (default) = no inbound 22 at all
// (manage via `az vm run-command` / Serial Console). Default-closed beats the old `*`.
var sshRules = empty(sshAllowedCidr) ? [] : [
  {
    name: 'SSH'
    properties: {
      priority: 1000
      direction: 'Inbound'
      access: 'Allow'
      protocol: 'Tcp'
      sourceAddressPrefix: sshAllowedCidr
      sourcePortRange: '*'
      destinationAddressPrefix: '*'
      destinationPortRange: '22'
    }
  }
]

resource nsg 'Microsoft.Network/networkSecurityGroups@2025-05-01' = {
  name: '${vmName}-nsg'
  location: location
  properties: {
    securityRules: concat(sshRules, [
      {
        name: 'HTTP'
        properties: {
          priority: 1010
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourceAddressPrefix: 'Internet'
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '80'
        }
      }
      {
        name: 'HTTPS'
        properties: {
          priority: 1020
          direction: 'Inbound'
          access: 'Allow'
          protocol: '*'
          sourceAddressPrefix: 'Internet'
          sourcePortRange: '*'
          destinationAddressPrefix: '*'
          destinationPortRange: '443'
        }
      }
    ])
  }
}

resource vnet 'Microsoft.Network/virtualNetworks@2025-05-01' = {
  name: '${vmName}-vnet'
  location: location
  properties: {
    addressSpace: { addressPrefixes: ['10.0.0.0/16'] }
    subnets: [
      {
        name: 'default'
        properties: {
          addressPrefix: '10.0.0.0/24'
          networkSecurityGroup: { id: nsg.id }
        }
      }
      {
        // Delegated to PostgreSQL Flexible Server for VNet injection (Managed DB mode).
        // Unused in Existing mode. The VM (default subnet) reaches the DB intra-VNet.
        name: 'postgres'
        properties: {
          addressPrefix: '10.0.1.0/24'
          delegations: [
            {
              name: 'pgflex'
              properties: { serviceName: 'Microsoft.DBforPostgreSQL/flexibleServers' }
            }
          ]
        }
      }
    ]
  }
}

resource publicIp 'Microsoft.Network/publicIPAddresses@2025-05-01' = {
  name: '${vmName}-pip'
  location: location
  sku: { name: 'Standard' }
  properties: { publicIPAllocationMethod: 'Static' }
}

resource nic 'Microsoft.Network/networkInterfaces@2025-05-01' = {
  name: '${vmName}-nic'
  location: location
  properties: {
    ipConfigurations: [
      {
        name: 'ipconfig1'
        properties: {
          subnet: { id: vnet.properties.subnets[0].id }
          privateIPAllocationMethod: 'Dynamic'
          publicIPAddress: { id: publicIp.id }
        }
      }
    ]
  }
}

// --- Managed database (databaseMode=Managed only): a PRIVATE Azure PostgreSQL Flexible
// Server, VNet-injected into the delegated subnet with a private DNS zone — NO public
// endpoint; only the VM (same VNet) can reach it. broch connects over TLS with the server
// authenticated (SSL Mode=VerifyFull, see pg.bicep) as the server admin to a provisioned
// 'brochdb' — the "external Postgres" the compose expects. ---
resource postgresDnsZone 'Microsoft.Network/privateDnsZones@2024-06-01' = if (databaseMode == 'Managed') {
  name: pgDnsZone
  location: 'global'
}

resource postgresDnsLink 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = if (databaseMode == 'Managed') {
  parent: postgresDnsZone
  name: '${vmName}-pg-link'
  location: 'global'
  properties: {
    registrationEnabled: false
    virtualNetwork: { id: vnet.id }
  }
}

// The server itself lives in pg.bicep so its admin password can come from kv.getSecret() — a Key
// Vault reference ARM resolves at deployment time (only module @secure() params accept it). First
// deploy: the supplied postgresAdminPassword is written to the vault (secPgAdminPassword) and read
// straight back here. Redeploy retry with a BLANK password: the write is skipped (blank never
// overwrites) and getSecret returns the FIRST attempt's value — so a retry needs only the master
// key, and the server's password stays consistent with the stored db-connection-string. A blank
// password with NO stored secret (misused first deploy) fails LOUDLY at deployment time — getSecret
// on a missing secret is an ARM error, not a boot-time brick. Requires enabledForTemplateDeployment
// on the vault (see the keyVault resource).
resource kvForPgSecret 'Microsoft.KeyVault/vaults@2025-05-01' existing = {
  name: kvName
}

module postgresServer 'pg.bicep' = if (databaseMode == 'Managed') {
  name: 'broch-pg-server'
  params: {
    location: location
    kvName: kvName
    pgServerName: pgServerName
    pgAdminUser: pgAdminUser
    pgDatabaseName: pgDatabaseName
    postgresSkuName: postgresSkuName
    administratorLoginPassword: kvForPgSecret.getSecret('pg-admin-password')
    delegatedSubnetResourceId: vnet.properties.subnets[1].id
    privateDnsZoneArmResourceId: postgresDnsZone.id
  }
  // keyVault: the vault (and its enabledForTemplateDeployment) must exist before the nested
  // deployment resolves the secret reference; secPgAdminPassword: a supplied password must land
  // before it is read back (skipped-when-blank is a legal dependsOn).
  dependsOn: [ postgresDnsLink, keyVault, secPgAdminPassword ]
}

// --- Customer-owned secret store. ALWAYS created now: it holds the deploy-time secrets the VM's
// user-assigned identity reads at BOOT (master key, setup token, DB credential, DNS-01 tokens) instead of
// those values living in customData (base64, ARM-Reader-readable). The generated break-glass VM password
// is kept in a SEPARATE vault (bgKeyVault, below) the VM identity canNOT read -- so a broch RCE can't use
// the VM identity to lift the host break-glass password. ACCESS-POLICY mode (not RBAC); this deployment
// writes the secrets via the control plane and grants the VM read via the vault's access policy -- both
// Contributor-covered, so the secrets path needs no Owner/UAA (see the keyVault resource for the why).
// The master key is customer-supplied and never transits Broch/Central (born in the customer tenant); it
// is stored here only so the VM can read it the same way as the rest. ---
// Two vaults per broch, both named for THIS deployment (vmName) + role and SHARING one id, so they read as
// an obvious pair: <vmName>-app-<id> (app secrets, access-policy) and <vmName>-bg-<id> (break-glass, RBAC).
// The <id> is not cosmetic randomness -- Key Vault names are unique across ALL of Azure, so a bare
// <vmName>-app would collide whenever two deployments share a vmName (the Marketplace default is 'broch').
// uniqueString(rg.id, vmName, location) is DETERMINISTIC: the same deployment always recomputes the same
// names, so a redeploy re-targets the same vaults (no churn); a different RG/subscription/region gets
// distinct ones. The LOCATION salt is deliberate: a soft-deleted vault reserves its global
// name for 7 days across ALL regions but is recoverable only in its own region. Without the salt, a
// same-name RG recreated in a DIFFERENT region derived the ghost's exact names and failed with
// VaultAlreadyExists — unfixable except by purge/wait. With it, cross-region recreation derives fresh
// names (clean create, ghosts expire harmlessly) while the one recoverable case — same RG name, same
// region — still re-derives identical names, so the recover pre-pass matches the ghost and targets the
// right vaults. The app vault is always access-policy (never flipped from RBAC, which would need
// Owner/UAA and break Contributor-deployability); its -app- name never collides with the RBAC -bg-
// vault. Length <= 24: take(vmName,12) + '-app-' (5) + id (7) = 24.
// The Azure Marketplace offer's create wizard probes soft-deleted vaults by these literal prefixes
// (with the default vmName) and passes the EXACT matching names as softDeletedVaultNames, which this
// template intersects with the names below to decide what to recover. Changing the vmName default, the
// '-app-'/'-bg-' infixes, or this derivation only means a ghost from the old scheme no longer matches
// the new name — so it is left to expire and the fresh vault is created clean, never a hard failure.
var kvId = take(uniqueString(resourceGroup().id, vmName, location), 7)
var kvBaseName = take(vmName, 12)
var kvName = '${kvBaseName}-app-${kvId}'
var bgKvName = '${kvBaseName}-bg-${kvId}'

// Recover a vault ONLY when its EXACT name is among the soft-deleted names supplied (the wizard's live
// probe, or a raw-form list). Intersecting on the exact computed name — NOT a prefix — is what makes a
// template-version name change safe: a ghost left by an older salt/naming scheme is simply not matched,
// so the createMode:'recover' pre-pass is skipped for it and the fresh (differently-named) vault is
// created clean, instead of the deploy hard-failing on a recover PUT against a name that exists in no
// state. bgKvName is only ever created in password mode, so gate its recovery on usePassword too.
var recoverAppVault = contains(softDeletedVaultNames, kvName)
var recoverBgVault = usePassword && contains(softDeletedVaultNames, bgKvName)

// User-assigned managed identity the VM uses to read the deploy-time secrets from Key Vault at boot.
// (Caddy's AzureDns challenge uses the system-assigned identity instead, added only in that mode and
// granted DNS Zone Contributor by dnsRoleAssignment; see the vm resource.) User-assigned, NOT
// system-assigned, on purpose: its principalId exists BEFORE the VM, so the app vault's access policy
// (below) names it and is in place the instant the vault is created -- cloud-init's boot-time secret
// fetch then does not race grant propagation. Declared ahead of the vault so the vault can reference it.
resource vmIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2024-11-30' = {
  name: '${vmName}-id'
  location: location
}

// Opt-in soft-delete recovery pre-pass for a RECREATED same-name resource group (see the param and
// kv-recover.bicep for the mechanism). Runs BEFORE the vault resources below, which then apply the
// full desired state — the fresh VM identity's access policy, enabledForTemplateDeployment, flags —
// as a normal update over the recovered vaults.
module kvRecover 'kv-recover.bicep' = if (recoverAppVault || recoverBgVault) {
  name: 'broch-kv-recover'
  params: {
    location: location
    kvName: kvName
    bgKvName: bgKvName
    // Each vault is recovered only if its exact name was supplied as soft-deleted (see the derivation
    // above). This also covers the SSH-key-then-password auth-mode flip: no bg ghost exists, its name
    // is not in the list, recoverBg stays false, and its recover PUT never runs.
    recoverApp: recoverAppVault
    recoverBg: recoverBgVault
  }
}

resource keyVault 'Microsoft.KeyVault/vaults@2025-05-01' = {
  name: kvName
  location: location
  dependsOn: [ kvRecover ]
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    // Access-policy mode (NOT RBAC). The VM identity's read grant is a data-plane PROPERTY of the vault,
    // written with Contributor on the vault -- so the deploy needs NO Microsoft.Authorization/
    // roleAssignments/write (i.e. Owner / User Access Administrator). The secret WRITES below are ARM
    // control-plane ops, Contributor-covered either way. 'get' only: the boot-fetch reads named secrets,
    // never lists. This keeps the appliance -- and the Azure Marketplace solution template compiled from
    // this exact file -- deployable by a plain Contributor, which RBAC mode silently broke: an
    // unconditional Key Vault Secrets User role assignment forced Owner/UAA on EVERY deploy. Bonus: access
    // policies are enforced by the vault directly, with no AAD-RBAC replication lag -- shrinking the
    // ~10-min propagation window the boot-fetch retry loop exists to survive (the loop stays as
    // belt-and-suspenders). The break-glass vault (bgKeyVault) stays RBAC: its grant is conditional on
    // adminObjectId, which the Marketplace never sets, so it does not raise the deploy floor.
    // TRADEOFF: accessPolicies/write is ALSO in Contributor, so anyone with Contributor on this RG can add
    // themselves to the policy and read these secrets. That is NOT a new exposure -- a Contributor already
    // has VM-level access (az vm run-command -> cat /opt/broch/.env) -- so the vault is not a boundary against
    // RG Contributors either way. The win is vs a subscription READER (customData was base64 Reader-decodable;
    // the vault is not) and the break-glass password, which stays in the RBAC bgKeyVault a Contributor cannot
    // self-grant. Lock down RG Contributor membership accordingly (README "Secrets & break-glass").
    enableRbacAuthorization: false
    accessPolicies: [
      {
        tenantId: subscription().tenantId
        objectId: vmIdentity.properties.principalId
        permissions: { secrets: [ 'get' ] }
      }
    ]
    // Lets THIS template read pg-admin-password back via getSecret() (the pg module), so a Redeploy
    // retry can leave the password blank. Trust surface: principals with Microsoft.KeyVault/vaults/
    // deploy/action (in Contributor) can reference these secrets from their own deployments — the
    // same class as the accessPolicies/write tradeoff above (an RG Contributor is already inside
    // this boundary via run-command), accepted for the same reason.
    enabledForTemplateDeployment: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
  }
}

// Separate vault holding ONLY the generated break-glass VM password (no-SSH-key mode). The VM's
// user-assigned identity has NO grant here -- so a broch RCE that mints an IMDS vault token cannot read
// the host break-glass password. Only the operator (adminObjectId) can, via the secret-scoped grant below.
resource bgKeyVault 'Microsoft.KeyVault/vaults@2025-05-01' = if (usePassword) {
  name: bgKvName
  location: location
  dependsOn: [ kvRecover ]
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
  }
}

// Rewritten on EVERY deploy (vmPasswordSeed is newGuid() per run). On a retry over an EXISTING VM,
// Azure ignores the adminPassword change, so the vault copy rotates away from the VM's real password —
// the documented "rotates on every redeploy" wart (README); re-read it from the vault, or reset with
// `az vm user update` if Serial Console break-glass is ever needed on such a box.
resource kvVmPassword 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = if (usePassword) {
  parent: bgKeyVault
  name: 'vm-admin-password'
  properties: { value: generatedVmPassword }
}

// Deploy-time secrets the VM fetches at boot (kept OUT of customData). Every deploy AND every retry
// re-supplies them (brochMasterKey and setupToken are ARM-required; the rest are enforced by the wizard
// on first deploys and fail closed at the boot-fetch if omitted on a raw Redeploy-form retry — see
// kvSecretMap).
resource secMasterKey 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = {
  parent: keyVault
  name: 'broch-master-key'
  properties: { value: checkedMasterKey }
}
// Existing mode only — Managed mode's db-connection-string is written by pg.bicep from the
// getSecret-resolved password (one source with the server's own password; see the module header).
resource secDbConn 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = if (databaseMode == 'Existing' && !empty(databaseConnectionString)) {
  parent: keyVault
  name: 'db-connection-string'
  properties: { value: databaseConnectionString }
}
// The Managed admin password lands in the vault standalone so the pg module can read it back via
// getSecret() on a blank-password retry. The module then composes db-connection-string from that
// SAME resolved value (see pg.bicep) — the standalone password and the one inside the connection
// string share one source and cannot be written from different values.
resource secPgAdminPassword 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = if (databaseMode == 'Managed' && !empty(postgresAdminPassword)) {
  parent: keyVault
  name: 'pg-admin-password'
  properties: { value: postgresAdminPassword }
}
resource secPgPassword 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = if (databaseMode == 'Local') {
  parent: keyVault
  name: 'postgres-password'
  properties: { value: localDbPassword }
}
// The setup token, on every deploy like the master key. Broch ignores it once an identity provider is
// set up in the app.
resource secSetupToken 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = {
  parent: keyVault
  name: 'broch-setup-token'
  properties: { value: checkedSetupToken }
}
resource secCloudflare 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = if (!empty(cloudflareApiToken)) {
  parent: keyVault
  name: 'cloudflare-api-token'
  properties: { value: cloudflareApiToken }
}
resource secAzureDnsSecret 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = if (!empty(azureClientSecret)) {
  parent: keyVault
  name: 'azure-dns-client-secret'
  properties: { value: azureClientSecret }
}
resource secAwsKeyId 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = if (!empty(awsAccessKeyId)) {
  parent: keyVault
  name: 'aws-access-key-id'
  properties: { value: awsAccessKeyId }
}
resource secAwsSecret 'Microsoft.KeyVault/vaults/secrets@2025-05-01' = if (!empty(awsSecretAccessKey)) {
  parent: keyVault
  name: 'aws-secret-access-key'
  properties: { value: awsSecretAccessKey }
}

// Optional: let the deployer read the BREAK-GLASS PASSWORD. Scoped to the break-glass VAULT (which holds
// ONLY vm-admin-password), so adminObjectId (e.g. a shared CI/CD principal) gains read on that and nothing
// else -- never the master key / setup token / DB credential / DNS tokens, which live in the app vault and
// are the VM identity's to read. Scoping to the vault (not the conditional secret resource) also avoids a
// conditional-scope mismatch some Bicep toolchains reject. Only meaningful when a break-glass password
// exists (no SSH key supplied); with an SSH key there is nothing to grant.
resource kvReadGrant 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(adminObjectId) && usePassword) {
  scope: bgKeyVault
  name: guid(bgKeyVault.id, adminObjectId, 'kv-secrets-user')
  properties: {
    principalId: adminObjectId
    principalType: adminObjectType
    // Key Vault Secrets User
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
  }
}

// Boot-fetch map: ENVKEY=secret-name pairs, ';'-joined. cloud-init splits this, fetches each from Key
// Vault via the VM identity, and appends KEY=value to /opt/broch/.env. The list is a PURE FUNCTION OF
// THE SELECTIONS (databaseMode / dnsProvider) — deliberately NOT of which
// secret params were supplied — for two load-bearing reasons:
// 1. customData is identical across every same-selection attempt, and Azure REJECTS a customData
//    change on an existing VM (PropertyChangeNotAllowed). A param-driven list would bake a DIFFERENT
//    fetch list into the VM whenever a retry's supplied-param set differed from the first attempt's —
//    leaving a VM that no corrected redeploy can ever fix (only deletion recovers it).
// 2. Fail closed over half-deployed: the raw Redeploy form cannot make a DNS credential conditionally
//    required, so an omitted-but-selected secret must brick the boot (fetch halts on the missing vault
//    secret; broch.service is never enabled) rather than come up without TLS and look healthy.
// The setup token is always listed: it is required like the master key, and Broch ignores it once an
// identity provider is set up in the app.
var kvSecretMap = join(filter([
  'BROCH_MASTER_KEY=broch-master-key'
  'BROCH_SETUP_TOKEN=broch-setup-token'
  databaseMode == 'Local' ? 'POSTGRES_PASSWORD=postgres-password' : 'BROCH_DB_CONNECTION_STRING=db-connection-string'
  dnsProvider == 'Cloudflare' ? 'CLOUDFLARE_API_TOKEN=cloudflare-api-token' : ''
  dnsProvider == 'AzureDnsServicePrincipal' ? 'AZURE_DNS_CLIENT_SECRET=azure-dns-client-secret' : ''
  dnsProvider == 'Route53' ? 'AWS_ACCESS_KEY_ID=aws-access-key-id' : ''
  dnsProvider == 'Route53' ? 'AWS_SECRET_ACCESS_KEY=aws-secret-access-key' : ''
], item => !empty(item)), ';')

// Dedicated data disk, attached in EVERY database mode. A SEPARATE resource so state survives VM
// recreation: createOption Empty is create-once (a redeploy never wipes it), and the VM attaches
// it. It backs /var/lib/docker/volumes, which holds ALL Docker named volumes: Caddy's cert/ACME
// store (caddy_data) in every mode — so a VM recreate re-uses the issued certificate instead of
// re-requesting from Let's Encrypt production (~5 duplicate certs/week/hostname; repeated
// recreates without this disk hit that limit and lock TLS issuance out for up to a week) — plus
// the bundled Postgres data dir in Local mode. Standard SSD is plenty for both.
resource dataDisk 'Microsoft.Compute/disks@2025-01-02' = {
  name: '${vmName}-data'
  location: location
  sku: { name: 'StandardSSD_LRS' }
  properties: {
    creationData: { createOption: 'Empty' }
    diskSizeGB: dataDiskSizeGb
    // The disk holds the TLS private keys (Caddy cert store) and, in Local mode, the bundled
    // Postgres data dir (pg_wal + all user state). Block the SAS-export path so a Contributor on
    // the RG can't `az disk grant-access` to download the raw ext4 image out-of-band — the data is
    // reachable only through the VM. publicNetworkAccess=Disabled is belt-and-suspenders (DenyAll
    // already covers it) and makes the hardened intent explicit.
    networkAccessPolicy: 'DenyAll'
    publicNetworkAccess: 'Disabled'
  }
}

resource vm 'Microsoft.Compute/virtualMachines@2025-04-01' = {
  name: vmName
  location: location
  // User-assigned identity ALWAYS (cloud-init reads the deploy-time secrets from Key Vault with it).
  // System-assigned is ADDED only for AzureDns managed-identity mode: Caddy's DefaultAzureCredential
  // (no client_id) picks the system-assigned identity that holds DNS Zone Contributor (granted below),
  // while cloud-init's KV fetch selects the user-assigned identity explicitly by client_id — so the two
  // never collide. The user-assigned identity exists before the app vault, so the vault's access policy
  // names it at creation and the boot-time fetch has an immediate (no-propagation-lag) data-plane grant.
  identity: {
    type: azureDnsManagedIdentity ? 'SystemAssigned, UserAssigned' : 'UserAssigned'
    userAssignedIdentities: { '${vmIdentity.id}': {} }
  }
  properties: {
    hardwareProfile: { vmSize: vmSize }
    osProfile: {
      computerName: vmName
      adminUsername: adminUsername
      customData: base64(checkedCloudInit)
      // No SSH key => generated password (break-glass via Serial Console; inbound SSH stays
      // closed by default). BYO key => key-only auth, no password. The password derives from a
      // @secure() seed param; the var loses the secure flag, hence the suppression.
      #disable-next-line use-secure-value-for-secure-inputs
      adminPassword: usePassword ? generatedVmPassword : null
      linuxConfiguration: {
        disablePasswordAuthentication: !usePassword
        ssh: usePassword ? null : {
          publicKeys: [
            {
              path: '/home/${adminUsername}/.ssh/authorized_keys'
              keyData: adminSshPublicKey
            }
          ]
        }
      }
    }
    storageProfile: {
      imageReference: {
        publisher: 'Canonical'
        offer: 'ubuntu-24_04-lts'
        sku: imageSku
        version: 'latest'
      }
      osDisk: {
        createOption: 'FromImage'
        managedDisk: { storageAccountType: 'Premium_LRS' }
      }
      // Attach the dedicated data disk in EVERY mode (it backs /var/lib/docker/volumes: the Caddy
      // cert store always, plus the Local-mode Postgres data). It is a separate resource (created
      // empty / never wiped by redeploy), so that state survives VM recreation. Declaring the
      // attachment unconditionally also means a redeploy in a DIFFERENT database mode can never
      // present a dataDisks:[] desired state that would detach the disk mid-flight.
      dataDisks: [
        {
          lun: 0
          createOption: 'Attach'
          // Detach (not Delete) on VM deletion: the whole point of the separate disk resource is that
          // the data survives `az vm delete` / a recreate. Already Azure's default for an attached
          // pre-existing disk, but stating it makes the durability guarantee ARM-enforced and unchecks
          // the disk in the Portal's "Delete VM" dialog, preventing an accidental data wipe.
          deleteOption: 'Detach'
          managedDisk: { id: dataDisk.id }
        }
      ]
    }
    networkProfile: { networkInterfaces: [ { id: nic.id } ] }
    // Managed boot diagnostics — REQUIRED for Azure Serial Console, the break-glass path when no
    // SSH key is set (the generated password is only reachable via Serial Console).
    diagnosticsProfile: { bootDiagnostics: { enabled: true } }
  }
  // Wait for the app vault (which carries the VM identity's access-policy read grant) + ALL the
  // deploy-time secrets before the VM boots and fetches, so the boot-time KV read never races their
  // creation. (The secrets dependsOn the vault, so its access policy is in place too.) Conditional secrets
  // that aren't deployed (their `if` is false) are silently skipped in dependsOn. (The boot-fetch also retries, and only writes its
  // completion sentinel after every secret lands -- so a missed one fails closed rather than starting
  // broch half-configured.) Managed mode additionally waits for the provisioned DB (broch runs EF
  // migrations against it on boot; the chain pulls in the private DNS link too).
  dependsOn: databaseMode == 'Managed' ? [kvVmPassword, secMasterKey, secSetupToken, secCloudflare, secAzureDnsSecret, secAwsKeyId, secAwsSecret, postgresServer] : [kvVmPassword, secMasterKey, secDbConn, secPgPassword, secSetupToken, secCloudflare, secAzureDnsSecret, secAwsKeyId, secAwsSecret]
}

// Auto-grant the VM's managed identity "DNS Zone Contributor" on the DNS zone's resource group,
// so Caddy's ACME DNS-01 works with NO manual post-deploy step. Scoped to the RG (Caddy is
// configured with the RG, not a single zone — it finds the zone matching the hostname, which may be
// any ancestor of it). dnsSubzone=Create skips it: that zone is the host itself, so the grant below
// is zone-scoped. Requires the deployer to have Owner / User Access Administrator on that RG; a
// deployer with only
// Contributor uses dnsProvider=AzureDnsServicePrincipal instead. RBAC propagation is eventual —
// Caddy retries issuance until the grant lands.
module dnsRoleAssignment 'dns-role.bicep' = if (azureDnsManagedIdentity && !createsSubzone) {
  name: 'broch-dns-role'
  scope: resourceGroup(dnsZoneResourceGroup)
  params: {
    principalId: vm.identity!.principalId
  }
}

// dnsSubzone=Create: the Broch host's own public zone, in this resource group. The customer delegates
// it from the parent zone with the NS records in the subzoneNameServers output. It goes when the
// resource group is deleted; a new deployment's zone gets new name servers. Once it is gone, the
// parent's NS records for it dangle and must be removed: a dangling delegation to a cloud DNS service
// can be taken over (README, "An Azure DNS zone for Broch only").
resource brochSubzone 'Microsoft.Network/dnsZones@2018-05-01' = if (createsSubzone) {
  name: checkedSubzoneName
  location: 'global'
  properties: {
    zoneType: 'Public'
  }
}

// DNS Zone Contributor for the VM's system-assigned identity (the one Caddy's Azure DNS module uses) on
// the created zone only, not its resource group: it can write the certificate challenge and the A
// records there and nowhere else. The zone is named exactly the Broch host, so Caddy's zone lookup
// (the SOA of _acme-challenge.<host>, once delegated) and the dynamic_dns block both name it. The
// deployer needs Owner or User Access Administrator on this resource group, as dnsProvider=AzureDns
// already does on the zone's. RBAC propagation is eventual; Caddy retries until the grant lands. A
// module so the assignment's name includes the principal (dns-zone-role.bicep says why).
module subzoneDnsRole 'dns-zone-role.bicep' = if (createsSubzone) {
  name: 'broch-dns-zone-role'
  params: {
    zoneName: brochSubzone.name
    principalId: vm.identity!.principalId
  }
}

// Human-readable SSH state for the vmAccess output (extracted to avoid deeply-nested ternaries).
var sshState = empty(sshAllowedCidr) ? 'closed' : 'limited to ${sshAllowedCidr}'
var sshStateWithHint = empty(sshAllowedCidr) ? 'closed (set sshAllowedCidr to open it)' : 'limited to ${sshAllowedCidr}'

// Cold-start expectation for the customer: the ARM deployment reports success several minutes
// before the appliance is reachable (VM boot + image pull + DNS propagation + ACME issuance).
// Surface it as an output so the portal shows it right when the customer is about to hit the URL,
// so the first-boot wait is not misread as a failed deploy.
output readiness string = createsSubzone
  // dnsSubzone=Create: nothing resolves until the customer's delegation exists.
  ? 'First boot takes ~3-10 minutes, but https://${wildcardHostname} will not load until you add the NS records in subzoneDelegationHint, they resolve, and Let\'s Encrypt issues the certificate -- this is expected, not a failed deploy. The appliance is ready when https://${wildcardHostname}/healthz returns 200.'
  : 'First boot takes ~3-10 minutes: VM provisioning, container pulls, DNS propagation, and Let\'s Encrypt TLS issuance. https://${wildcardHostname} will not load until this finishes -- this is expected, not a failed deploy. The appliance is ready when https://${wildcardHostname}/healthz returns 200.'
output publicIpAddress string = publicIp.properties.ipAddress
output dnsHint string = dnsAutoRecords == 'Auto'
  ? 'dnsAutoRecords=Auto: the appliance creates and maintains the A records ${wildcardHostname} and *.${wildcardHostname} -> ${publicIp.properties.ipAddress} itself; there are none to create.'
  // The created zone hides any record for the host at the parent, so Manual records go in it.
  : createsSubzone
  ? 'Create A records in the Azure DNS zone this deployment created, ${checkedSubzoneName} (not in ${dnsZone}): @ and * -> ${publicIp.properties.ipAddress}.'
  : 'Create A records: ${wildcardHostname} and *.${wildcardHostname} -> ${publicIp.properties.ipAddress} (DNS-only / grey-cloud on Cloudflare)'
// Developer Access: the loopback record is the operator's (it never points at this VM, so the
// appliance's automatic records don't make it).
output accessDnsHint string = empty(checkedAccessDomain)
  ? 'Developer Access is off (accessSubdomain is empty).'
  : 'Developer Access: create *.${checkedAccessDomain} A 127.200.0.1 (DNS-only / grey-cloud on Cloudflare). It resolves to each developer\'s own machine; the appliance does not create it.'
output databaseHost string = databaseMode == 'Managed' ? pgHost : (databaseMode == 'Local' ? 'local (PostgreSQL on this VM)' : 'external (you supplied the connection string)')
output keyVaultName string = keyVault.name
output breakGlassKeyVaultName string = usePassword ? bgKvName : ''
output managedIdentityPrincipalId string = vm.?identity.?principalId ?? ''
// The user-assigned identity the app vault's access policy grants secret-read; cloud-init's boot-time
// fetch selects it by client_id. It holds no DNS rights: in dnsProvider=AzureDns mode, DNS Zone
// Contributor goes to the system-assigned identity (managedIdentityPrincipalId above, present only in
// that mode), which Caddy's Azure DNS module picks because it is configured without a client_id.
output vmIdentityPrincipalId string = vmIdentity.properties.principalId
output dnsRoleAssignment string = createsSubzone
  ? 'DNS Zone Contributor granted automatically on the created zone "${checkedSubzoneName}" only.'
  : azureDnsManagedIdentity ? 'DNS Zone Contributor granted automatically on resource group "${dnsZoneResourceGroup}".' : '(provider authenticates with a supplied credential; no role assignment)'
// dnsSubzone=Create: the created zone's name servers, to add as NS records for the Broch host at the
// parent zone's DNS provider. Empty with dnsSubzone=Existing.
output subzoneNameServers array = createsSubzone ? brochSubzone!.properties.nameServers : []
output subzoneDelegationHint string = createsSubzone
  ? 'At the DNS provider for ${dnsZone}, add NS records for ${checkedSubzoneName} with these values: ${join(brochSubzone!.properties.nameServers, ', ')}. Broch\'s certificate is issued once the delegation resolves; Caddy retries with a growing wait, so restart Caddy after adding them (README). Before deleting this resource group, remove these NS records: a delegation to a deleted zone can be taken over.'
  : 'dnsSubzone is Existing: no DNS zone was created.'
// Sign-in setup: a fresh install starts in it, and this is the page where the deployer enters the
// setupToken they supplied (Broch 2.1.0 and later).
output setupUrl string = uri('https://${wildcardHostname}', '/setup/identity')
output vmAccess string = usePassword ? 'No SSH key set; inbound SSH ${sshState}. Break-glass: Azure Serial Console as "${adminUsername}" (password in Key Vault "${bgKvName}", secret "vm-admin-password"), or `az vm run-command`.' : 'SSH key set for "${adminUsername}"; inbound SSH ${sshStateWithHint}.'
