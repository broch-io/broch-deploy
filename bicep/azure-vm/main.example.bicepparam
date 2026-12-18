// Example parameters for main.bicep. Copy to a local `main.bicepparam` and fill in.
// DO NOT commit real secrets — pass brochMasterKey / cloudflareApiToken on the
// CLI (--parameters) or via Key Vault references instead, and keep your real
// .bicepparam out of git.
using 'main.bicep'

// --- Networking / access ---
// SSH is closed by default (no inbound 22) and the VM is provisioned with a generated
// break-glass password — manage via `az vm run-command` / Serial Console. No SSH key
// required. Uncomment ONLY if you specifically want key-based SSH (then also set a CIDR):
// param adminSshPublicKey = 'ssh-ed25519 AAAA...your-public-key... you@example'
// param sshAllowedCidr    = '203.0.113.0/24'
// Optional, no-SSH-key mode only: AAD object ID granted read on the generated break-glass VM
// password (not the app secrets):
// param adminObjectId = '<your-user-or-group-object-id>'

// Master key — REQUIRED (>=32 chars). The at-rest encryption root; generate with
// `openssl rand -base64 48` and supply the SAME value on every (re)deploy. For an existing DB,
// use that database's key (a different key can't decrypt its data: Broch keeps it and starts
// unconfigured until it gets the right key; a change an admin makes meanwhile replaces what it kept).
// Prefer --parameters over committing.
param brochMasterKey = '<run: openssl rand -base64 48>' // placeholder is <32 chars on purpose — @minLength rejects it until you replace it

// Setup token — REQUIRED (>=32 chars). The one-time token you enter on the setupUrl page to set sign-in
// up in the app; generate it with `openssl rand -hex 32` and save it until sign-in is set up (README
// "Sign-in setup"). Prefer --parameters over committing.
param setupToken = '<run: openssl rand -hex 32>' // placeholder is <32 chars on purpose — @minLength rejects it until you replace it

// --- Database: Existing (bring your own) | Managed (provision a private Flex Server) | Local (on the VM) ---
param databaseMode = 'Existing'
// Existing: SSL Mode=VerifyFull authenticates the server (certificate chain + hostname) as well as
// encrypting; Require only encrypts. Azure Flexible Server chains to public roots, so no CA file is needed.
param databaseConnectionString = 'Host=mydb.postgres.database.azure.com;Database=brochdb;Username=<user>;Password=<pw>;SSL Mode=VerifyFull' // prefer --parameters
// Managed (set databaseMode = 'Managed' above, then):
// param postgresAdminPassword = '<strong-password>'  // prefer --parameters
// param postgresSkuName       = 'Standard_B1ms'      // B1ms | B2s | D2ds_v5 | D4ds_v5
// Local (set databaseMode = 'Local'): Postgres runs ON the VM on a small dedicated data disk —
// zero prerequisites, but YOU manage backups (no automated backups / PITR). Optional size override:
// param dataDiskSizeGb = 4   // GiB; Broch's DB is tiny — size up only for large audit-log history
// Optional hardening: by default the Local Postgres password is DERIVED (computable by anyone with
// Reader on the subscription). Set an explicit one for any deployment where the VM identity could be
// compromised, and re-supply the SAME value on every redeploy (Postgres keeps its first password):
// param localDbAdminPassword = '<strong-password>'  // prefer --parameters
// NOTE: re-pass databaseMode = 'Local' on every redeploy. The <vmName>-data disk stays attached in
// every mode, but a VM deployed in another mode ignores the database on it.

// --- Domain + TLS (bring your own domain) ---
// The public hostname is composed from the zone + share subdomain: this serves
// broch.example.com and *.broch.example.com. shareSubdomain is required: Broch does not run at the apex.
param dnsZone = 'example.com'
param shareSubdomain = 'broch'
// Caddy issues the certificates from Let's Encrypt (ACME DNS-01). Need your own certificate? Use the
// Docker Compose with-postgres-byo-cert variant instead of this template.
param acmeEmail = 'ops@example.com'
// DNS-01 provider. Pick one and set its credentials:
param dnsProvider = 'Cloudflare'
param cloudflareApiToken = '<cloudflare-zone-dns-token>' // Zone:Read + DNS:Edit; prefer --parameters
// Azure DNS (zone in this subscription; dnsZoneResourceGroup is required) — managed identity. The
// template grants it DNS Zone Contributor, which needs Owner/UAA; with only Contributor, use the
// service principal below:
// param dnsProvider          = 'AzureDns'
// param dnsZoneResourceGroup = '<dns-zone-resource-group>'
// Azure DNS — service principal (Contributor is enough; pre-grant the SP on the zone):
// param dnsProvider       = 'AzureDnsServicePrincipal'
// param dnsZoneResourceGroup = '<dns-zone-resource-group>'
// param azureTenantId     = '<tenant-id>'
// param azureClientId     = '<app-client-id>'
// param azureClientSecret = '<app-client-secret>'      // prefer --parameters
// AWS Route 53:
// param dnsProvider        = 'Route53'
// param awsAccessKeyId     = '<aws-access-key-id>'
// param awsSecretAccessKey = '<aws-secret-access-key>' // prefer --parameters
// A new Azure DNS zone for broch.example.com only, created in this resource group: no token and no
// access to example.com's zone. Add the subzoneNameServers output as NS records for broch.example.com
// at example.com's DNS provider. Developer Access stays off with it.
// param dnsProvider          = 'AzureDns'
// param dnsSubzone           = 'Create'
// param dnsZoneResourceGroup = '<this-deployment-resource-group>'
// Developer Access (optional): Caddy also issues *.access.<dnsZone> with the same credential.
// param accessSubdomain = 'access'

// Sign-in is set up IN-APP after the deploy, not here: open the setupUrl output and enter the
// setupToken above (README, "Sign-in setup").
// Telemetry, logging, and the license are configured IN-APP (Admin UI) after first
// sign-in too. The central server URL defaults to https://api.broch.io in code.

// --- Optional ---
// param vmSize   = 'Standard_B2ps_v2' // ARM64; check family quota/availability in your region
// param imageSku = 'server-arm64'     // required with an ARM64 vmSize
// param brochVersion = '2.1.3'     // defaults to a concrete pinned version; used when the VM is created or
//                                    // recreated. Upgrade a running VM in place (README "Pulling a new Broch image").
// Private pre-release/beta image — server/username default to GHCR, so set only the token:
// param brochImage = 'ghcr.io/broch-io/broch-beta'
// param registryPassword = '<registry-token>'  // prefer --parameters
